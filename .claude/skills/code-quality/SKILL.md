---
name: code-quality
description: Audit arango-query-core for unnecessary complexity, duplicated logic, and reuse misses — a simplicity/necessity-ladder review, distinct from pr-review's correctness and mergeability focus. Use for a whole-repo audit or a diff/PR-scoped quality pass, or when asked whether something "needs to be this complicated" or could reuse existing logic.
---

# Code quality (arango-query-core)

## Invocation
`/code-quality audit` — scan the whole `arango_query_core` package for
unnecessary complexity, duplicated logic, and reuse misses.
`/code-quality review <diff | branch | PR number>` — same lens, scoped to a
change instead of the whole repo.

## Purpose
`pr-review` asks "is this safe to merge" — mergeability, the CI gate,
hand-traced correctness. This skill asks a different question: "does this
need to exist, and is it the simplest form that works." It's a simplicity and
reuse audit, modeled on the necessity ladder from the `ponytail` skill
(github.com/DietrichGebert/ponytail), adapted to this repo's small,
zero-dependency-core package. Run it alongside `pr-review`, not instead of
it — a change can be perfectly safe to merge and still be more complicated
than it needs to be.

## The necessity ladder
For any new or existing piece of logic, check in this order and stop at the
first rung that holds:

1. Does this need to exist at all?
2. Is equivalent logic already somewhere in this codebase? Grep for the
   concept before writing it.
3. Could the standard library do it?
4. Is there an already-installed dependency that does it?
5. Can it collapse to one line?
6. Is it the minimum that works?

This repo already has a model reuse chain worth following: `grounding.py`'s
`_sanitize_label`/`_CONTROL_CHARS_RE`/`_WHITESPACE_RUN_RE` → `host.py`'s
`_clean`/`LINE_MAX`, built on those primitives → `engine.py`'s
`generate(context=...)`, reusing `host.py`'s `_clean`/`LINE_MAX` rather than
writing a fourth sanitizer. Three PRs, three different authors, each checked
for reuse before writing new code. That's rung 2 working as intended.

## Never cut
Do not flag or suggest simplifying away trust-boundary validation, security
checks, input sanitization (e.g. `nl.host._clean`, `nl.grounding._sanitize_label`),
or data-loss handling, even when it reads as "extra" code for what the rest
of the function does. These are explicitly out of scope for simplification
pressure.

## Whole-repo audit protocol (`/code-quality audit`)
1. Read every file under `arango_query_core/` in full — skip `tests/` and
   `docs/`, this is a source-quality audit. The package is small enough
   (~4600 lines across 18 files as of the first audit) to read end to end
   rather than sample.
2. Map entry points and real data flow: which modules sit on paths many
   callers depend on (`mapping.py`'s `MappingResolver`, `nl/engine.py`'s
   `NLQueryEngine`) versus edge plumbing (`extensions.py`, `errors.py`).
3. For each file, check against the necessity ladder. Flag: logic
   reimplemented when it already exists elsewhere in the package, duplicated
   blocks that should collapse to one shared helper, dead code (a symbol with
   zero callers across the package and test suite, not exported from an
   `__init__.py`), and abstractions broader than any real caller needs.
4. Rank findings by reach × impact, not file order — a duplication on the
   central `MappingResolver` path outranks one in a UI-only summary method.
5. Also report genuine positive examples (reuse chains followed correctly,
   a deliberate decision not to merge two similar-looking things because it
   would cost something real). This is a comparative audit, not a complaint
   list — the point is showing where the codebase already holds the line as
   much as where it doesn't.

## Diff-scoped protocol (`/code-quality review <target>`)
Same ladder, applied only to the lines a diff/PR touches plus the code it
calls into — not the whole repo. Use when assessing one PR's quality,
alongside or after a `pr-review` correctness pass.

## Report
State file and line range, what the code does today, which rung it should
sit on instead and why, and a reach/impact ranking. Lead with the
highest-reach finding, not the first one found.

## History
- **2026-11-20, first whole-repo audit.** Found: `MappingResolver.resolve_entity`/
  `resolve_relationship` duplicate their lookup-and-fallback-hint body
  (`mapping.py`); `resolve_properties`/`resolve_indexes` duplicate the same
  dict-lookup pattern (`mapping.py`); three independent XSD-type mapping
  tables for the same ~8 types across `owl_turtle.py` and `owl_rdflib.py`;
  two inconsistent `_local_name` implementations (`grounding.py` vs
  `owl_rdflib.py`) that disagree on a URI containing both `#` and `/`; a
  repeated conditional-merge pattern in `schema_summary()`. All still open.
  Also found and fixed two dead symbols with zero callers anywhere
  (`providers.py`'s `_get_default_provider`/`_DEFAULT_PROVIDER*`,
  `synthbank.py`'s `_SHAPES_BY_NAME`) — removed in commit `5d88e9c`.
- **2026-11-23, fixed the five open findings.** `resolve_entity`/
  `resolve_relationship` now share one `_resolve_entity_or_relationship`
  helper; `resolve_properties`/`resolve_indexes` now share one `_raw_mapping`
  lookup; `schema_summary()`'s two property-dict blocks now share one
  `_property_optional_fields` helper (`mapping.py`). The two xsd-to-simple
  tables (`owl_turtle._from_xsd_type`, `owl_rdflib._xsd_to_simple`) now share
  one canonical `_XSD_LOCAL_TO_SIMPLE` dict in `owl_turtle.py` — `owl_rdflib`
  imports it rather than duplicating it, since importing the plain,
  zero-extra-dependency `owl_turtle` module costs nothing (unlike importing
  `nl.grounding`, which would wrongly couple the `owl` extra to the `nl`
  extra). `owl_turtle._to_xsd_type` goes the opposite direction with its own
  lossy alias choices and was never actually duplicated, so it was left as
  its own table. `owl_rdflib._local_name`'s splitting bug (checked `#`
  first and used everything after it even when a `/` followed) is fixed
  in place, not merged with `grounding._local_name`, for the same
  extras-coupling reason — they remain two independent, now-each-correct
  implementations, not one shared one. Unifying the xsd tables onto
  `owl_rdflib`'s already-correct data also fixed a latent gap: `_from_xsd_type`
  previously had no `xsd:float` entry and fell back to `"string"`; nothing
  tested that gap, so this is a one-line consequence of the merge, not a
  deliberate separate fix.
