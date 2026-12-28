"""Which properties of a mapping can be searched, and through which index.

A search on a property that no index serves does not fail in ArangoDB: a view
that does not index a field, or indexes it with another analyzer, matches
nothing. So a translator has to know before it runs a query, and the editor and
the NL prompt must not offer a search the translator would refuse. All of them
read one :class:`SearchCatalog`.

Two steps, so that a cached or hand-written mapping works as a fresh one does:

* :func:`record_search_indexes` asks the database and writes what it finds into
  the mapping. Run it once, after the schema analysis.
* :func:`read_search_catalog` reads the mapping, and nothing else.

What it writes, on an entity of the physical mapping::

    "textIndexes": [{"view": "TicketText", "analyzer": "text_en", "fields": ["body"]}]

one entry per view and analyzer, with nested fields dotted, and on the entity's
``indexes`` entries ``geoJson`` (type ``geo``) and ``params`` (type ``vector``),
under ArangoDB's own names. A database does not say which text an embedding was
made from, nor by which model, so the mapping has to, on the property that holds
the embedding::

    "bodyEmbedding": {"embedding": {"of": "body", "space": "tickets-minilm-v2"}}

A view is not put among ``indexes``: consumers pick
an index hint from that list, and a view is not one.

Behaviour was measured on ArangoDB 3.11.14 and 3.12.12.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from .mapping import CATCH_ALL_KEY

__all__ = [
    "SearchCatalog",
    "SearchKind",
    "SearchableProperty",
    "record_search_indexes",
    "read_search_catalog",
    "search_fingerprint",
]

logger = logging.getLogger(__name__)

SearchKind = Literal["text", "geo", "vector"]

#: Longitudes and latitudes in degrees, the only coordinates ArangoDB's geo
#: functions read.
_WGS84 = 4326

#: Declared property types that hold no text. An unknown type is not judged.
_NOT_TEXT = frozenset({"number", "integer", "int", "float", "double", "boolean", "bool", "object", "array"})

#: Index type -> the key of its entry that a search depends on.
_INDEX_DETAILS = {"geo": "geoJson", "vector": "params"}

#: Pipeline steps that change words without splitting or joining them.
_WORD_FILTERS = frozenset({"identity", "norm", "stem", "stopwords"})


# ---------------------------------------------------------------------------
# The catalog
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SearchableProperty:
    """One way to search one property of one class."""

    entity: str
    prop: str
    kind: SearchKind
    collection: str
    fields: tuple[str, ...]
    """Where the searched value is stored, dotted when nested. Two for a
    geometry kept as a pair of numbers: the latitude's, then the longitude's."""
    indexed: bool = True
    """Whether an index is known to serve it. Always true for text and vector,
    which need one; without one a geometry is searched by scanning."""
    index: str | None = None
    """The name of the view (text) or of the index, when the mapping gives it."""
    analyzer: str | None = None
    """Text only: the analyzer the view applies, and a query must use."""
    metric: str | None = None
    """Vector only: ``cosine``, ``l2`` or ``innerProduct``."""
    dimensions: int | None = None
    """Vector only."""
    text_field: str | None = None
    """Vector only: where :attr:`prop`, a text, is stored, dotted when nested;
    :attr:`fields` holds its embeddings. ``None`` where the mapping links no
    text: :attr:`prop` is then the embedding itself, which can be compared with
    a vector, not with a text."""
    space: str | None = None
    """Vector only: the embedding space, a name the mapping gives the model that
    made the embeddings. Only vectors of one space can be compared."""

    @property
    def name(self) -> str:
        """``Class.property``, as :attr:`~arango_query_core.nl.HostPredicate.applies_to` writes it."""
        return f"{self.entity}.{self.prop}"


@dataclass(frozen=True)
class SearchCatalog:
    """Every searchable property of a mapping, by class, property and kind."""

    properties: tuple[SearchableProperty, ...] = ()

    def of(self, kind: SearchKind) -> tuple[SearchableProperty, ...]:
        return tuple(p for p in self.properties if p.kind == kind)

    def names(self, kind: SearchKind) -> tuple[str, ...]:
        """``Class.property`` of each property searchable as *kind*."""
        return tuple(dict.fromkeys(p.name for p in self.of(kind)))

    def get(self, entity: str, prop: str, kind: SearchKind) -> SearchableProperty | None:
        return next((p for p in self.of(kind) if (p.entity, p.prop) == (entity, prop)), None)


def read_search_catalog(physical_mapping: Mapping[str, Any] | None) -> SearchCatalog:
    """Read the catalog from a physical mapping.

    A property is searchable

    * by text when a ``textIndexes`` entry of its class lists its field;
    * by place when its ``geometry`` says it is stored in a way ArangoDB's geo
      functions read, or, with no ``geometry``, when a geo index serves it;
    * by vector when a vector index covers its field, or its ``embedding`` names
      one. When the ``embedding`` says which property it was made from (``of``),
      that text is the searchable one, and is listed instead.

    Nothing is guessed: a class whose mapping lists no properties has none that
    are searchable. When several indexes serve one property, the first listed
    is used. Malformed entries are skipped.
    """
    found: list[SearchableProperty] = []
    for entity, collection, spec in _entities(physical_mapping):
        for prop, prop_spec in _properties(spec):
            path = _field_path(prop, prop_spec)
            dotted = ".".join(path) if path else ""
            for read in (_text, _geo, _vector):
                how = read(spec, prop_spec, dotted)
                if how is not None:
                    listed = how.pop("of", None) or prop
                    found.append(SearchableProperty(entity, listed, collection=collection, **how))
    return SearchCatalog(tuple(sorted(found, key=lambda p: (p.entity, p.prop, p.kind))))


def _text(entity: Mapping[str, Any], _prop: Mapping[str, Any], field: str) -> dict[str, Any] | None:
    for entry in _dicts(entity.get("textIndexes")):
        view, analyzer, fields = entry.get("view"), entry.get("analyzer"), entry.get("fields")
        if _name(view) and _name(analyzer) and isinstance(fields, list) and field and field in fields:
            return {"kind": "text", "fields": (field,), "index": view, "analyzer": analyzer}
    return None


def _geo(entity: Mapping[str, Any], prop: Mapping[str, Any], field: str) -> dict[str, Any] | None:
    declared = "geometry" in prop
    fields = _geometry_fields(prop["geometry"], field) if declared else (field,)
    if not all(fields):
        return None
    for index in _indexes(entity, "geo", fields):
        # Made without geoJson, a one-field index reads [latitude, longitude]:
        # it finds no GeoJSON document, and swaps the axes of an array.
        if len(fields) == 2 or index.get("geoJson") is not False:
            return {"kind": "geo", "fields": fields, "index": _name(index.get("name"))}
    return {"kind": "geo", "fields": fields, "indexed": False} if declared else None


def _geometry_fields(geometry: Any, field: str) -> tuple[str, ...]:
    """The stored fields of a declared geometry; ``("",)`` when ArangoDB's geo
    functions cannot read it."""
    unreadable = ("",)
    if (
        not isinstance(geometry, Mapping)
        or geometry.get("model", "geography") != "geography"
        or geometry.get("srid", _WGS84) != _WGS84
    ):
        return unreadable
    encoding = geometry.get("encoding")
    if encoding in ("geojson", "lonLatArray"):
        return (field,)
    pair = geometry.get("fields")
    if encoding != "latLonPair" or not isinstance(pair, list) or len(pair) != 2:
        return unreadable
    paths = [_literal_path(name if isinstance(name, list) else [name]) for name in pair]
    return tuple(".".join(path) if path else "" for path in paths)


def _vector(entity: Mapping[str, Any], prop: Mapping[str, Any], field: str) -> dict[str, Any] | None:
    if not field:
        return None
    raw = prop.get("embedding")
    declared = raw if isinstance(raw, Mapping) else {}
    index = next(_indexes(entity, "vector", (field,)), None)
    if index is None:
        # A mapping that lists no indexes may still name the one there is.
        if _name(declared.get("index")) is None:
            return None
        index = {"name": declared["index"]}
    raw = index.get("params")
    # What the index was built with holds, whatever the mapping says of it.
    params = {"metric": declared.get("metric"), "dimension": declared.get("dimensions")}
    params.update(raw if isinstance(raw, Mapping) else {})
    dimensions = params["dimension"]
    of, properties = _name(declared.get("of")), dict(_properties(entity))
    text = _field_path(of, properties[of]) if of in properties else None
    return {
        "kind": "vector",
        "fields": (field,),
        "index": _name(index.get("name")),
        "metric": _name(params["metric"]),
        "dimensions": dimensions if type(dimensions) is int else None,
        "space": _name(declared.get("space")),
        "of": of if text else None,
        "text_field": ".".join(text) if text else None,
    }


# ---------------------------------------------------------------------------
# Reading a mapping
# ---------------------------------------------------------------------------


def _name(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _dicts(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def _entities(physical_mapping: Mapping[str, Any] | None) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """``(name, collection, spec)`` of each entity stored in a collection. The
    catch-all entry (:data:`~arango_query_core.mapping.CATCH_ALL_KEY`) maps
    labels the mapping does not name, and is not a class of its own."""
    entities = (physical_mapping or {}).get("entities")
    for name, spec in entities.items() if isinstance(entities, dict) else ():
        if name == CATCH_ALL_KEY:
            continue
        collection = _name(spec.get("collectionName")) if isinstance(spec, dict) else None
        if collection:
            yield str(name), collection, spec


def _properties(entity: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    properties = entity.get("properties")
    for name, spec in properties.items() if isinstance(properties, dict) else ():
        if isinstance(spec, dict):
            yield str(name), spec


def _indexes(entity: Mapping[str, Any], kind: str, fields: Sequence[str]) -> Iterator[dict[str, Any]]:
    for index in _dicts(entity.get("indexes")):
        if index.get("type") == kind and index.get("fields") == list(fields):
            yield index


def _field_path(name: str, spec: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Where a property is stored: ``path``, else ``field``, else its name."""
    path = spec.get("path")
    return _literal_path(path if isinstance(path, list) else [spec.get("field") or name])


