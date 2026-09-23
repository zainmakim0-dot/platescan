"""History: search, export, per-plate summary, corrections, stats."""
from __future__ import annotations

import csv
import io
import json
import time
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, Response

from .. import formats
from ..alerts import pattern_matches
from ..normalize import clean_plate
from .deps import bool_q, json_body, services

router = APIRouter()
EXPORT_COLS = ["id", "plate", "display", "read", "confidence", "region", "country", "source", "camera_id",
               "first_seen", "last_seen", "dwell", "frames", "direction", "match_kind", "record_id", "special_code",
               "vehicle_type", "vehicle_color", "corrected", "original", "note", "crop_url", "frame_url"]
RANGES = {"24h": (86400, 24), "7d": (7 * 86400, 28), "30d": (30 * 86400, 30)}
MAX_OFFSET = 10**9
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _filters(request: Request) -> dict:
    q = request.query_params
    f = {"q": q.get("q", ""), "lookalike": bool(bool_q(q.get("lookalike"))), "source": q.get("source") or None,
         "listed": bool_q(q.get("listed")), "alerts_only": bool(bool_q(q.get("alerts_only")))}
    try:
        for k in ("since", "until"):
            if q.get(k):
                f[k] = float(q[k])
        if q.get("camera_id"):
            f["camera_id"] = int(q["camera_id"])
    except ValueError:
        raise HTTPException(400, "since and until are Unix times in seconds; camera_id is a number.")
    return f


@router.get("/api/events")
def list_events(request: Request, limit: int = 50, offset: int = 0):
    items, total = services(request).store.search(**_filters(request), limit=min(500, max(1, limit)),
                                                  offset=min(MAX_OFFSET, max(0, offset)))
    return {"items": items, "total": total}


def _csv_cell(v):
    """Blank for None; text that a spreadsheet would run as a formula gets a leading quote."""
    if v is None:
        return ""
    if isinstance(v, str) and v.startswith(FORMULA_START):
        return "'" + v
    return v


@router.get("/api/events.csv", response_class=PlainTextResponse)
def export_csv(request: Request):
    items, _ = services(request).store.search(**_filters(request), limit=100_000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(EXPORT_COLS)
    for e in items:
        w.writerow([_csv_cell(e.get(k)) for k in EXPORT_COLS])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="platescan-events.csv"'})


@router.get("/api/events.jsonl")
def export_jsonl(request: Request):
    items, _ = services(request).store.search(**_filters(request), limit=100_000)
    body = "".join(json.dumps(e, default=str) + "\n" for e in items)
    return Response(body, media_type="application/x-ndjson",
                    headers={"Content-Disposition": 'attachment; filename="platescan-events.jsonl"'})


@router.get("/api/events/{event_id}")
def get_event(request: Request, event_id: int):
    e = services(request).store.get_event(event_id)
    if e is None:
        raise HTTPException(404, "No such event.")
    return e


@router.patch("/api/events/{event_id}")
async def patch_event(request: Request, event_id: int):
    svc = services(request)
    body = await json_body(request)
    if body.get("plate") is not None and not isinstance(body["plate"], str):
        raise HTTPException(400, "plate must be text.")
    return await run_in_threadpool(_patch_event, svc, event_id, body)


def _patch_event(svc, event_id: int, body: dict) -> dict:
    e = svc.store.get_event(event_id)
    if e is None:
        raise HTTPException(404, "No such event.")
    fields: dict = {}
    if "note" in body:
        fields["note"] = "" if body["note"] is None else str(body["note"])[:2000]
    if body.get("plate"):
        key = clean_plate(body["plate"])
        if not key or len(key) > 10:
            raise HTTPException(400, "A plate is 1 to 10 letters or digits.")
        if key != e["plate"]:
            res = formats.resolve(key, (1.0,) * len(key), svc.settings()["home_regions"])
            rec = svc.registry.lookup(key) if svc.registry is not None else None
            fields.update(plate=key, display=rec.plate if rec else res.display, region=res.region, corrected=True,
                          original=e["original"] or e["plate"], record_id=rec.record_id if rec else None,
                          special_code=rec.special_code if rec else None, match_kind="exact" if rec else None)
    svc.store.update_event(event_id, **fields)
    ev = svc.store.get_event(event_id)
    svc.alerts.event(ev, "update")
    if "plate" in fields:
        svc.alerts.check(ev)
    return ev


@router.delete("/api/events/{event_id}")
def delete_event(request: Request, event_id: int):
    if not services(request).store.delete_event(event_id):
        raise HTTPException(404, "No such event.")
    return {"ok": True}


@router.get("/api/plates/{plate}")
def plate(request: Request, plate: str):
    svc = services(request)
    key = clean_plate(plate)
    summary = svc.store.plate_summary(key)
    rec = svc.registry.lookup(key) if svc.registry is not None else None
    if summary is None and rec is None:
        raise HTTPException(404, "Never seen, and not on your list.")
    if summary is None:  # on the list, never seen: the same keys as store.plate_summary
        summary = {"plate": key, "display": rec.plate, "visits": 0, "first_seen": None, "last_seen": None,
                   "avg_dwell": None, "cameras": [], "record_id": rec.record_id, "special_code": rec.special_code,
                   "vehicle_type": None, "vehicle_color": None, "alerts": 0, "events": []}
    summary["record"] = rec.to_dict() if rec else None
    summary["watch"] = [w for w in svc.store.list_watch() if w["active"] and pattern_matches(w["pattern"], key)]
    return summary


@router.get("/api/stats")
def stats(request: Request, range: str = "24h"):
    span, buckets = RANGES.get(range, RANGES["24h"])
    now = time.time()
    return services(request).store.stats(since=now - span, until=now, buckets=buckets)


@router.get("/api/export/corrections.zip")
def corrections(request: Request):
    svc = services(request)
    buf = io.BytesIO()
    labels = io.StringIO()
    w = csv.writer(labels)
    w.writerow(["file", "plate", "original"])
    offset = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        while True:
            items, total = svc.store.search(limit=500, offset=offset)
            for e in items:
                if e["corrected"] and e["crop_path"]:
                    p = svc.store.media_dir / e["crop_path"]
                    if p.exists():
                        name = f"crops/{e['id']}.jpg"
                        z.write(p, name)
                        w.writerow([name, e["plate"], e["original"] or ""])
            offset += 500
            if offset >= total:
                break
        z.writestr("labels.csv", labels.getvalue())
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="platescan-corrections.zip"'})
