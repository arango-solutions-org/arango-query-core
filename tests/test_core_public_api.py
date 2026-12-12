"""Unit tests for the previously untested core public API surface (#26 C-14).

Covers AqlFragment/AqlQuery, AqlExecutor/safe_execute/explain_aql,
ExtensionPolicy/ExtensionRegistry, is_valid_collection_name/COLLECTION_NAME_RE,
MappingResolver endpoint inference and statistics helpers, OpenAI/OpenRouter
HTTP request/response mapping, and cached_few_shot_index.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from arango_query_core import (
    COLLECTION_NAME_RE,
    AqlExecutor,
    AqlFragment,
    AqlQuery,
    CoreError,
    ExtensionPolicy,
    ExtensionRegistry,
    MappingBundle,
    MappingResolver,
    RelationshipStats,
    explain_aql,
    is_valid_collection_name,
    safe_execute,
)
from arango_query_core.nl import OpenAIProvider, OpenRouterProvider, cached_few_shot_index

# ── AqlFragment & AqlQuery ──────────────────────────────────────────────────


def test_aql_fragment_add_merges_text_and_bind_vars() -> None:
    a = AqlFragment("FOR n IN nodes  ", {"x": 1, "shared": "ok"})
    b = AqlFragment("  FILTER n.x == @x RETURN n", {"shared": "ok", "y": 2})
    c = a + b
    assert c.text == "FOR n IN nodes\nFILTER n.x == @x RETURN n"
    assert c.bind_vars == {"x": 1, "shared": "ok", "y": 2}
    assert (AqlFragment("") + AqlFragment("RETURN 1")).text == "RETURN 1"
    assert AqlFragment("RETURN 1").__add__("not-a-fragment") is NotImplemented  # type: ignore[arg-type]


def test_aql_fragment_bind_var_collision_raises_core_error() -> None:
    a = AqlFragment("RETURN @x", {"x": 1})
    b = AqlFragment("RETURN @x", {"x": 2})
    with pytest.raises(CoreError) as exc:
        _ = a + b
    assert exc.value.code == "BIND_VAR_COLLISION"


# ── Collection name guard ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("users", True),
        ("_edges", True),
        ("Order-Items_2026", True),
        ("a" * 256, True),
        ("a" * 257, False),
        ("", False),
        ("1starts_with_digit", False),
        ("has space", False),
        ("bad`backtick", False),
        ("line\nbreak", False),
    ],
)
def test_is_valid_collection_name(name: str, expected: bool) -> None:
    assert is_valid_collection_name(name) is expected
    assert bool(COLLECTION_NAME_RE.match(name)) is expected


# ── ExtensionPolicy & ExtensionRegistry ─────────────────────────────────────


def test_extension_policy_and_registry() -> None:
    disabled = ExtensionRegistry()
    disabled.register_function("arango.fn", lambda ast, ctx: ("fn", ast, ctx))
    with pytest.raises(CoreError) as exc:
        disabled.compile_function("arango.fn", "a", "c")
    assert exc.value.code == "EXTENSIONS_DISABLED"

    policy = ExtensionPolicy(
        enabled=True,
        allowlist={"arango.ok", "arango.proc", "arango.denied"},
        denylist={"arango.denied"},
    )
    reg = ExtensionRegistry(policy=policy)
    reg.register_function("arango.ok", lambda ast, ctx: f"fn:{ast}:{ctx}")
    reg.register_procedure("arango.proc", lambda ast, ctx: f"proc:{ast}:{ctx}")

    assert reg.compile_function("arango.ok", "x", 1) == "fn:x:1"
    assert reg.compile_procedure("arango.proc", "y", 2) == "proc:y:2"

    with pytest.raises(CoreError) as denied_exc:
        reg.compile_function("arango.denied", "x", 1)
    assert denied_exc.value.code == "EXTENSION_DENIED"

    with pytest.raises(CoreError) as not_allowed:
        reg.compile_function("arango.other", "x", 1)
    assert not_allowed.value.code == "EXTENSION_NOT_ALLOWED"

    open_reg = ExtensionRegistry(policy=ExtensionPolicy(enabled=True))
    with pytest.raises(CoreError) as unknown_fn:
        open_reg.compile_function("arango.missing", "x", 1)
    assert unknown_fn.value.code == "UNKNOWN_EXTENSION"
    with pytest.raises(CoreError) as unknown_proc:
        open_reg.compile_procedure("arango.missing", "x", 1)
    assert unknown_proc.value.code == "UNKNOWN_EXTENSION"


# ── AqlExecutor, safe_execute, explain_aql ──────────────────────────────────


class _FakeAql:
    def __init__(self, *, explain_result: Any = None, explain_error: Exception | None = None) -> None:
        self.executed: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.explain_result = explain_result if explain_result is not None else {"plan": {}}
        self.explain_error = explain_error

    def execute(self, text: str, *, bind_vars: dict[str, Any], **kwargs: Any) -> list[dict[str, Any]]:
        self.executed.append((text, dict(bind_vars), dict(kwargs)))
        return [{"ok": True}]

    def explain(self, text: str, *, bind_vars: dict[str, Any]) -> Any:
        if self.explain_error is not None:
            raise self.explain_error
        return self.explain_result


class _FakeDb:
    def __init__(self, aql: _FakeAql) -> None:
        self.aql = aql


@dataclass
class _Session:
    tenant_id: str
    tenant_key: str


def test_aql_executor_forwards_query_and_kwargs() -> None:
    aql = _FakeAql()
    ex = AqlExecutor(_FakeDb(aql))
    q = AqlQuery("RETURN @v", {"v": 7})
    assert ex.execute(q, batch_size=10, full_count=True) == [{"ok": True}]
    assert aql.executed == [("RETURN @v", {"v": 7}, {"batch_size": 10, "full_count": True})]


def test_safe_execute_enforces_session_binds_and_validator() -> None:
    aql = _FakeAql()
    db = _FakeDb(aql)
    session = _Session(tenant_id="t-real", tenant_key="k-real")

    with pytest.raises(PermissionError, match="no authenticated session"):
        safe_execute(
            db=db,
            aql="RETURN 1",
            client_bind_vars={},
            session=None,
            validator=lambda **_: None,
            manifest=None,
            sharding_profile=None,
        )

    # Session overrides caller-supplied tenantId/tenantKey when referenced.
    seen_validator_kwargs: dict[str, Any] = {}

    def ok_validator(**kwargs: Any) -> None:
        seen_validator_kwargs.update(kwargs)

    cursor, bv = safe_execute(
        db=db,
        aql="FOR d IN docs FILTER d.tid == @tenantId AND d.tk == @tenantKey AND d.x == @x RETURN d",
        client_bind_vars={"tenantId": "spoofed", "tenantKey": "spoofed", "x": 42},
        session=session,
        validator=ok_validator,
        manifest={"v": 1},
        sharding_profile={"s": 1},
        execute_kwargs={"batch_size": 25},
    )
    assert cursor == [{"ok": True}]
    assert bv == {"tenantId": "t-real", "tenantKey": "k-real", "x": 42}
    assert seen_validator_kwargs["bind_vars"] == bv
    assert aql.executed[-1][2] == {"batch_size": 25}

    # Unreferenced tenantId/tenantKey (including @@tenantId or @tenantIdentifier) are dropped.
    _, bv_global = safe_execute(
        db=db,
        aql="FOR c IN @@tenantId FILTER c.id == @tenantIdentifier RETURN c",
        client_bind_vars={"tenantId": "inert", "tenantKey": "inert", "tenantIdentifier": "abc"},
        session=session,
        validator=ok_validator,
        manifest=None,
        sharding_profile=None,
    )
    assert bv_global == {"tenantIdentifier": "abc"}

    # Validator refusal prevents execution.
    before = len(aql.executed)

    def deny(**_: Any) -> None:
        raise RuntimeError("tenant scope violation")

    with pytest.raises(RuntimeError, match="tenant scope violation"):
        safe_execute(
            db=db,
            aql="RETURN 1",
            client_bind_vars={},
            session=session,
            validator=deny,
            manifest=None,
            sharding_profile=None,
        )
    assert len(aql.executed) == before


def test_explain_aql_success_error_dict_and_exception_summary() -> None:
    ok, msg = explain_aql(_FakeDb(_FakeAql(explain_result={"plan": {}})), "RETURN 1")
    assert (ok, msg) == (True, "")

    ok2, msg2 = explain_aql(
        _FakeDb(_FakeAql(explain_result={"error": True, "errorMessage": "syntax error near X"})),
        "BAD",
    )
    assert (ok2, msg2) == (False, "syntax error near X")

    long_err = RuntimeError("first line: " + "x" * 600 + "\nsecond line detail")
    ok3, msg3 = explain_aql(_FakeDb(_FakeAql(explain_error=long_err)), "BAD")
    assert ok3 is False
    assert "\n" not in msg3
    assert len(msg3) == 500
    assert msg3.endswith("...")

    # The server's error dict is cut the same way: one line, "..." marking a cut.
    long_dict = {"error": True, "errorMessage": "planner: " + "y" * 600 + "\ndetail"}
    ok4, msg4 = explain_aql(_FakeDb(_FakeAql(explain_result=long_dict)), "BAD")
    assert ok4 is False and "\n" not in msg4 and len(msg4) == 500 and msg4.endswith("...")


# ── MappingResolver helpers & statistics ────────────────────────────────────


def _stats_resolver() -> MappingResolver:
    bundle = MappingBundle(
        conceptual_schema={
            "entities": [
                {"name": "Person", "properties": []},
                {"name": "Movie", "properties": []},
                {"name": "Tag", "properties": []},
            ],
            "relationships": [
                {"type": "REVIEWED", "fromEntity": "Person", "toEntity": "Movie"},
                {"type": "KNOWS", "fromEntity": "Person", "toEntity": "Person"},
                {"type": "TAGGED", "fromEntity": ["Person", "Movie"], "toEntity": "Tag"},
            ],
        },
        physical_mapping={
            "entities": {
                "Person": {"style": "COLLECTION", "collectionName": "persons"},
                "Movie": {"style": "COLLECTION", "collectionName": "movies"},
                "Tag": {"style": "LABEL", "collectionName": "nodes", "typeField": "t", "typeValue": "Tag"},
            },
            "relationships": {
                "REVIEWED": {"style": "DEDICATED_COLLECTION", "edgeCollectionName": "reviewed"},
                "KNOWS": {"style": "DEDICATED_COLLECTION", "edgeCollectionName": "knows"},
                "TAGGED": {"style": "GENERIC_WITH_TYPE", "edgeCollectionName": "reviewed"},
            },
        },
        metadata={
            "statistics": {
                "entities": {"Person": {"estimated_count": 100}},
                "collections": {"persons": {"count": 100}},
                "relationships": {
                    "REVIEWED": {
                        "edge_count": 500,
                        "source_count": 100,
                        "target_count": 50,
                        "avg_out_degree": 10.0,
                        "avg_in_degree": 1.0,
                        "cardinality_pattern": "1:N",
                        "selectivity": 0.5,
                    },
                    "KNOWS": {
                        "edge_count": 200,
                        "avg_out_degree": 1.0,
                        "avg_in_degree": 10.0,
                    },
                    "TAGGED": {
                        "edge_count": 50,
                        "avg_out_degree": 2.0,
                        "avg_in_degree": 2.0,
                    },
                },
            }
        },
    )
    return MappingResolver(bundle)


def test_resolver_infer_endpoint_label_and_collections() -> None:
    r = _stats_resolver()
    assert r.infer_endpoint_label("REVIEWED", "OUTBOUND") == "Movie"
    assert r.infer_endpoint_label("REVIEWED", "INBOUND") == "Person"
    assert r.infer_endpoint_label("REVIEWED", "ANY") is None
    assert r.infer_endpoint_label("KNOWS", "ANY") == "Person"
    # Union domain or non-COLLECTION endpoint returns None.
    assert r.infer_endpoint_label("TAGGED", "INBOUND") is None
    assert r.infer_endpoint_label("TAGGED", "OUTBOUND") is None
    assert r.infer_endpoint_label("MISSING", "OUTBOUND") is None

    assert r.all_entity_labels() == ["Person", "Movie", "Tag"]
    assert r.all_relationship_types() == ["REVIEWED", "KNOWS", "TAGGED"]
    assert r.all_edge_collections() == ["reviewed", "knows"]


def test_resolver_statistics_and_preferred_direction() -> None:
    r = _stats_resolver()
    assert r.estimated_count("Person") == 100
    assert r.estimated_count("Missing") is None
    assert r.collection_count("persons") == 100
    assert r.collection_count("missing") is None

    rs = r.relationship_stats("REVIEWED")
    assert rs == RelationshipStats(
        edge_count=500,
        source_count=100,
        target_count=50,
        avg_out_degree=10.0,
        avg_in_degree=1.0,
        cardinality_pattern="1:N",
        selectivity=0.5,
    )
    assert r.relationship_stats("MISSING") is None

    assert r.preferred_traversal_direction("REVIEWED") == "INBOUND"
    assert r.preferred_traversal_direction("KNOWS") == "OUTBOUND"
    assert r.preferred_traversal_direction("TAGGED") is None
    assert r.preferred_traversal_direction("MISSING") is None


# ── OpenAI / OpenRouter HTTP paths & cached_few_shot_index ──────────────────


def test_openai_and_openrouter_http_request_and_usage_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import requests

    captured: list[tuple[str, dict[str, str], dict[str, Any], int]] = []

    class _Resp:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "MATCH (n) RETURN n"}}],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 15,
                    "total_tokens": 135,
                    "prompt_tokens_details": {"cached_tokens": 80},
                },
            }

    def fake_post(url: str, *, headers: dict[str, str], json: dict[str, Any], timeout: int) -> _Resp:
        captured.append((url, headers, json, timeout))
        return _Resp()

    monkeypatch.setattr(requests, "post", fake_post)

    oa = OpenAIProvider(api_key="oa-key", base_url="https://oa.example/v1", model="gpt-5", timeout=15)
    text, usage = oa.generate("SYS", "USR")
    assert text == "MATCH (n) RETURN n"
    assert usage == {
        "prompt_tokens": 120,
        "completion_tokens": 15,
        "total_tokens": 135,
        "cached_tokens": 80,
    }
    assert captured[0][0] == "https://oa.example/v1/chat/completions"
    assert captured[0][1]["Authorization"] == "Bearer oa-key"
    assert captured[0][2]["model"] == "gpt-5"
    assert captured[0][3] == 15

    orr = OpenRouterProvider(api_key="or-key", model="openai/gpt-5-mini")
    text2, _ = orr.generate("SYS", "USR")
    assert text2 == "MATCH (n) RETURN n"
    assert captured[1][0] == "https://openrouter.ai/api/v1/chat/completions"
    assert captured[1][1]["Authorization"] == "Bearer or-key"


def test_cached_few_shot_index_memoizes_per_path_and_mode(tmp_path: Path) -> None:
    corpus = tmp_path / "bank.yml"
    corpus.write_text('examples:\n  - question: "find users"\n    query: "SELECT 1"\n', encoding="utf-8")
    cached_few_shot_index.cache_clear()
    try:
        idx1 = cached_few_shot_index(str(corpus), "bm25")
        idx2 = cached_few_shot_index(str(corpus), "bm25")
        assert idx1 is idx2
        assert idx1.examples == [("find users", "SELECT 1")]
    finally:
        cached_few_shot_index.cache_clear()


def test_schema_summary_reports_the_same_statistics_as_the_resolver_methods() -> None:
    """schema_summary read the raw statistics itself, so a stored "12" reached
    the summary as text while estimated_count() gave 12; it now asks the methods."""
    bundle = MappingBundle(
        conceptual_schema={
            "entities": [{"name": "Person", "properties": []}],
            "relationships": [{"type": "KNOWS", "fromEntity": "Person", "toEntity": "Person"}],
        },
        physical_mapping={
            "entities": {"Person": {"style": "COLLECTION", "collectionName": "persons"}},
            "relationships": {"KNOWS": {"style": "DEDICATED_COLLECTION", "edgeCollectionName": "knows"}},
        },
        metadata={
            "statistics": {
                "entities": {"Person": {"estimated_count": "12"}},
                "relationships": {"KNOWS": {"edge_count": "30", "avg_out_degree": "2.5"}},
            }
        },
    )
    r = MappingResolver(bundle)
    summary = r.schema_summary()
    assert summary["entities"][0]["estimatedCount"] == r.estimated_count("Person") == 12
    rs = r.relationship_stats("KNOWS")
    assert rs is not None
    assert summary["relationships"][0]["statistics"] == {
        "edgeCount": 30,
        "avgOutDegree": 2.5,
        "avgInDegree": 0.0,
        "cardinalityPattern": "N:M",
        "selectivity": 1.0,
    }