def _literal_path(path: list[Any]) -> tuple[str, ...] | None:
    """*path*, unless a name in it is empty or holds a dot. ArangoDB's views
    and indexes do not tell the attribute ``"a.b"`` from ``b`` inside ``a``."""
    return tuple(path) if path and all(_name(s) and "." not in s for s in path) else None


# ---------------------------------------------------------------------------
# Asking the database
# ---------------------------------------------------------------------------

#: The analyzer a view or an inverted index applies to a stored field, when a
#: text search can use it.
_AnalyzerOf = Callable[[tuple[str, ...]], str | None]


def record_search_indexes(db: Any, physical_mapping: Mapping[str, Any]) -> None:
    """Write into *physical_mapping* what *db* knows about searching its classes.

    *db* is a python-arango database. Views are read once, and the indexes of
    a collection only when the mapping lists a geo or vector index on it.
    Something that cannot be read (a user without permission) is logged and
    left out; the mapping is valid without it.

    A field is recorded for text search only when the search would be right:

    * **its analyzer splits text into words.** ``identity`` matches whole
      values only, and n-grams match other words: "delivery" finds
      "deliverance";
    * **the analyzer stores frequencies.** Every BM25 score is 0 otherwise;
    * **the property has one value**, as far as the mapping says. ArangoDB
      matches words spread over the elements of an array.
    """
    entities = list(_entities(physical_mapping))
    _record_index_details(db, entities)
    try:
        analyzers = _word_analyzers(db)
        links = [
            (v, c, of)
            for v, _, found in _views(db, log_level=logging.WARNING)
            for c, of in _links(found, analyzers)
        ]
    except Exception:  # noqa: BLE001 - the mapping is valid without its views
        logger.warning("could not read the views of the database; no text search is recorded", exc_info=True)
        return
    for _, collection, spec in entities:
        entries: dict[tuple[str, str], list[str]] = {}
        for prop, prop_spec in _properties(spec):
            path = _field_path(prop, prop_spec)
            if path is None or not _may_hold_text(path, prop_spec, spec):
                continue
            for view, linked, analyzer_of in links:
                analyzer = analyzer_of(path) if linked == collection else None
                if analyzer is not None:
                    fields = entries.setdefault((view, analyzer), [])
                    if ".".join(path) not in fields:
                        fields.append(".".join(path))
        spec.pop("textIndexes", None)
        if entries:
            spec["textIndexes"] = [
                {"view": view, "analyzer": analyzer, "fields": sorted(fields)}
                for (view, analyzer), fields in sorted(entries.items())
            ]


