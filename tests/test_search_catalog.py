"""Which properties can be searched, and through which index.

The fake database answers with what python-arango 8 returned for ArangoDB
3.12.12, cut to the keys that are read. The expected analyzers are those with
which a search on the server found its document; ``None`` is where it found
nothing, a wrong document, or only scores of 0. The same rules are checked
against a server in arango-sparql-py's ``test_search_catalog_live.py``.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

import pytest

from arango_query_core import SearchCatalog, read_search_catalog, record_search_indexes, search_fingerprint

FNP = ["frequency", "norm", "position"]
TEXT = {"locale": "en", "case": "lower", "stemming": True}


def analyzer(
    name: str, kind: str = "text", properties: dict | None = None, features: list | None = None
) -> dict:
    return {
        "name": name,
        "type": kind,
        "properties": TEXT if properties is None else properties,
        "features": FNP if features is None else features,
    }


ANALYZERS = [
    analyzer("identity", "identity", {}, ["frequency", "norm"]),
    analyzer("text_en"),
    analyzer("text_de", properties={**TEXT, "locale": "de"}),
    analyzer("shop::unscored", features=[]),
    analyzer("shop::freq", features=["frequency"]),
    analyzer("shop::edge", properties={**TEXT, "edgeNgram": {"min": 2, "max": 4, "preserveOriginal": False}}),
    analyzer("shop::seg", "segmentation", {"break": "alpha", "case": "lower"}),
    analyzer("shop::seg_all", "segmentation", {"break": "all", "case": "lower"}),
    analyzer("shop::ngram", "ngram", {"min": 2, "max": 3, "preserveOriginal": False}),
    analyzer("shop::spaces", "delimiter", {"delimiter": " "}),
    analyzer("shop::commas", "delimiter", {"delimiter": ","}),
    analyzer(
        "shop::pipe",
        "pipeline",
        {"pipeline": [{"type": "norm", "properties": {}}, {"type": "text", "properties": TEXT}]},
    ),
    analyzer(
        "shop::pipe_ngram",
        "pipeline",
        {"pipeline": [{"type": "text", "properties": TEXT}, {"type": "ngram", "properties": {}}]},
    ),
    analyzer("shop::pipe_norm", "pipeline", {"pipeline": [{"type": "norm", "properties": {}}]}),
    analyzer("_system::shared"),
]


class FakeCollection:
    def __init__(self, indexes: list[dict] | Exception) -> None:
        self._indexes = indexes

    def indexes(self) -> list[dict]:
        if isinstance(self._indexes, Exception):
            raise self._indexes
        return copy.deepcopy(self._indexes)


class FakeDatabase:
    """The parts of python-arango's ``StandardDatabase`` that are called."""

    name = "shop"

    def __init__(
        self,
        views: dict[str, dict | Exception] | Exception | None = None,
        indexes: dict[str, list[dict] | Exception] | None = None,
        analyzers: list[dict] | None = None,
    ) -> None:
        self._views = {} if views is None else views
        self._collection_indexes = indexes or {}
        self._analyzers = ANALYZERS if analyzers is None else analyzers
        self.asked: list[str] = []

    def views(self) -> list[dict]:
        if isinstance(self._views, Exception):
            raise self._views
        return [
            {
                "id": "1",
                "name": n,
                "type": v.get("type", "arangosearch") if isinstance(v, dict) else "arangosearch",
            }
            for n, v in self._views.items()
        ]

    def view(self, name: str) -> dict:
        assert isinstance(self._views, dict)
        view = self._views[name]
        if isinstance(view, Exception):
            raise view
        return copy.deepcopy(view)

    def analyzers(self) -> list[dict]:
        return copy.deepcopy(self._analyzers)

    def collection(self, name: str) -> FakeCollection:
        self.asked.append(name)
        return FakeCollection(self._collection_indexes[name])


def links(**by_collection: dict) -> dict:
    return {"type": "arangosearch", "links": by_collection}


def mapping(properties: dict[str, dict], **spec: Any) -> dict:
    return {
        "entities": {
            "Ticket": {"style": "COLLECTION", "collectionName": "tickets", "properties": properties, **spec}
        }
    }


def recorded(db: FakeDatabase, physical: dict, entity: str = "Ticket") -> list[dict] | None:
    record_search_indexes(db, physical)
    return physical["entities"][entity].get("textIndexes")


