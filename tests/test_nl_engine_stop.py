"""``generate(should_continue=...)``: a caller may stop the loop between attempts.

A caller answering under a deadline needs the engine to stop starting repair
rounds once too little time is left, and to end the way a spent retry budget
ends: the first valid candidate that drew only a soft objection is returned with
that objection, and otherwise the last failure is (arango-query-core#28).

Fakes follow ``tests/test_nl_engine.py``: a scripted provider and an adapter that
accepts any query containing ``SELECT``.
"""

from __future__ import annotations

import pytest
from test_nl_engine import FakeAdapter  # tests/ is on sys.path (pytest rootdir import)
from test_nl_engine_extraction_and_resilience import ScriptedProvider

from arango_query_core.nl import NLQueryEngine
from arango_query_core.nl.postconditions import PostconditionContext, PostconditionViolation

GOOD = "SELECT ?s WHERE { ?s ?p ?o }"
OTHER = "SELECT ?o WHERE { ?s ?p ?o }"


class SoftOnFirst:
    """A soft objection to the first query it sees; nothing after."""

    code = "soft_on_first"

    def __init__(self) -> None:
        self.seen = 0

    def check(self, query: str, *, context: PostconditionContext) -> PostconditionViolation | None:
        self.seen += 1
        if self.seen == 1:
            return PostconditionViolation(
                reason="This may count twice.", suggested_hint="Use DISTINCT.", code=self.code, soft=True
            )
        return None

    def prompt_section(self) -> str:
        return ""


class HardAlways:
    """A hard objection to every query."""

    code = "hard_always"

    def check(self, query: str, *, context: PostconditionContext) -> PostconditionViolation | None:
        return PostconditionViolation(reason="Never right.", suggested_hint="", code=self.code)

    def prompt_section(self) -> str:
        return ""


class Stopper:
    """``should_continue`` that answers from a script and records what it was asked."""

    def __init__(self, *answers: bool) -> None:
        self._answers = list(answers)
        self.asked: list[int] = []

    def __call__(self, attempt: int) -> bool:
        self.asked.append(attempt)
        return self._answers.pop(0)


def test_stop_WhenAValidQueryDrewOnlyASoftObjection_ShouldReturnItWithTheObjection() -> None:
    provider = ScriptedProvider(GOOD, OTHER)
    stop = Stopper(False)
    result = NLQueryEngine(provider=provider, adapter=FakeAdapter(), postconditions=[SoftOnFirst()]).generate(
        "everything", should_continue=stop
    )
    assert result.ok and result.query == GOOD
    assert result.postcondition is not None and result.postcondition.code == "soft_on_first"
    assert result.stopped_early
    assert len(provider.calls) == 1 and stop.asked == [1]
    assert result.retries == 0


def test_stop_WhenNoCandidateIsValid_ShouldReturnTheLastFailure() -> None:
    provider = ScriptedProvider("ask {}", GOOD)
    result = NLQueryEngine(provider=provider, adapter=FakeAdapter()).generate(
        "everything", should_continue=Stopper(False)
    )
    assert not result.ok and result.query == ""
    assert result.error and result.validation is not None and not result.validation.ok
    assert result.stopped_early
    assert len(provider.calls) == 1


def test_stop_WhenTheOnlyObjectionIsHard_ShouldFailClosed() -> None:
    provider = ScriptedProvider(GOOD, GOOD)
    result = NLQueryEngine(provider=provider, adapter=FakeAdapter(), postconditions=[HardAlways()]).generate(
        "everything", should_continue=Stopper(False)
    )
    assert not result.ok and result.query == ""
    assert result.error == "Never right. (hard_always)"
    assert result.stopped_early


def test_stop_ShouldBeAskedBeforeEachRepairAndNeverBeforeTheFirstAttempt() -> None:
    provider = ScriptedProvider("ask {}", "ask {} again", GOOD)
    stop = Stopper(True, False)
    result = NLQueryEngine(provider=provider, adapter=FakeAdapter(), max_retries=2).generate(
        "everything", should_continue=stop
    )
    assert stop.asked == [1, 2]
    assert len(provider.calls) == 2
    assert not result.ok and result.stopped_early and result.retries == 1


def test_stop_WhenItAlwaysContinues_ShouldBehaveAsWithout() -> None:
    plain, checked = (
        ScriptedProvider("ask {}", "ask {} again", GOOD),
        ScriptedProvider("ask {}", "ask {} again", GOOD),
    )
    without = NLQueryEngine(provider=plain, adapter=FakeAdapter()).generate("everything")
    with_check = NLQueryEngine(provider=checked, adapter=FakeAdapter()).generate(
        "everything", should_continue=lambda attempt: True
    )
    assert checked.calls == plain.calls
    assert (with_check.ok, with_check.query, with_check.retries) == (
        without.ok,
        without.query,
        without.retries,
    )
    assert not with_check.stopped_early and not without.stopped_early


def test_stop_WhenTheFirstAttemptIsClean_ShouldNeverBeAsked() -> None:
    stop = Stopper()
    result = NLQueryEngine(provider=ScriptedProvider(GOOD), adapter=FakeAdapter()).generate(
        "everything", should_continue=stop
    )
    assert result.ok and stop.asked == [] and not result.stopped_early


def test_stop_WhenTheBudgetIsSpent_ShouldNotBeReportedAsAStop() -> None:
    provider = ScriptedProvider("ask {}", "ask {} again")
    result = NLQueryEngine(provider=provider, adapter=FakeAdapter(), max_retries=1).generate(
        "everything", should_continue=lambda attempt: True
    )
    assert not result.ok and not result.stopped_early


def test_stop_WhenEveryAttemptBeforeTheStopRaised_ShouldReRaiseTheProviderError() -> None:
    provider = ScriptedProvider(TimeoutError("slow"), GOOD)
    engine = NLQueryEngine(provider=provider, adapter=FakeAdapter(), retry_provider_errors=True)
    with pytest.raises(TimeoutError, match="slow"):
        engine.generate("everything", should_continue=Stopper(False))
    assert len(provider.calls) == 1


def test_stop_WhenTheCheckRaises_ShouldPropagate() -> None:
    def broken(attempt: int) -> bool:
        raise RuntimeError("clock unavailable")

    with pytest.raises(RuntimeError, match="clock unavailable"):
        NLQueryEngine(provider=ScriptedProvider("ask {}", GOOD), adapter=FakeAdapter()).generate(
            "everything", should_continue=broken
        )
