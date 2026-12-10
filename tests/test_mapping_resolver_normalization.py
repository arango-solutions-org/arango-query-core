"""Case/separator-insensitive label & relationship-type resolution.

Regression for the FinReflectKG vocabulary bug
(``docs/finreflectkg-cypher-vocabulary-bug-report.md``): hand-written / ported
Cypher whose label or relationship spelling differs from the mapping key only
by case or ``_``/``-``/space must still resolve — including the analyzer's
lossy rename (``FIN_METRIC`` exported as ``FINMETRIC``). Exact match is tried
first; an ambiguous normalized collision raises rather than guessing.
"""

from __future__ import annotations

import pytest

from arango_query_core import CoreError
from arango_query_core.mapping import MappingBundle, MappingResolver


def _bundle() -> MappingBundle:
    pm = {
        "entities": {
            # analyzer stripped the underscore + upper-cased the real `FIN_METRIC`
            "FINMETRIC": {
                "style": "LABEL",
                "collectionName": "Node",
                "typeField": "type",
                "typeValue": "FIN_METRIC",
            },
            "ORG": {
                "style": "LABEL",
                "collectionName": "Node",
                "typeField": "type",
                "typeValue": "ORG",
            },
        },
        "relationships": {
            "has_stake_in": {
                "style": "GENERIC_WITH_TYPE",
                "edgeCollectionName": "relations",
                "typeField": "type",
                "typeValue": "has_stake_in",
            },
        },
    }
    return MappingBundle(
        conceptual_schema={"entities": [], "relationships": []},
        physical_mapping=pm,
        metadata={},
    )


@pytest.fixture
def resolver() -> MappingResolver:
    return MappingResolver(_bundle())


class TestEntityNormalization:
    def test_exact_match(self, resolver):
        assert resolver.resolve_entity("FINMETRIC")["typeValue"] == "FIN_METRIC"

    def test_analyzer_rename_underscore(self, resolver):
        # the real data value FIN_METRIC resolves to the exported FINMETRIC key
        assert resolver.resolve_entity("FIN_METRIC")["typeValue"] == "FIN_METRIC"

    def test_case_insensitive(self, resolver):
        assert resolver.resolve_entity("fin_metric")["typeValue"] == "FIN_METRIC"
        assert resolver.resolve_entity("org")["typeValue"] == "ORG"

    def test_still_not_found(self, resolver):
        with pytest.raises(CoreError) as exc:
            resolver.resolve_entity("ORG_REG")  # genuinely absent (analyzer cap)
        assert exc.value.code == "MAPPING_NOT_FOUND"


class TestRelationshipNormalization:
    def test_exact_match(self, resolver):
        assert resolver.resolve_relationship("has_stake_in")["typeValue"] == "has_stake_in"

    def test_neo4j_vocabulary(self, resolver):
        # ported Neo4j spelling Has_Stake_In → exported has_stake_in
        assert resolver.resolve_relationship("Has_Stake_In")["typeValue"] == "has_stake_in"

    def test_case_insensitive(self, resolver):
        assert resolver.resolve_relationship("HAS_STAKE_IN")["typeValue"] == "has_stake_in"

    def test_still_not_found(self, resolver):
        with pytest.raises(CoreError) as exc:
            resolver.resolve_relationship("knows")
        assert exc.value.code == "MAPPING_NOT_FOUND"


class TestAmbiguity:
    def test_ambiguous_collision_raises(self):
        pm = {
            "entities": {
                "FooBar": {"style": "COLLECTION", "collectionName": "FooBar"},
                "foo_bar": {"style": "COLLECTION", "collectionName": "foo_bar"},
            },
            "relationships": {},
        }
        b = MappingBundle(
            conceptual_schema={"entities": [], "relationships": []},
            physical_mapping=pm,
            metadata={},
        )
        r = MappingResolver(b)
        # exact still works for each
        assert r.resolve_entity("FooBar")["collectionName"] == "FooBar"
        assert r.resolve_entity("foo_bar")["collectionName"] == "foo_bar"
        # but a non-exact spelling that normalizes to both is refused
        with pytest.raises(CoreError) as exc:
            r.resolve_entity("FOOBAR")
        assert exc.value.code == "AMBIGUOUS_MAPPING"
        with pytest.raises(CoreError) as exc2:
            r.resolve_properties("FOOBAR")
        assert exc2.value.code == "AMBIGUOUS_MAPPING"
        with pytest.raises(CoreError) as exc3:
            r.resolve_indexes("FOOBAR")
        assert exc3.value.code == "AMBIGUOUS_MAPPING"


class TestNormalizedPropertiesIndexesAndMalformedInputs:
    def test_properties_indexes_and_vci_use_normalized_lookup(self):
        """#26 C-2: resolve_properties, resolve_indexes, and has_vci match resolve_entity/relationship."""
        pm = {
            "entities": {
                "FINMETRIC": {
                    "style": "LABEL",
                    "collectionName": "fin",
                    "properties": {"value": {"field": "val", "type": "number"}},
                    "indexes": [{"type": "persistent", "fields": ["val"]}],
                },
            },
            "relationships": {
                "has_stake_in": {
                    "style": "GENERIC_WITH_TYPE",
                    "edgeCollectionName": "relations",
                    "properties": {"share": {"field": "pct"}},
                    "indexes": [{"type": "persistent", "fields": ["_from", "type"]}],
                },
            },
        }
        r = MappingResolver(MappingBundle(conceptual_schema={}, physical_mapping=pm, metadata={}))
        assert list(r.resolve_properties("FIN_METRIC")) == ["value"]
        assert r.resolve_properties("FIN_METRIC") == r.resolve_properties("FINMETRIC")
        assert r.resolve_indexes("FIN_METRIC") == r.resolve_indexes("FINMETRIC")
        assert len(r.resolve_indexes("FIN_METRIC")) == 1
        assert list(r.resolve_properties("Has_Stake_In")) == ["share"]
        assert r.has_vci("Has_Stake_In") is True
        assert r.has_vci("has_stake_in") is True

    def test_malformed_wire_metadata_and_entries_raise_core_error_not_attribute_error(self):
        """#26 C-11: metadata=None and non-dict entries fail cleanly."""
        from arango_query_core.mapping import mapping_from_wire_dict

        b = mapping_from_wire_dict({"metadata": None})
        r = MappingResolver(b)
        assert r.estimated_count("Person") is None
        assert r.schema_summary() == {"entities": [], "relationships": []}

        bad_ent = MappingResolver(
            MappingBundle(
                conceptual_schema={},
                physical_mapping={"entities": {"Bad": "not-a-dict"}, "relationships": {}},
                metadata={},
            )
        )
        with pytest.raises(CoreError) as exc:
            bad_ent.resolve_properties("Bad")
        assert exc.value.code == "INVALID_MAPPING"

        bad_rel = MappingResolver(
            MappingBundle(
                conceptual_schema={},
                physical_mapping={"entities": {}, "relationships": {"REL": "not-a-dict"}},
                metadata={},
            )
        )
        with pytest.raises(CoreError) as exc2:
            bad_rel.all_edge_collections()
        assert exc2.value.code == "INVALID_MAPPING"
