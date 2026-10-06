"""The audit log for administrators: browse, export (itself logged), and check the chain."""
from __future__ import annotations

import csv
import io
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ..audit import ACTIONS, HASHED, record, shown
from ..store import csv_cell
from .deps import ADMIN, export_reason, services

router = APIRouter(dependencies=[ADMIN])
MAX_EXPORT = 1_000_000


def _filters(request: Request) -> dict:
    q = request.query_params
    f = {"username": q.get("user") or None, "action": q.get("action") or None, "q": (q.get("q") or "").strip() or None}
    try:
        for k in ("since", "until"):
            f[k] = float(q[k]) if q.get(k) else None
    except ValueError:
        raise HTTPException(400, "since and until are Unix times in seconds.")
    return f


@router.get("/api/audit")
def audit(request: Request, limit: int = 100, offset: int = 0):
    """Newest first: {"items", "total", "actions": {action: words}}. Filters: user, action,
    since, until (Unix seconds), q (text in the target, query, detail or reason)."""
    rows, total = services(request).store.audit_rows(limit=min(500, max(1, limit)), offset=max(0, offset),
                                                     **_filters(request))
    return {"items": [shown(r) for r in rows], "total": total, "actions": ACTIONS}


@router.get("/api/audit.csv")
def audit_csv(request: Request):
    reason = export_reason(request)
    f = _filters(request)
    rows, total = services(request).store.audit_rows(limit=MAX_EXPORT, **f)
    record(request, "audit_export", detail={"reason": reason, "rows": total,
                                            "filters": {k: v for k, v in f.items() if v is not None}})
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = (*HASHED, "prev_hash", "hash")
    w.writerow([*cols, "action_label"])      # the label is not hashed: it is only for reading
    for r in rows:
        w.writerow([*(csv_cell(r[k]) for k in cols), csv_cell(ACTIONS.get(r["action"], r["action"]))])
    stamp = time.strftime("%Y-%m-%d")
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="platescan-audit-{stamp}.csv"'})


@router.get("/api/audit/verify")
def verify(request: Request):
    return services(request).audit.verify()
