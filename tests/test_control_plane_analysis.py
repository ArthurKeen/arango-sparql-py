"""Under a control plane a project whose analysis shows tenants is not queried without a mapping (PRD §8.7, #335).

Every user there reads with the deployment's own database credential. With no
mapping from the project, only an analysis can show that no tenants share the
database, so there is no answer until there is one, and none if it shows them.
"""

from __future__ import annotations

import types
from typing import Any

import pytest

from arango_sparql.nl2sparql.client import LLMResponse, ScriptedLLMClient
from arango_sparql.service import app, schema_warm
from arango_sparql.service.routes import schema as schema_routes
from arango_sparql.service.routes.nl import _llm_client_factory
from arango_sparql.service.security import _sessions
from arango_sparql.translate.mapping import MappingBundle, mapping_from_wire_dict
from tests.test_control_plane_mode import (  # noqa: F401 — pytest fixtures
    LIBRARY_MAPPING,
    _bearer,
    _FakeDb,
    client,
    governed,
)
from tests.test_control_plane_tenant import LIB, SCOPED, TRANSLATES

# Imported fixtures are requested by name.
# ruff: noqa: F811

QUERY = f"PREFIX : <{LIB}> SELECT ?m WHERE {{ ?m a :Member }}"
ONTOLOGY = f"""
@prefix : <{LIB}> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix phys: <https://arango.solutions/phys#> .
:Member a owl:Class ; phys:collectionName "members" .
"""

#: The analyzer's marking (0.23.0) of a database with a ``Tenant`` class.
MARKED: dict[str, dict[str, Any]] = {
    "Tenant": {"role": "tenant_root"},
    "Member": {"role": "tenant_scoped", "tenantEntity": "Tenant", "tenantField": "tenant_id"},
    "Invoice": {"role": "tenant_scoped", "tenantEntity": "Tenant"},
    "Country": {"role": "global"},
}


def _analysis(*scoped: str, kind: str = "analyzer", report: Any = None) -> MappingBundle:
    """An analysis of members (and whatever *scoped* names) with those entities marked."""
    entities: dict[str, Any] = {
        name: {"style": "COLLECTION", "collectionName": f"{name.lower()}s"} for name in {"Member", *scoped}
    }
    for name in scoped:
        entities[name]["tenantScope"] = MARKED[name]
    return mapping_from_wire_dict(
        {
            "conceptualSchema": {"entities": [], "relationships": []},
            "physicalMapping": {"entities": entities, "relationships": {}},
            "metadata": {"tenantScopeReport": report} if report else {},
            "owl_turtle": ONTOLOGY,
            "source": {"kind": kind},
        }
    )