- **2026-12-11, second whole-repo audit (at 0.3.0, `56d71ee`), fixed in
  0.3.1.** Read in two halves (core/OWL and `nl/`), each finding re-checked by
  running it. Fixed: `owl_rdflib` had drifted from `owl_turtle` again — it
  dropped `UNION` supertypes and lost `labelValue`, `subtypes` and
  `GENERIC_WITH_TYPE`'s type fields (a real data-loss bug; both readers now
  share `_entity_entry`/`_relationship_entry`, the same fix as the 11-23 xsd
  table); `fewshot._tokenize` split accented words that grounding's #29 fix
  had already folded (now reuses `grounding._fold`); the engine loop's
  `while self.max_retries >= 0` and three-way budget logic (one `_may_retry`;
  negative `max_retries` now raises); three copies of the "expected dict"
  error and a re-fetched table in `mapping.py`; `schema_summary` re-reading
  statistics that `estimated_count`/`relationship_stats` already parse
  (the copies had diverged); and small items (one annotation regex, one
  style-annotation table, one graph walk, one fold per text, a shared fence
  info string, one error-shortening rule in `exec.py`). Left open on purpose:
  `resolve_properties` reads camelCase before snake_case, the reverse of
  `_either_spelling`, so routing it through that helper would change
  precedence; the private aliases `engine._USAGE_KEYS` and
  `grounding._local_name` have no consumer left but removing them waits for
  0.4.0 (PRD §6), along with the stale `_local_name` row in
  `tests/test_consumer_contract.py`; `providers._chat` (one caller) and
  `get_llm_provider`'s repeated branches, and `synthbank._predicates_of`'s
  fallback to the private `_predicates`, are low-reach and were not in
  scope.
- **2026-12-26, third audit (at 0.3.2, `9a58706`).** The only source change
  since the last audit was the new `geometry.py`, so it was read in full, the
  0.3.1 fix commit `7d7671a` got the diff-scoped lens, and the open items were
  re-checked. Found and fixed the same day: `geometry._check_contacts` and
  `_check_apart` each ran the same west-to-east sweep (sort by `west`, drop
  every active item that ends west of here); one `_overlapping` generator now
  serves both. Nits, also fixed: `normalize_geojson`'s inline depth table,
  whose `.get(kind, 3)` default silently stood for `MultiPolygon`, is now a
  `_DEPTH` table beside `_TYPES` that is indexed, not defaulted;
  `keyword.rstrip("ZM")` was computed three times in `_WktReader.read`, now
  once. No behaviour change. Not flagged, on purpose: `_excerpt` vs
  `exec._one_short_line` (different jobs: a repr excerpt at 80 vs a first line
  at 500); hand-written vector maths (`math.sumprod` needs 3.12, the core has
  no dependencies, and shapely is planar); `_contains` walking `ring.raw`
  rather than `ring.open` (deliberate: `raw` keeps the stretch along a pole
  that `_place` merges away). The 0.3.1 fixes are clean. The `phys:style`
  alias only `owl_rdflib` reads is not drift: both writers (ours,
  schema-analyzer's `owl_export`) emit `phys:mappingStyle`. The open items
  from 12-11 are unchanged.
- **2026-12-28, diff-scoped review of #53 (`search_catalog.py`, 0.3.3).**
  Found and fixed: `_entities` yielded the catch-all `"*"` entry as a class,
  so the catalog listed `*.name` as searchable and `record_search_indexes`
  wrote `textIndexes` into it. `mapping.py` already had the rule
  (`all_entity_labels` skips `CATCH_ALL_KEY`); `_entities` now skips it too.
  No consumer had a `"*"` entry yet, so it was latent. Also fixed, as a
  follow-up: `_inverted_index` re-fetched a collection's index list once per
  inverted index a `search-alias` view references, on the fingerprint's
  often-asked path; `_views` now lists each collection's indexes once per
  call. Not flagged, on purpose:
  `_field_path`'s `field`-else-name fallback vs `mapping.py`'s (one expression;
  `_field_path` also reads `path` and refuses dotted names); `_link_analyzer`
  vs `_index_analyzer` (different ArangoDB inheritance rules); `_NOT_TEXT` vs
  the OWL type tables (a different question); `_WGS84` vs `geometry.CRS84`
  (the same reference system named for different jobs).
