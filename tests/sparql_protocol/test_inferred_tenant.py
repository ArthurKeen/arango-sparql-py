"""Every route that translates applies the tenant fields an analysis found (PRD §6.5.1, #335)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from arango_sparql.nl2sparql.client import LLMResponse, ScriptedLLMClient
from arango_sparql.service import app
from arango_sparql.service.mapping import with_inferred_tenants
from arango_sparql.service.routes import schema as _schema
from arango_sparql.service.routes.nl import _llm_client_factory
from arango_sparql.translate.mapping import MappingBundle, mapping_from_wire_dict
from arango_sparql.translate.resolver import SchemaResolver

from .conftest import _FakeAql, set_aql_rows
from .test_tenant import _last_call

ONTOLOGY = """
@prefix : <http://ex.org/> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix phys: <http://arangodb.com/schema/physical#> .
:Member a owl:Class ; phys:collectionName "members" .
"""
QUERY = "SELECT ?m WHERE { ?m a <http://ex.org/Member> }"
RPC = ["/translate", "/explain", "/execute", "/profile", "/nl-translate", "/nl-explain", "/nl-execute"]


def _analysis() -> MappingBundle:
    scope = {"role": "tenant_scoped", "tenantEntity": "Tenant", "tenantField": "tenant_id"}
    member = {"style": "COLLECTION", "collectionName": "members", "tenantScope": scope}
    return mapping_from_wire_dict(
        {
            "physicalMapping": {"entities": {"Member": member}, "relationships": {}},
            "owl_turtle": ONTOLOGY,
            "source": {"kind": "analyzer"},
        }
    )


@pytest.fixture
def token(session_token: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("ARANGO_SPARQL_DEFAULT_TENANT", raising=False)
    _schema._resolve_schema_cache().put("test_db", _analysis())
    set_aql_rows(session_token, [])
    monkeypatch.setattr(_FakeAql, "explain", lambda self, q, bind_vars=None, **k: {}, raising=False)
    answer = LLMResponse(content=QUERY, prompt_tokens=1, completion_tokens=1, total_tokens=2)
    app.dependency_overrides[_llm_client_factory] = lambda: ScriptedLLMClient([answer] * 2, latency_ms=0)
    yield session_token
    app.dependency_overrides.pop(_llm_client_factory, None)


def _post(client: TestClient, route: str, token: str, **headers: str) -> Any:
    asked = {"nl": "who are the members"} if route.startswith("/nl") else {"sparql": QUERY}
    body = {**asked, "ontology_ttl": ONTOLOGY}
    return client.post(route, json=body, headers={"X-Arango-Session": token, **headers})


@pytest.mark.parametrize("route", RPC)
def test_a_named_tenant_filters_on_every_route(client, token, route) -> None:
    r = _post(client, route, token, **{"X-Tenant-Id": "acme"})
    assert r.status_code == 200, r.text
    assert ".tenant_id ==" in r.json()["aql"]
    assert "acme" in r.json()["bind_vars"].values()


@pytest.mark.parametrize("route", RPC)
def test_no_tenant_is_answered_unfiltered(client, token, route) -> None:
    r = _post(client, route, token)
    assert r.status_code == 200, r.text
    assert "tenant_id" not in r.json()["aql"]


def test_no_tenant_is_reported(client, token) -> None:
    codes = [w["code"] for w in _post(client, "/translate", token).json()["schema_warnings"]]
    assert codes == ["W_SCHEMA_TENANT_NOT_FILTERED"]


def test_the_default_tenant_counts_as_named(client, token, monkeypatch) -> None:
    monkeypatch.setenv("ARANGO_SPARQL_DEFAULT_TENANT", "acme")
    assert "acme" in _post(client, "/translate", token).json()["bind_vars"].values()


@pytest.mark.parametrize("tenant", ["acme", None])
def test_sparql_uses_the_analyzers_own_ontology(client, token, tenant) -> None:
    headers = {"X-Arango-Session": token, **({"X-Tenant-Id": tenant} if tenant else {})}
    r = client.get("/sparql", params={"query": QUERY}, headers=headers)
    assert r.status_code == 200, r.text
    aql, bind_vars = _last_call(token)
    assert (".tenant_id ==" in aql) == (tenant is not None)
    assert ("acme" in bind_vars.values()) == (tenant is not None)


def test_under_a_control_plane_nothing_is_inferred(monkeypatch) -> None:
    monkeypatch.setenv("CONTROL_PLANE_URL", "http://control-plane:8000/api")
    bundle = _analysis()
    resolver = with_inferred_tenants(SchemaResolver.from_mapping_bundle(bundle), bundle, "acme")
    assert resolver.resolve_class("http://ex.org/Member").tenant_field is None
    monkeypatch.delenv("CONTROL_PLANE_URL")
    resolver = with_inferred_tenants(SchemaResolver.from_mapping_bundle(bundle), bundle, "acme")
    assert resolver.resolve_class("http://ex.org/Member").tenant_field == "tenant_id"
