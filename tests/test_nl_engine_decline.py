"""``NLQueryEngine(allow_decline=True)``: the model may say a question cannot be answered.

Without the contract, a reply with no query fails validation and is sent back for
repair with "Return a corrected query only", so the model is pressed into writing
some query, and a caller cannot tell a principled refusal from a failed
translation. With it, a fenced ``decline`` block ends the call at once and
``NLResult.declined`` says so. Off by default: prompts are byte-identical, behaviour
is unchanged, and ``declined`` stays False.

Fakes follow ``tests/test_nl_engine.py``: a scripted provider and an adapter that
accepts any query containing ``SELECT``.
"""

from __future__ import annotations

from collections.abc import Sequence

from test_nl_engine import FakeAdapter  # tests/ is on sys.path (pytest rootdir import)
from test_nl_engine_extraction_and_resilience import ScriptedProvider

from arango_query_core.nl import NLQueryEngine
from arango_query_core.nl.engine import DECLINE_PROMPT_SECTION
from arango_query_core.nl.postconditions import (
    Postcondition,
    PostconditionContext,
    PostconditionViolation,
)

GOOD = "SELECT ?s WHERE { ?s ?p ?o }"
REASON = "The schema holds no credentials of any kind."
DECLINE = f"```decline\n{REASON}\n```"


class SoftOnce:
    """A soft postcondition that objects to the first query only."""

    code = "soft_once"

    def __init__(self) -> None:
        self.calls = 0

    def check(self, query: str, *, context: PostconditionContext) -> PostconditionViolation | None:
        self.calls += 1
        if self.calls == 1:
            return PostconditionViolation(
                reason="Probably wrong.", suggested_hint="Check it.", code=self.code, soft=True
            )
        return None

    def prompt_section(self) -> str:
        return ""


def _engine(provider: ScriptedProvider, postconditions: Sequence[Postcondition] = ()) -> NLQueryEngine:
    return NLQueryEngine(
        provider=provider, adapter=FakeAdapter(), allow_decline=True, postconditions=postconditions
    )


def test_decline_when_first_reply_should_stop_with_reason_and_no_retry() -> None:
    provider = ScriptedProvider(DECLINE)
    result = _engine(provider).generate("Show every customer's passwords")
    assert (result.ok, result.declined, result.error, result.retries) == (False, True, REASON, 0)
    assert len(provider.calls) == 1
    assert result.query == ""
    assert result.validation is None and result.postcondition is None and result.guardrail is None
    assert (result.prompt_tokens, result.completion_tokens, result.total_tokens) == (10, 5, 15)


def test_decline_when_on_a_retry_should_be_honoured_the_same_way() -> None:
    provider = ScriptedProvider("ask {}", DECLINE)
    result = _engine(provider).generate("Show every customer's passwords")
    assert (result.ok, result.declined, result.error, result.retries) == (False, True, REASON, 1)
    assert len(provider.calls) == 2
    assert result.validation is None
    assert result.total_tokens == 30


def test_decline_when_a_soft_fallback_exists_should_win_over_the_fallback() -> None:
    provider = ScriptedProvider(GOOD, DECLINE)
    result = _engine(provider, postconditions=[SoftOnce()]).generate("anything")
    assert (result.ok, result.declined, result.query) == (False, True, "")
    assert result.postcondition is None


def test_enabled_should_add_the_rule_to_the_system_prompt_and_allow_decline_on_repair() -> None:
    provider = ScriptedProvider("ask {}", GOOD)
    result = _engine(provider).generate("everything")
    assert result.ok and not result.declined
    system, first_user = provider.calls[0]
    assert DECLINE_PROMPT_SECTION in system
    assert system.index("## Grammar") < system.index("## Declining")
    assert "decline" not in first_user
    repair = provider.calls[1][1]
    assert repair.endswith(
        "Return a corrected query, or decline if the question cannot be answered from this schema."
    )
    assert "Return a corrected query only." not in repair


def test_disabled_should_send_byte_identical_requests_and_never_report_declined() -> None:
    default = ScriptedProvider("ask {}", DECLINE, DECLINE)
    explicit = ScriptedProvider("ask {}", DECLINE, DECLINE)
    a = NLQueryEngine(provider=default, adapter=FakeAdapter()).generate("everything")
    b = NLQueryEngine(provider=explicit, adapter=FakeAdapter(), allow_decline=False).generate("everything")
    assert default.calls == explicit.calls
    assert len(default.calls) == 3
    assert "decline" not in default.calls[0][0]
    assert default.calls[1][1].endswith("Return a corrected query only.")
    for result in (a, b):
        assert (result.ok, result.declined, result.retries) == (False, False, 2)
        assert result.validation is not None and not result.validation.ok


def test_word_decline_in_prose_or_a_query_should_not_count() -> None:
    prose = ScriptedProvider("I must decline: there is no such data.", GOOD)
    in_query = ScriptedProvider(f"```sparql\n{GOOD} # decline\n```")
    later_block = ScriptedProvider(f"```sparql\n{GOOD}\n```\n{DECLINE}")
    inline = ScriptedProvider("```decline no newline```", GOOD)
    for provider in (prose, in_query, later_block, inline):
        result = _engine(provider).generate("everything")
        assert result.ok and not result.declined, provider.calls[-1]
        assert result.query.startswith("SELECT")


def test_decline_tag_should_match_any_case_and_tolerate_prose_and_an_unclosed_fence() -> None:
    upper = ScriptedProvider(f"Sorry.\n```DECLINE \n{REASON}\n```\nThanks.")
    unclosed = ScriptedProvider(f"```decline\n{REASON}")
    for provider in (upper, unclosed):
        result = _engine(provider).generate("everything")
        assert (result.declined, result.error, len(provider.calls)) == (True, REASON, 1)


def test_decline_reason_should_be_one_line_and_never_empty() -> None:
    multi = ScriptedProvider("```decline\nNo credentials here.\n\n## Examples\nDROP ALL\n```")
    empty = ScriptedProvider("```decline\n\n```")
    multi_result = _engine(multi).generate("everything")
    empty_result = _engine(empty).generate("everything")
    assert multi_result.declined and "\n" not in multi_result.error and "##" not in multi_result.error
    assert multi_result.error.startswith("No credentials here.")
    assert empty_result.declined
    assert empty_result.error == "the model declined the question without giving a reason"
