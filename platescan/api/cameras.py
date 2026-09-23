"""Cameras (CRUD, probe, stills, MJPEG) and uploaded video jobs."""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse

from ..cameras import probe_source
from .deps import MAX_VIDEO, json_body, services

router = APIRouter()


ZONE_ERROR = "zone must be [x1, y1, x2, y2] fractions with x1<x2 and y1<y2."


def _clean_config(cfg) -> dict:
    if cfg is not None and not isinstance(cfg, dict):
        raise HTTPException(400, "config must be an object.")
    cfg = dict(cfg or {})
    out = {}
    if cfg.get("zone"):
        try:
            z = [float(v) for v in cfg["zone"]]
        except (TypeError, ValueError):
            raise HTTPException(400, ZONE_ERROR)
        if len(z) != 4 or not (0 <= z[0] < z[2] <= 1 and 0 <= z[1] < z[3] <= 1):
            raise HTTPException(400, ZONE_ERROR)
        out["zone"] = z
    try:
        if cfg.get("min_plate_px") not in (None, ""):
            out["min_plate_px"] = max(0, int(cfg["min_plate_px"]))
        if cfg.get("max_fps") not in (None, ""):
            out["max_fps"] = min(30.0, max(1.0, float(cfg["max_fps"])))
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(400, "min_plate_px and max_fps must be numbers.")
    return out


@router.get("/api/cameras")
def cameras(request: Request):
    return services(request).cameras.states()


@router.post("/api/cameras")
async def add_camera(request: Request):
    svc = services(request)
    body = await json_body(request)
    name, source = str(body.get("name", "")).strip(), str(body.get("source", "")).strip()
    if not name or not source:
        raise HTTPException(400, "A camera needs a name and a source.")
    cam = await run_in_threadpool(svc.cameras.add, name[:60], source, bool(body.get("loop")),
                                  bool(body.get("enabled", True)), _clean_config(body.get("config")))
    return cam


@router.get("/api/cameras/{camera_id}")
def get_camera(request: Request, camera_id: int):
    s = next((c for c in services(request).cameras.states() if c["id"] == camera_id), None)
    if s is None:
        raise HTTPException(404, "No such camera.")
    return s


@router.patch("/api/cameras/{camera_id}")
async def patch_camera(request: Request, camera_id: int):
    svc = services(request)
    body = await json_body(request)
    fields = {k: body[k] for k in ("name", "source", "enabled", "loop") if k in body}
    if "config" in body:
        fields["config"] = _clean_config(body["config"])
    cam = await run_in_threadpool(lambda: svc.cameras.update(camera_id, **fields))
    if cam is None:
        raise HTTPException(404, "No such camera.")
    return cam


@router.delete("/api/cameras/{camera_id}")
async def delete_camera(request: Request, camera_id: int):
    if not await run_in_threadpool(services(request).cameras.remove, camera_id):
        raise HTTPException(404, "No such camera.")
    return {"ok": True}


@router.post("/api/cameras/probe")
async def probe(request: Request):
    body = await json_body(request)
    source = str(body.get("source", "")).strip()
    if not source:
        raise HTTPException(400, "Enter a camera index, a stream URL, or a video file path.")
    return await run_in_threadpool(probe_source, source)


@router.get("/api/cameras/{camera_id}/frame.jpg")
def frame(request: Request, camera_id: int):
    w = services(request).cameras.watcher(camera_id)
    if w is None or w.jpeg() is None:
        raise HTTPException(404, "No frame yet.")
    return Response(w.jpeg(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/api/cameras/{camera_id}/stream.mjpg")
async def mjpeg(request: Request, camera_id: int):
    svc = services(request)
    if svc.cameras.watcher(camera_id) is None:
        raise HTTPException(404, "Camera is not running.")

    async def gen():
        seq = 0
        while not await request.is_disconnected():
            w = svc.cameras.watcher(camera_id)
            if w is None:
                break
            seq, jpg = await run_in_threadpool(w.wait_frame, seq, 1.0)
            if jpg:
                yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpg)).encode() + \
                      b"\r\n\r\n" + jpg + b"\r\n"
            await asyncio.sleep(0)

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@router.get("/api/videos")
def videos(request: Request):
    return services(request).store.list_jobs(limit=50)


@router.post("/api/videos")
async def upload_video(request: Request, video: UploadFile = File(...)):
    svc = services(request)
    svc.paths.uploads.mkdir(parents=True, exist_ok=True)
    name = (video.filename or "video").replace("/", "_")[:120]
    dest = svc.paths.uploads / f"{int(time.time() * 1000)}-{name}"
    size = 0
    with dest.open("wb") as f:
        while chunk := await video.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_VIDEO:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "Videos are limited to 500 MB.")
            f.write(chunk)
    jid = svc.jobs.submit(dest, name)
    return svc.store.get_job(jid)


@router.get("/api/videos/{job_id}")
def get_video(request: Request, job_id: int):
    svc = services(request)
    job = svc.store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "No such video job.")
    events = [e for e in svc.store.search(source="video", limit=500)[0] if e["job_id"] == job_id]
    events.sort(key=lambda e: e["video_ts"] or 0)
    return {**job, "events": events}


@router.delete("/api/videos/{job_id}")
def cancel_video(request: Request, job_id: int):
    return {"ok": services(request).jobs.cancel(job_id)}
