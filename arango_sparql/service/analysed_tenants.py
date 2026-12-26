"""Whether an analysis shows tenants, and what a control plane does about it (PRD §8.7, #335).

Under a governance control plane every user reads with the deployment's own
database credential, so what a project may query must not rest on a guess. The
analyzer marks tenants by name (a class called ``Tenant``, fields like
``tenant_id``). That is good evidence that a database holds tenants' rows, but
not enough to filter them by: classes reached only through links carry no
field, the field may name the project's own customers, and a request ontology
can rename a class. So a project whose analysis shows tenants is not queried
until it has a mapping of its own, in which a person has said which rows are
whose (``phys:tenantField``) or, by leaving that out, that all are its own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import HTTPException

from ..translate.mapping import MappingBundle
from . import control_plane

RETRY_AFTER_SECONDS = "30"


def shows_tenants(bundle: MappingBundle) -> bool:
    """Whether the analysis found a tenant class or tenant fields.

    The analyzer classifies every entity (``tenantScope``, even ``global``
    ones) as soon as it finds a tenant class, and none otherwise.
    """
    if (bundle.metadata or {}).get("tenantScopeReport"):
        return True
    return any(
        isinstance(spec, dict) and (spec.get("tenantScope") or spec.get("tenantField"))
        for spec in bundle.entities().values()
    )


def rests_on_analysis(session: Any) -> bool:
    """Whether what *session* may query is decided by an analysis of the
    database: under a control plane, with no mapping from the project."""
    return control_plane.mode() and getattr(session, "project_mapping", None) is None


def not_ready(message: str) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={"error": message, "code": "E_SCHEMA_UNAVAILABLE"},
        headers={"Retry-After": RETRY_AFTER_SECONDS},
    )


def _mapping_required(why: str) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={
            "error": (
                f"{why}, and every user here reads with the same database login. Give the project a "
                "mapping: phys:tenantField on a class keeps its rows to this deployment's tenant, and a "
                "mapping without it says every row may be read in this project."
            ),
            "code": "E_PROJECT_MAPPING_REQUIRED",
        },
    )


def require_no_tenants(
    bundle: MappingBundle | None, *, analyzer_installed: bool, reanalyse: Callable[[], None]
) -> MappingBundle:
    """*bundle*, the analysis of the whole database, if it is evidence that no
    tenants share it; otherwise the refusal.

    Only the analyzer looks for tenants. No analysis yet is a 503, and so is
    one from the heuristic detector, which *reanalyse* then replaces; without
    the analyzer installed nothing can replace it, so that is a 403.
    """
    if bundle is None:
        raise not_ready(
            "The schema for this database is being analyzed in the background, and queries wait for it: "
            "it shows whether several tenants share the database. Retry shortly."
        )
    if shows_tenants(bundle):
        raise _mapping_required("This project's database appears to hold several tenants' rows")
    if getattr(bundle.source, "kind", None) != "analyzer":
        if not analyzer_installed:
            raise _mapping_required(
                "This deployment cannot tell whether several tenants share the project's database "
                "(the schema analyzer is not installed)"
            )
        reanalyse()
        raise not_ready(
            "The schema for this database was built without looking for tenants, and is being analyzed "
            "again. Retry shortly."
        )
    return bundle