def analyzer_for(view: dict, path: list[str], indexes: list[dict] | None = None) -> str | None:
    db = FakeDatabase({"v": view}, {"tickets": indexes or []})
    found = recorded(db, mapping({"p": {"path": path}}))
    if found is None:
        return None
    assert [(e["view"], e["fields"]) for e in found] == [("v", [".".join(path)])]
    return found[0]["analyzer"]


# ---------------------------------------------------------------------------
# Text: what a view indexes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "path", "expected"),
    [
        ({"fields": {"body": {"analyzers": ["text_en"]}}}, ["body"], "text_en"),
        ({"analyzers": ["text_en"], "fields": {"body": {}}}, ["body"], "text_en"),
        ({"analyzers": ["text_en"], "fields": {"body": {}}}, ["title"], None),
        # A nested field: its own analyzers, else those of the level above.
        ({"analyzers": ["text_en"], "fields": {"n": {"fields": {"note": {}}}}}, ["n", "note"], "text_en"),
        (
            {"analyzers": ["text_en"], "fields": {"n": {"analyzers": ["text_de"], "fields": {"note": {}}}}},
            ["n", "note"],
            "text_de",
        ),
        # includeAllFields reaches every depth, also through a listed field ...
        ({"analyzers": ["text_en"], "includeAllFields": True}, ["n", "deep", "x"], "text_en"),
        ({"analyzers": ["text_en"], "includeAllFields": True, "fields": {"n": {}}}, ["n", "note"], "text_en"),
        (
            {"analyzers": ["text_en"], "includeAllFields": True, "fields": {"n": {"analyzers": ["text_de"]}}},
            ["n", "note"],
            "text_de",
        ),
        # ... unless that field switches it off.
        (
            {
                "analyzers": ["text_en"],
                "includeAllFields": True,
                "fields": {"n": {"includeAllFields": False}},
            },
            ["n", "note"],
            None,
        ),
        ({"analyzers": ["text_en"], "fields": {"n": {}}}, ["n", "note"], None),
        ({"fields": {"n": {"analyzers": ["text_en"], "includeAllFields": True}}}, ["n", "note"], "text_en"),
        # A view without analyzers uses identity.
        ({"includeAllFields": True}, ["body"], None),
        # The first usable analyzer of several.
        ({"analyzers": ["identity", "text_de", "text_en"], "fields": {"body": {}}}, ["body"], "text_de"),
    ],
)
def test_the_analyzer_a_view_applies_to_a_field(link: dict, path: list[str], expected: str | None) -> None:
    assert analyzer_for(links(tickets=link), path) == expected


@pytest.mark.parametrize(
    ("name", "usable"),
    [
        ("text_en", True),
        ("freq", True),
        ("seg", True),
        ("spaces", True),
        ("pipe", True),
        ("::shared", True),
        ("_system::shared", True),
        ("shop::seg", True),
        ("identity", False),  # whole values only
        ("unscored", False),  # every score is 0
        ("edge", False),  # "delivery" finds "deliverance"
        ("ngram", False),
        ("pipe_ngram", False),
        ("seg_all", False),  # the spaces are words too
        ("commas", False),
        ("pipe_norm", False),
        ("dropped", False),
    ],
)
def test_only_an_analyzer_that_gives_scored_words_is_recorded(name: str, usable: bool) -> None:
    view = links(tickets={"fields": {"body": {"analyzers": [name]}}})
    assert analyzer_for(view, ["body"]) == (name if usable else None)


ALIAS = {"type": "search-alias", "indexes": [{"collection": "tickets", "index": "inv"}]}


def inverted(fields: list[dict], **index: Any) -> list[dict]:
    defaults = {"analyzer": "identity", "features": ["frequency", "norm"], "include_all_fields": False}
    return [
        {"type": "primary", "name": "primary", "fields": ["_key"]},
        {"type": "inverted", "name": "inv", "fields": fields, **defaults, **index},
    ]


