"""The analyzer's nested ``tenantScope`` filters a class when the caller names a tenant (PRD §6.5.1, #335)."""

from __future__ import annotations

from typing import Any

import pytest

from arango_sparql.api import translate
from arango_sparql.translate.mapping import MappingBundle, mapping_from_wire_dict
from arango_sparql.translate.resolver import SchemaResolver
from arango_sparql.translate.tenant_inference import NOT_FILTERED, apply_inferred_tenants

NS = "http://arangodb.com/schema/hybrid#"
PHYS = "http://arangodb.com/schema/physical#"
HEAD = f"@prefix : <{NS}> . @prefix owl: <http://www.w3.org/2002/07/owl#> . @prefix phys: <{PHYS}> .\n"
SCOPED = {"role": "tenant_scoped", "tenantEntity": "Tenant", "tenantField": "tenant_id"}


def _entity(collection: str, scope: dict[str, Any] | None, **spec: Any) -> dict[str, Any]:
    marked = {"tenantScope": scope} if scope else {}
    return {"style": "COLLECTION", "collectionName": collection, **marked, **spec}


ENTITIES: dict[str, dict[str, Any]] = {
    "Tenant": _entity("tenants", {"role": "tenant_root"}),
    "Member": _entity("members", SCOPED),
    "Invoice": _entity("invoices", {"role": "tenant_scoped", "tenantEntity": "Tenant"}),
    "Country": _entity("countries", {"role": "global"}),
}


def _bundle(entities: dict[str, dict[str, Any]], owl: str | None = None) -> MappingBundle:
    return mapping_from_wire_dict(
        {
            "physicalMapping": {"entities": entities, "relationships": {}},
            "owl_turtle": owl,
            "source": {"kind": "analyzer"},
        }
    )


def _owl(entities: dict[str, dict[str, Any]]) -> str:
    """As the analyzer exports it: the collection and label, and no tenant field."""
    lines = []
    for name, spec in entities.items():
        label = (
            f' ; phys:typeField "type" ; phys:typeValue "{spec["typeValue"]}"' if "typeValue" in spec else ""
        )
        lines.append(f':{name} a owl:Class ; phys:collectionName "{spec["collectionName"]}"{label} .')
    return HEAD + "\n".join(lines)


def _run(cls: str, tenant: str | None, *, entities: Any = None, owl: str | None = None) -> Any:
    entities = entities or ENTITIES
    bundle = _bundle(entities, owl or _owl(entities))
    resolver = SchemaResolver.from_mapping_bundle(bundle)
    apply_inferred_tenants(resolver, bundle, tenant)
    return translate(f"SELECT ?x WHERE {{ ?x a <{NS}{cls}> }}", resolver=resolver, tenant_id=tenant)


def _warned(result: Any) -> list[str]:
    return [w["iri"] for w in result.schema_warnings if w["code"] == NOT_FILTERED]


def test_a_named_tenant_filters_the_class() -> None:
    result = _run("Member", "acme")
    assert "FILTER doc1.tenant_id == @" in result.aql
    assert "acme" in result.bind_vars.values()
    assert _warned(result) == []


def test_without_a_tenant_the_class_is_read_with_an_advisory() -> None:
    result = _run("Member", None)
    assert "tenant_id" not in result.aql
    assert _warned(result) == [f"{NS}Member"]


def test_a_class_with_no_tenant_field_says_it_was_not_filtered() -> None:
    result = _run("Invoice", "acme")
    assert "acme" not in result.bind_vars.values()
    assert _warned(result) == [f"{NS}Invoice"]
    assert _warned(_run("Invoice", None)) == [], "said only to a caller who named a tenant"


@pytest.mark.parametrize("cls", ["Tenant", "Country"])
@pytest.mark.parametrize("tenant", ["acme", None])
def test_other_classes_are_neither_filtered_nor_warned_about(cls: str, tenant: str | None) -> None:
    result = _run(cls, tenant)
    assert "acme" not in result.bind_vars.values()
    assert _warned(result) == []


@pytest.mark.parametrize(
    "location,expected",
    [
        ({"field": "TENANT_ID"}, "doc1.TENANT_ID =="),
        ({"path": ["TENANT_ID"]}, "doc1.TENANT_ID =="),
        ({}, "doc1.tenant_id =="),
    ],
)
def test_the_filter_tests_the_stored_attribute(location: dict[str, Any], expected: str) -> None:
    entities = {"Member": _entity("members", SCOPED, properties={"tenant_id": location})}
    assert expected in _run("Member", "acme", entities=entities).aql


