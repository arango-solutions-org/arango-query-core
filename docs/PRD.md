# arango-query-core — Product Requirements Document

**Status:** Active development · **v0.3.4**
**Last updated:** 2026-12-28
**Owner:** arango-query-core maintainers

> This PRD governs the standalone `arango-query-core` distribution. The
> design source of record for the extraction that created this repo is
> [`arango-sparql-py/docs/architecture/proposals/nl-engine-extraction.md`](https://github.com/arango-solutions-org/arango-sparql-py/blob/main/docs/architecture/proposals/nl-engine-extraction.md)
> (Accepted — step 1 shipped 2026-07-16). Where this PRD and that
> proposal disagree, this PRD wins for current intent; the proposal wins
> for historical rationale. The consuming products' PRDs
> ([`arango-cypher/docs/PRD.md`](https://github.com/arango-solutions-org/arango-cypher/blob/main/docs/PRD.md),
> `arango-sparql-py`) govern everything language-specific.

---

## 1. Executive summary

`arango-query-core` is the **shared conceptual-model and NL substrate**
for the ArangoDB query transpilers — `arango-cypher-py` (Cypher→AQL)
and `arango-sparql-py` (SPARQL→AQL) — and, through them, the
contextual-data-fabric's federated query engine.

It ships two things:

1. **The conceptual↔physical model contract** — `MappingBundle` and its
   resolver, wire-format parsing, hashing, OWL/Turtle round-trip, plus
   AQL fragment types, safe execution helpers, an extension registry,
   and the shared error base. Today `arango-cypher-py` imports this half
   directly; `arango-schema-analyzer` emits the wire format without
   importing this package, and `arango-sparql-py` currently retains a
   local `MappingBundle` with RPT extensions.
2. **A language-agnostic NL→query engine** — LLM provider abstraction
   (OpenAI / OpenRouter / Anthropic with prompt caching), BM25/dense
   few-shot retrieval, caller-supplied semantic postconditions, and the
   generate→validate→repair loop, with everything language-specific
   delegated to an eight-seam `QueryLanguageAdapter` protocol
   implemented *next to* each transpiler, never here. All three
   consumers (`arango-cypher-py`, `arango-sparql-py`, and
   `contextual-data-fabric`) run on this shared `NLQueryEngine`.

### 1.1 Defining decisions (confirmed 2026-07-16)

- **Adapters stay in their transpiler repos.** `nl2cypher` lives in
  arango-cypher-py, `nl2sparql` in arango-sparql-py. Validating a
  generated query requires the transpiler stack; importing one here
  would create a dependency cycle or force consumers to install both
  query languages. Dependencies point one way: transpilers → this
  package.
- **Zero hard dependencies.** The core installs with no runtime deps;
  rdflib, requests, PyYAML, rank_bm25, and sentence-transformers are
  lazily imported behind the `owl`, `nl`, and `dense` extras. A consumer
  that only needs `MappingBundle` pays for nothing else.
- **One distribution, not two.** The distribution name stays
  `arango-query-core` even though it now also carries the NL engine —
  conceptual-model identity is signaled at the subpackage level
  (`arango_query_core.nl`), not by minting a second artifact.
- **PyPI publication.** Published on PyPI since v0.1.0 (2026-07-17).
  Breaking API changes ship only on minor (`0.x.0`) bumps with explicit
  changelog notices; patch releases within a minor line stay
  backwards-compatible because the transpilers declare one minor line as
  their version range (the 0.3.x line today; see §6).
- **Behavioral reference.** The code was seeded verbatim from
  arango-cypher-py @ `5a1392b`; that repo's NL eval suite is the
  non-regression gate for the re-point.
- **0.2.0 shipped the eight-seam protocol (2026-08-23).** Entity
  grounding (6), predicate grounding (7), and relationship-path
  grounding (8) joined `QueryLanguageAdapter` as unconditionally called
  methods alongside caller-supplied postconditions (`nl.postconditions`),
  `nl.synthbank`, and `DenseRetriever` (`dense` extra). All three
  consumers moved onto the 0.2.x line, and onto 0.3.x with the 0.3.0
  breaking release (2026-12-10).

## 2. Problem statement

Three engines were about to exist: the mature `nl2cypher` engine
(~7.5k LOC) in arango-cypher-py, a stub port in arango-sparql-py whose
TODO said "port the LLM provider abstraction, BM25 fewshot index, and
tenant guardrail", and the fabric's M5 WP-D1 plan to harvest nl2cypher
and "swap ~5 seams to emit SPARQL". Likewise `MappingBundle` shipped
inside arango-cypher-py's wheel, forcing the SPARQL leg to transitively
depend on the Cypher repo. Extracting the shared substrate while the
port was a stub and the harvest hadn't started was the cheapest moment
to prevent a three-way fork.

## 3. Goals / non-goals

### Goals

- One pinned artifact carrying the conceptual-model contract and the
  NL engine, consumed by both transpilers and the fabric.
- A small, stable public API: the package `__all__` plus the eight-seam
  `QueryLanguageAdapter` protocol. Stability of the seam list is the
  product; churn here multiplies into release + pin-bump work across
  every consumer (see §6).
- Safety invariants preserved from the source repo: bind parameters
  throughout, regex-validated collection names before any string
  interpolation into AQL, guardrail verdicts surfaced (never silently
  dropped).

### Non-goals

- **Per-language adapters** (grammar prompts, few-shot corpora,
  validators, repair rules, guardrail AST checks) — these live with
  their transpilers.
- **Entity resolution beyond the extracted interface**, transpilation
  itself, HTTP surfaces, CLIs, UIs — all product-repo concerns.
- **Schema inference** — `arangodb-schema-analyzer` remains canonical;
  this package only defines the bundle format it feeds.

## 4. Package architecture

| Module / subpackage | Purpose |
| --- | --- |
| `mapping` | `MappingBundle`, `MappingResolver` (incl. supertypes: `SUPERTYPE_STYLES`, `is_supertype`, `supertype_members`), `MappingSource`, `PropertyInfo`, `IndexInfo`, `RelationshipStats`; `TEMPORAL_ENCODINGS` (the accepted `PropertyInfo.encoding` values, `epoch_ms` and `iso8601`); `mapping_from_wire_dict`, `mapping_hash`; collection-name grammar guard (`COLLECTION_NAME_RE`, `is_valid_collection_name`) |
| `owl_turtle` / `owl_rdflib` | OWL/Turtle ⇄ MappingBundle round-trip: `mapping_to_turtle` / `turtle_to_mapping` (no dependency) and `parse_owl_with_rdflib`, the rdflib parser behind the `owl` extra (rdflib is imported on call; without it, the call raises with the install hint) |
| `aql` | `AqlFragment`, `AqlQuery` value types |
| `exec` | `AqlExecutor` dataclass, `safe_execute` (session tenant-bind injection when `@tenantId`/`@tenantKey` are referenced), `explain_aql`, transactional multi-statement execution (`Statement`, `PlanExecutionError`, `run_statements`) |
| `extensions` | `ExtensionRegistry` / `ExtensionPolicy` for `arango.*` extension functions |
| `geometry` | `geometry_from_wkt`, `normalize_geojson`, `GeometryError` (plus `MAX_POSITIONS` and `CRS84` in the module): a geometry constant, checked and written as ArangoDB reads it (R8) |
| `search_catalog` | `record_search_indexes`, `read_search_catalog`, `SearchCatalog`, `SearchableProperty`, `search_fingerprint`: which properties can be searched, and through which index (R9) |
| `errors` | `CoreError` shared base |
| `nl.engine` | `NLQueryEngine` — prompt assembly, few-shot retrieval, provider call, generate→validate→repair loop; `NLResult`, whose token counters are named by `USAGE_KEYS`. The query is the first fenced block anywhere in a response (prose around it is ignored), else the bare response. An adapter's optional `normalize` seam repairs each candidate before validation. `generate(user_hint=...)` appends a caller hint to the first user message only, leaving the cacheable system prefix alone. `generate(context=...)` places a per-request fact (such as the date relative words are counted from) after the question on every attempt, repairs included, cleaned to one line of at most 600 characters; it never reaches the system prompt, retrieval or postconditions, and empty means a byte-identical request. With `retry_provider_errors=True`, a provider call that raises uses one attempt of the budget (`NLResult.provider_errors`), and the last error is re-raised only if no attempt returned a response; the default propagates the first error. `generate(should_continue=...)` is asked before each attempt after the first; when it returns False the loop stops and ends as a spent budget ends (the soft fallback, else the last failure), with `NLResult.stopped_early` True. The engine keeps no clock: a caller under a deadline decides from its own. `generate(max_execution_retries=...)` separates the retry budget for postcondition rejections from `max_retries` (syntax repairs and retried provider errors) so neither kind consumes the other's budget; `None` keeps the single shared budget. An optional `host_extensions` renders `nl.host`'s section straight after the grammar section, inside the cacheable prefix; unset or empty, the system prompt is unchanged. With `allow_decline=True` (off by default: prompts are byte-identical, behaviour is unchanged and `NLResult.declined` is always False), the model may decline: `DECLINE_PROMPT_SECTION` follows the host section and asks for a fenced block tagged `decline` holding one sentence of reason; a reply whose first fenced block has that tag ends the call without validation or retry, with `NLResult.declined` True and the reason in `error`, and repair prompts allow a decline instead of demanding a query. |
| `nl.providers` | `LLMProvider` protocol; `OpenAIProvider`, `OpenRouterProvider`, `AnthropicProvider` (with prompt-cache system-block splitting, `split_system_for_anthropic_cache`); env-driven `get_llm_provider` |
| `nl.fewshot` | `FewShotIndex` over `(question, query)` pairs (legacy corpus keys accepted); the `Retriever` protocol, `BM25Retriever` (rank_bm25, `nl` extra) and `DenseRetriever` (sentence-transformers, `dense` extra), selected via `mode="bm25"\|"dense"\|"auto"`; `cached_few_shot_index` memoizes the expensive dense build |
| `nl.grounding` | Seam 6/7 retrieval: `LabelIndex`/`GroundedEntity` (entity grounding) and `PredicateIndex`/`GroundedPredicate` (predicate/schema-convention grounding, renders IRI local names not labels), sharing one token-substring scorer; `local_name` (an IRI's local name) |
| `nl.host` | `HostExtensions` (`HostPredicate`, `PropertyFact`, `rules`) and `host_prompt_section` — what a host's engine accepts beyond the target language (a registered predicate, per-property facts, its own limits), rendered as one system-prompt section that adds to the grammar and never lifts its rules. Host prose is one line, capped, and cannot open a section or carry the `## Examples` cache marker |
| `nl.pathindex` | Seam 8: `ClassPathIndex`/`ClassPath` — bounded shortest predicate paths between two seam-6/7-anchored classes over the TBox's class-connectivity graph |
| `nl.postconditions` | Caller-supplied semantic invariants (`Postcondition`, `PostconditionContext`, `PostconditionViolation`, `run_postconditions`, and `postcondition_prompt_sections`, which collects their prompt text) enforced through the engine's own retry budget; fails closed on exhaustion, unless a valid candidate drew only a soft violation (`PostconditionViolation.soft`); the first such candidate is returned, with the violation on `NLResult.postcondition` |
| `nl.synthbank` | `SHAPE_CATALOG`/`ShapeTemplate` — 9 ontology-agnostic compositional query-shape templates for synthetic few-shot bank generation |
| `nl.seams` | `QueryLanguageAdapter` — the eight language-specific seams: (1) grammar prompt section, (2) few-shot corpus, (3) syntax validator, (4) repair rules keyed on validator errors, (5) guardrail checks, (6) entity grounding index, (7) predicate grounding index, (8) relationship-path grounding index. Optional, outside the protocol: `normalize(query) -> str`, a deterministic repair applied before validation. Plus `ValidationResult`, `GuardrailVerdict` |

## 5. Requirements

- **R1 — Dependency-free core.** `pip install arango-query-core` must
  succeed and import with zero runtime dependencies. Optional
  capability arrives only via extras: `[owl]` (rdflib), `[nl]`
  (requests, PyYAML, rank_bm25), and `[dense]` (sentence-transformers).
- **R2 — Python ≥ 3.11**, tested on 3.11 and 3.12 in CI.
- **R3 — Safe-by-construction AQL surfaces.** Collection names embedded
  into AQL are regex-validated first (`is_valid_collection_name`);
  `safe_execute` injects session `tenantId` / `tenantKey` only when the
  AQL references `@tenantId` / `@tenantKey` (dropping inert
  caller-supplied tenant binds) and runs the injected plan validator
  before executing.
- **R4 — Language-agnostic engine.** Nothing under `arango_query_core`
  may import a transpiler or assume a target query language beyond the
  adapter's `language` tag. The engine treats validation and guardrail
  results as opaque adapter verdicts.
- **R5 — Deterministic contract types.** `mapping_hash` over a bundle
  is stable across processes (canonical JSON) so consumers can use it
  for cache keys and change detection.
- **R6 — Quality gates.** ruff (lint + format), mypy, and pytest run in
  CI on every push/PR; all three must pass before a release is tagged.
- **R7 — Label hierarchies (supertypes).** A supertype is a label whose
  instances are the instances of other labels (LDBC's `Message` is every
  `Post` and every `Comment`).
  - **Styles.** It is mapped with one of two entity styles (`SUPERTYPE_STYLES`):
    - `MULTI_LABEL`: the members share one collection, and documents list
      their labels in an array field (`labelsField`, `labelValue`).
    - `UNION`: the members have collections of their own (`members`).
  - **Members** come from the physical `members` list or the conceptual
    entity's `subtypes`.
  - **Resolver.** `MappingResolver.supertype_members()` flattens nested
    supertypes, and refuses unknown members and cycles (`INVALID_MAPPING`).
    A supertype without properties of its own has its members' properties.
    `edge_constrains_target` treats a supertype target as guaranteed when
    every class an edge endpoint can be is a member.
  - **New styles fail closed.** Supertypes get styles of their own, so a
    consumer that does not handle them rejects the mapping instead of
    misreading it.
  - **OWL.** OWL/Turtle round-trips the hierarchy as `rdfs:subClassOf`.
- **R8 — Geometry constants.** ArangoDB does not reject a bad geometry: it
  answers null for every document, or answers for another shape. So
  `geometry_from_wkt` (SPARQL's `geo:wktLiteral`) and `normalize_geojson` (a
  query parameter) return a GeoJSON geometry that ArangoDB reads as its author
  meant, or raise `GeometryError` (`INVALID_GEOMETRY`) naming what is wrong
  and where. Both apply the same rules, measured on ArangoDB 3.12.12.
  - **Types.** `Point`, `LineString`, `Polygon` and their `Multi` forms.
    Geometry collections, empty geometries and a third coordinate are refused.
  - **Coordinates** are longitude, latitude (CRS84), in range. Any other
    coordinate reference system is refused.
  - **Ring direction** in the input means nothing. Outer rings are written
    counter-clockwise and holes clockwise, because ArangoDB reads a clockwise
    ring as everything outside it. The direction is judged on the sphere.
  - **Rings** are closed, and neither cross nor touch themselves. Two rings may
    share a position, but not an edge, and may not cross.
  - **Nesting.** A hole lies inside its outer ring and in no other hole. The
    polygons of a `MultiPolygon` do not overlap; one may lie in another's hole.
  - **Edges** span less than 180 degrees of longitude, and do not join the two
    poles: beyond that, which way round the globe they go is not clear.
  - **Size.** At most 5,000 positions unless the caller sets another limit.
    Checking costs more than linear time, and a query may be untrusted.
- **R9 — The catalog of searchable properties.** A view that does not index a
  field, or indexes it with another analyzer, matches nothing, without an
  error. So the translators, editors and prompts of both languages read one
  `SearchCatalog`, made from the mapping alone by `read_search_catalog`.
  - **Recording.** `record_search_indexes(db, physical_mapping)` writes
    `textIndexes` (`view`, `analyzer`, `fields`) on each entity, and adds
    `geoJson` and `params` to its geo and vector `indexes` entries. `db` is a
    python-arango database; this package does not import python-arango. What
    cannot be read is logged and left out.
  - **Text** is recorded only where a word search answers rightly: the analyzer
    splits text into words (not `identity`, not n-grams) and stores
    frequencies, and the property has one value, as far as the mapping says.
    `arangosearch` links are resolved as ArangoDB does (inherited analyzers
    and `includeAllFields`), and `search-alias` views through their inverted
    indexes.
  - **Geo.** A declared `geometry` counts when ArangoDB's geo functions read
    its encoding, with or without an index. An undeclared one needs a geo index
    whose record does not say `geoJson: false`.
  - **Vector** needs a vector index; the catalog gives its metric and
    dimensions.
  - **Nothing is guessed.** A class whose mapping lists no properties has none
    that are searchable.
  - **Freshness.** `search_fingerprint(db)` digests the views, for a cache whose
    schema fingerprint covers only collections and indexes.
  - Measured on ArangoDB 3.11.14 and 3.12.12; arango-sparql-py tests the rules
    against a server.

## 6. Versioning & release policy

- **Consumer pinning.** `contextual-data-fabric` pins exact versions
  (CC-9; `deploy/pins/`, `==0.3.1` today) and re-runs its golden/eval
  suites on every bump. The two transpilers (`arango-cypher-py` and
  `arango-sparql-py`) declare one minor line as their version band in
  `pyproject.toml` (today `>=0.3.0,<0.4.0` for `arango-cypher-py` and
  `>=0.3.2,<0.4.0` for `arango-sparql-py`, whose GeoSPARQL functions use
  0.3.2's geometry constants), setting the floor deliberately when
  adopting a new feature and taking newer patch releases in that line
  automatically on install.
- **Compatibility rule.** Because consumers take patch releases within
  their minor line without a pin change, a patch release must **not**
  break existing behavior or remove any name consumers import (enforced
  by `tests/test_consumer_contract.py`). Behavior-changing or breaking
  updates ship on minor (`0.x.0`) releases with explicit breaking notes
  in `CHANGELOG.md`, and each consumer adopts one by moving its band (as
  all three did for 0.3.0).
- **Releases.** Tag releases `vX.Y.Z`; maintain `CHANGELOG.md`
  (Keep-a-Changelog style). Published on PyPI since v0.1.0 (2026-07-17).

## 7. Current state

See [`CHANGELOG.md`](../CHANGELOG.md) for the release history. The
latest release is 0.3.4 (2026-12-28, embeddings in the search catalog). All three
consumers are on the 0.3.x line: `arango-cypher-py` declares
`>=0.3.0,<0.4.0`, `arango-sparql-py` declares `>=0.3.3,<0.4.0`, and
`contextual-data-fabric` pins `==0.3.1`.
ruff, mypy, and pytest are green in CI.

## 8. Roadmap (extraction steps 1–4, then the 0.3.x move)

1. ~~Carve `arango-query-core` into its own repo/distribution.~~ ✅
2. ~~Re-point `nl2cypher` (`arango-cypher-py`) at this core on 0.2.x
   (seams 6–8 + postconditions).~~ ✅
3. ~~Re-point `nl2sparql` (`arango-sparql-py`) at this core on 0.2.x
   (seams 6–8 + postconditions).~~ ✅
4. ~~Hand `contextual-data-fabric` WP-D1 the shared `NLQueryEngine` +
   adapter pins.~~ ✅

5. ~~Move all three consumers onto the 0.3.x band (`PropertyInfo.type`
   defaulting to `""`, strict `LLM_PROVIDER` validation, removal of the
   `PRE_CYPHER_113` aliases).~~ ✅

Later: adopt the shared `MappingBundle` in `arango-sparql-py`, or record
the deliberate fork in an ADR.

## 9. Risks

- **Seam churn.** Every engine change is a release + 2–3 pin bumps.
  Mitigation: the public surface is deliberately the seam list — small
  and stable.
- **Guardrails don't fully extract.** AST validators are
  language-specific; the split is interface-in-core
  (`GuardrailVerdict`), implementation-in-adapter. A weak adapter
  guardrail is a consumer-repo bug, but this package must never make
  one easy to bypass (verdicts gate returns; refusals carry reasons).
- **Single-maintainer coordination** across three consuming repos.
  Mitigation: this PRD + the changelog are the coordination surface.
