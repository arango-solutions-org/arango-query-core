"""Language-agnostic NL→query generation loop.

Composes the three shared pieces — an :class:`~arango_query_core.nl.providers.LLMProvider`,
a :class:`~arango_query_core.nl.fewshot.FewShotIndex`, and a
:class:`~arango_query_core.nl.seams.QueryLanguageAdapter` — into the
generate → validate → repair retry loop shared by ``nl2cypher``,
``nl2sparql``, and the contextual-data-fabric's NL front-end. The engine
owns *flow* and *accounting*; every judgement about the target language
lives behind the adapter seams.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .host import HostExtensions, _clean, host_prompt_section
from .postconditions import (
    Postcondition,
    PostconditionContext,
    PostconditionViolation,
    postcondition_prompt_sections,
    run_postconditions,
)
from .providers import LLMProvider
from .seams import GuardrailVerdict, QueryLanguageAdapter, ValidationResult

USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens")
_USAGE_KEYS = USAGE_KEYS

logger = logging.getLogger(__name__)


@dataclass
class NLResult:
    """Outcome of one NL→query generation.

    ``query`` is empty when generation failed (``ok`` False); ``error``
    then carries the last validation failure, postcondition violation or
    guardrail refusal. ``ok`` True with a non-None ``postcondition`` means a
    soft fallback: the retry budget ran out and ``query`` is the first valid
    candidate whose only objection was soft (``PostconditionViolation.soft``).
    Token fields accumulate across retries so cost accounting sees the
    whole conversation, not the last attempt.
    """

    query: str = ""
    ok: bool = False
    error: str = ""
    retries: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    guardrail: GuardrailVerdict | None = None
    validation: ValidationResult | None = None
    postcondition: PostconditionViolation | None = None
    provider_errors: int = 0
    """Provider calls that raised and were retried (``retry_provider_errors``)."""
    declined: bool = False
    """The model declined the question (``allow_decline``): ``ok`` is False,
    ``error`` holds the model's reason, and ``validation``, ``postcondition`` and
    ``guardrail`` are None. Always False when declining is not enabled."""
    stopped_early: bool = False
    """The caller's ``should_continue`` stopped the loop before a repair round.
    The result is otherwise what a spent retry budget gives: the soft fallback
    if there is one, else the last failure. False when the loop was not stopped."""


@dataclass
class NLQueryEngine:
    """Generate a target-language query from a natural-language question.

    ``few_shot_k`` examples are retrieved per question from the
    adapter's corpus (seam 2) and rendered under ``## Examples`` — the
    section :func:`~arango_query_core.nl.providers.split_system_for_anthropic_cache`
    treats as the cache boundary, so the static prefix (grammar +
    schema) stays cacheable across questions. ``grounding_k`` entities
    are likewise retrieved per question from the adapter's grounding
    index (seam 6) and rendered after the few-shot section — also
    post-cache-boundary, per-question dynamic content. ``predicate_k``
    predicates are retrieved per question from the adapter's predicate
    index (seam 7) and rendered AFTER the entity section — same
    post-cache-boundary, per-question dynamic content discipline.
    ``path_k`` navigation hints are retrieved per question from the
    adapter's path index (seam 8) and rendered AFTER the predicate
    section — same post-cache-boundary discipline; the adapter resolves
    the anchor/target identifiers from its own seam-6/7 state (D-02).

    ``host_extensions`` (:mod:`~arango_query_core.nl.host`) is rendered straight
    after the grammar section, before ``## Examples``, so it is part of the
    cacheable prefix. Caller postconditions' prompt sections come last; when a
    ``## Examples`` section is present they therefore fall after the cache split.
    """

    provider: LLMProvider
    adapter: QueryLanguageAdapter
    few_shot_k: int = 3
    grounding_k: int = 20
    predicate_k: int = 20
    path_k: int = 5
    max_retries: int = 2
    guardrail_context: dict[str, Any] = field(default_factory=dict)
    postconditions: Sequence[Postcondition] = ()
    postcondition_mapping: Any = None
    retry_provider_errors: bool = False
    """When True, a provider call that raises (a timeout, a 5xx) uses one
    attempt of the ``max_retries`` budget and the loop goes on; the count is
    on :attr:`NLResult.provider_errors`. If no attempt ever returned a
    response, the last exception is re-raised. False (the default) lets the
    first exception propagate, as before."""
    host_extensions: HostExtensions | None = None
    """What the host's engine accepts beyond the target language (:mod:`.host`),
    rendered straight after the grammar section, inside the cacheable prefix.
    ``None`` or a declaration that renders nothing leaves the system prompt
    byte-identical."""
    allow_decline: bool = False
    """When True, the model may decline a question it cannot answer from the
    schema shown: the system prompt gains :data:`DECLINE_PROMPT_SECTION` (after
    the host section, inside the cacheable prefix), repair prompts allow a
    decline, and a reply whose first fenced block is tagged ``decline`` ends the
    call at once — no validation, no retry — with :attr:`NLResult.declined`
    True. False (the default) leaves prompts byte-identical and behaviour
    unchanged; :attr:`NLResult.declined` is then always False."""

    def generate(
        self,
        question: str,
        *,
        schema_context: str = "",
        user_hint: str = "",
        context: str = "",
        should_continue: Callable[[int], bool] | None = None,
        max_execution_retries: int | None = None,
    ) -> NLResult:
        """Generate a query for *question*.

        *user_hint* is appended to the **first** attempt's user message only —
        e.g. "your previous query failed with ..." when a caller re-asks after a
        failure. It leaves the system prompt (the cacheable prefix), few-shot
        retrieval and postcondition context untouched; retries carry their own
        "previous query was rejected" text.

        *context* follows the question on **every** attempt, repairs included: a
        fact about this request that the answer depends on, such as the date that
        relative words ("this quarter", "the last 30 days") are counted from. It is
        reduced to one line of at most 600 characters by the rule :mod:`.host`
        applies to host prose, and it never reaches the system prompt, retrieval
        or :attr:`PostconditionContext.question`, so a check that reads the
        asker's words never reads it. The engine gives it no meaning. Empty, or
        empty once cleaned, means a byte-identical request.

        *should_continue*, when given, is called before each attempt after the
        first, with that attempt's number (1 for the first repair), and never
        before the first. If it returns False, no further provider call is made
        and the call ends as a spent retry budget ends: the first valid candidate
        that drew only a soft objection is returned with it, otherwise the last
        failure, and :attr:`NLResult.stopped_early` is True. The engine keeps no
        clock: a caller under a deadline decides from its own. An exception it
        raises propagates. ``None`` (the default) leaves the loop unchanged.

        *max_execution_retries*, when given, separates the retry budget for
        postcondition (execution) rejections from :attr:`max_retries` (syntax
        repairs and retried provider errors): syntax repairs do not spend
        *max_execution_retries*, and postcondition rejections do not spend
        :attr:`max_retries`. The loop stops as soon as the failing kind has
        spent its own budget (at most ``1 + max_retries + max_execution_retries``
        provider calls). ``None`` (the default) keeps the single shared
        :attr:`max_retries` budget.
        """
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if max_execution_retries is not None and max_execution_retries < 0:
            raise ValueError("max_execution_retries must be >= 0")

        result = NLResult()
        system = self._system_prompt(question, schema_context)
        note = _clean(context)
        asked = f"{question}\n\n{note}" if note else question
        user = f"{asked}\n\n{user_hint}" if user_hint else asked
        last_provider_error: Exception | None = None
        failure: ValidationResult | None = None
        violation: PostconditionViolation | None = None
        candidate = ""
        # First valid candidate whose only objection was soft: what the call
        # returns if the budget runs out without a clean candidate.
        fallback: tuple[str, ValidationResult, PostconditionViolation] | None = None
        clean = False

        max_attempts = (
            self.max_retries + 1
            if max_execution_retries is None
            else self.max_retries + max_execution_retries + 1
        )
        attempt = 0
        spent = {"syntax": 0, "execution": 0}

        def _may_retry(kind: str) -> bool:
            """Whether a failure of *kind* (``"syntax"`` — a syntax repair or a
            provider error — or ``"execution"`` — a postcondition rejection) gets
            another attempt, spending one from its budget if so. With one shared
            budget, every kind spends :attr:`max_retries`."""
            if max_execution_retries is None:
                return attempt < self.max_retries
            budget = self.max_retries if kind == "syntax" else max_execution_retries
            if spent[kind] >= budget:
                return False
            spent[kind] += 1
            return True

        while True:
            if attempt > 0 and should_continue is not None and not should_continue(attempt):
                result.stopped_early = True
                break
            if attempt > 0 and failure is not None:
                # A postcondition rejection carries its own correction text;
                # otherwise fall back to the adapter's syntactic repair hint.
                if violation is not None:
                    hint = f"{violation.reason} {violation.suggested_hint}".strip()
                else:
                    assert failure is not None
                    hint = self.adapter.repair_hint(candidate, failure) or failure.error
                user = (
                    f"{asked}\n\n"
                    f"Your previous {self.adapter.language} query was rejected:\n"
                    f"```{self.adapter.language}\n{candidate}\n```\n"
                    f"Problem: {hint}\n"
                    + (_DECLINE_REPAIR_LINE if self.allow_decline else "Return a corrected query only.")
                )
            if attempt > 0:
                result.retries = attempt
            try:
                content, usage = self.provider.generate(system, user)
            except Exception as exc:
                if not self.retry_provider_errors:
                    raise
                result.provider_errors += 1
                last_provider_error = exc
                logger.warning(
                    "NL provider call failed (attempt %d/%d): %s: %s",
                    attempt + 1,
                    max_attempts,
                    type(exc).__name__,
                    exc,
                )
                if not _may_retry("syntax"):
                    break
                attempt += 1
                continue
            for key in _USAGE_KEYS:
                setattr(result, key, getattr(result, key) + int(usage.get(key, 0) or 0))
            if not isinstance(content, str):
                candidate = ""
                failure = ValidationResult(ok=False, error="provider returned non-string content")
                result.validation = failure
                violation = None
                if not _may_retry("syntax"):
                    break
                attempt += 1
                continue
            if self.allow_decline:
                reason = _decline_reason(content)
                if reason is not None:
                    # A principled "no" is final: honoured on a retry too, ahead
                    # of any soft-objection fallback, and never sent for repair.
                    result.declined = True
                    result.error = reason
                    result.validation = result.postcondition = None
                    return result
            candidate = self._normalize(_strip_code_fence(content, self.adapter.language))
            failure = self.adapter.validate(candidate)
            result.validation = failure
            if not failure.ok:
                violation = None
                if not _may_retry("syntax"):
                    break
                attempt += 1
                continue
            # Valid query — enforce caller postconditions (semantic/execution
            # invariants parse/translate cannot catch).
            violation = run_postconditions(
                candidate,
                self.postconditions,
                PostconditionContext(
                    schema_summary=schema_context,
                    question=question,
                    attempt=attempt,
                    mapping=self.postcondition_mapping,
                ),
            )
            result.postcondition = violation
            if violation is None:
                clean = True
                break
            # Soft only if no check objected as hard (run_postconditions
            # returns a hard violation ahead of any soft one).
            if violation.soft and fallback is None:
                fallback = (candidate, failure, violation)
            if not _may_retry("execution"):
                break
            attempt += 1

        if not clean and fallback is not None:
            # Budget spent, or the caller stopped the loop, without a clean
            # candidate. If one drew only a soft objection, return it — with the
            # objection on the result — rather than refuse a query that may well
            # be right.
            candidate, result.validation, result.postcondition = fallback
            failure, violation = result.validation, None

        if failure is None and last_provider_error is not None:
            # Every attempt raised: nothing to report but the failure itself.
            raise last_provider_error
        if failure is None or not failure.ok:
            result.error = failure.error if failure else "provider returned nothing"
            return result
        if violation is not None:
            # Budget spent on a valid-but-semantically-rejected query with no
            # soft-only candidate to fall back on — fail closed rather than
            # return a plausible wrong answer.
            result.error = f"{violation.reason} ({violation.code})"
            return result

        verdict = self.adapter.guardrails(candidate, dict(self.guardrail_context))
        result.guardrail = verdict
        if not verdict.allowed:
            result.error = "; ".join(verdict.reasons) or "guardrail refused the query"
            return result

        result.query = candidate
        result.ok = True
        return result

    def _normalize(self, candidate: str) -> str:
        """The adapter's optional deterministic repair (``normalize`` seam),
        applied before validation; the result is what is validated, quoted in
        retries and returned. A ``normalize`` that raises is logged and the
        candidate is kept — a broken repair must not abort generation."""
        normalize = getattr(self.adapter, "normalize", None)
        if not callable(normalize):
            return candidate
        try:
            normalized = normalize(candidate)
        except Exception as exc:  # noqa: BLE001 - see docstring
            logger.warning("adapter.normalize raised %s: %s; keeping the candidate", type(exc).__name__, exc)
            return candidate
        return normalized if isinstance(normalized, str) else candidate

    def _system_prompt(self, question: str, schema_context: str) -> str:
        sections = [self.adapter.grammar_prompt_section(schema_context)]
        # Static per engine, so it sits with the grammar, before the ``## Examples``
        # cache boundary. ``""`` when nothing is declared, and the join drops it.
        sections.append(host_prompt_section(self.host_extensions))
        if self.allow_decline:
            sections.append(DECLINE_PROMPT_SECTION)
        index = self.adapter.few_shot_index()
        if index is not None:
            examples = index.format_prompt_section(
                question, k=self.few_shot_k, language=self.adapter.language
            )
            if examples:
                sections.append(examples)
        grounding = self.adapter.grounding_index()
        if grounding is not None:
            block = self.adapter.grounding_prompt_section(question, grounding, k=self.grounding_k)
            if block:
                sections.append(block)
        predicates = self.adapter.predicate_index()
        if predicates is not None:
            pred_block = self.adapter.predicate_prompt_section(question, predicates, k=self.predicate_k)
            if pred_block:
                sections.append(pred_block)
        paths = self.adapter.path_index()
        if paths is not None:
            path_block = self.adapter.path_prompt_section(question, paths, k=self.path_k)
            if path_block:
                sections.append(path_block)
        # Caller postconditions announce their invariants up front so the model
        # aims to satisfy them, not just get corrected after breaking one. They are
        # static per call but appended last: when an ``## Examples`` section is
        # present, split_system_for_anthropic_cache splits there and these land in
        # the uncached suffix; without one, the whole prompt is a single cached block.
        sections.extend(postcondition_prompt_sections(self.postconditions))
        return "\n\n".join(s for s in sections if s)


#: A fence's info string ("sparql", "decline"): the rest of the opening line.
#: Shared so the query reader and the decline reader open a fence alike.
_FENCE_INFO = r"[^\n`]*"
_FENCED_BLOCK = re.compile(rf"```{_FENCE_INFO}\n(.*?)```", re.DOTALL)
_QUERY_OPTION = re.compile(r"\w+\s*=|\d")
_FENCE_OPEN = re.compile(rf"```({_FENCE_INFO})\n")

DECLINE_TAG = "decline"
"""Info-string of the fenced block a model replies with to decline (``allow_decline``)."""

DECLINE_PROMPT_SECTION = (
    "## Declining\n"
    "If the question cannot be answered from the schema shown, do not write a query. "
    f"Reply with a fenced block tagged `{DECLINE_TAG}` holding one sentence that says why:\n"
    f"```{DECLINE_TAG}\n<why this question cannot be answered from this schema>\n```"
)
"""Output-format rule added to the system prompt when ``allow_decline`` is True."""

_DECLINE_REPAIR_LINE = (
    "Return a corrected query, or decline if the question cannot be answered from this schema."
)
_DECLINE_NO_REASON = "the model declined the question without giving a reason"


def _decline_reason(content: str) -> str | None:
    """The model's reason if *content* is a decline, else None.

    Only a fenced block counts, and only when it is the response's **first**
    fenced block — the same block :func:`_strip_code_fence` would take as the
    query — with the info-string ``decline`` (any case). The word "decline" in
    prose or inside a query block is not a decline. The opening fence may sit
    anywhere in the response, but the tag must end its line. A fence that is
    opened and never closed still counts (looser than query extraction, which
    takes an unclosed fence only at the start). The reason is reduced to one
    line by :mod:`.host`'s rule, which drops ASCII control characters only, and
    capped at 600 characters; an empty block gets a generic reason.
    """
    opening = _FENCE_OPEN.search(content)
    if opening is None or opening.group(1).strip().lower() != DECLINE_TAG:
        return None
    body = content[opening.end() :]
    closing = body.find("```")
    if closing != -1:
        body = body[:closing]
    return _clean(body) or _DECLINE_NO_REASON


def _strip_code_fence(content: str, language: str) -> str:
    """Extract the query from a fenced code block, tolerating bare text.

    LLMs frequently wrap the answer in ```<lang> fences despite the
    output-format contract, and often lead with prose ("Here is the
    query:") or follow with an explanation. The first fenced block wherever
    it appears is the query; a response that only opens a fence yields what
    follows it; a response without a fence is returned as is.
    """
    text = content.strip()
    block = _FENCED_BLOCK.search(text)
    if block is not None:
        return block.group(1).strip()
    if not text.startswith("```"):
        return text
    first_newline = text.find("\n")
    if first_newline == -1:
        # One-line fence: "```sparql SELECT …```" — drop the language tag.
        inner = text.strip("`").strip()
        parts = inner.split(None, 1)
        tagged = len(parts) == 2 and parts[0].lower() == language.lower()
        # Cypher's own "CYPHER 25 …" / "CYPHER runtime=… …" prefix is query text, not a tag.
        if tagged and not _QUERY_OPTION.match(parts[1]):
            return parts[1]
        return inner
    body = text[first_newline + 1 :]
    closing = body.rfind("```")
    if closing != -1:
        body = body[:closing]
    return body.strip()