def _may_hold_text(path: tuple[str, ...], prop: Mapping[str, Any], entity: Mapping[str, Any]) -> bool:
    return (
        not path[0].startswith("_")
        and path != (entity.get("typeField"),)
        and prop.get("multiValued") is not True
        and "geometry" not in prop
        and str(prop.get("type")).lower() not in _NOT_TEXT
    )


# upstream: arango-solutions-org/arango-schema-analyzer#45 — remove when its index entries carry both
def _record_index_details(db: Any, entities: list[tuple[str, str, dict[str, Any]]]) -> None:
    """Add ``geoJson`` and ``params`` to the index entries that lack them."""
    lacking: dict[str, list[dict[str, Any]]] = {}
    for _, collection, spec in entities:
        for entry in _dicts(spec.get("indexes")):
            detail = _INDEX_DETAILS.get(str(entry.get("type")))
            if detail and detail not in entry:
                lacking.setdefault(collection, []).append(entry)
    for collection, entries in lacking.items():
        try:
            indexes = {index.get("name"): index for index in db.collection(collection).indexes()}
        except Exception:  # noqa: BLE001 - the mapping is valid without the details
            logger.warning(
                "could not read the indexes of collection %r; its geo and vector searches may be "
                "refused or answered without an index",
                collection,
                exc_info=True,
            )
            continue
        for entry in entries:
            index = indexes.get(entry.get("name"), {})
            flag, params = index.get("geo_json", index.get("geoJson")), index.get("params")
            if entry["type"] == "geo" and isinstance(flag, bool):
                entry["geoJson"] = flag
            elif entry["type"] == "vector" and isinstance(params, dict):
                entry["params"] = {k: params[k] for k in ("metric", "dimension") if k in params}


