"""Watchlist, alerts, settings, the plate list, notifications, and data deletion."""
from __future__ import annotations

import csv
import io
import os
import tempfile
import time

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from ..formats import region_choices
from ..registry import CsvRegistry
from .deps import json_body, read_limited, services

router = APIRouter()


@router.get("/api/watchlist")
def watchlist(request: Request):
    return services(request).store.list_watch()


@router.post("/api/watchlist")
async def add_watch(request: Request):
    svc = services(request)
    body = await json_body(request)
    pattern = "".join(ch for ch in str(body.get("pattern", "")).upper() if ch.isalnum() or ch in "*?")
    if not pattern or pattern.strip("*?") == "":
        raise HTTPException(400, "Enter a plate or a pattern with at least one letter or digit.")
    wid = svc.store.add_watch(pattern, str(body.get("label", ""))[:80], bool(body.get("fuzzy", True)))
    return next(w for w in svc.store.list_watch() if w["id"] == wid)


@router.patch("/api/watchlist/{watch_id}")
async def patch_watch(request: Request, watch_id: int):
    svc = services(request)
    body = await json_body(request)
    svc.store.update_watch(watch_id, **{k: body[k] for k in ("label", "fuzzy", "active") if k in body})
    w = next((w for w in svc.store.list_watch() if w["id"] == watch_id), None)
    if w is None:
        raise HTTPException(404, "No such rule.")
    return w


@router.delete("/api/watchlist/{watch_id}")
def delete_watch(request: Request, watch_id: int):
    if not services(request).store.delete_watch(watch_id):
        raise HTTPException(404, "No such rule.")
    return {"ok": True}


@router.get("/api/alerts")
def alerts(request: Request, open: bool = False, limit: int = 100):
    return services(request).store.list_alerts(unacked_only=open, limit=min(500, limit))


@router.post("/api/alerts/ack")
async def ack(request: Request):
    body = await json_body(request) if await request.body() else {}
    n = services(request).store.ack_alert(body.get("id"))
    services(request).bus.publish("alerts.ack", {"id": body.get("id")})
    return {"acked": n}


def _dir_bytes(path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _settings_payload(svc) -> dict:
    db = svc.store.path
    db_bytes = sum(p.stat().st_size for p in db.parent.glob(db.name + "*") if p.exists())
    return {"settings": svc.settings(), "regions": region_choices(),
            "vehicle_lookup": {"provider": type(svc.vehicle_lookup).__name__ if svc.vehicle_lookup else None},
            "storage": {"db_bytes": db_bytes, "media_bytes": _dir_bytes(svc.store.media_dir),
                        "events": svc.store.search(limit=1)[1]}}


@router.get("/api/settings")
def get_settings(request: Request):
    return _settings_payload(services(request))


@router.patch("/api/settings")
async def patch_settings(request: Request):
    svc = services(request)
    try:
        svc.update_settings(await json_body(request))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    svc.bus.publish("settings", {})
    return _settings_payload(svc)


@router.delete("/api/data")
def delete_data(request: Request):
    svc = services(request)
    svc.store.delete_all()
    svc.paths.media.mkdir(parents=True, exist_ok=True)  # /media is served from it
    svc.bus.publish("data.cleared", {})
    return {"ok": True}


@router.get("/api/list")
def plate_list(request: Request):
    reg = services(request).registry
    if reg is None:
        return {"count": 0, "sample": []}
    return {"count": len(reg), "sample": [r.to_dict() for r in list(reg.records())[:5]]}


@router.post("/api/list")
async def replace_list(request: Request, file: UploadFile = File(...)):
    svc = services(request)
    data = await read_limited(file, 20 * 1024 * 1024)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "The list must be a UTF-8 CSV file.")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or not {"id", "plate", "special_code"} <= set(rows[0].keys()):
        raise HTTPException(400, "The CSV needs the columns id, plate, special_code.")
    target = svc.paths.plates_csv
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".csv")
    try:
        with os.fdopen(fd, "w", newline="") as f:
            f.write(text)
        # Load it before it replaces the old list: a file the registry can't read would
        # otherwise also stop the next startup.
        CsvRegistry(tmp)
    except Exception as e:
        os.unlink(tmp)
        raise HTTPException(400, f"Could not read the list: every row needs an id, a plate and a "
                                 f"special_code ({type(e).__name__}).")
    os.replace(tmp, target)
    svc.reload_registry()
    svc.bus.publish("list", {"count": len(svc.registry)})
    return {"count": len(svc.registry), "sample": [r.to_dict() for r in list(svc.registry.records())[:5]]}


@router.post("/api/notify/test")
def notify_test(request: Request):
    svc = services(request)
    payload = {"test": True, "time": time.time()}
    web = svc.alerts.webhook.send_sync("platescan test", "If you can read this, alerts reach you.", payload) \
        if svc.alerts.webhook.enabled() else None
    mac = False
    for n in svc.alerts.notifiers:
        if n.enabled():
            n.send("platescan test", "If you can read this, alerts reach you.", payload)
            mac = True
    svc.bus.publish("alert", {"test": True, "label": "Test alert", "event": {"display": "TEST-123", "plate": "TEST123"}})
    return {"webhook": list(web) if web else None, "macos": mac}
