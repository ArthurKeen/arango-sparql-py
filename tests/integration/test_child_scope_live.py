"""Shifted dates (#337) and typed constant subjects (#338) in nested scopes,
on a real ArangoDB.

``tests/translate/test_child_scope_state.py`` pins which comparison and which
collections the AQL uses; this checks the answers against pyoxigraph's. Gated
like the rest of the integration suite (``RUN_INTEGRATION=1``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any

import pytest

from arango_sparql.api import translate
from arango_sparql.translate.resolver import SchemaResolver
from tests.integration.conftest import (
    DEFAULT_ARANGO_DB,
    DEFAULT_ARANGO_PASSWORD,
    DEFAULT_ARANGO_URL,
    DEFAULT_ARANGO_USER,
    arangodb_reachable,
    ensure_test_database,
    integration_enabled,
    try_boot_arangodb_via_compose,
)

pytestmark = pytest.mark.integration

oxi = pytest.importorskip("pyoxigraph", reason="pyoxigraph is the ground truth for these tests")

_EX = "http://ex.org/"
_XSD = "http://www.w3.org/2001/XMLSchema#"
_EVENTS, _COMPANIES, _TRIPLES, _DEFAULT = (
    "ChildScopeEvents",
    "ChildScopeCompanies",
    "ChildScopeTriples",
    "ChildScopeDefault",
)
_TTL = f"""
@prefix : <{_EX}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix phys: <https://arango.solutions/phys#> .
:Event a owl:Class ; phys:collectionName "{_EVENTS}" .
:Company a owl:Class ; phys:collectionName "{_COMPANIES}" .
:start a owl:DatatypeProperty ; rdfs:domain :Event .
:end a owl:DatatypeProperty ; rdfs:domain :Event .
:label a owl:DatatypeProperty ; rdfs:domain :Event .
:name a owl:DatatypeProperty .
"""
_MIXED_TTL = _TTL + f':Person a owl:Class ; phys:collectionName "{_TRIPLES}" ; phys:mappingStyle "RPT" .\n'

# ``start`` - one day against ``end``, in zones whose strings order the other
# way round: "early" ends before it (kept), "late" after it (dropped).
# Subtracted, because pyoxigraph can leave a ``dateTime + duration`` unbound
# (``docs/architecture/ldbc_benchmark_plan.md``, Risks).
_EVENT_DOCS = [
    {
        "_key": "early",
        "_uri": f"{_EX}early",
        "start": "2020-06-16T23:00:00Z",
        "end": "2020-06-16T00:30:00+02:00",
        "label": "l",
    },
    {
        "_key": "late",
        "_uri": f"{_EX}late",
        "start": "2020-06-16T23:30:00+02:00",
        "end": "2020-06-15T22:00:00Z",
        "label": "l",
    },
]
_COMPANY_DOCS = [{"_key": "x", "_uri": f"{_EX}x", "name": "Acme"}]
_RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
_TRIPLE_ROWS = [
    {"subject_uri": f"{_EX}p", "predicate": _RDF_TYPE, "object_uri": f"{_EX}Person"},
    {"subject_uri": f"{_EX}p", "predicate": f"{_EX}name", "object_value": "Ann"},
]
_DATA = (
    "".join(
        f"<{d['_uri']}> a <{_EX}Event> ; "
        f'<{_EX}start> "{d["start"]}"^^<{_XSD}dateTime> ; '
        f'<{_EX}end> "{d["end"]}"^^<{_XSD}dateTime> ; '
        f'<{_EX}label> "{d["label"]}" .\n'
        for d in _EVENT_DOCS
    )
    + f'<{_EX}x> a <{_EX}Company> ; <{_EX}name> "Acme" .\n<{_EX}p> a <{_EX}Person> ; <{_EX}name> "Ann" .\n'
)
_PREFIX = f"PREFIX : <{_EX}> PREFIX xsd: <{_XSD}> "
_DAY = '"P1D"^^xsd:dayTimeDuration'
_SHIFT = f"?e a :Event ; :start ?s . BIND(?s - {_DAY} AS ?x)"


@pytest.fixture(scope="module")
def db() -> Iterator[Any]:
    if not integration_enabled():
        pytest.skip("set RUN_INTEGRATION=1 to enable integration tests")
    if not arangodb_reachable() and not try_boot_arangodb_via_compose():
        pytest.skip(f"ArangoDB at {DEFAULT_ARANGO_URL} is unreachable and could not be booted")
    from arango import ArangoClient

    ensure_test_database()
    handle = ArangoClient(hosts=DEFAULT_ARANGO_URL).db(
        DEFAULT_ARANGO_DB, username=DEFAULT_ARANGO_USER, password=DEFAULT_ARANGO_PASSWORD
    )
    contents: dict[str, list[dict[str, Any]]] = {
        _EVENTS: _EVENT_DOCS,
        _COMPANIES: _COMPANY_DOCS,
        _TRIPLES: _TRIPLE_ROWS,
        _DEFAULT: [],
    }
    for name, docs in contents.items():
        if handle.has_collection(name):
            handle.delete_collection(name)
        handle.create_collection(name).insert_many(docs)
    yield handle
    for name in contents:
        handle.delete_collection(name)


def _rows(db: Any, body: str, ontology: str) -> list[dict[str, Any]]:
    resolver = SchemaResolver.from_turtle(ontology, default_collection=_DEFAULT)
    result = translate(_PREFIX + body, resolver=resolver)
    return [
        {k: v for k, v in row.items() if v is not None}
        for row in db.aql.execute(result.aql, bind_vars=result.bind_vars)
    ]


def _bag(rows: list[dict[str, Any]]) -> Counter[frozenset[tuple[str, str]]]:
    return Counter(frozenset((k, str(v)) for k, v in row.items()) for row in rows)


def _oxi_rows(body: str) -> list[dict[str, Any]]:
    store = oxi.Store()
    store.load(_DATA.encode(), format=oxi.RdfFormat.TURTLE)
    solutions = store.query(_PREFIX + body)
    names = [v.value for v in solutions.variables]
    return [{n: s[n].value for n in names if s[n] is not None} for s in solutions]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(f"SELECT ?e {{ {_SHIFT} ?e :end ?y FILTER(?y < ?x) }}", id="same-scope"),
        pytest.param(
            f"SELECT ?e {{ {_SHIFT} FILTER EXISTS {{ ?e :end ?y FILTER(?y < ?x) }} }}", id="into-exists"
        ),
        pytest.param(
            f"SELECT ?e ?f {{ {_SHIFT} OPTIONAL {{ ?f a :Event ; :end ?y FILTER(?y < ?x) }} }}",
            id="into-optional",
        ),
        pytest.param(
            f'SELECT ?e {{ {{ {_SHIFT} }} UNION {{ ?e a :Event ; :label "none" ; :end ?s '
            f"BIND(?s - {_DAY} AS ?x) }} ?e :end ?y FILTER(?y < ?x) }}",
            id="out-of-union",
        ),
        pytest.param(
            f"SELECT ?e {{ {{ SELECT ?e ?x {{ {_SHIFT} }} }} ?e :end ?y FILTER(?y < ?x) }}",
            id="out-of-sub-select",
        ),
        pytest.param(
            f"SELECT ?e {{ ?e a :Event ; :end ?y OPTIONAL {{ ?e :start ?s BIND(?s - {_DAY} AS ?x) }} "
            f"FILTER(?y < ?x) }}",
            id="out-of-optional",
        ),
    ],
)
def test_a_shifted_date_compares_by_instant_across_scopes(db: Any, body: str) -> None:
    expected = _oxi_rows(body)
    assert expected, "the reference answer must not be empty"
    assert _bag(_rows(db, body, _TTL)) == _bag(expected)


def test_a_union_variable_one_arm_binds_to_a_label_still_equals_it(db: Any) -> None:
    body = f'SELECT ?e {{ {{ {_SHIFT} }} UNION {{ ?e a :Event ; :label ?x }} FILTER(?x = "l") }}'
    assert _bag(_rows(db, body, _TTL)) == _bag([{"e": f"{_EX}early"}, {"e": f"{_EX}late"}])


@pytest.mark.parametrize(
    "nested",
    [
        "{{ {x} :name ?n }} UNION {{ {x} :nick ?n }}",
        "OPTIONAL {{ {x} :name ?n }}",
        "FILTER EXISTS {{ {x} :name ?n }}",
        "{{ SELECT ?n {{ {x} :name ?n }} }}",
        "OPTIONAL {{ {{ {x} :name ?n }} UNION {{ {x} :nick ?n }} }}",
    ],
    ids=["union", "optional", "exists", "sub-select", "union-in-optional"],
)
@pytest.mark.parametrize(
    ("subject", "cls", "ontology"),
    [("x", "Company", _TTL), ("p", "Person", _MIXED_TTL)],
    ids=["document", "triples-table"],
)
def test_a_typed_constant_keeps_its_values_in_a_nested_scope(
    db: Any, subject: str, cls: str, ontology: str, nested: str
) -> None:
    iri = f"<{_EX}{subject}>"
    shown = "?t" if nested.startswith("FILTER") else "?t ?n"  # an EXISTS binds nothing outside it
    body = f"SELECT {shown} {{ {iri} a :{cls} . BIND(1 AS ?t) {nested.format(x=iri)} }}"
    expected = _oxi_rows(body)
    assert expected, "the reference answer must not be empty"
    assert _bag(_rows(db, body, ontology)) == _bag(expected)
