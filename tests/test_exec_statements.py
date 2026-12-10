"""Tests for transactional multi-statement execution (run_statements)."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from arango_query_core import AqlQuery, PlanExecutionError, Statement, run_statements


class _FakeTxnAql:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any], int | None]] = []

    def execute(self, query: str, *, bind_vars: dict[str, Any], batch_size: int | None = None) -> Any:
        self.calls.append((query, dict(bind_vars), batch_size))
        return iter(self._handler(len(self.calls), query, bind_vars))


class _FakeTxn:
    def __init__(
        self,
        handler: Any,
        *,
        commit_error: Exception | None = None,
        abort_error: Exception | None = None,
    ) -> None:
        self.aql = _FakeTxnAql(handler)
        self._commit_error = commit_error
        self._abort_error = abort_error
        self.committed = False
        self.aborted = False

    def commit_transaction(self) -> None:
        if self._commit_error is not None:
            raise self._commit_error
        self.committed = True

    def abort_transaction(self) -> None:
        self.aborted = True
        if self._abort_error is not None:
            raise self._abort_error


class _FakeDb:
    def __init__(self, txn: _FakeTxn) -> None:
        self.txn = txn
        self.begin_kwargs: dict[str, Any] | None = None

    def begin_transaction(self, **kwargs: Any) -> _FakeTxn:
        self.begin_kwargs = kwargs
        return self.txn


def test_run_statements_feeds_rows_forward_and_commits() -> None:
    def handler(step: int, query: str, bind_vars: dict[str, Any]) -> list[Any]:
        if step == 1:
            return [{"_key": "1", "v": bind_vars["seed"]}]
        if step == 2:
            return [{"doubled": r["v"] * 2} for r in bind_vars["prev_rows"]]
        raise AssertionError(f"unexpected step {step}")

    txn = _FakeTxn(handler)
    db = _FakeDb(txn)
    q1 = AqlQuery("INSERT {v: @seed} INTO items RETURN NEW", {"seed": 21})
    q2 = AqlQuery("FOR r IN @prev_rows RETURN {doubled: r.v * 2}", {"extra": True})

    rows = run_statements(
        db,
        [Statement(q1), Statement(q2, input_param="prev_rows")],
        write_collections=["b", "a", "a"],
        batch_size=50,
        lock_timeout=10,
    )

    assert rows == [{"doubled": 42}]
    assert txn.committed and not txn.aborted
    assert db.begin_kwargs == {"write": ["a", "b"], "allow_implicit": True, "lock_timeout": 10}
    assert txn.aql.calls[0] == (q1.text, {"seed": 21}, 50)
    assert txn.aql.calls[1] == (q2.text, {"extra": True, "prev_rows": [{"_key": "1", "v": 21}]}, 50)
    # Caller's AqlQuery bind_vars are not mutated.
    assert "prev_rows" not in q2.bind_vars


def test_run_statements_empty_raises_value_error() -> None:
    db = _FakeDb(_FakeTxn(lambda *_: []))
    with pytest.raises(ValueError, match="at least one statement"):
        run_statements(db, [], write_collections=["items"])
    assert db.begin_kwargs is None


def test_run_statements_aborts_on_step_failure_and_chains_cause() -> None:
    boom = RuntimeError("ERR 1210 unique constraint violated")

    def handler(step: int, query: str, bind_vars: dict[str, Any]) -> list[Any]:
        if step == 1:
            return [{"id": 1}]
        raise boom

    txn = _FakeTxn(handler)
    db = _FakeDb(txn)
    stmts = [
        Statement(AqlQuery("INSERT {} INTO a RETURN NEW", {})),
        Statement(AqlQuery("INSERT {} INTO b RETURN NEW", {}), input_param="rows"),
    ]

    with pytest.raises(PlanExecutionError) as exc_info:
        run_statements(db, stmts, write_collections=["a", "b"])

    err = exc_info.value
    assert err.step == 2
    assert err.total == 2
    assert err.__cause__ is boom
    assert "step 2 of 2 failed" in str(err)
    assert txn.aborted and not txn.committed


def test_run_statements_reports_commit_failure_as_step_total_plus_one() -> None:
    commit_err = RuntimeError("write-write conflict on commit")
    txn = _FakeTxn(lambda *_: [{"ok": True}], commit_error=commit_err)
    db = _FakeDb(txn)
    stmts = [Statement(AqlQuery("RETURN 1", {})), Statement(AqlQuery("RETURN 2", {}))]

    with pytest.raises(PlanExecutionError) as exc_info:
        run_statements(db, stmts, write_collections=["a"])

    err = exc_info.value
    assert err.step == 3
    assert err.total == 2
    assert err.__cause__ is commit_err
    assert "the commit failed" in str(err)
    assert txn.aborted and not txn.committed


def test_run_statements_logs_abort_error_without_masking_original(
    caplog: pytest.LogCaptureFixture,
) -> None:
    step_err = RuntimeError("original failure")
    abort_err = OSError("connection lost during abort")
    txn = _FakeTxn(lambda *_: (_ for _ in ()).throw(step_err), abort_error=abort_err)
    db = _FakeDb(txn)

    with caplog.at_level(logging.ERROR), pytest.raises(PlanExecutionError) as exc_info:
        run_statements(db, [Statement(AqlQuery("RETURN 1", {}))], write_collections=["a"])

    assert exc_info.value.__cause__ is step_err
    assert "connection lost during abort" in caplog.text
    assert txn.aborted


def test_run_statements_non_exception_base_exception_aborts_and_propagates() -> None:
    def handler(step: int, query: str, bind_vars: dict[str, Any]) -> list[Any]:
        raise KeyboardInterrupt()

    txn = _FakeTxn(handler)
    db = _FakeDb(txn)

    with pytest.raises(KeyboardInterrupt):
        run_statements(db, [Statement(AqlQuery("RETURN 1", {}))], write_collections=["a"])

    assert txn.aborted and not txn.committed
