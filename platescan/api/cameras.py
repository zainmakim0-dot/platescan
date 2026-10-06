"""Cameras (CRUD, probe, stills, MJPEG) and uploaded video jobs."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import threading
import time
import uuid
import weakref

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from starlette.datastructures import UploadFile

from ..audit import VIEW_DEBOUNCE_S, record
from ..cameras import probe_source
from ..camhosts import forbidden_host
from ..compliance import blocked_message, is_blocked
from ..redact import UnclearUrl, is_masked_echo, mask_source, mask_text, parse_url
from ..security import from_this_mac
from .deps import ADMIN, MAX_VIDEO, OPERATOR, VIEWER, SessionWatch, bool_field, json_body, services, str_field

router = APIRouter(dependencies=[VIEWER])
RESTART_GRACE_S = 15.0  # how long an MJPEG stream waits for a restarting camera's new watcher
TOO_BIG = "Videos are limited to 500 MB."
MAX_ACTIVE_VIDEOS = 5  # queued + running (+ uploads still arriving)
TOO_MANY_VIDEOS = (f"{MAX_ACTIVE_VIDEOS} videos are already waiting or being read. "
                   "Try again when one of them finishes.")
NO_VIDEO = "Send the video as a file in the form field \"video\"."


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


def _shown(cam: dict | None) -> dict | None:
    """A camera as responses show it: the source's password masked, here and in its error."""
    if cam is None:
        return None
    src = cam.get("source")
    return {**cam, "source": mask_source(src), **({"error": mask_text(cam["error"], src)} if "error" in cam else {})}


@router.get("/api/cameras")
def cameras(request: Request):
    return [_shown(c) for c in services(request).cameras.states()]


SOURCE_MAX = 4096  # characters in a camera source


def _source(body: dict, default=None):
    src = body.get("source", default)
    if isinstance(src, int) and not isinstance(src, bool):  # a USB camera index sent as a number
        body = {**body, "source": str(src)}
    return _stored(str_field(body, "source", default, max_len=SOURCE_MAX))


def _stored(source):
    """A relative path to a file that exists is stored absolute, like the CLI's --camera, so
    the camera still works when the app is started from another folder. The path is made
    absolute without following symlinks, so a link the user repoints keeps working. Device
    indexes, URLs, absolute paths, paths that do not exist and anything pathlib cannot check
    are kept as typed."""
    if not source or source.isdigit() or "://" in source:
        return source
    try:
        if os.path.isabs(source):
            return source
        path = os.path.abspath(os.path.expanduser(source))  # the working folder + source, normalised
        if len(path) > SOURCE_MAX or not os.path.isfile(path):
            return source
        return path
    except (OSError, RuntimeError, ValueError):  # a NUL byte, a name too long, an unknown ~user
        return source


URL_SCHEMES = ("rtsp", "rtsps", "http", "https")
BAD_SCHEME = "A camera address must start with rtsp://, rtsps://, http:// or https://."
BAD_HOST = "That camera address can't be used: it needs a host, and not 0.0.0.0 or a link-local address."
LOCAL_ONLY = ("A video file or a USB camera can only be set from a browser on the Mac running platescan. "
              "From here, use the camera's network address (rtsp:// or http://).")
GENERIC_OPEN_ERROR = "couldn't open that camera"


def _check_source(request: Request, source: str) -> None:
    """Who may point a camera where, from the web (the CLI and --camera write the store
    directly). A network address: rtsp(s) or http(s) only, never a host _forbidden_host
    refuses (link-local, 0.0.0.0, ...; camhosts.py), read one unambiguous way (redact.parse_url). A file
    path or a device index: only from a browser on this Mac, so someone on the network can't
    read the Mac's files or devices. Blocking (it may look the host up): run it in a thread."""
    if "://" not in source:
        if not from_this_mac(request):
            raise HTTPException(403, LOCAL_ONLY)
        return
    try:
        u = parse_url(source)  # the reading masking uses too; anything ambiguous is refused
    except UnclearUrl as e:
        raise HTTPException(400, str(e))
    if u.scheme.lower() not in URL_SCHEMES:
        raise HTTPException(400, BAD_SCHEME)
    if forbidden_host(u.host):
        raise HTTPException(400, BAD_HOST)


def _camera_detail(fields: dict) -> dict:
    """What a camera change records: every field but the source's value, which can hold a
    password (rtsp://user:pass@...); only that it changed."""
    return {k: ("changed" if k == "source" else v) for k, v in fields.items()}


def _refuse_if_blocked(svc, enabling: bool) -> None:
    """409 for turning a camera on where private plate readers are banned (and no override)."""
    settings = svc.settings()
    if enabling and is_blocked(settings):
        raise HTTPException(409, blocked_message(settings))