@pytest.fixture
def analysed(governed: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Sets what the project's database analyses to; ``None`` leaves it unanalysed.
    Background analyses are recorded in ``warms`` and do not finish."""
    monkeypatch.setattr(_FakeDb, "explain", lambda self, q, bind_vars=None, **k: {}, raising=False)
    ran: list[Any] = []
    monkeypatch.setattr(_FakeDb, "execute", lambda self, *a, **k: ran.append(a) or iter([]))
    warms: list[str] = []
    monkeypatch.setattr(schema_warm, "_start_thread", lambda target, name: warms.append(name))
    monkeypatch.setattr(schema_routes, "analyzer_available", lambda: True)
    answer = LLMResponse(content=QUERY, prompt_tokens=1, completion_tokens=1, total_tokens=2)
    app.dependency_overrides[_llm_client_factory] = lambda: ScriptedLLMClient([answer] * 2, latency_ms=0)
    schema_routes._reset_cache()
    schema_warm._reset_for_tests()

    def use(bundle: MappingBundle | None) -> None:
        schema_routes._reset_cache()
        if bundle is not None:
            schema_routes._resolve_schema_cache().put("library", bundle)

    yield types.SimpleNamespace(use=use, ran=ran, warms=warms, plane=governed)
    app.dependency_overrides.pop(_llm_client_factory, None)
    schema_routes._reset_cache()
    schema_warm._reset_for_tests()


ROUTES = [*TRANSLATES, "/sparql"]


def _ask(client: Any, route: str, **body: Any) -> Any:
    headers = _bearer("tok-alice")
    if route == "/sparql":
        return client.get("/sparql", params={"query": QUERY}, headers=headers)
    asked = {"nl": "who are the members"} if route.startswith("/nl") else {"sparql": QUERY}
    return client.post(route, json={**asked, "ontology_ttl": ONTOLOGY, **body}, headers=headers)


def _code(r: Any) -> str:
    body = r.json()
    return str((body.get("detail") if isinstance(body.get("detail"), dict) else body)["code"])


@pytest.mark.parametrize("route", ROUTES)
def test_an_analysis_that_shows_tenants_refuses_every_query_route(analysed, client, route) -> None:
    analysed.use(_analysis("Tenant", "Member"))
    r = _ask(client, route)
    assert r.status_code == 403, r.text
    assert _code(r) == "E_PROJECT_MAPPING_REQUIRED"
    assert "phys:tenantField" in r.text
    assert analysed.ran == []


@pytest.mark.parametrize("route", ROUTES)
def test_an_analysis_that_shows_none_is_queried(analysed, client, route) -> None:
    analysed.use(_analysis())
    r = _ask(client, route)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("scoped", MARKED)
def test_any_marked_class_is_evidence(analysed, client, scoped) -> None:
    """A class with no tenant field, or a global one, is marked only when a tenant class was found."""
    analysed.use(_analysis(scoped))
    assert _ask(client, "/execute").status_code == 403


def test_the_analyzers_report_alone_is_evidence(analysed, client) -> None:
    analysed.use(_analysis(report={"tenantEntity": "Tenant", "denormScopedCount": 0}))
    assert _ask(client, "/execute").status_code == 403


@pytest.mark.parametrize("route", ROUTES)
def test_no_query_before_the_analysis(analysed, client, route) -> None:
    """Not answered in the request's own ontology, which could name any collection."""
    analysed.use(None)
    r = _ask(client, route)
    assert r.status_code == 503, r.text
    assert _code(r) == "E_SCHEMA_UNAVAILABLE"
    assert r.headers["retry-after"] == "30"
    assert "being analyzed in the background" in r.text
    assert analysed.ran == []
    assert len(analysed.warms) == 1


@pytest.mark.parametrize("route", ["/execute", "/sparql"])
def test_a_failed_analysis_is_not_evidence(analysed, client, monkeypatch, route) -> None:
    def fail(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("scan failed")

    monkeypatch.setattr(schema_routes, "_read_or_warm", fail)
    r = _ask(client, route)
    assert r.status_code == 503, r.text
    assert _code(r) == "E_SCHEMA_UNAVAILABLE"
    assert analysed.ran == []


def test_a_heuristic_schema_is_analysed_again(analysed, client) -> None:
    analysed.use(_analysis(kind="heuristic"))
    r = _ask(client, "/execute")
    assert r.status_code == 503, r.text
    assert _ask(client, "/execute").status_code == 503
    assert len(analysed.warms) == 1, "one analysis, however often the client asks"
    assert analysed.ran == []


def test_without_the_analyzer_a_mapping_is_needed(analysed, client, monkeypatch) -> None:
    monkeypatch.setattr(schema_routes, "analyzer_available", lambda: False)
    analysed.use(_analysis(kind="heuristic"))
    r = _ask(client, "/execute")
    assert r.status_code == 403, r.text
    assert _code(r) == "E_PROJECT_MAPPING_REQUIRED"
    assert analysed.warms == []


@pytest.mark.parametrize(
    "method,path",
    [("GET", "/schema/introspect"), ("GET", "/schema/owl"), ("POST", "/schema/force-reacquire")],
)
def test_the_heuristic_strategy_is_refused(analysed, client, method, path) -> None:
    """One user's heuristic run would replace the schema every session is served."""
    analysed.use(_analysis("Tenant"))
    r = client.request(method, f"{path}?strategy=heuristic&force=true", headers=_bearer("tok-alice"))
    assert r.status_code == 403, r.text
    assert _code(r) == "E_SCHEMA_STRATEGY_REFUSED"
    assert _ask(client, "/execute").status_code == 403


def test_a_graph_without_the_tenant_class_is_still_refused(analysed, client, monkeypatch) -> None:
    analysed.use(_analysis("Tenant"))
    members_only = types.SimpleNamespace(vertex_collections=lambda: ["members"], edge_definitions=lambda: [])
    monkeypatch.setattr(_FakeDb, "graph", lambda self, name: members_only, raising=False)
    client.get("/graphs", headers=_bearer("tok-alice"))
    (session,) = _sessions.values()
    session.graph_name = "members-only"
    bundle, _, _ = schema_routes._session_schema(session, strategy="auto")
    assert bundle is not None and set(bundle.entities()) == {"Member"}, "the graph really is scoped"
    assert _ask(client, "/execute").status_code == 403


@pytest.mark.parametrize("mapping", [SCOPED, LIBRARY_MAPPING], ids=["tenant field", "none"])
def test_a_project_mapping_decides_instead(analysed, client, mapping) -> None:
    """With a tenant field or without: a person has said whose the rows are."""
    analysed.plane.mappings["library"] = mapping
    analysed.use(_analysis("Tenant", "Member"))
    lib = LIB if mapping is SCOPED else "https://example.org/library#"
    query = f"SELECT ?m WHERE {{ ?m a <{lib}Member> }}"
    r = client.post("/translate", json={"sparql": query}, headers=_bearer("tok-alice"))
    assert r.status_code == 200, r.text
    assert (".org ==" in r.json()["aql"]) == (mapping is SCOPED)


def test_the_schema_can_still_be_browsed(analysed, client) -> None:
    analysed.use(_analysis("Tenant", "Member"))
    r = client.get("/schema/introspect", headers=_bearer("tok-alice"))
    assert r.status_code == 200, r.text


def test_off_a_control_plane_nothing_is_refused(monkeypatch) -> None:
    from arango_sparql.service.analysed_tenants import rests_on_analysis

    monkeypatch.delenv("CONTROL_PLANE_URL", raising=False)
    assert not rests_on_analysis(types.SimpleNamespace(project_mapping=None))
    assert schema_routes._strategy_or_422("heuristic") == "heuristic"