@pytest.mark.parametrize(
    ("index", "path", "expected"),
    [
        (inverted([{"name": "body", "analyzer": "text_en", "features": FNP}]), ["body"], "text_en"),
        (inverted([{"name": "body", "analyzer": "text_en", "features": []}]), ["body"], None),
        (inverted([{"name": "body"}]), ["body"], None),
        (inverted([{"name": "body"}], analyzer="text_en", features=FNP), ["body"], "text_en"),
        (inverted([{"name": "body"}], analyzer="text_en", features=FNP), ["title"], None),
        (inverted([], analyzer="text_en", features=FNP, include_all_fields=True), ["n", "note"], "text_en"),
        (
            inverted([{"name": "n", "includeAllFields": True, "analyzer": "text_en", "features": FNP}]),
            ["n", "deep", "x"],
            "text_en",
        ),
        (inverted([{"name": "n", "analyzer": "text_en", "features": FNP}]), ["n", "note"], None),
        (inverted([{"name": "tags[*]", "analyzer": "text_en", "features": FNP}]), ["tags"], None),
    ],
)
def test_a_search_alias_view_is_read_through_its_inverted_index(
    index: list[dict], path: list[str], expected: str | None
) -> None:
    assert analyzer_for(ALIAS, path, index) == expected


@pytest.mark.parametrize(
    ("spec", "searchable"),
    [
        ({"field": "body"}, True),
        ({}, True),  # the property's name is the field
        ({"field": "body", "type": "string"}, True),
        ({"field": "body", "type": "unknown"}, True),
        ({"field": "body", "type": "number"}, False),
        ({"field": "body", "multiValued": True}, False),  # words spread over values would match
        ({"field": "_uri"}, False),
        ({"field": "kind"}, False),
        ({"field": "a.b"}, False),  # a view does not tell it from b inside a
        ({"field": "body", "geometry": {"encoding": "wkt"}}, False),
    ],
)
def test_only_a_property_that_holds_one_text_is_recorded(spec: dict, searchable: bool) -> None:
    db = FakeDatabase({"v": links(tickets={"analyzers": ["text_en"], "includeAllFields": True})})
    assert bool(recorded(db, mapping({"p": spec}, typeField="kind"))) is searchable


def test_classes_that_share_a_collection_each_record_their_own_fields() -> None:
    db = FakeDatabase({"v": links(all={"analyzers": ["text_en"], "includeAllFields": True})})
    shared = {"style": "LABEL", "collectionName": "all", "typeField": "kind"}
    physical = {
        "entities": {
            "Ticket": {**shared, "properties": {"body": {"field": "body"}, "title": {"field": "title"}}},
            "Note": {**shared, "properties": {"text": {"field": "body"}, "again": {"field": "body"}}},
            "Customer": {**shared, "properties": {"age": {"field": "age", "type": "number"}}},
            "Triples": {"style": "RPT", "triplesCollection": "all", "properties": {"body": {}}},
        }
    }
    record_search_indexes(db, physical)
    entry = {"view": "v", "analyzer": "text_en"}
    assert physical["entities"]["Ticket"]["textIndexes"] == [{**entry, "fields": ["body", "title"]}]
    assert physical["entities"]["Note"]["textIndexes"] == [{**entry, "fields": ["body"]}]
    assert "textIndexes" not in physical["entities"]["Customer"]
    assert "textIndexes" not in physical["entities"]["Triples"]
    assert read_search_catalog(physical).names("text") == (
        "Note.again",
        "Note.text",
        "Ticket.body",
        "Ticket.title",
    )


def test_the_catch_all_entry_is_not_a_class() -> None:
    db = FakeDatabase({"v": links(all={"analyzers": ["text_en"], "includeAllFields": True})})
    catch_all = {
        "style": "LABEL",
        "collectionName": "all",
        "typeField": "kind",
        "properties": {"name": {"field": "name"}, "place": {"geometry": {"encoding": "geojson"}}},
        "textIndexes": [{"view": "old", "analyzer": "text_en", "fields": ["name"]}],
    }
    physical = {
        "entities": {
            "Ticket": {"collectionName": "all", "properties": {"body": {"field": "body"}}},
            "*": copy.deepcopy(catch_all),
        }
    }
    record_search_indexes(db, physical)
    assert physical["entities"]["*"] == catch_all
    assert [p.name for p in read_search_catalog(physical).properties] == ["Ticket.body"]


def test_the_first_view_by_name_serves_a_property_that_several_index() -> None:
    link = {"fields": {"body": {"analyzers": ["text_en"]}}}
    db = FakeDatabase({"b": links(tickets=link), "a": links(tickets=link), "c": links(other=link)})
    physical = mapping({"body": {}})
    assert [e["view"] for e in recorded(db, physical) or []] == ["a", "b"]
    found = read_search_catalog(physical).get("Ticket", "body", "text")
    assert found is not None
    assert (found.index, found.analyzer, found.fields, found.indexed) == ("a", "text_en", ("body",), True)


