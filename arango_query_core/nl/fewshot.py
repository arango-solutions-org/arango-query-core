"""Few-shot example retrieval for NL→query prompts.

At prompt-construction time, pick the top-K (NL question → query answer)
pairs from a curated seed corpus that are most similar to the user's
question, and inject them into the adapter's prompt builder. This lifts
the LLM out of zero-shot mode without leaking physical schema details:
the corpus contains only conceptual-schema queries.

The retrieval machinery is target-language-agnostic — the query half of
each pair is opaque text. The language surfaces in exactly two places:
the corpus file's example key (canonically ``query``; the per-language
legacy spellings ``cypher`` / ``sparql`` / ``aql`` are accepted so
existing corpora load unchanged) and the fenced-code-block tag in
:meth:`FewShotIndex.format_prompt_section` (the ``language`` argument).

``rank_bm25`` is imported lazily inside :class:`BM25Retriever` so this
module stays import-safe when the dependency is not installed. Callers
should use :meth:`FewShotIndex.from_corpus_files`, which transparently
downgrades to a no-op retriever if BM25 is unavailable.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Protocol, runtime_checkable

from .grounding import _fold

logger = logging.getLogger(__name__)

# Recognized spellings of the example's query field, canonical first.
_QUERY_KEYS = ("query", "cypher", "sparql", "aql")

# Pinned dense-embedding model + HF revision (commit hash), verified present
# on huggingface.co before pinning (see arango-sparql-py Phase 7 Plan 01
# SUMMARY for the verification record). Pinning a specific revision (not
# "main") keeps DenseRetriever's retrieval order reproducible across runs
# regardless of upstream repo changes.
DEFAULT_DENSE_MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_DENSE_REVISION = "7dbbc90392e2f80f3d3c277d6e90027e55de9125"


@runtime_checkable
class Retriever(Protocol):
    """Protocol for retrievers that return (question, query) pairs."""

    def retrieve(self, question: str, k: int = 3) -> list[tuple[str, str]]: ...


def _tokenize(text: str) -> list[str]:
    """Lower-cased, accent-folded word tokens for BM25 scoring.

    Folds accents with grounding's rule (:func:`.grounding._fold`), so
    "Zürich" is one token, ``zurich``, and matches "Zurich"; underscores stay
    inside a token, so an identifier such as ``FIN_METRIC`` is one token.
    """
    return re.findall(r"\w+", _fold(text))


class BM25Retriever:
    """BM25-based retriever over a fixed list of ``(question, query)`` examples.

    ``rank_bm25`` is imported lazily so the module can be imported even
    when the dependency is not installed.  Attempting to *construct* a
    ``BM25Retriever`` without ``rank_bm25`` raises :class:`ImportError`
    with a helpful message.
    """

    def __init__(self, examples: list[tuple[str, str]]) -> None:
        try:
            from rank_bm25 import BM25Okapi
        except ImportError as exc:
            raise ImportError(
                "BM25Retriever requires the 'rank_bm25' package. "
                "Install it with `pip install rank_bm25>=0.2.2` or "
                "`pip install 'arango-query-core[nl]'`."
            ) from exc

        self._examples: list[tuple[str, str]] = list(examples)
        self._tokenized: list[list[str]] = [_tokenize(q) for q, _ in self._examples]
        safe_corpus = [toks or ["<empty>"] for toks in self._tokenized]
        self._bm25 = BM25Okapi(safe_corpus) if self._examples else None

    def retrieve(self, question: str, k: int = 3) -> list[tuple[str, str]]:
        if not self._examples or self._bm25 is None or k <= 0:
            return []
        tokens = _tokenize(question)
        if not tokens:
            return []
        scores = self._bm25.get_scores(tokens)
        ranked = sorted(
            range(len(self._examples)),
            key=lambda i: (-float(scores[i]), i),
        )
        out: list[tuple[str, str]] = []
        for idx in ranked[:k]:
            if float(scores[idx]) <= 0.0:
                continue
            out.append(self._examples[idx])
        return out


class DenseRetriever:
    """Dense-embedding retriever over a fixed list of ``(question, query)`` examples.

    Ranks examples by descending cosine similarity between the query's
    sentence embedding and each bank question's pre-computed embedding
    (normalized-embedding dot product == cosine similarity).

    ``sentence-transformers`` is imported lazily so the module can be
    imported even when the dependency is not installed. Attempting to
    *construct* a ``DenseRetriever`` without ``sentence-transformers``
    (and without an injected ``encoder``) raises :class:`ImportError`
    with a helpful message — mirrors :class:`BM25Retriever`'s contract.
    """

    def __init__(
        self,
        examples: list[tuple[str, str]],
        *,
        model_id: str = DEFAULT_DENSE_MODEL_ID,
        revision: str = DEFAULT_DENSE_REVISION,
        encoder=None,
    ) -> None:
        self._examples: list[tuple[str, str]] = list(examples)

        if encoder is not None:
            # Test / injection path: skip the lazy import entirely.
            self._encode = encoder
        else:
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:
                raise ImportError(
                    "DenseRetriever requires the 'sentence-transformers' package. "
                    "Install it with `pip install sentence-transformers` or "
                    "`pip install 'arango-query-core[dense]'`."
                ) from exc

            self._model = SentenceTransformer(model_id, revision=revision)
            self._encode = lambda texts: self._model.encode(texts, normalize_embeddings=True)

        if self._examples:
            self._bank_embeddings = self._encode([q for q, _ in self._examples])
        else:
            self._bank_embeddings = None

    def retrieve(self, question: str, k: int = 3) -> list[tuple[str, str]]:
        if not self._examples or self._bank_embeddings is None or k <= 0:
            return []
        q_emb = self._encode([question])[0]
        scores = self._bank_embeddings @ q_emb
        ranked = sorted(
            range(len(self._examples)),
            key=lambda i: (-float(scores[i]), i),
        )
        return [self._examples[i] for i in ranked[:k]]


class _NoopRetriever:
    """Fallback retriever used when BM25 / corpora are unavailable."""

    def retrieve(self, question: str, k: int = 3) -> list[tuple[str, str]]:
        return []


class FewShotIndex:
    """A retrieval index wrapping a :class:`Retriever` implementation.

    Use :meth:`from_corpus_files` to build an index from one or more
    YAML corpus files. If ``rank_bm25`` is unavailable or all corpora
    are empty, the resulting index silently degrades to a no-op
    retriever — :meth:`retrieve` returns an empty list so the caller
    falls back to a zero-shot prompt.
    """

    def __init__(
        self,
        retriever: Retriever,
        examples: list[tuple[str, str]] | None = None,
    ) -> None:
        self._retriever = retriever
        if examples is not None:
            self._examples: list[tuple[str, str]] = list(examples)
        else:
            self._examples = list(getattr(retriever, "_examples", []))

    @property
    def examples(self) -> list[tuple[str, str]]:
        """Read-only view of all examples loaded into the index."""
        return list(self._examples)

    @property
    def retriever(self) -> Retriever:
        """Read-only access to the wrapped :class:`Retriever` instance.

        Public so callers (e.g. the eval sweep's ``isinstance(index.retriever,
        DenseRetriever)`` guard) never need to reach into the private
        ``_retriever`` attribute.
        """
        return self._retriever

    @classmethod
    def from_corpus_files(
        cls, paths: list[Path], *, mode: str = "auto", strict: bool = False
    ) -> FewShotIndex:
        """Load YAML corpora and build a retriever-backed index.

        The corpus file shape is::

            version: 1
            examples:
              - question: "Find a person by name"
                query: 'MATCH (p:Person {name: "Tom Hanks"}) RETURN p'

        ``query`` is the canonical key; the legacy per-language keys
        ``cypher`` / ``sparql`` / ``aql`` are accepted as fallbacks so
        pre-extraction corpora load without rewriting.

        ``mode`` selects the retriever backend and its degrade behavior:

        - ``"dense"``: construct a :class:`DenseRetriever`. Hard-raises
          ``ImportError`` if ``sentence-transformers`` is unavailable —
          no silent downgrade (measurement integrity for explicit dense
          requests, e.g. the eval sweep).
        - ``"bm25"``: construct a :class:`BM25Retriever`. Degrades to
          :class:`_NoopRetriever` if ``rank_bm25`` is unavailable.
        - ``"auto"`` (default): try dense, then BM25, then no-op — never
          raises for missing optional dependencies. Preserves today's
          behavior for callers that don't pass ``mode=``.

        ``strict`` (default ``False``): when ``True``, a missing or unreadable
        corpus file or malformed YAML raises instead of logging a warning and
        skipping that file.
        """
        examples: list[tuple[str, str]] = []
        try:
            import yaml
        except ImportError:
            logger.info("PyYAML not available; FewShotIndex falls back to no-op retriever.")
            return cls(_NoopRetriever())

        for path in paths:
            try:
                data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            except Exception as exc:
                if strict:
                    raise
                logger.warning("Failed to load corpus %s: %s", path, exc)
                continue
            raw = data.get("examples") if isinstance(data, dict) else None
            if not isinstance(raw, list):
                continue
            for entry in raw:
                if not isinstance(entry, dict):
                    continue
                q = entry.get("question")
                text = next(
                    (entry[key] for key in _QUERY_KEYS if isinstance(entry.get(key), str)),
                    None,
                )
                if isinstance(q, str) and isinstance(text, str) and q.strip() and text.strip():
                    examples.append((q.strip(), text.strip()))

        if not examples:
            return cls(_NoopRetriever(), examples=[])

        retriever: Retriever
        if mode == "dense":
            # Explicit dense request: let ImportError propagate (hard raise).
            retriever = DenseRetriever(examples)
        elif mode == "bm25":
            try:
                retriever = BM25Retriever(examples)
            except ImportError as exc:
                logger.info("rank_bm25 not installed; FewShotIndex degrades to no-op: %s", exc)
                retriever = _NoopRetriever()
        else:  # "auto" (default) — dense -> bm25 -> noop, never raises
            try:
                retriever = DenseRetriever(examples)
            except ImportError as exc:
                logger.info(
                    "sentence-transformers not installed; FewShotIndex falls back to BM25: %s",
                    exc,
                )
                try:
                    retriever = BM25Retriever(examples)
                except ImportError as exc2:
                    logger.info("rank_bm25 not installed; FewShotIndex degrades to no-op: %s", exc2)
                    retriever = _NoopRetriever()
        return cls(retriever, examples=examples)

    def retrieve(self, question: str, k: int = 3) -> list[tuple[str, str]]:
        return self._retriever.retrieve(question, k=k)

    def format_prompt_section(self, question: str, k: int = 3, *, language: str = "") -> str:
        """Render the ``## Examples`` section for *question*.

        Returns the empty string when no examples match, matching the
        contract expected by adapters' prompt builders — which suppress
        the section entirely on an empty list. ``language`` tags the
        fenced code blocks (``cypher``, ``sparql``, …); the empty
        default leaves the fence untagged.
        """
        matches = self.retrieve(question, k=k)
        if not matches:
            return ""
        lines = ["## Examples"]
        for nl, query in matches:
            lines.append(f"Q: {nl}")
            lines.append(f"```{language}")
            lines.append(query.strip())
            lines.append("```")
        return "\n".join(lines)


@lru_cache(maxsize=4)
def cached_few_shot_index(bank_path: str, mode: str) -> FewShotIndex:
    """Memoized :class:`FewShotIndex` factory, keyed on bank path + mode.

    A model-backed retriever (:class:`DenseRetriever`) loads a
    ``SentenceTransformer`` model and embeds the whole bank at
    construction time — expensive work that must happen ONCE per
    process, not once per :class:`~arango_query_core.nl.seams.QueryLanguageAdapter`
    (adapters are commonly constructed fresh per request / per eval
    case). Callers needing a fresh index (e.g. test isolation) can call
    ``cached_few_shot_index.cache_clear()``.
    """
    return FewShotIndex.from_corpus_files([Path(bank_path)], mode=mode)
