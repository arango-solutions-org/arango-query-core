# Changelog

All notable changes to `arango-query-core` are documented here, per
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). See
[`docs/PRD.md` §6](docs/PRD.md) for the versioning and consumer-compatibility
policy: patch (`0.x.y`) releases stay backwards-compatible; pre-1.0, **minor**
bumps may break the API and this file must say so explicitly.

## [0.3.4] - 2026-12-28

### Added

- **`search_catalog` reads a property mapping's `embedding`.** A property that
  holds embeddings can say which text they were made from (`of`) and by which
  model (`space`, a name). The catalog then lists the text as searchable by
  vector (`Ticket.body`, with the new `text_field` and `space` attributes), since
  that is what a query names. Without `of` nothing changes. `metric`,
  `dimensions` and `index` fill in for a mapping that lists no index details;
  the index's own win.

### Changed

- **`search_catalog` lists a collection's indexes once per reading of the views,**
  however many `search-alias` views refer to them.

### Fixed

- **`search_catalog` no longer treats the catch-all entity `"*"` as a class.**
  `read_search_catalog` listed its properties as `*.name` and so on, which the
  editor and the NL prompt would offer as searchable, and
  `record_search_indexes` wrote `textIndexes` into it. Both now skip
  `CATCH_ALL_KEY`, as `MappingResolver.all_entity_labels` does.

## [0.3.3] - 2026-12-27

### Added

- **`arango_query_core.search_catalog`: which properties can be searched, and
  through which view or index.** `record_search_indexes(db, physical_mapping)`
  reads ArangoSearch and search-alias views, analyzers, and the details of geo
  and vector indexes from the database into the mapping.
  `read_search_catalog(physical_mapping)` returns the `SearchCatalog` that a
  translator, an editor and a prompt share, and `search_fingerprint(db)`
  changes when a view does. For the text, geo and vector searches of
  `arango-sparql-py` and `arango-cypher-py`. No new dependency.

## [0.3.2] - 2026-12-25

### Added

- **`arango_query_core.geometry`: checked geometry constants for ArangoDB's
  geo functions.** `geometry_from_wkt(text)` reads WKT and
  `normalize_geojson(geometry)` reads a GeoJSON object. Both return GeoJSON
  with its rings in the direction ArangoDB expects, or raise `GeometryError`
  (a `CoreError`, code `INVALID_GEOMETRY`). They refuse what ArangoDB answers
  with null or for another shape: a ring that is open or meets itself, a hole
  outside its polygon, polygons that overlap, coordinates out of range, an
  edge half way round the globe. For `arango-sparql-py`'s GeoSPARQL functions
  and `arango-cypher-py`'s `arango.geo_*`. No new dependency.

## [0.3.1] - 2026-12-11

### Fixed

- **`parse_owl_with_rdflib` keeps every mapping style that `turtle_to_mapping`
  keeps.** On the same Turtle it dropped a `UNION` supertype entirely (it has
  no collection) and lost `MULTI_LABEL`'s `labelValue`, the conceptual
  `subtypes` that supertypes resolve through, and `GENERIC_WITH_TYPE`'s
  `typeField`/`typeValue`. Both readers now build entries with one builder,
  so the rdflib reader also applies the line reader's per-style defaults
  (for example a `LABEL` class without `phys:typeValue` gets its own name)
  and keeps `typeField`, `typeValue` and `labelsField` only on the styles
  that use them. An ontology without `phys:` annotations still gives an
  empty physical mapping.
- **Few-shot (BM25) retrieval folds accents.** Its tokenizer split
  "Zürich" into "z" and "rich", so an example mentioning Zürich never
  matched a question saying Zurich, and dropped non-Latin words. It now uses
  grounding's accent folding (0.2.12); an identifier such as `FIN_METRIC`
  stays one token. Example rankings can change for questions with accented
  or non-Latin words.
