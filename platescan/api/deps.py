from __future__ import annotations

import cv2
import numpy as np
from fastapi import HTTPException, Request, UploadFile

MAX_IMAGE = 25 * 1024 * 1024
MAX_VIDEO = 500 * 1024 * 1024


def services(request: Request):
    return request.app.state.services


async def read_limited(upload: UploadFile, limit: int) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File is larger than {limit // (1024 * 1024)} MB.")
    return data


def decode_image(data: bytes) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "Could not decode image. Send a JPEG, PNG, or WebP.")
    return img


async def json_body(request: Request) -> dict:
    """The request's JSON object; 400 (not a 500) for malformed JSON or a non-object."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "The request body must be JSON.")
    if not isinstance(body, dict):
        raise HTTPException(400, "The request body must be a JSON object.")
    return body


def bool_q(v: str | None) -> bool | None:
    if v is None or v == "":
        return None
    return v.lower() in ("1", "true", "yes", "on")