def test_a_tenant_nested_in_an_object_is_not_filtered_and_says_so() -> None:
    entities = {"Member": _entity("members", SCOPED, properties={"tenant_id": {"path": ["org", "id"]}})}
    result = _run("Member", "acme", entities=entities)
    assert "acme" not in result.bind_vars.values()
    assert _warned(result) == [f"{NS}Member"]


def test_another_class_on_the_same_collection_is_held_to_the_tenant() -> None:
    owl = HEAD + ':Zed a owl:Class ; phys:collectionName "members" .'
    assert ".tenant_id ==" in _run("Zed", "acme", owl=owl).aql


def test_a_class_named_as_the_collection_is_held_to_the_tenant() -> None:
    assert ".tenant_id ==" in _run("members", "acme", owl=HEAD + ":members a owl:Class .").aql


SHARED = {
    "Person": _entity("nodes", SCOPED, style="LABEL", typeField="type", typeValue="person"),
    "Place": _entity("nodes", {"role": "global"}, style="LABEL", typeField="type", typeValue="place"),
}


def test_a_shared_collection_is_filtered_by_label() -> None:
    assert ".tenant_id ==" in _run("Person", "acme", entities=SHARED).aql
    assert "tenant_id" not in _run("Place", "acme", entities=SHARED).aql


def test_a_class_covering_scoped_and_other_documents_says_it_is_not_filtered() -> None:
    result = _run(
        "Node", "acme", entities=SHARED, owl=HEAD + ':Node a owl:Class ; phys:collectionName "nodes" .'
    )
    assert "tenant_id" not in result.aql
    assert _warned(result) == [f"{NS}Node"]


def test_a_declared_tenant_field_decides_alone() -> None:
    owl = HEAD + (
        ':Doc a owl:Class ; phys:collectionName "docs" ; phys:tenantField "org" .\n'
        ':Member a owl:Class ; phys:collectionName "members" .'
    )
    result = _run("Member", "acme", owl=owl)
    assert "tenant_id" not in result.aql and _warned(result) == []


def test_a_reused_resolver_reports_the_advisory_each_time() -> None:
    bundle = _bundle(ENTITIES, _owl(ENTITIES))
    resolver = SchemaResolver.from_mapping_bundle(bundle)
    apply_inferred_tenants(resolver, bundle, None)
    query = f"SELECT ?x WHERE {{ ?x a <{NS}Member> }}"
    assert [_warned(translate(query, resolver=resolver)) for _ in range(2)] == [[f"{NS}Member"]] * 2


def test_the_analyzers_own_marking_and_export_are_filtered() -> None:
    """The real shapes, so a change of either in the analyzer is noticed here."""
    enrichment = pytest.importorskip("schema_analyzer.enrichment")
    from schema_analyzer import export_mapping
    from schema_analyzer.owl_export import export_conceptual_model_as_owl_turtle

    names = {"Tenant": ["name"], "Member": ["name", "tenant_id"]}
    model: dict[str, Any] = {
        "conceptualSchema": {
            "entities": [
                {"name": n, "labels": [n], "properties": [{"name": p} for p in ps]} for n, ps in names.items()
            ],
            "relationships": [],
            "properties": [],
        },
        "physicalMapping": {
            "entities": {
                n: {
                    "style": "COLLECTION",
                    "collectionName": f"{n.lower()}s",
                    "properties": {p: {"field": p} for p in ps},
                }
                for n, ps in names.items()
            },
            "relationships": {},
        },
        "metadata": {},
    }
    enrichment._apply_tenant_scope(model)
    exported = export_mapping(model, target="cypher")
    bundle = mapping_from_wire_dict(
        {
            "conceptualSchema": exported["conceptualSchema"],
            "physicalMapping": exported["physicalMapping"],
            "owl_turtle": export_conceptual_model_as_owl_turtle(model),
            "source": {"kind": "analyzer"},
        }
    )
    resolver = SchemaResolver.from_mapping_bundle(bundle)
    apply_inferred_tenants(resolver, bundle, "acme")
    result = translate(f"SELECT ?x WHERE {{ ?x a <{NS}Member> }}", resolver=resolver, tenant_id="acme")
    assert ".tenant_id ==" in result.aql
