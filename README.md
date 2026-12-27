# arango-query-core

Shared conceptual-model and NL substrate for the ArangoDB query
transpilers — [`arango-cypher`](https://github.com/arango-solutions-org/arango-cypher)
(`arango-cypher-py`, Cypher→AQL) and
[`arango-sparql-py`](https://github.com/arango-solutions-org/arango-sparql-py)
(SPARQL→AQL) — and, through them, the contextual-data-fabric's
federated query engine.

Carved out of `arango-cypher-py` (which previously shipped
`arango_query_core` inside its own wheel) so all three consumers share
one NL engine and a common conceptual↔physical mapping contract.

## What's here

See [`docs/PRD.md`](docs/PRD.md) for the full architecture and requirements.

| Subpackage / module | Purpose |
| --- | --- |
| `arango_query_core.mapping` | `MappingBundle` — the conceptual↔physical model contract (entities, relationships, physical annotations) consumed by `arango-cypher-py` (`arango-schema-analyzer` produces the wire format without importing this package; `arango-sparql-py` currently maintains its own `MappingBundle` with RPT extensions) |
| `arango_query_core.owl_turtle` / `owl_rdflib` | OWL/Turtle ⇄ MappingBundle round-trip (rdflib optional, via the `owl` extra) |
| `arango_query_core.aql` / `exec` / `extensions` / `errors` | AQL fragment types, safe execution helpers, extension registry, error base |
| `arango_query_core.geometry` | WKT and GeoJSON constants for ArangoDB's geo functions: refuses a shape that ArangoDB would answer wrongly or with null, and writes rings in the direction it expects |
| `arango_query_core.search_catalog` | Which properties of a mapping can be searched (text, geo, vector) and through which view or index; reads ArangoSearch views, analyzers and index details from a database into the mapping |
| `arango_query_core.nl` | Language-agnostic NL→query engine shared by `arango-cypher-py`, `arango-sparql-py`, and `contextual-data-fabric`: LLM providers (OpenAI / OpenRouter / Anthropic with prompt caching), BM25/dense few-shot retrieval, caller-supplied semantic postconditions, and the generate→validate→repair loop |
| `arango_query_core.nl.seams` | `QueryLanguageAdapter` — the eight language-specific seams an adapter implements (grammar prompt, corpus, validator, repair rules, guardrails, entity/predicate/path grounding) |
| `arango_query_core.nl.grounding` / `pathindex` | Entity, predicate, and relationship-path grounding retrieval (seams 6-8) — inject known IDs, schema conventions, and navigation hints into the prompt |
| `arango_query_core.nl.host` | `HostExtensions` — what the host's engine accepts beyond the target language (registered predicates, per-property facts, its own limits), rendered after the grammar section via `NLQueryEngine(host_extensions=...)` |
| `arango_query_core.nl.postconditions` | Caller-supplied semantic invariants enforced through the same generate→validate→retry budget, failing closed on exhaustion |
| `arango_query_core.nl.synthbank` | Ontology-agnostic query-shape template catalog for synthetic few-shot bank generation |

## What's deliberately NOT here

The per-language adapters live next to their transpilers (`nl2cypher` in
`arango-cypher-py`, `nl2sparql` in `arango-sparql-py`) so dependencies point
one way (transpilers → this package); see [`docs/PRD.md` §1.1](docs/PRD.md).

## Install

```bash
pip install arango-query-core            # mapping/aql core, zero deps
pip install "arango-query-core[owl]"     # + rdflib OWL round-trip
pip install "arango-query-core[nl]"      # + NL engine runtime deps
pip install "arango-query-core[dense]"   # + dense-embedding few-shot retrieval
```

## Versioning

Published on PyPI since v0.1.0. See [`docs/PRD.md` §6](docs/PRD.md) for the
versioning and consumer-compatibility policy.