@router.post("/api/cameras", dependencies=[ADMIN])
async def add_camera(request: Request):
    svc = services(request)
    body = await json_body(request)
    name, source = str_field(body, "name", "", max_len=60), _source(body, "")
    if not name or not source:
        raise HTTPException(400, "A camera needs a name and a source.")
    await run_in_threadpool(_check_source, request, source)
    loop, enabled = bool_field(body, "loop", False), bool_field(body, "enabled", True)
    _refuse_if_blocked(svc, enabled)
    config = _clean_config(body.get("config"))
    cam = await run_in_threadpool(svc.cameras.add, name, source, loop, enabled, config)
    record(request, "camera_add", target=f"camera {cam['id']}", detail={"name": name, "enabled": enabled})
    return _shown(cam)


@router.get("/api/cameras/{camera_id}")
def get_camera(request: Request, camera_id: int):
    s = next((c for c in services(request).cameras.states() if c["id"] == camera_id), None)
    if s is None:
        raise HTTPException(404, "No such camera.")
    return _shown(s)


@router.patch("/api/cameras/{camera_id}", dependencies=[ADMIN])
async def patch_camera(request: Request, camera_id: int):
    svc = services(request)
    body = await json_body(request)
    fields = {}
    if "name" in body:
        fields["name"] = str_field(body, "name", max_len=60)
        if not fields["name"]:
            raise HTTPException(400, "A camera needs a name.")
    if "source" in body:
        stored = await run_in_threadpool(svc.store.get_camera, camera_id)
        sent = body["source"]
        if stored is not None and (is_masked_echo(sent, stored["source"]) or sent == stored["source"]):
            pass  # what a response showed came back unchanged: keep the stored source
        else:
            fields["source"] = _source(body)
            if not fields["source"]:
                raise HTTPException(400, "A camera needs a source.")
            await run_in_threadpool(_check_source, request, fields["source"])
    for k in ("enabled", "loop"):
        if k in body:
            fields[k] = bool_field(body, k)
    _refuse_if_blocked(svc, fields.get("enabled", False))
    if "config" in body:
        fields["config"] = _clean_config(body["config"])
    cam = await run_in_threadpool(lambda: svc.cameras.update(camera_id, **fields))
    if cam is None:
        raise HTTPException(404, "No such camera.")
    record(request, "camera_edit", target=f"camera {camera_id}", detail=_camera_detail(fields))
    return _shown(cam)


@router.delete("/api/cameras/{camera_id}", dependencies=[ADMIN])
async def delete_camera(request: Request, camera_id: int):
    svc = services(request)
    cam = await run_in_threadpool(svc.store.get_camera, camera_id)
    if not await run_in_threadpool(svc.cameras.remove, camera_id):
        raise HTTPException(404, "No such camera.")
    record(request, "camera_remove", target=f"camera {camera_id}", detail={"name": cam["name"] if cam else None})
    return {"ok": True}


@router.post("/api/cameras/probe", dependencies=[ADMIN])
async def probe(request: Request):
    """{"source": ...}; with "camera_id", the masked source a response showed for that camera
    tests the stored one."""
    svc = services(request)
    body = await json_body(request)
    source = str(body.get("source", "")).strip()
    if not source:
        raise HTTPException(400, "Enter a camera index, a stream URL, or a video file path.")
    cid = body.get("camera_id")
    stored = None
    if isinstance(cid, int) and not isinstance(cid, bool):
        stored = await run_in_threadpool(svc.store.get_camera, cid)
    if stored is not None and (is_masked_echo(source, stored["source"]) or source == stored["source"]):
        source = stored["source"]  # testing a camera already set up
    else:
        await run_in_threadpool(_check_source, request, source)
    out = await run_in_threadpool(probe_source, source)
    if out.get("error") and not from_this_mac(request):
        # from elsewhere, one plain message: the detail could tell whether a path exists here
        return {**out, "error": GENERIC_OPEN_ERROR}
    return {**out, "error": mask_text(out.get("error"), source)}


@router.get("/api/cameras/{camera_id}/frame.jpg")
def frame(request: Request, camera_id: int):
    """The latest picture; for a stopped camera, the last one it showed."""
    jpg = services(request).cameras.still(camera_id)
    if jpg is None:
        raise HTTPException(404, "No frame yet.")
    record(request, "camera_view", target=f"camera {camera_id}", debounce=VIEW_DEBOUNCE_S)
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/api/cameras/{camera_id}/stream.mjpg")
async def mjpeg(request: Request, camera_id: int):
    svc = services(request)
    stopping = request.app.state.stopping  # the server is shutting down: end the stream
    # Every lookup runs off the event loop: nothing here may wait on a camera being restarted.
    if await run_in_threadpool(svc.cameras.watcher, camera_id) is None:
        raise HTTPException(404, "Camera is not running.")
    watch = SessionWatch(request)
    await run_in_threadpool(lambda: record(request, "camera_view", target=f"camera {camera_id}",
                                           debounce=VIEW_DEBOUNCE_S))

    async def gen():
        seq, current, missing_since = 0, None, None
        while not stopping.is_set() and not await request.is_disconnected() and await watch.still_ok():
            w = await run_in_threadpool(svc.cameras.watcher, camera_id)
            if w is None:
                # A settings change restarts the camera: wait for its new watcher rather than end
                # the stream, unless the camera was removed or turned off.
                cam = await run_in_threadpool(svc.store.get_camera, camera_id)
                now = time.monotonic()
                missing_since = missing_since or now
                if cam is None or not cam["enabled"] or now - missing_since > RESTART_GRACE_S:
                    break
                await asyncio.sleep(0.2)
                continue
            missing_since = None
            if w is not current:  # a new watcher counts its frames from zero
                current, seq = w, 0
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