def _word_analyzers(db: Any) -> dict[str, frozenset[str]]:
    """The features of each analyzer that splits text into words, by the names
    a view may give it."""
    out: dict[str, frozenset[str]] = {}
    for analyzer in db.analyzers():
        name = str(analyzer.get("name"))
        if _splits_words(analyzer.get("type"), analyzer.get("properties") or {}):
            features = frozenset(analyzer.get("features") or ())
            out[name] = features
            # Listed with its database's name, which a view leaves out: ``text``
            # for this database's, ``::text`` for one in _system.
            database, _, local = name.rpartition("::")
            if database == getattr(db, "name", None):
                out[local] = features
            if database == "_system":
                out[f"::{local}"] = features
    return out


def _splits_words(kind: Any, properties: Mapping[str, Any]) -> bool:
    if kind == "text":
        return not properties.get("edgeNgram")
    if kind == "segmentation":
        return properties.get("break", "alpha") in ("alpha", "graphic")
    if kind == "delimiter":
        delimiter = properties.get("delimiter")
        return isinstance(delimiter, str) and delimiter.isspace()
    if kind == "pipeline":
        steps = [(s.get("type"), s.get("properties") or {}) for s in _dicts(properties.get("pipeline"))]
        splitting = [_splits_words(*step) for step in steps]
        return any(splitting) and all(
            splits or step[0] in _WORD_FILTERS for splits, step in zip(splitting, steps, strict=True)
        )
    return False