def test_recording_again_replaces_what_was_recorded() -> None:
    physical = mapping({"body": {}})
    db = FakeDatabase({"v": links(tickets={"fields": {"body": {"analyzers": ["text_en"]}}})})
    first = recorded(db, physical)
    assert recorded(db, physical) == first
    assert recorded(FakeDatabase(), physical) is None


# ---------------------------------------------------------------------------
# What cannot be read
# ---------------------------------------------------------------------------


def test_a_view_that_cannot_be_read_does_not_hide_the_others(caplog: pytest.LogCaptureFixture) -> None:
    link = {"fields": {"body": {"analyzers": ["text_en"]}}}
    db = FakeDatabase({"a": PermissionError("forbidden: secret [read]"), "b": links(tickets=link)})
    with caplog.at_level(logging.WARNING):
        assert [e["view"] for e in recorded(db, mapping({"body": {}})) or []] == ["b"]
    assert "could not read view 'a'" in caplog.text


def test_an_alias_whose_index_is_gone_is_left_out(caplog: pytest.LogCaptureFixture) -> None:
    db = FakeDatabase({"v": ALIAS}, {"tickets": []})
    with caplog.at_level(logging.WARNING):
        assert recorded(db, mapping({"body": {}})) is None
    assert "could not read view 'v'" in caplog.text


def test_unreadable_views_leave_the_mapping_as_it_was(caplog: pytest.LogCaptureFixture) -> None:
    before = [{"view": "v", "analyzer": "text_en", "fields": ["body"]}]
    physical = mapping({"body": {}}, textIndexes=before)
    with caplog.at_level(logging.WARNING):
        assert recorded(FakeDatabase(PermissionError("forbidden")), physical) == before
    assert "could not read the views" in caplog.text


# ---------------------------------------------------------------------------
# Geo and vector indexes
# ---------------------------------------------------------------------------

GEO = {"type": "geo", "name": "g", "fields": ["at"]}
VECTOR = {"type": "vector", "name": "x", "fields": ["e"]}
SERVER_INDEXES = [
    {"type": "geo", "name": "g", "fields": ["at"], "geo_json": True, "best_indexed_level": 17},
    {
        "type": "vector",
        "name": "x",
        "fields": ["e"],
        "params": {"dimension": 3, "metric": "cosine", "nLists": 2, "trainingIterations": 25},
        "training_state": "ready",
    },
]


def test_the_details_a_search_depends_on_are_added_to_index_entries() -> None:
    db = FakeDatabase(indexes={"tickets": SERVER_INDEXES})
    persistent = {"type": "persistent", "name": "p", "fields": ["at"]}
    physical = mapping({}, indexes=[dict(GEO), dict(VECTOR), persistent])
    record_search_indexes(db, physical)
    assert physical["entities"]["Ticket"]["indexes"] == [
        {**GEO, "geoJson": True},
        {**VECTOR, "params": {"metric": "cosine", "dimension": 3}},
        persistent,
    ]
    assert db.asked == ["tickets"]


def test_a_collection_is_asked_only_for_details_that_are_missing() -> None:
    db = FakeDatabase(indexes={})
    record_search_indexes(db, mapping({}, indexes=[{**GEO, "geoJson": False}, {"type": "persistent"}]))
    record_search_indexes(db, mapping({}))
    assert db.asked == []


def test_indexes_that_cannot_be_read_are_left_as_they_were(caplog: pytest.LogCaptureFixture) -> None:
    db = FakeDatabase(indexes={"tickets": PermissionError("forbidden")})
    physical = mapping({}, indexes=[dict(GEO)])
    with caplog.at_level(logging.WARNING):
        record_search_indexes(db, physical)
    assert physical["entities"]["Ticket"]["indexes"] == [GEO]
    assert "could not read the indexes of collection 'tickets'" in caplog.text


def geo(spec: dict, *indexes: dict) -> tuple | None:
    found = read_search_catalog(mapping({"at": spec}, indexes=list(indexes))).get("Ticket", "at", "geo")
    return None if found is None else (found.fields, found.indexed, found.index)


PAIR = {"type": "geo", "name": "pair", "fields": ["pos.lat", "lon"]}
LAT_LON = {"geometry": {"encoding": "latLonPair", "fields": [["pos", "lat"], "lon"]}}


