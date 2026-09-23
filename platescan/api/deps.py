from __future__ import annotations

import cv2
import numpy as np
from fastapi import HTTPException, Request, UploadFile

MAX_IMAGE = 25 * 1024 * 1024
MAX_VIDEO = 500 * 1024 * 1024
_MISSING = object()


def services(request: Request):
    return request.app.state.services


async def read_limited(upload: UploadFile, limit: int) -> bytes:
    if upload.size is not None and upload.size > limit:
        raise HTTPException(413, f"File is larger than {limit // (1024 * 1024)} MB.")
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File is larger than {limit // (1024 * 1024)} MB.")
    return data


def decode_image(data: bytes) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "Could not decode image. Send a JPEG, PNG, or WebP.")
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
