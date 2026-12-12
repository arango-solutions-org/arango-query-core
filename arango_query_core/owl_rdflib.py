"""OWL Turtle ingestion via rdflib — for importing external ontologies.

Unlike :mod:`owl_turtle` (which round-trips our own annotation convention),
this module uses ``rdflib`` for robust parsing of arbitrary OWL/Turtle files
produced by Protégé, TopBraid, or any standards-compliant OWL toolchain.
"""

from __future__ import annotations

import re
from typing import Any

from .mapping import MappingBundle, MappingSource
from .owl_turtle import _PHYS_ANNOTATIONS, _XSD_LOCAL_TO_SIMPLE, _entity_entry, _relationship_entry


def parse_owl_with_rdflib(turtle_text: str) -> MappingBundle:
    """Parse an OWL/Turtle ontology using rdflib and produce a MappingBundle.

    Handles:
    - ``owl:Class`` → entity in conceptual schema
    - ``owl:ObjectProperty`` → relationship in conceptual schema
    - ``rdfs:domain`` / ``rdfs:range`` → fromEntity / toEntity
    - ``owl:DatatypeProperty`` → property on the domain entity
    - ``rdfs:label`` → human-readable name
    - Custom ``phys:`` annotations → physical mapping (if present)
    """
    try:
        import rdflib
    except ImportError as e:
        raise ImportError(
            "rdflib is required for OWL ingestion. Install with: pip install arango-query-core[owl]"
        ) from e

    g = rdflib.Graph()
    g.parse(data=turtle_text, format="turtle")

    OWL = rdflib.Namespace("http://www.w3.org/2002/07/owl#")
    RDFS = rdflib.Namespace("http://www.w3.org/2000/01/rdf-schema#")
    RDF = rdflib.Namespace("http://www.w3.org/1999/02/22-rdf-syntax-ns#")
    PHYS = rdflib.Namespace("http://arangodb.com/schema/physical#")

    classes = [(cls, _local_name(cls)) for cls in _named_classes(g, RDF, OWL)]
    entity_props: dict[str, list[dict[str, str]]] = {name: [] for _, name in classes}

    # ── Extract datatype properties ──────────────────────────────────
    # A property's domain may be one class, several (each gets the field),
    # or an owl:unionOf class expression — arangodb-schema-analyzer's form
    # for a field several classes share. phys:attributeName names the
    # stored field when it differs from the property name.
    fields: dict[str, dict[str, str]] = {}
    for prop in g.subjects(RDF.type, OWL.DatatypeProperty):
        prop_name = _local_name(prop)
        range_uri = g.value(prop, RDFS.range)
        prop_entry: dict[str, str] = {"name": prop_name}
        if range_uri:
            prop_entry["type"] = _xsd_to_simple(str(range_uri))
        attribute = g.value(prop, PHYS.attributeName)
        for domain_node in g.objects(prop, RDFS.domain):
            for domain_name in _domain_names(g, domain_node, OWL):
                if domain_name in entity_props:
                    entity_props[domain_name].append(prop_entry)
                    if attribute:
                        fields.setdefault(domain_name, {})[prop_name] = str(attribute)

    # ── Classes: conceptual entity + physical entry ──────────────────
    # The style-specific part of a physical entry comes from owl_turtle's
    # builder, so both readers agree on every style. Only a class with a
    # collection, or a UNION supertype (which has none), is mapped: an
    # ontology without phys: annotations gives an empty physical mapping.
    entities: list[dict[str, Any]] = []
    physical_entities: dict[str, dict[str, Any]] = {}
    for cls, name in classes:
        subtypes = [_local_name(s) for s in g.subjects(RDFS.subClassOf, cls) if isinstance(s, rdflib.URIRef)]
        entity: dict[str, Any] = {"name": name, "labels": [name], "properties": entity_props[name]}
        if subtypes:
            entity["subtypes"] = subtypes
        entities.append(entity)
        ann = _annotations(g, cls, PHYS)
        if ann.get("collectionName") or ann.get("mappingStyle") == "UNION":
            pm_entry = _entity_entry(name, ann, subtypes)
            pm_entry["properties"] = {prop: {"field": f} for prop, f in fields.get(name, {}).items()}
            physical_entities[name] = pm_entry

    # ── Object properties: relationship + physical entry ─────────────
    relationships: list[dict[str, Any]] = []
    physical_rels: dict[str, dict[str, Any]] = {}
    for prop in g.subjects(RDF.type, OWL.ObjectProperty):
        rel_name = _local_name(prop)
        domain = g.value(prop, RDFS.domain)
        range_ = g.value(prop, RDFS.range)
        relationships.append(
            {
                "type": rel_name,
                "fromEntity": _endpoint_value(g, domain, OWL),
                "toEntity": _endpoint_value(g, range_, OWL),
                "properties": [],
            }
        )
        ann = _annotations(g, prop, PHYS)
        edge_coll = ann.get("edgeCollectionName") or ann.get("collectionName")
        if edge_coll:
            pm_entry = _relationship_entry(rel_name, {**ann, "edgeCollectionName": edge_coll})
            pm_entry["properties"] = {}
            if domain:
                pm_entry["domain"] = _endpoint_value(g, domain, OWL)
            if range_:
                pm_entry["range"] = _endpoint_value(g, range_, OWL)
            physical_rels[rel_name] = pm_entry

    return MappingBundle(
        conceptual_schema={"entities": entities, "relationships": relationships},
        physical_mapping={"entities": physical_entities, "relationships": physical_rels},
        metadata={"source": "owl_rdflib"},
        owl_turtle=turtle_text,
        source=MappingSource(kind="owl_turtle"),
    )