@pytest.mark.parametrize(
    ("spec", "indexes", "expected"),
    [
        # Not declared: the index is the only evidence.
        ({}, [], None),
        ({}, [{**GEO, "geoJson": True}], (("at",), True, "g")),
        ({}, [GEO], (("at",), True, "g")),  # an old record does not say
        ({}, [{**GEO, "geoJson": False}], None),  # it finds no GeoJSON
        ({}, [{**GEO, "geoJson": False}, {**GEO, "geoJson": True, "name": "h"}], (("at",), True, "h")),
        # Declared: searchable with or without an index.
        ({"geometry": {"encoding": "geojson"}}, [], (("at",), False, None)),
        ({"geometry": {"encoding": "lonLatArray"}}, [{**GEO, "geoJson": True}], (("at",), True, "g")),
        ({"geometry": {"encoding": "lonLatArray"}}, [{**GEO, "geoJson": False}], (("at",), False, None)),
        (LAT_LON, [PAIR], (("pos.lat", "lon"), True, "pair")),
        (LAT_LON, [{**PAIR, "geoJson": False}], (("pos.lat", "lon"), True, "pair")),
        (LAT_LON, [{**PAIR, "fields": ["lon", "pos.lat"]}], (("pos.lat", "lon"), False, None)),
        # Declared as something ArangoDB's geo functions cannot read.
        ({"geometry": {"encoding": "wkt"}}, [GEO], None),
        ({"geometry": {"encoding": "geojson", "model": "planar"}}, [GEO], None),
        ({"geometry": {"encoding": "geojson", "srid": 25833}}, [GEO], None),
        (
            {"geometry": {"encoding": "geojson", "srid": 4326, "model": "geography"}},
            [],
            (("at",), False, None),
        ),
        ({"geometry": {"encoding": "latLonPair", "fields": ["lat"]}}, [], None),
        ({"geometry": "geojson"}, [GEO], None),
    ],
)
def test_which_geometries_are_searchable(spec: dict, indexes: list[dict], expected: tuple | None) -> None:
    assert geo(spec, *indexes) == expected


def test_a_vector_index_gives_its_metric_and_dimensions() -> None:
    indexes = [{**VECTOR, "params": {"metric": "l2", "dimension": 8}}]
    found = read_search_catalog(mapping({"e": {}, "body": {}}, indexes=indexes))
    assert found.names("vector") == ("Ticket.e",)
    (vector,) = found.properties
    assert (vector.index, vector.metric, vector.dimensions, vector.collection) == ("x", "l2", 8, "tickets")
    # The mapping of an analysis that did not say.
    (unknown,) = read_search_catalog(mapping({"e": {}}, indexes=[VECTOR])).properties
    assert (unknown.metric, unknown.dimensions) == (None, None)


EMBEDDING = {"of": "body", "space": "minilm", "dimensions": 8, "metric": "cosine"}
VECTOR_INDEX = {**VECTOR, "fields": ["vec"], "params": {"metric": "l2", "dimension": 4}}


def test_a_text_is_searched_through_the_embedding_that_names_it() -> None:
    physical = mapping(
        {"body": {"field": "text"}, "bodyVector": {"field": "vec", "embedding": EMBEDDING}},
        indexes=[VECTOR_INDEX],
    )
    found = read_search_catalog(physical)
    assert found.names("vector") == ("Ticket.body",)
    vector = found.get("Ticket", "body", "vector")
    assert vector is not None
    assert (vector.text_field, vector.fields, vector.space) == ("text", ("vec",), "minilm")
    # The index is what a search runs on: it wins over the declaration.
    assert (vector.index, vector.metric, vector.dimensions) == ("x", "l2", 4)


def test_an_embedding_may_name_an_index_the_mapping_does_not_list() -> None:
    def vectors(**embedding: Any) -> tuple:
        properties = {"body": {}, "vec": {"embedding": {**EMBEDDING, **embedding}}}
        return read_search_catalog(mapping(properties)).of("vector")

    (vector,) = vectors(index="by_hand")
    assert (vector.index, vector.metric, vector.dimensions) == ("by_hand", "cosine", 8)
    assert vectors() == ()  # nothing says there is an index


@pytest.mark.parametrize("embedding", [{}, {"space": "minilm"}, {"of": "gone"}, {"of": 3}, "body", None])
def test_an_embedding_of_no_known_text_is_listed_itself(embedding: Any) -> None:
    physical = mapping({"body": {}, "vec": {"embedding": embedding}}, indexes=[VECTOR_INDEX])
    (vector,) = read_search_catalog(physical).of("vector")
    assert (vector.name, vector.text_field) == ("Ticket.vec", None)


