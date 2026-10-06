"""The compliance checklist and jurisdiction rules, for administrators."""
from __future__ import annotations

from fastapi import APIRouter, Request

from .. import compliance
from .deps import ADMIN, services

router = APIRouter(dependencies=[ADMIN])


@router.get("/api/compliance")
def get_compliance(request: Request):
    """{as_of, disclaimer, jurisdiction (the chosen rule or null), blocked, checklist, rules}."""
    svc = services(request)
    state = request.app.state
    return compliance.overview(svc, lan=bool(getattr(state, "lan", False)), https=bool(getattr(state, "https", False)),
                               filevault=getattr(svc, "filevault", compliance.filevault_on))
