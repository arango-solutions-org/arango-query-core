"""OWL Turtle serialization and deserialization for MappingBundle.

Supports round-tripping between the internal MappingBundle format and
an OWL/Turtle ontology representation, following the ArangoDB annotation
convention using ``phys:`` annotations for physical mapping info.
"""

from __future__ import annotations

import re
from typing import Any

from .errors import CoreError
from .mapping import MappingBundle, MappingSource

_LOCAL_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")

_PREFIXES = """\
@prefix : <http://arangodb.com/schema/hybrid#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix phys: <http://arangodb.com/schema/physical#> .
"""


def _require_local_name(value: Any, *, kind: str) -> str:
    """Validate that *value* is a safe unescaped Turtle local name."""
    if not isinstance(value, str) or not _LOCAL_NAME_RE.match(value):
        raise CoreError(
            f"Invalid OWL/Turtle local name for {kind}: {value!r} "
            "(expected letters, digits, and underscores only)",
            code="INVALID_MAPPING",
        )
    return value


def _escape_literal(value: str) -> str:
    """Escape a string for a double-quoted Turtle string literal."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")


def _unescape_literal(value: str) -> str:
    """Inverse of :func:`_escape_literal` for double-quoted Turtle literals."""
    return re.sub(
        r"\\([\\\"nr])",
        lambda m: {"\\": "\\", '"': '"', "n": "\n", "r": "\r"}[m.group(1)],
        value,
    )


def _format_endpoint(endpoint: Any, *, kind: str) -> str:
    """Format a relationship domain/range (single class or union list) as Turtle."""
    if isinstance(endpoint, list):
        if not endpoint:
            raise CoreError(f"Empty {kind} list in relationship mapping", code="INVALID_MAPPING")
        names = [_require_local_name(item, kind=kind) for item in endpoint]
        if len(names) == 1:
            return f":{names[0]}"
        members = " ".join(f":{m}" for m in names)
        return f"[ a owl:Class ; owl:unionOf ( {members} ) ]"
    return f":{_require_local_name(endpoint, kind=kind)}"


def mapping_to_turtle(bundle: MappingBundle) -> str:
    """Serialize a MappingBundle to OWL/Turtle format."""
    lines = [_PREFIXES.strip(), ""]

    lines.append(": a owl:Ontology ;")
    lines.append('  rdfs:label "Conceptual Schema" ;')
    lines.append('  rdfs:comment "Conceptual schema from ArangoDB mapping." .')
    lines.append("")

    lines.append("phys:mappingStyle a owl:AnnotationProperty .")
    lines.append("phys:collectionName a owl:AnnotationProperty .")
    lines.append("phys:typeField a owl:AnnotationProperty .")
    lines.append("phys:typeValue a owl:AnnotationProperty .")
    lines.append("phys:labelsField a owl:AnnotationProperty .")
    lines.append("phys:edgeCollectionName a owl:AnnotationProperty .")
    lines.append("")

    cs = bundle.conceptual_schema
    pm = bundle.physical_mapping
    entities = pm.get("entities", {})
    relationships = pm.get("relationships", {})

    for entity_def in cs.get("entities", []):
        name = entity_def.get("name", "")
        if not name:
            continue
        _require_local_name(name, kind="entity")
        lines.append(f":{name} a owl:Class ;")
        lines.append(f'  rdfs:label "{_escape_literal(name)}" .')
        emap = entities.get(name, {})
        style = str(emap.get("style", "COLLECTION"))
        lines.append(f':{name} phys:mappingStyle "{_escape_literal(style)}" .')
        coll = emap.get("collectionName", "")
        if coll:
            lines.append(f':{name} phys:collectionName "{_escape_literal(str(coll))}" .')
        if style == "LABEL":
            tf = emap.get("typeField", "")
            tv = emap.get("typeValue", "")
            lf = emap.get("labelsField", "")
            if tf:
                lines.append(f':{name} phys:typeField "{_escape_literal(str(tf))}" .')
            if tv:
                lines.append(f':{name} phys:typeValue "{_escape_literal(str(tv))}" .')
            if lf:
                lines.append(f':{name} phys:labelsField "{_escape_literal(str(lf))}" .')
        elif style == "LABELS" and emap.get("labelsField"):
            lines.append(f':{name} phys:labelsField "{_escape_literal(str(emap["labelsField"]))}" .')
        if style == "MULTI_LABEL":
            for annot in ("labelsField", "labelValue"):
                if emap.get(annot):
                    lines.append(f':{name} phys:{annot} "{_escape_literal(str(emap[annot]))}" .')
        # A supertype's members are its OWL subclasses. Only fall back to
        # conceptual subtypes when physical ``members`` is absent (``None``),
        # matching MappingResolver._declared_members: an explicit empty list
        # stays empty.
        raw_members = emap.get("members")
        members = entity_def.get("subtypes") if raw_members is None else raw_members
        for member in members or []:
            _require_local_name(member, kind="supertype member")
            lines.append(f":{member} rdfs:subClassOf :{name} .")

        for prop in entity_def.get("properties", []):
            pname = prop.get("name", "")
            if not pname:
                continue
            _require_local_name(pname, kind="entity property")
            ptype = prop.get("type", "string")
            xsd = _to_xsd_type(ptype)
            lines.append(f":{pname} a owl:DatatypeProperty ;")
            lines.append(f"  rdfs:domain :{name} ;")
            lines.append(f"  rdfs:range {xsd} .")

        lines.append("")

    for rel_def in cs.get("relationships", []):
        rtype = rel_def.get("type", "")
        if not rtype:
            continue
        _require_local_name(rtype, kind="relationship")
        from_e = rel_def.get("fromEntity", "Any")
        to_e = rel_def.get("toEntity", "Any")
        from_ttl = _format_endpoint(from_e, kind="relationship fromEntity")
        to_ttl = _format_endpoint(to_e, kind="relationship toEntity")
        lines.append(f":{rtype} a owl:ObjectProperty ;")
        lines.append(f'  rdfs:label "{_escape_literal(rtype)}" ;')
        lines.append(f"  rdfs:domain {from_ttl} ;")
        lines.append(f"  rdfs:range {to_ttl} .")
        rmap = relationships.get(rtype, {})
        rstyle = str(rmap.get("style", "DEDICATED_COLLECTION"))
        lines.append(f':{rtype} phys:mappingStyle "{_escape_literal(rstyle)}" .')
        ecoll = rmap.get("edgeCollectionName", "")
        if ecoll:
            lines.append(f':{rtype} phys:edgeCollectionName "{_escape_literal(str(ecoll))}" .')
        if rstyle == "GENERIC_WITH_TYPE":
            tf = rmap.get("typeField", "")
            tv = rmap.get("typeValue", "")
            if tf:
                lines.append(f':{rtype} phys:typeField "{_escape_literal(str(tf))}" .')
            if tv:
                lines.append(f':{rtype} phys:typeValue "{_escape_literal(str(tv))}" .')

        for prop in rel_def.get("properties", []):
            pname = prop.get("name", "")
            if not pname:
                continue
            _require_local_name(pname, kind="relationship property")
            ptype = prop.get("type", "string")
            xsd = _to_xsd_type(ptype)
            lines.append(f":{rtype}_{pname} a owl:DatatypeProperty ;")
            lines.append(f"  rdfs:domain :{rtype} ;")
            lines.append(f"  rdfs:range {xsd} .")

        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def turtle_to_mapping(turtle: str) -> MappingBundle:
    """Parse an OWL/Turtle string into a MappingBundle.

    A line-oriented reader for the layout :func:`mapping_to_turtle` and
    arangodb-schema-analyzer write (no rdflib needed; see
    :mod:`.owl_rdflib` for arbitrary Turtle). A datatype property keeps its
    full local name (``:file_name`` is ``file_name``); only a relationship
    property written ``:<REL>_<prop>`` with ``rdfs:domain :<REL>`` loses the
    ``<REL>_`` prefix. Its domain may be one class, several ``rdfs:domain``
    lines, or an ``owl:unionOf`` list (the analyzer's form for a field
    several classes share), and ``phys:attributeName`` names the stored
    field when it differs from the property name.
    """
    classes: dict[str, dict[str, str]] = {}
    obj_props: dict[str, dict[str, Any]] = {}
    data_props: list[dict[str, Any]] = []
    annotations: dict[str, dict[str, str]] = {}
    subclasses: dict[str, list[str]] = {}  # supertype -> member classes (rdfs:subClassOf)

    current_subject: str | None = None
    current_kind: str | None = None  # "class", "objprop", "dataprop"

    for line in turtle.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("@prefix") or stripped.startswith("#"):
            continue

        m_class = re.match(r":(\w+)\s+a\s+owl:Class", stripped)
        if m_class:
            current_subject = m_class.group(1)
            current_kind = "class"
            classes.setdefault(current_subject, {})
            continue

        m_objprop = re.match(r":(\w+)\s+a\s+owl:ObjectProperty", stripped)
        if m_objprop:
            current_subject = m_objprop.group(1)
            current_kind = "objprop"
            obj_props.setdefault(current_subject, {})
            continue

        m_sub = re.match(r":(\w+)\s+rdfs:subClassOf\s+:(\w+)\s*\.", stripped)
        if m_sub:
            subclasses.setdefault(m_sub.group(2), []).append(m_sub.group(1))
            continue

        m_dataprop = re.match(r":(\w+)\s+a\s+owl:DatatypeProperty", stripped)
        if m_dataprop:
            current_subject = m_dataprop.group(1)
            current_kind = "dataprop"
            data_props.append({"name": current_subject, "domains": []})
            continue

        m_union = re.match(r"rdfs:(domain|range)\s+\[.*owl:unionOf\s*\(([^)]*)\)", stripped)
        if m_union:
            pred = m_union.group(1)
            union_members = re.findall(r":(\w+)", m_union.group(2))
            if pred == "domain" and current_kind == "dataprop" and data_props:
                data_props[-1]["domains"].extend(union_members)
            elif current_kind == "objprop" and current_subject and union_members:
                obj_props[current_subject][pred] = (
                    union_members[0] if len(union_members) == 1 else union_members
                )
            continue

        m_domain = re.match(r"rdfs:domain\s+:(\w+)", stripped)
        if m_domain:
            domain = m_domain.group(1)
            if current_kind == "dataprop" and data_props:
                data_props[-1]["domains"].append(domain)
            elif current_kind == "objprop" and current_subject:
                obj_props[current_subject]["domain"] = domain
            continue

        m_range = re.match(r"rdfs:range\s+:?(\S+)", stripped)
        if m_range:
            rng = m_range.group(1).rstrip(" .;")
            if current_kind == "dataprop" and data_props:
                data_props[-1]["range"] = rng
            elif current_kind == "objprop" and current_subject:
                obj_props[current_subject]["range"] = rng.lstrip(":")
            continue

        for annot in (
            "mappingStyle",
            "collectionName",
            "typeField",
            "typeValue",
            "labelsField",
            "edgeCollectionName",
            "attributeName",
            "labelValue",
        ):
            m_a = re.match(rf':(\w+)\s+phys:{annot}\s+"((?:[^"\\]|\\.)*)"', stripped)
            if m_a:
                subject = m_a.group(1)
                val = _unescape_literal(m_a.group(2))
                annotations.setdefault(subject, {})[annot] = val

    entities_cs: list[dict[str, Any]] = []
    entities_pm: dict[str, dict[str, Any]] = {}
    for name in classes:
        own = [dp for dp in data_props if name in dp["domains"]]
        props = [{"name": dp["name"], "type": _from_xsd_type(dp.get("range", "xsd:string"))} for dp in own]
        cs_entry: dict[str, Any] = {"name": name, "labels": [name], "properties": props}
        if subclasses.get(name):
            cs_entry["subtypes"] = list(subclasses[name])
        entities_cs.append(cs_entry)
        ann = annotations.get(name, {})
        style = ann.get("mappingStyle", "COLLECTION")
        pm_entry: dict[str, Any] = {"style": style}
        if style == "UNION":
            # A UNION supertype has no collection of its own; its members are its subclasses.
            pm_entry["members"] = list(subclasses.get(name, []))
        else:
            pm_entry["collectionName"] = ann.get("collectionName", name.lower() + "s")
        if style == "LABEL":
            pm_entry["typeField"] = ann.get("typeField", "type")
            pm_entry["typeValue"] = ann.get("typeValue", name)
            if ann.get("labelsField"):
                pm_entry["labelsField"] = ann["labelsField"]
        elif style == "LABELS":
            pm_entry["labelsField"] = ann.get("labelsField", "labels")
        if style == "MULTI_LABEL":
            pm_entry["labelsField"] = ann.get("labelsField", "labels")
            pm_entry["labelValue"] = ann.get("labelValue", name)
        fields = {
            dp["name"]: {"field": annotations[dp["name"]]["attributeName"]}
            for dp in own
            if annotations.get(dp["name"], {}).get("attributeName")
        }
        if fields:
            pm_entry["properties"] = fields
        entities_pm[name] = pm_entry

    rels_cs: list[dict[str, Any]] = []
    rels_pm: dict[str, dict[str, Any]] = {}
    for rtype in obj_props:
        op = obj_props[rtype]
        from_e = op.get("domain", "Any")
        to_e = op.get("range", "Any")
        props = [
            {
                # Exactly the `<REL>_` prefix mapping_to_turtle adds, not every occurrence.
                "name": dp["name"].removeprefix(f"{rtype}_"),
                "type": _from_xsd_type(dp.get("range", "xsd:string")),
            }
            for dp in data_props
            if rtype in dp["domains"]
        ]
        rels_cs.append({"type": rtype, "fromEntity": from_e, "toEntity": to_e, "properties": props})
        ann = annotations.get(rtype, {})
        pm_entry = {
            "style": ann.get("mappingStyle", "DEDICATED_COLLECTION"),
            "edgeCollectionName": ann.get("edgeCollectionName", rtype.lower()),
        }
        if pm_entry["style"] == "GENERIC_WITH_TYPE":
            pm_entry["typeField"] = ann.get("typeField", "type")
            pm_entry["typeValue"] = ann.get("typeValue", rtype)
        rels_pm[rtype] = pm_entry

    return MappingBundle(
        conceptual_schema={"entities": entities_cs, "relationships": rels_cs},
        physical_mapping={"entities": entities_pm, "relationships": rels_pm},
        metadata={"provider": "owl_turtle_import"},
        source=MappingSource(kind="owl_turtle"),
    )


def _to_xsd_type(t: str) -> str:
    return {
        "string": "xsd:string",
        "integer": "xsd:integer",
        "int": "xsd:integer",
        "number": "xsd:decimal",
        "float": "xsd:decimal",
        "double": "xsd:double",
        "boolean": "xsd:boolean",
        "date": "xsd:date",
        "datetime": "xsd:dateTime",
    }.get(t.lower(), "xsd:string")


#: XSD local name (no ``xsd:`` prefix, no namespace URI) -> our simple type
#: string. The one source of truth for the xsd-to-simple direction, shared by
#: :func:`_from_xsd_type` (strips an ``xsd:`` prefix) and
#: :func:`owl_rdflib._xsd_to_simple` (strips a full XMLSchema URI down to the
#: same local name) -- so a type the OWL-import path recognizes is also
#: recognized round-tripping our own convention, and vice versa.
_XSD_LOCAL_TO_SIMPLE: dict[str, str] = {
    "string": "string",
    "integer": "integer",
    "int": "integer",
    "decimal": "number",
    "double": "number",
    "float": "number",
    "boolean": "boolean",
    "date": "date",
    "dateTime": "datetime",
}


def _from_xsd_type(t: str) -> str:
    return _XSD_LOCAL_TO_SIMPLE.get(t.split(":", 1)[-1], "string")
