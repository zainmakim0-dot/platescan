"""Photo scans and browser-webcam frames."""
from __future__ import annotations

import time

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from ..compliance import blocked_message, is_blocked

from .deps import MAX_IMAGE, OPERATOR, decode_image, read_limited, services

router = APIRouter(dependencies=[OPERATOR])  # scanning saves reads and runs plate lookups


def _scan(svc, img, save: bool) -> dict:
    t0 = time.perf_counter()
    results = svc.photo.analyze(img, "photo")
    ms = round((time.perf_counter() - t0) * 1000, 1)
    saved: dict[int, dict] = {}
    if save and results:
        svc.photo.save(svc.store, results, img, "photo")
        for r in results:
            ev = svc.store.get_event(r.event_id)
            svc.alerts.event(ev, "new")
            r.alerts = svc.alerts.check(ev, r.read.chars, [c["plate"] for c in r.candidates])
            saved[r.event_id] = ev
    plates = [r.to_dict() for r in results]
    for p in plates:  # the saved event's pictures (None when not saved, or images are off)
        ev = saved.get(p["event_id"]) or {}
        p["crop_url"], p["frame_url"] = ev.get("crop_url"), ev.get("frame_url")
    lookup_error = None
    if svc.vehicle_lookup is not None:
        for p in plates:
            try:
                info = svc.vehicle_lookup.lookup(p["plate"])
                p["lookup"] = info.to_dict() if info else None
            except PermissionError as e:
                lookup_error = svc.vehicle_lookup_error = str(e)  # Settings shows it from now on
                svc.vehicle_lookup_refused = svc.vehicle_lookup
                svc.vehicle_lookup = None  # the key or plan is refused: stop asking this session
                break
    h, w = img.shape[:2]
    return {"plates": plates, "ms": ms, "width": w, "height": h, "lookup_error": lookup_error}


@router.post("/api/scan")
async def scan(request: Request, image: UploadFile = File(...), save: bool = False):
    svc = services(request)
    data = await read_limited(image, MAX_IMAGE)
    return await run_in_threadpool(lambda: _scan(svc, decode_image(data), save))


@router.post("/scan")
async def scan_compat(request: Request, image: UploadFile = File(...)):
    """Old endpoint kept for scripts: same as /api/scan without saving."""
    svc = services(request)
    data = await read_limited(image, MAX_IMAGE)
    return await run_in_threadpool(lambda: _scan(svc, decode_image(data), False))


@router.post("/api/live/{session}")
async def live(request: Request, session: str, image: UploadFile = File(...)):
    svc = services(request)
    # The browser/phone live camera is a camera watching a scene, like the cameras page's, so a
    # jurisdiction that bans private plate readers stops it too (same 409 and message). Photo
    # scans above stay allowed: someone choosing to read one plate in a picture is not a reader.
    settings = svc.settings()
    if is_blocked(settings):
        raise HTTPException(409, blocked_message(settings))
    data = await read_limited(image, MAX_IMAGE)
    return await run_in_threadpool(lambda: svc.live.frame(session[:64], decode_image(data)))