- **`NLQueryEngine.generate` raises `ValueError` for a negative
  `max_retries`**, as it already did for a negative `max_execution_retries`.
  A negative value made no provider call and returned
  `error="provider returned nothing"`.
- **`schema_summary()` reports the same statistics as `estimated_count()`
  and `relationship_stats()`**, which it now calls instead of re-reading the
  metadata: a count stored as `"12"` is reported as `12`, and degrees as
  floats.
- **`explain_aql` shortens a server error dict as it shortens an exception**:
  its first line, cut at 500 characters with `...` marking the cut (it was cut
  at 500 with no mark and could span lines).

### Changed

- Internal clean-ups with no behaviour change: one helper for the three
  "expected dict" mapping errors and one physical-table accessor in
  `mapping.py`; one retry-budget helper in the engine loop; `owl_turtle`
  reads `phys:` annotations with one pattern and writes style annotations
  from one table (output byte-identical); `owl_rdflib` walks the graph once;
  grounding folds each text once; the query and decline fence patterns share
  one info-string definition.

## [0.3.0] - 2026-12-10

### Changed (breaking)

- **`PropertyInfo.type` now defaults to `""` instead of `"string"`** when a
  mapping entry declares no `type` (or sets `"type": None`) (#19). Callers
  must not treat an undeclared type as a string; matches `PropertyInfo.role`
  and `PropertyInfo.encoding`.
- **`get_llm_provider()` raises `ValueError` on unrecognized `LLM_PROVIDER`**
  instead of silently falling through to API-key auto-detection; accepted
  values remain `'openai'`, `'openrouter'`, and `'anthropic'` (refs #26 C-5).

### Removed (breaking)

- Removed the deprecated `arango_query_core.nl.providers._get_default_provider`
  alias (and the `PRE_CYPHER_113` compatibility entries in
  `tests/test_consumer_contract.py`); call `arango_query_core.nl.get_llm_provider()`.

## [0.2.14] - 2026-12-10

### Added

- Public exports for previously private symbols used by consumers:
  `arango_query_core.nl.local_name` (keeping `_local_name` as an alias in
  `nl.grounding`), `arango_query_core.nl.USAGE_KEYS`, and the read-only
  `PredicateIndex.predicates` property (refs #26 C-6).
- `NLQueryEngine.generate(..., max_execution_retries=None)`: separates the retry
  budget for postcondition (execution) rejections from `max_retries` (syntax
  repairs and retried provider errors). When set, syntax repairs do not spend
  `max_execution_retries` and postcondition rejections do not spend
  `max_retries`; the loop ends as soon as the failing kind exhausts its own
  budget (at most `1 + max_retries + max_execution_retries` calls). `None` (the
  default) keeps the single shared `max_retries` budget (#24).
- `FewShotIndex.from_corpus_files(..., strict=False)`: pass `strict=True` to
  raise on missing/unreadable corpus files or malformed YAML instead of skipping
  them (refs #26 C-4).
- Mapping contract (`mapping.py`) and `owl_turtle` round-trip support optional
  `labelsField` on `LABEL`-style entities (multi-label LPG nodes carrying both
  `typeField`/`typeValue` and a labels array; omitted when absent) (#20).
- Transactional multi-statement AQL execution (`Statement`, `PlanExecutionError`,
  `run_statements` in `arango_query_core.exec`, re-exported from the package
  root): executes a sequence of `AqlQuery` statements in one stream transaction,
  feeding each statement's rows into the next via `input_param`, committing on
  success, and aborting with a chained `PlanExecutionError` on any step or
  commit failure (#21).
- `LabelIndex.format_prompt_section(..., show_labels=True)`: pass
  `show_labels=False` to omit the quoted match labels (`— "…"`) and render
  `- {id_prefix}{id}{id_suffix} ({type})`. The default (`True`) keeps existing
  output byte-identical (#13).
- **`NLQueryEngine(allow_decline=True)`: the model may decline a question it
  cannot answer from the schema shown (#12).** Off by default: prompts are
  byte-identical and behaviour is unchanged; `NLResult` gains one field,
  `declined`, which is always False unless enabled. When enabled, the system
  prompt gains a `## Declining` section (`engine.DECLINE_PROMPT_SECTION`, after
  the host section, inside the cacheable prefix): reply with a fenced block
  tagged `decline` holding one sentence that says why. A reply whose first
  fenced block carries that tag (any case) ends the call at once, on the first
  attempt or a retry, before validation and ahead of any soft-postcondition
  fallback: `ok=False`, `declined=True`, the reason in `error` (one line, as
  host prose is cleaned), tokens counted as usual. Repair prompts read "Return
  a corrected query, or decline if the question cannot be answered from this
  schema." The word "decline" in prose or inside a query block is not a
  decline. Callers can now tell a principled refusal from a failed translation.

### Fixed

- `MappingResolver.resolve_properties`, `resolve_indexes`, and `has_vci` now use
  the same case- and separator-insensitive fallback (and `AMBIGUOUS_MAPPING`
  check) as `resolve_entity` and `resolve_relationship` (refs #26 C-2).
- Malformed mapping wire inputs (`metadata: None`, non-dict entity or
  relationship entries) now fall back cleanly or raise
  `CoreError(INVALID_MAPPING)` instead of `AttributeError` (refs #26 C-11).
- `_BaseChatProvider._chat` raises `ValueError` naming `refusal` or
  `finish_reason` when an OpenAI-compatible response carries `content: null`,
  and `NLQueryEngine.generate` treats non-string provider content as a failed
  attempt instead of crashing with `AttributeError` (refs #26 C-3).
- `_BaseChatProvider` strips trailing slashes from `base_url`, matching
  `AnthropicProvider` (refs #26 C-12).
- `FewShotIndex.from_corpus_files` logs missing or malformed corpus files at
  `WARNING` instead of `INFO` (refs #26 C-4).
- `postcondition_prompt_sections` logs a `WARNING` naming the check's `code`
  when `prompt_section()` raises (refs #26 C-13).
- `mapping_to_turtle` no longer expands conceptual `subtypes` when a `UNION`
  entity explicitly declares `"members": []` (only falls back to `subtypes` when
  `members` is absent, matching `MappingResolver._declared_members`) (#22).
- `mapping_to_turtle` emits valid OWL/Turtle for union relationship endpoints
  (`owl:unionOf ( :A :B )`), escapes string literals (`\"`, `\\`, newlines), and
  rejects invalid local names with `CoreError(INVALID_MAPPING)`; both
  `turtle_to_mapping` and `parse_owl_with_rdflib` now round-trip union
  object-property domains and ranges (refs #26 C-1).

## [0.2.13] - 2026-12-07

### Added

- `NLQueryEngine.generate(should_continue=...)`: a callable asked before each attempt
  after the first, with that attempt's number. When it returns False the loop makes no
  further provider call and ends as a spent retry budget ends: the first valid
  candidate that drew only a soft objection is returned with it, otherwise the last
  failure, and the new `NLResult.stopped_early` is True. A caller under a deadline
  can now stop repair rounds without raising from its provider, which unwound past
  the soft fallback (#28). `None`, the default, leaves the loop unchanged.
- `AnthropicProvider` takes `thinking` (sent as the request's `thinking` object) and
  `effort` (sent as `output_config.effort`), and `temperature=None` sends no
  temperature. Claude Sonnet 5 and later, and Opus 4.7 and later, reject any
  non-default temperature, so with the default `temperature=0.0` every request to
  them failed; Claude Sonnet 5.5 also thinks before answering unless sent
  `thinking={"type": "between_tools"}`. The defaults are unchanged and send the same
  request as before.

## [0.2.12] - 2026-12-04

### Added

- `LABELS` entity style: `{"style": "LABELS", "collectionName": "nodes", "labelsField": "labels"}`
  keeps a node's labels in an array field of a shared collection, so a node can
  carry several labels (Neo4j-shaped data; the label predicate is
  `"Label" IN doc.labels`). `resolve_entity` returns it unchanged,
  `schema_summary` reports `labelsField`, and the OWL Turtle export/import and
  the rdflib import carry `phys:labelsField`. Shared with arango-gql-gateway,
  so a mapping from either tool works in either. Distinct from `MULTI_LABEL`
  (0.2.5, below): `LABELS` is a plain entity whose own declared name is the
  array value to match; `MULTI_LABEL` is a supertype matching a separate,
  explicit `labelValue` across its members' shared collection.
- `CATCH_ALL_KEY` (`"*"`): a `*` key under `entities` or `relationships`
  resolves any label or type with no entry of its own, after exact and
  normalized lookup. It is not listed by `all_entity_labels` /
  `all_relationship_types`. Bundles without a `*` key behave as before.

### Fixed

- Path grounding (`ClassPathIndex`) no longer gives a class its siblings'
  edges. Subclass links were merged into one component, so two classes under
  a shared parent (or under any common root) shared every edge and the prompt
  listed paths the schema does not have. A class now shares the edges of its
  ancestors and descendants only, followed transitively.
- Entity and predicate grounding fold accents on both sides and ignore stop
  words in labels. "Zurich" finds `Zürich`, "Nestle" finds `Nestlé`, and
  "Richard" no longer finds `Zürich` (main cut it into "z" and "rich"),
  composed or decomposed. "The Home Depot" no longer matches every question
  containing "the". A label made only of stop words (`WHO`, `The Who`) still
  matches through those words, as before. Ranking can change: a stop word in
  a label that has other words no longer counts as a hit.
- A one-line fenced answer (```` ```sparql SELECT … ``` ````) loses its
  language tag instead of failing validation and spending a retry. Cypher's
  own `CYPHER 25 …` / `CYPHER runtime=… …` prefix is kept.
- `mapping_hash` and `mapping_from_wire_dict` read snake_case and camelCase
  keys by one rule (snake_case, else camelCase, else `{}`; an empty value
  falls through). **Some hashes change:** a dict with an empty snake_case
  value beside a filled camelCase one, an explicit `null` camelCase value,
  or an empty non-dict snake_case value (`[]`, `""`). A consumer that stores
  hashes (arango-cypher keeps `mapping_hash` in SQLite for corrections) can
  miss rows stored under the old hash for such inputs after upgrading.
- Without rdflib, `parse_owl_with_rdflib` names the right package to install
  (`arango-query-core[owl]`).

### Changed

- `parse_owl_with_rdflib` is always importable from the package root; the
  `None` fallback could never be reached, because rdflib is imported on call.
- The two OpenAI-compatible providers share one `generate`; the unused
  `synthbank._sorted_predicates` helper is removed. No behaviour change.

## [0.2.11] - 2026-12-01

### Fixed

- **`arango_query_core.nl.providers._get_default_provider` is back, as a
  deprecated alias** (#27). 0.2.10 removed it as unused, but arango-cypher-py
  checkouts from before arango-cypher#113 import it, so `import arango_cypher`
  failed there. It now warns `DeprecationWarning` and returns
  `get_llm_provider()`. Unlike the original it does not cache: it reads the
  environment on each call. It and `_NoopRetriever` may be removed in 0.2.12
  at the earliest.

### Added

- **A test that every name a consumer imports still imports**
  (`tests/test_consumer_contract.py`). It pins the 67 module/name pairs that
  the non-test code of arango-cypher-py, arango-sparql-py and
  contextual-data-fabric imports from this package, plus the two private names
  older arango-cypher-py checkouts import. Removing or renaming one now fails
  here before a release instead of in a consumer after it.

## [0.2.10] - 2026-11-23

### Fixed

- **`owl_turtle`'s Turtle→MappingBundle round-trip recognized every XSD
  datatype `owl_rdflib`'s rdflib-based importer did except `xsd:float`.**
  A property declared `xsd:float` round-tripped to our `"string"` simple
  type instead of `"number"`; the two modules' xsd-to-simple-type tables
  had drifted independently. They now share one table, so both paths agree
  on all nine recognized types.

## [0.2.9] - 2026-11-12

### Fixed

- **Grounding finds a name told apart by a short token.** The scorer shared by
  `LabelIndex` and `PredicateIndex` dropped every token under three
  characters, so "HP Inc.", "GE Co.", "3M Co.", "AT&T Inc." or the "31" of
  "Account Name 31" among "Account Name 1" to "200" was never retrieved, even
  when the question gave the exact stored name. A token under three characters
  now counts when the question holds it as a whole word, never as a substring
  ("GE" is not found in "manager"). Before short words are read, possessive and
  contraction endings are removed ("Media's", "don't"), accented words stay
  whole ("Société" yields no "t"), a repeated short token counts once ("J&J"),
  and one- and two-letter English words ("of", "at", "ok") are not counted.
  Tokens of three or more characters match exactly as before. Retrieval can
  only gain results; an item that matched before keeps its long-token hits, so
  its rank changes only against items that now also match a short token.

## [0.2.8] - 2026-11-09

### Added

- **`NLQueryEngine.generate(context=...)`**, `""` by default. A fact about one
  request that the answer depends on, such as the date that "this quarter" or
  "the last 30 days" is counted from. It follows the question in the user
  message of **every** attempt, repairs included, where `user_hint` reaches the
  first attempt only. It is cleaned by the host-prose rule (one line, runs of
  `#` collapsed, at most 600 characters) and never reaches the system prompt,
  retrieval or `PostconditionContext.question`. Empty, or empty once cleaned,
  every request is byte-identical to before.

## [0.2.7] - 2026-11-06

### Added

- **Host extensions** (`arango_query_core.nl.host`). A host whose engine
  accepts more than the target language can now say so without rewriting
  the adapter's grammar section. `HostExtensions` declares:
  - `predicates`: `HostPredicate`, a predicate the host's engine accepts
    (such as a registered text match), the `Class.property` names it may be
    used on, what not to write instead, and where the engine refuses it;
  - `rules`: the host's own limits that are not about one property, one
    sentence each;
  - `properties`: `PropertyFact`, per-property facts (`type`, `required`,
    `orderable`, `description`; names follow `PropertyInfo`).

  `host_prompt_section()` renders them as one section that adds to the
  grammar and says that everything the grammar forbids stays forbidden.
  Host prose is collapsed to one line, capped at 600 characters, and has
  runs of `#` collapsed, so it cannot open a prompt section or carry the
  `## Examples` cache marker. Names are validated when built. All four
  names are exported from `arango_query_core.nl`.
- **`NLQueryEngine.host_extensions`**, `None` by default. The section goes
  straight after the grammar section, inside the cacheable prefix, before
  `## Examples`. With `None`, or a declaration that renders nothing, the
  system prompt is byte-identical to 0.2.6's.

### Fixed

- The engine comment and the `nl.postconditions` docstrings claimed that
  postcondition prompt sections stay inside the cacheable prefix. They are
  appended last, so when a `## Examples` section is present they fall after
  `split_system_for_anthropic_cache`'s split. Comments only; behaviour is
  unchanged.

## [0.2.6] - 2026-10-29

### Added

- **Temporal property encodings.** A property may declare how its temporal
  values are stored, `"encoding": "epoch_ms"` (integer milliseconds since the
  epoch) or `"iso8601"` (an ISO-8601 string), read into
  `PropertyInfo.encoding` (empty when not declared) and carried by
  `schema_summary()`. Any other value is refused with `INVALID_MAPPING`.
  The vocabulary is `TEMPORAL_ENCODINGS`. It is a physical detail, like
  `field`, so OWL/Turtle does not carry it. arango-cypher-py lowers temporal
  accessors, functions and arithmetic from it (LDBC WP-41).

## [0.2.5] - 2026-10-26

### Added

- **Supertypes (label hierarchies).** A supertype is a label that stands for
  other labels, such as LDBC's `Message`, which is every `Post` and every
  `Comment`. It is mapped with one of two new entity styles,
  `SUPERTYPE_STYLES`:
  - `MULTI_LABEL`: the members share a collection and list their labels in
    an array field (`labelsField`, `labelValue`);
  - `UNION`: the members have their own collections (`members`).
- **New resolver methods.** `MappingResolver.is_supertype()` and
  `supertype_members()`. The latter flattens nested supertypes and refuses
  unknown members and cycles with `INVALID_MAPPING`. A supertype without
  properties of its own has its members' properties.
- **`edge_constrains_target`** treats a supertype target as guaranteed when
  every class an edge endpoint can be is a member: `HAS_CREATOR`'s domain
  `[Post, Comment]` guarantees `Message`.
- **OWL/Turtle** writes and reads the hierarchy as `rdfs:subClassOf`.
  `turtle_to_mapping` no longer invents a `collectionName` for a `UNION`
  supertype. The rdflib parser does not read `rdfs:subClassOf` yet.

The change is additive: mappings without the new styles resolve exactly as
before. A consumer that switches on `style` and does not handle the new
values rejects them rather than misreading them.

## [0.2.4] - 2026-10-21

### Added

- `QueryLanguageAdapter` may define `normalize(query) -> str`, an optional seam
  `NLQueryEngine` calls on every candidate after the fence is stripped and
  before `validate`. Use it for a deterministic repair that would otherwise
  cost an LLM retry; nl2cypher uses it to rewrite labels the schema does not
  have. What it returns is validated, quoted in retries and returned. A
  `normalize` that raises is logged and the candidate kept. It is not a
  protocol member, so existing adapters are unaffected. #8
- `NLQueryEngine.generate(..., user_hint="")` appends a caller hint to the
  first attempt's user message only, for example "your previous query
  failed with …" when re-asking. It leaves the system prompt (the cacheable
  prefix), few-shot retrieval and postcondition context untouched. #10
- `NLQueryEngine(retry_provider_errors=True)`: a provider call that raises (a
  timeout, a 5xx) uses one attempt of `max_retries`, and the loop goes on.
  `NLResult.provider_errors` counts them. If no attempt returned a response,
  the last exception is re-raised. The default (`False`) keeps today's
  behaviour: the first exception propagates. #9

### Fixed

- The engine finds the query in the first fenced block anywhere in the
  response. It used to strip a fence only when the response started with
  one, so "Here is the query: ```…```" failed validation and spent a retry.
  A response that opens a fence without closing it yields what follows the
  fence, and a response with no fence is returned as is, as before. When a
  response has two fenced blocks, the first is taken; it used to be
  everything from the first opening fence to the last closing one. #7

## [0.2.3] - 2026-10-21

### Added

- `PostconditionViolation.soft` (default `False`): a soft violation is
  retried like any other, but when the retry budget is spent
  `NLQueryEngine.generate` returns the first valid candidate whose only
  objection was soft, instead of failing closed. The candidate still passes
  guardrails, and the violation stays on `NLResult.postcondition` (`ok` True
  with a non-None `postcondition` marks a soft fallback). For checks such as
  "the query returned no rows", where empty is sometimes the right answer.
  `run_postconditions` now returns the first *hard* violation ahead of any
  soft one, so a hard check listed after a soft one still applies. Additive;
  existing checks are unaffected. Part of #4.

## [0.2.2] - 2026-10-21

### Fixed

- **Traversals no longer hint an array-expanded edge index.** `resolve_indexes`
  treated any edge index led by `_from` / `_to` as a vertex-centric index, so
  `[_from, type, toLabels[*]]` (r2g's opt-in `LpgLayout.index_edge_labels`
  shape) could become arango-cypher-py's traversal `indexHint`. A persistent
  index stores one entry per array element and a traversal scans all of them,
  so the hinted traversal returned each edge once per label -- inflated counts,
  no error (measured on ArangoDB 3.12.9: 20x the rows at one hop, 400x at two).
  Such an index is now never `vci`, even with an explicit `vci: true` flag. With
  only that index, arango-cypher-py reports a missing VCI instead of hinting it;
  next to a flat `[_from, type]` index, the flat one is hinted, whatever the
  order.
- **The schema analyzer's verdict is honored.** When a relationship mapping
  carries arangodb-schema-analyzer's `vci.indexLevel.indexes[].traversalSafe:
  false` (analyzer 0.15.2+), that index is not traversal-safe, whatever its
  shape. Older exports carry no verdict; the local array-expansion check still
  applies to them.

### Added

- `IndexInfo.traversal_safe` (default `True`): False when a traversal must not
  use the index. Additive; existing callers are unaffected.

## [0.2.1] - 2026-10-16

### Fixed

- **OWL import keeps property names.** `owl_turtle.turtle_to_mapping` cut
  every datatype-property name at its last underscore — a rule meant for the
  `:<REL>_<prop>` relationship properties `mapping_to_turtle` writes — so
  `file_name` imported as `name` and `account_id` as `id`, including on a
  round trip of this library's own export. Entity properties now keep their
  full name; relationship properties lose exactly their `<REL>_` prefix.
- **Shared fields reach every class.** Both importers (`turtle_to_mapping`
  and the rdflib-based `parse_owl_with_rdflib`) dropped a property whose
  `rdfs:domain` is an `owl:unionOf` list — arangodb-schema-analyzer
  0.15.1's form for a field several classes share — and the rdflib one read
  only the first of several domains. Each member / domain now gets the field,
  and the anonymous union class is no longer imported as an entity.
- **Stored field names.** `phys:attributeName` (analyzer 0.15.1) now maps a
  property to its stored field in the physical mapping
  (`properties.<name>.field`), so a sanitized or renamed field (`file-name`,
  `page_count`) resolves to the attribute that holds it.

## [0.2.0] - 2026-08-23

### BREAKING

- `QueryLanguageAdapter` grows from five seams to **eight** — seams 6-8
  (`grounding_index`/`grounding_prompt_section`,
  `predicate_index`/`predicate_prompt_section`,
  `path_index`/`path_prompt_section`) are now called *unconditionally*
  by `NLQueryEngine._system_prompt`. An adapter missing any of the
  eight methods raises `AttributeError` at prompt-build time — there
  is no `hasattr` fallback. Existing adapters must implement the three
  new methods (returning `None` from the `*_index()` half is a valid
  "run ungrounded" no-op, mirroring seam 2's `few_shot_index() -> None`
  contract) before bumping their pin past this release.

### Added

- **Seam 6 — entity/instance grounding** (`nl.grounding.LabelIndex` /
  `GroundedEntity`): retrieves matching instances from the target data
  and injects their exact IDs into the prompt, so the model references
  a specific entity instead of guessing a name-literal match. Measured
  lifting execution-graded accuracy from 12.2% to 24.5% on a CK25 spike
  (McNemar p=0.031, 0 regressions).
- **Seam 7 — predicate/schema-convention grounding**
  (`nl.grounding.PredicateIndex` / `GroundedPredicate`): a distilled
  usage cheat-sheet for TBox predicates (domain/range/kind/derived
  usage shape) instead of making the model infer conventions from raw
  `rdfs:domain`/`rdfs:range` triples. Renders the predicate's **IRI
  local name** as the identifier to emit (human label demoted to a
  gloss) — fixes models inventing predicates from the label instead of
  using the real vocabulary term (9/10 previously-invented-predicate
  CK25 cases corrected, 0 regressions).
- **Seam 8 — relationship-path grounding** (`nl.pathindex.ClassPathIndex`
  / `ClassPath`): bounded shortest predicate paths between two
  seam-6/7-anchored classes over the TBox's own class-connectivity
  graph — fixes the model grounding the right entity but inventing a
  predicate path that executes to an empty result set.
- **Caller-supplied postconditions** (`nl.postconditions`): a
  language-agnostic mechanism for enforcing semantic invariants a
  generated query must satisfy — the class of bug that `validate()`
  and `guardrails()` both miss (a well-formed, allowed query that is
  nonetheless semantically wrong). Rides the same generate→validate→
  retry budget; fails closed on exhaustion rather than returning a
  plausible-but-wrong query. `NLQueryEngine` gains `postconditions` /
  `postcondition_mapping`.
- **`nl.synthbank`** — a query-first synthetic few-shot template
  catalog (`SHAPE_CATALOG`, `ShapeTemplate`): 9 ontology-agnostic
  compositional query shapes (lookup, value_object, category_filter,
  scalar_count, grouped_aggregation, top_n, offset, negation, two_hop),
  promoted out of arango-sparql-py's eval-side bank generator so
  onboarding callers and a future Cypher front-end share one catalog.
- **`DenseRetriever`** (`nl.fewshot`, `dense` extra): cosine-similarity
  few-shot retrieval over sentence embeddings, as an alternative to
  BM25. Pinned model + revision hash for reproducible ranking.
  `FewShotIndex.from_corpus_files(..., mode=...)` dispatches between
  `"dense"` (hard-raises if unavailable), `"bm25"`, and `"auto"`
  (dense → BM25 → no-op, never raises — the default, preserving prior
  behavior for existing callers). `cached_few_shot_index` memoizes the
  expensive dense build per (bank path, mode).
- New `dense` extra (`sentence-transformers>=3.0`); `py.typed` marker.

### Fixed

- `PredicateIndex.format_prompt_section` rendered a predicate's
  `rdfs:label` as the identifier to emit; now renders the IRI local
  name (see seam 7 above).

146 tests (up from 78 at 0.1.0); ruff (lint + format) and mypy clean.

## [0.1.0] - 2026-07-17

Initial standalone release — extraction step 1 (see `docs/PRD.md`).

### Added

- Conceptual↔physical model contract, seeded verbatim from
  arango-cypher-py @ `5a1392b`: `MappingBundle`, `MappingResolver`,
  `mapping_from_wire_dict`, `mapping_hash`, collection-name grammar
  guard, OWL/Turtle ⇄ bundle round-trip (`owl` extra), AQL fragment
  types, `safe_execute` / `explain_aql`, extension registry,
  `CoreError` base — with their five test modules.
- `arango_query_core.nl` — language-agnostic NL→query engine:
  `NLQueryEngine` (generate→validate→repair loop), LLM providers
  (OpenAI / OpenRouter / Anthropic with prompt caching), BM25 few-shot
  retrieval over `(question, query)` pairs (`nl` extra), and the
  five-seam `QueryLanguageAdapter` protocol (`nl.seams`).
- Zero hard runtime dependencies; `owl` / `nl` / `dev` extras.
- CI: ruff (lint + format), mypy, pytest on Python 3.11 / 3.12.

[0.3.4]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.14...v0.3.0
[0.2.14]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.13...v0.2.14
[0.2.13]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.12...v0.2.13
[0.2.12]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.11...v0.2.12
[0.2.11]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.10...v0.2.11
[0.2.10]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.9...v0.2.10
[0.2.9]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.8...v0.2.9
[0.2.8]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.7...v0.2.8
[0.2.7]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.6...v0.2.7
[0.2.6]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/arango-solutions-org/arango-query-core/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/arango-solutions-org/arango-query-core/tree/v0.1.0