def _annotations(g: Any, node: Any, phys: Any) -> dict[str, str]:
    """*node*'s non-empty ``phys:`` annotations by name. ``phys:style``, the
    older spelling of ``phys:mappingStyle``, wins when both are present."""
    ann = {a: str(v) for a in _PHYS_ANNOTATIONS if (v := g.value(node, phys[a]))}
    style = g.value(node, phys.style)
    if style:
        ann["mappingStyle"] = str(style)
    return ann


def _named_classes(g: Any, rdf: Any, owl: Any) -> list[Any]:
    """Every ``owl:Class`` with an IRI. An anonymous class expression (the
    ``[ a owl:Class ; owl:unionOf ( … ) ]`` of a shared field's domain) is not
    an entity."""
    import rdflib

    return [c for c in g.subjects(rdf.type, owl.Class) if isinstance(c, rdflib.URIRef)]


def _domain_names(g: Any, domain: Any, owl: Any) -> list[str]:
    """Class names a ``rdfs:domain`` value covers: the class itself, or every
    member of an ``owl:unionOf`` list."""
    import rdflib
    from rdflib.collection import Collection

    if isinstance(domain, rdflib.BNode):
        members = g.value(domain, owl.unionOf)
        return [_local_name(m) for m in Collection(g, members)] if members is not None else []
    return [_local_name(domain)]


def _endpoint_value(g: Any, node: Any, owl: Any) -> str | list[str]:
    """Object-property domain/range as a single class name, a union list, or ``"Any"``."""
    if node is None:
        return "Any"
    names = _domain_names(g, node, owl)
    if not names:
        return "Any"
    return names[0] if len(names) == 1 else names


def _local_name(uri: Any) -> str:
    """Extract the local (fragment / last-path-segment) name from a URI.

    The true last ``#``- or ``/``-delimited segment, whichever comes last in
    the string -- not "after the last ``#`` if any ``#`` exists", which
    mis-splits a URI with a ``/`` after its last ``#``.
    """
    s = str(uri)
    return re.split(r"[#/]", s)[-1] if s else s


def _xsd_to_simple(uri: str) -> str:
    """Map an XSD datatype URI to a simple type string."""
    return _XSD_LOCAL_TO_SIMPLE.get(_local_name(uri), "string")