NAME_MAX = 120


def _base_name(filename: str | None) -> str:
    base = re.split(r"[\\/]", filename or "")[-1]
    return re.sub(r"[\x00-\x1f\x7f]", "", base).strip()


def _safe_ext(filename: str | None) -> str:
    """The upload's own extension (from the whole name, before any shortening), or .bin."""
    ext = os.path.splitext(_base_name(filename))[1].lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,8}", ext) else ".bin"


def _display_name(filename: str | None) -> str:
    base = _base_name(filename)
    if len(base) > NAME_MAX:  # shorten the stem, keep the extension people recognise
        stem, ext = os.path.splitext(base)
        ext = ext if len(ext) <= 9 else ""
        base = stem[:NAME_MAX - len(ext) - 1].rstrip() + "…" + ext
    return base or "video"


def _save_upload(src, dest, known_size: int | None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    src.seek(0)
    try:
        with dest.open("wb") as f:
            if known_size is not None:  # already checked against MAX_VIDEO
                shutil.copyfileobj(src, f, 1024 * 1024)
                return
            total = 0
            while chunk := src.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_VIDEO:
                    raise HTTPException(413, TOO_BIG)
                f.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


_uploading: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # Services -> uploads arriving
_uploading_lock = threading.Lock()


def _reserve_video_slot(svc) -> None:
    """Count this upload against MAX_ACTIVE_VIDEOS before any of it is read; 429 when full."""
    with _uploading_lock:
        arriving = _uploading.get(svc, 0)
        if svc.store.count_jobs() + arriving >= MAX_ACTIVE_VIDEOS:
            raise HTTPException(429, TOO_MANY_VIDEOS)
        _uploading[svc] = arriving + 1


def _release_video_slot(svc) -> None:
    with _uploading_lock:
        _uploading[svc] = max(0, _uploading.get(svc, 0) - 1)


@router.post("/api/videos", dependencies=[OPERATOR])
async def upload_video(request: Request):
    """multipart/form-data with the file in "video". The form is read here, after the queue
    check, so a refused upload is never spooled to disk."""
    svc = services(request)
    # A video is recorded camera footage: reading it is what a banned plate reader does, only
    # later. Where private readers are banned (and no override), refuse it like the cameras.
    settings = await run_in_threadpool(svc.settings)
    if is_blocked(settings):
        raise HTTPException(409, blocked_message(settings, video=True))
    await run_in_threadpool(_reserve_video_slot, svc)
    try:
        try:
            form = await request.form(max_files=1, max_fields=10)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, NO_VIDEO)
        try:
            video = form.get("video")
            if not isinstance(video, UploadFile):
                raise HTTPException(400, NO_VIDEO)
            if video.size is not None and video.size > MAX_VIDEO:
                raise HTTPException(413, TOO_BIG)
            name = _display_name(video.filename)  # shown to people; never part of a path
            dest = svc.paths.uploads / f"{int(time.time() * 1000)}-{uuid.uuid4().hex}{_safe_ext(video.filename)}"
            await run_in_threadpool(_save_upload, video.file, dest, video.size)
            jid = await run_in_threadpool(svc.jobs.submit, dest, name)
        finally:
            await form.close()
    finally:
        _release_video_slot(svc)
    return await run_in_threadpool(svc.store.get_job, jid)


@router.get("/api/videos/{job_id}")
def get_video(request: Request, job_id: int):
    svc = services(request)
    job = svc.store.get_job(job_id)
    if job is None:
        raise HTTPException(404, "No such video job.")
    record(request, "video_view", target=f"video {job_id}", debounce=VIEW_DEBOUNCE_S)
    return {**job, "events": svc.store.events_for_job(job_id)}


@router.delete("/api/videos/{job_id}", dependencies=[OPERATOR])
def cancel_video(request: Request, job_id: int):
    svc = services(request)
    if svc.store.get_job(job_id) is None:
        raise HTTPException(404, "No such video job.")
    return {"ok": svc.jobs.cancel(job_id)}