def test_the_first_listed_of_two_embeddings_of_one_text_is_used() -> None:
    physical = mapping(
        {"body": {}, "new": {"embedding": {"of": "body"}}, "a_old": {"embedding": {"of": "body"}}},
        indexes=[{**VECTOR, "fields": ["a_old"]}, {**VECTOR, "fields": ["new"]}],
    )
    found = read_search_catalog(physical)
    assert found.names("vector") == ("Ticket.body",)
    first = found.get("Ticket", "body", "vector")
    assert first is not None and first.fields == ("new",)


@pytest.mark.parametrize(
    "physical",
    [
        None,
        {},
        {"entities": []},
        {"entities": {"A": "tickets", "B": {}, "C": {"collectionName": 3}}},
        mapping({}),
        {"entities": {"A": {"collectionName": "a", "properties": ["p"]}}},
        mapping(
            {"p": {}, "q": "text", "r": {"path": []}, "s": {"path": [1]}},
            indexes=["x", {"type": "vector", "fields": "p"}, {"type": "geo"}],
            textIndexes=[None, {"view": "v", "fields": ["p"]}, {"view": "v", "analyzer": "a", "fields": "p"}],
        ),
    ],
)
def test_a_mapping_that_says_nothing_usable_has_an_empty_catalog(physical: dict | None) -> None:
    assert read_search_catalog(physical) == SearchCatalog()


# ---------------------------------------------------------------------------
# The fingerprint
# ---------------------------------------------------------------------------


def test_the_fingerprint_changes_with_the_views_and_nothing_else() -> None:
    link = {"analyzers": ["text_en"], "fields": {"body": {}, "title": {}}}
    view = links(tickets=link)
    base = search_fingerprint(FakeDatabase({"v": view}))
    assert len(base) == 64

    reordered = links(tickets={"fields": {"title": {}, "body": {}}, "analyzers": ["text_en"]})
    tuned = {**view, "commit_interval_msec": 5}
    for same in ({"v": reordered}, {"v": tuned}):
        assert search_fingerprint(FakeDatabase(same)) == base
    assert search_fingerprint(FakeDatabase({"v": view}, analyzers=ANALYZERS[::-1])) == base

    changed = [
        FakeDatabase({"v": links(tickets={**link, "analyzers": ["text_de"]})}),
        FakeDatabase({"v": links(tickets={**link, "includeAllFields": True})}),
        FakeDatabase({"w": view}),
        FakeDatabase({"v": view, "w": view}),
        FakeDatabase({"v": view}, analyzers=[*ANALYZERS, analyzer("shop::new")]),
    ]
    assert len({base, *map(search_fingerprint, changed)}) == len(changed) + 1


def test_the_fingerprint_follows_the_index_behind_an_alias() -> None:
    def fingerprint(**index: Any) -> str:
        return search_fingerprint(FakeDatabase({"v": ALIAS}, {"tickets": inverted([], **index)}))

    assert fingerprint(include_all_fields=True) != fingerprint()
    assert fingerprint(analyzer="text_en") != fingerprint()


def test_a_collection_is_asked_once_for_the_inverted_indexes_of_all_views() -> None:
    two = {
        "type": "search-alias",
        "indexes": [{"collection": "tickets", "index": i} for i in ("inv", "inv2")],
    }
    indexes = inverted([{"name": "body", "analyzer": "text_en", "features": FNP}])
    indexes.append(
        {**indexes[1], "name": "inv2", "fields": [{"name": "title", "analyzer": "text_de", "features": FNP}]}
    )
    views = {"a": ALIAS, "b": two}

    db = FakeDatabase(views, {"tickets": indexes})
    assert search_fingerprint(db)
    assert db.asked == ["tickets"]

    db = FakeDatabase(views, {"tickets": indexes})
    physical = mapping({"body": {}, "title": {}})
    assert recorded(db, physical) == [
        {"view": "a", "analyzer": "text_en", "fields": ["body"]},
        {"view": "b", "analyzer": "text_de", "fields": ["title"]},
        {"view": "b", "analyzer": "text_en", "fields": ["body"]},
    ]
    assert db.asked == ["tickets"]


def test_a_database_without_views_has_an_empty_fingerprint() -> None:
    assert search_fingerprint(FakeDatabase()) == ""
