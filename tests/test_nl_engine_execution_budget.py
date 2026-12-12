"""Separate execution-retry budget on NLQueryEngine.generate (#24)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from arango_query_core.nl import (
    GuardrailVerdict,
    NLQueryEngine,
    PostconditionContext,
    PostconditionViolation,
    ValidationResult,
)


class _ScriptedProvider:
    def __init__(self, *replies: str | Exception) -> None:
        self._replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def generate(self, system: str, user: str) -> tuple[str, dict[str, int]]:
        self.calls.append((system, user))
        item = self._replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


class _FakeAdapter:
    language = "sparql"

    def grammar_prompt_section(self, schema_context: str) -> str:
        return "GRAMMAR"

    def few_shot_index(self) -> Any:
        return None

    def validate(self, query: str) -> ValidationResult:
        if query.startswith("SELECT"):
            return ValidationResult(ok=True)
        return ValidationResult(ok=False, error="not a SELECT")

    def repair_hint(self, query: str, failure: ValidationResult) -> str:
        return "Start with SELECT."

    def guardrails(self, query: str, context: dict[str, Any]) -> GuardrailVerdict:
        return GuardrailVerdict(allowed=True)

    def grounding_index(self) -> Any:
        return None

    def grounding_prompt_section(self, question: str, index: Any, k: int = 20) -> str:
        return ""

    def predicate_index(self) -> Any:
        return None

    def predicate_prompt_section(self, question: str, index: Any, k: int = 20) -> str:
        return ""

    def path_index(self) -> Any:
        return None

    def path_prompt_section(self, question: str, index: Any, k: int = 5) -> str:
        return ""


@dataclass
class _ExecutionCheck:
    """Accepts queries containing 'ROWS'; otherwise returns an empty-result objection."""

    soft: bool = False
    code: str = "execution_empty"
    seen: list[str] = field(default_factory=list)

    def prompt_section(self) -> str:
        return ""

    def check(self, query: str, *, context: PostconditionContext) -> PostconditionViolation | None:
        self.seen.append(query)
        if "ROWS" in query:
            return None
        return PostconditionViolation(
            reason="Query returned no rows.",
            suggested_hint="Broaden the filter.",
            code=self.code,
            soft=self.soft,
        )


def test_syntax_repairs_do_not_consume_execution_budget() -> None:
    """Two syntax repairs still leave the full execution-retry budget intact."""
    check = _ExecutionCheck()
    provider = _ScriptedProvider(
        "BAD 1",  # syntax retry 1/2
        "BAD 2",  # syntax retry 2/2
        "SELECT 1",  # executed #1 -> execution retry 1/2
        "SELECT 2",  # executed #2 -> execution retry 2/2
        "SELECT ROWS",  # executed #3 -> succeeds!
    )
    engine = NLQueryEngine(
        provider=provider,
        adapter=_FakeAdapter(),
        max_retries=2,
        postconditions=[check],
    )
    result = engine.generate("q", max_execution_retries=2)
    assert result.ok
    assert result.query == "SELECT ROWS"
    assert result.retries == 4
    assert len(provider.calls) == 5
    assert check.seen == ["SELECT 1", "SELECT 2", "SELECT ROWS"]


def test_execution_budget_alone_ends_the_loop() -> None:
    """Exhausting max_execution_retries stops even when syntax retries remain unused."""
    check = _ExecutionCheck(soft=False)
    provider = _ScriptedProvider(
        "SELECT 1",  # executed #1 -> execution retry 1/1
        "SELECT 2",  # executed #2 -> budget spent (1/1), stops here
        "SELECT ROWS",  # must never be called
    )
    engine = NLQueryEngine(
        provider=provider,
        adapter=_FakeAdapter(),
        max_retries=5,
        postconditions=[check],
    )
    result = engine.generate("q", max_execution_retries=1)
    assert not result.ok
    assert result.query == ""
    assert "execution_empty" in result.error
    assert result.retries == 1
    assert len(provider.calls) == 2
    assert check.seen == ["SELECT 1", "SELECT 2"]


def test_zero_execution_retries_runs_at_most_one_executed_candidate() -> None:
    """max_execution_retries=0 allows syntax repairs to reach one executed candidate, then stops."""
    check = _ExecutionCheck(soft=True)
    provider = _ScriptedProvider(
        "BAD 1",  # syntax retry 1/2
        "SELECT 1",  # executed #1 -> soft violation, 0 execution retries -> soft fallback
        "SELECT ROWS",  # must never be called
    )
    engine = NLQueryEngine(
        provider=provider,
        adapter=_FakeAdapter(),
        max_retries=2,
        postconditions=[check],
    )
    result = engine.generate("q", max_execution_retries=0)
    assert result.ok
    assert result.query == "SELECT 1"
    assert result.postcondition is not None and result.postcondition.soft
    assert len(provider.calls) == 2
    assert check.seen == ["SELECT 1"]


def test_syntax_budget_exhaustion_still_returns_earlier_soft_fallback() -> None:
    """If an earlier valid candidate drew only a soft objection, syntax exhaustion falls back to it."""
    check = _ExecutionCheck(soft=True)
    provider = _ScriptedProvider(
        "SELECT 1",  # executed #1 -> soft fallback recorded, execution retry 1/3
        "BAD 1",  # syntax retry 1/1
        "BAD 2",  # syntax budget spent -> stops, returns SELECT 1
        "SELECT ROWS",  # must never be called
    )
    engine = NLQueryEngine(
        provider=provider,
        adapter=_FakeAdapter(),
        max_retries=1,
        postconditions=[check],
    )
    result = engine.generate("q", max_execution_retries=3)
    assert result.ok
    assert result.query == "SELECT 1"
    assert result.postcondition is not None and result.postcondition.soft
    assert len(provider.calls) == 3


def test_provider_errors_spend_syntax_budget_not_execution_budget() -> None:
    check = _ExecutionCheck()
    provider = _ScriptedProvider(
        TimeoutError("transient"),  # provider error -> syntax retry 1/1
        "SELECT 1",  # executed #1 -> execution retry 1/1
        "SELECT ROWS",  # executed #2 -> succeeds
    )
    engine = NLQueryEngine(
        provider=provider,
        adapter=_FakeAdapter(),
        max_retries=1,
        retry_provider_errors=True,
        postconditions=[check],
    )
    result = engine.generate("q", max_execution_retries=1)
    assert result.ok
    assert result.query == "SELECT ROWS"
    assert result.provider_errors == 1
    assert result.retries == 2


def test_should_continue_and_allow_decline_work_with_separate_budget() -> None:
    check = _ExecutionCheck(soft=True)
    seen_attempts: list[int] = []
    provider = _ScriptedProvider("BAD 1", "SELECT 1", "SELECT 2", "SELECT 3")
    engine = NLQueryEngine(provider=provider, adapter=_FakeAdapter(), max_retries=2, postconditions=[check])
    result = engine.generate(
        "q",
        max_execution_retries=3,
        should_continue=lambda attempt: (seen_attempts.append(attempt), attempt < 2)[1],
    )
    assert result.stopped_early is True
    assert result.ok and result.query == "SELECT 1"
    assert seen_attempts == [1, 2]

    decline_provider = _ScriptedProvider("SELECT 1", "```decline\nNot in schema.\n```")
    decline_engine = NLQueryEngine(
        provider=decline_provider,
        adapter=_FakeAdapter(),
        max_retries=1,
        postconditions=[_ExecutionCheck(soft=True)],
        allow_decline=True,
    )
    declined = decline_engine.generate("q", max_execution_retries=3)
    assert declined.declined is True and not declined.ok
    assert declined.error == "Not in schema."


def test_negative_max_execution_retries_raises_value_error() -> None:
    engine = NLQueryEngine(provider=_ScriptedProvider("SELECT 1"), adapter=_FakeAdapter())
    with pytest.raises(ValueError, match="max_execution_retries"):
        engine.generate("q", max_execution_retries=-1)


def test_negative_max_retries_raises_value_error_before_any_call() -> None:
    """A negative max_retries made no provider call and returned "provider
    returned nothing"; it is refused like a negative max_execution_retries."""
    provider = _ScriptedProvider("SELECT 1")
    engine = NLQueryEngine(provider=provider, adapter=_FakeAdapter(), max_retries=-1)
    with pytest.raises(ValueError, match="max_retries"):
        engine.generate("q")
    assert provider.calls == []
