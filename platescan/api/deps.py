from __future__ import annotations

import io
import time

import cv2
import numpy as np
from PIL import Image
from fastapi import Depends, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from .. import MAX_PIXELS
from ..accounts import COOKIE, role_at_least

MAX_IMAGE = 25 * 1024 * 1024
MAX_VIDEO = 500 * 1024 * 1024
_MISSING = object()


def services(request: Request):
    return request.app.state.services


# -- who may do what -----------------------------------------------------------------------
# The API enforces roles; the app only hides controls. Each router requires a viewer and
# routes that change things ask for more (see accounts.ROLES).
NEEDS = {"viewer": "Sign in first.",
         "operator": "This needs an operator or administrator account. Ask an administrator.",
         "admin": "Only an administrator can do this."}
MAX_REASON = 200
MUST_CHANGE = "Choose a new password first: an administrator set this one."
MUST_CHANGE_HEADER = {"X-Platescan-Error": "must-change"}  # machine-readable, for the SPA
MUST_CHANGE_OPEN = {"/api/me", "/api/me/password"}


def current_user(request: Request) -> dict:
    """The signed-in user (set by signin.AuthMiddleware); 401 without one."""
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "Sign in first.")
    return user


def require(role: str):
    async def check(request: Request) -> dict:
        user = current_user(request)
        # A password an administrator set (or reset) is known to them: until its owner picks
        # their own, the account can only see who it is and change the password.
        if user.get("must_change") and request.url.path not in MUST_CHANGE_OPEN:
            raise HTTPException(403, MUST_CHANGE, headers=MUST_CHANGE_HEADER)
        if not role_at_least(user.get("role"), role):
            raise HTTPException(403, NEEDS[role])
        return user
    check.__name__ = f"require_{role}"
    return check


VIEWER, OPERATOR, ADMIN = (Depends(require(r)) for r in ("viewer", "operator", "admin"))

SESSION_RECHECK_S = 5.0  # how often an open stream (SSE, MJPEG) re-checks its sign-in


class SessionWatch:
    """Sign-in is checked when a stream opens; a stream can stay open for days. Streams call
    `still_ok()` in their loop: at most every SESSION_RECHECK_S it looks the session up again
    (one indexed row) and says False once it was ended, its user disabled or removed, or the
    account must choose a new password, so the stream stops."""

    def __init__(self, request: Request) -> None:
        self.accounts = services(request).accounts
        self.token = request.cookies.get(COOKIE)
        self.next_check = time.monotonic() + SESSION_RECHECK_S
        self.ok = True

    async def still_ok(self) -> bool:
        if self.ok and time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + SESSION_RECHECK_S
            user = await run_in_threadpool(self.accounts.session_user, self.token)
            self.ok = bool(user) and not user.get("must_change") and role_at_least(user.get("role"), "viewer")
        return self.ok


def clean_reason(v, doing: str = "doing this") -> str:
    """A reason for the audit log: text of 1 to MAX_REASON characters, whitespace collapsed;
    400 otherwise, saying what it is for."""
    reason = " ".join(v.split()) if isinstance(v, str) else ""
    if not reason or len(reason) > MAX_REASON:
        raise HTTPException(400, f"Say why you are {doing}, in up to {MAX_REASON} characters.")
    return reason


def export_reason(request: Request) -> str:
    """The `reason` query parameter every export must give (it goes in the audit log)."""
    return clean_reason(request.query_params.get("reason") or "", "exporting this")


def query_reason(request: Request, doing: str) -> str:
    return clean_reason(request.query_params.get("reason") or "", doing)


async def read_limited(upload: UploadFile, limit: int) -> bytes:
    if upload.size is not None and upload.size > limit:
        raise HTTPException(413, f"File is larger than {limit // (1024 * 1024)} MB.")
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File is larger than {limit // (1024 * 1024)} MB.")
    return data


# Fail closed: an upload's size is read from its header (Pillow) before any decoding, and an
# image whose size can't be read is refused rather than decoded. OpenCV's own cap
# (OPENCV_IO_MAX_IMAGE_PIXELS, set in platescan/__init__) refuses anything bigger inside the
# decoder whatever the header claimed, and the decoded size is checked again after.
UNREADABLE = "Could not decode image. Send a JPEG, PNG, or WebP."
NO_SIZE = "Could not read this image's size. Send a JPEG, PNG, or WebP."
TOO_BIG = f"Image is larger than {MAX_PIXELS // 1_000_000} megapixels. Send a smaller picture."


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from the image's header without decoding it; None when unknown. A file
    with several frames (an animated PNG/WebP, a multi-page TIFF) reports its largest."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            for i in range(1, min(getattr(im, "n_frames", 1), 64)):
                im.seek(i)
                w, h = max(w, im.size[0]), max(h, im.size[1])
            return w, h
    except Image.DecompressionBombError:  # Pillow's own refusal: far past our limit anyway
        return (MAX_PIXELS + 1, 1)
    except Exception:
        return None


def decode_image(data: bytes) -> np.ndarray:
    if not data:
        raise HTTPException(400, UNREADABLE)
    size = image_size(data)
    if size is None:
        raise HTTPException(400, NO_SIZE)
    if size[0] * size[1] > MAX_PIXELS:
        raise HTTPException(413, TOO_BIG)
    try:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    except cv2.error as e:  # OpenCV's own pixel cap, or a file it can't take
        if "MAX_IMAGE_PIXELS" in str(e) or "pixels" in str(e).lower():
            raise HTTPException(413, TOO_BIG)
        img = None
    if img is None:
        raise HTTPException(400, UNREADABLE)
    if img.shape[0] * img.shape[1] > MAX_PIXELS:  # the decoder disagreed with the header
        raise HTTPException(413, TOO_BIG)
    return img


def is_json(request: Request) -> bool:
    return request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"


async def json_body(request: Request) -> dict:
    """The request's JSON object. 415 unless sent as application/json (a browser can't send that
    cross-site without a preflight), 400 for malformed JSON or a non-object."""
    if not is_json(request):
        raise HTTPException(415, "Send the request body as application/json.")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "The request body must be JSON.")
    if not isinstance(body, dict):
        raise HTTPException(400, "The request body must be a JSON object.")
    return body


def bool_field(body: dict, key: str, default=_MISSING):
    """body[key] as a real JSON boolean; 400 for anything else ("false" would otherwise be truthy)."""
    v = body.get(key, default)
    if v is _MISSING:
        return v
    if not isinstance(v, bool):
        raise HTTPException(400, f"{key} must be true or false.")
    return v


def str_field(body: dict, key: str, default=_MISSING, max_len: int = 200):
    v = body.get(key, default)
    if v is _MISSING:
        return v
    if not isinstance(v, str):
        raise HTTPException(400, f"{key} must be text.")
    return v.strip()[:max_len]


def bool_q(v: str | None) -> bool | None:
    if v is None or v == "":
        return None
    return v.lower() in ("1", "true", "yes", "on")