def _views(db: Any, *, log_level: int) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """``(name, type, definition)`` of each view that can be read. The
    definition of a ``search-alias`` view is its inverted indexes' own. A view
    that cannot be read is logged at *log_level* and left out."""
    # A collection's indexes are listed once however many inverted indexes on
    # it the views refer to: the fingerprint is asked often.
    indexes_of: dict[str, list[dict[str, Any]]] = {}
    for listed in sorted(db.views(), key=lambda view: str(view.get("name"))):
        name, kind = str(listed.get("name")), str(listed.get("type"))
        try:
            view = db.view(name)
            if kind == "search-alias":
                indexes = [
                    (ref["collection"], _inverted_index(db, ref["collection"], ref["index"], indexes_of))
                    for ref in _dicts(view.get("indexes"))
                ]
                yield name, kind, {"indexes": indexes}
            else:
                yield name, kind, {"links": view.get("links") or {}}
        except Exception:  # noqa: BLE001 - other views can still be read
            logger.log(log_level, "could not read view %r; it is left out", name, exc_info=True)


def _inverted_index(
    db: Any, collection: str, name: str, indexes_of: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    if collection not in indexes_of:
        indexes_of[collection] = db.collection(collection).indexes()
    index = next(i for i in indexes_of[collection] if i.get("name") == name)
    keep = ("fields", "analyzer", "features", "include_all_fields")
    return {key: index.get(key) for key in keep}


def _links(
    definition: Mapping[str, Any], analyzers: Mapping[str, frozenset[str]]
) -> Iterator[tuple[str, _AnalyzerOf]]:
    """``(collection, analyzer of a field)`` for each collection of a view."""
    for collection, link in definition.get("links", {}).items():
        yield collection, partial(_link_analyzer, analyzers, link)
    for collection, index in definition.get("indexes", ()):
        yield collection, partial(_index_analyzer, analyzers, index)


def _link_analyzer(
    analyzers: Mapping[str, frozenset[str]], link: Mapping[str, Any], path: tuple[str, ...]
) -> str | None:
    """The first usable analyzer an ``arangosearch`` link applies to *path*.

    A listed field takes ``analyzers`` and ``includeAllFields`` from the level
    above unless it sets its own. An unlisted one is indexed only under
    ``includeAllFields``.
    """
    names, every = link.get("analyzers") or ["identity"], bool(link.get("includeAllFields"))
    level: Mapping[str, Any] = link
    for segment in path:
        listed = (level.get("fields") or {}).get(segment)
        if listed is None:
            if not every:
                return None
            break
        names, every = listed.get("analyzers") or names, bool(listed.get("includeAllFields", every))
        level = listed
    return next((n for n in names if "frequency" in analyzers.get(n, ())), None)


def _index_analyzer(
    analyzers: Mapping[str, frozenset[str]], index: Mapping[str, Any], path: tuple[str, ...]
) -> str | None:
    """The analyzer an inverted index applies to *path*, when it is usable: of
    the entry for the field, else of the nearest one above it that includes
    everything below, else the index's own when it includes all fields."""
    entries = {entry.get("name"): entry for entry in _dicts(index.get("fields"))}
    found: Mapping[str, Any] | None = entries.get(".".join(path))
    for depth in range(len(path) - 1, 0, -1):
        above = entries.get(".".join(path[:depth]))
        if found is None and above is not None and above.get("includeAllFields"):
            found = above
    if found is None:
        if not index.get("include_all_fields"):
            return None
        found = {}
    name = found.get("analyzer") or index.get("analyzer")
    features = found.get("features", index.get("features"))
    return name if name in analyzers and "frequency" in (features or ()) else None


def search_fingerprint(db: Any) -> str:
    """A digest of what :func:`record_search_indexes` reads from *db*'s views;
    empty when there are none.

    A schema fingerprint made of collections and indexes does not change when a
    view does, so a cached mapping would keep its old ``textIndexes``. Combine
    the two. Views, and analyzers when there is a view, are all it asks for.
    """
    views = list(_views(db, log_level=logging.DEBUG))  # asked often
    if not views:
        return ""
    analyzers = sorted(
        (str(a.get("name")), a.get("type"), a.get("properties"), sorted(a.get("features") or ()))
        for a in db.analyzers()
        if "::" in str(a.get("name"))  # the built-in ones do not change
    )
    text = json.dumps([views, analyzers], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
