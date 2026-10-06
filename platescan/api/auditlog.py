"""The audit log for administrators: browse, export (itself logged), and check the chain."""
from __future__ import annotations

import csv
import io
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ..audit import ACTIONS, HASHED, record, shown
from ..store import csv_cell
from .deps import ADMIN, export_reason, services

router = APIRouter(dependencies=[ADMIN])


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
    """Every matching row, newest first, streamed a page at a time (no cap, memory-bounded).
    The export is recorded before the first byte, with the number of rows it will hold."""
    reason = export_reason(request)
    f = _filters(request)
    store = services(request).store
    upto, total = store.audit_snapshot(**f)
    record(request, "audit_export", detail={"reason": reason, "rows": total,
                                            "filters": {k: v for k, v in f.items() if v is not None}})
    cols = (*HASHED, "prev_hash", "hash")

    def lines():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([*cols, "action_label"])      # the label is not hashed: it is only for reading
        for n, r in enumerate(store.iter_audit(upto, **f), 1):
            w.writerow([*(csv_cell(r[k]) for k in cols), csv_cell(ACTIONS.get(r["action"], r["action"]))])
            if n % 200 == 0:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    stamp = time.strftime("%Y-%m-%d")
    return StreamingResponse(lines(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="platescan-audit-{stamp}.csv"'})


@router.get("/api/audit/verify")
def verify(request: Request):
    return services(request).audit.verify()
