"""Photos of reads, under /media. A route rather than a static mount, so that viewing a photo
is checked like any API call (signed in, no password change pending) and is audited: the
privacy policy promises that every view of plate data is recorded."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ..audit import VIEW_DEBOUNCE_S, record
from .deps import VIEWER, services

router = APIRouter(dependencies=[VIEWER])
EVENT_FILE = re.compile(r"(\d+)-[a-z]+\.jpg")  # store.save_media names files "<event id>-frame.jpg"


def media_file(root: Path, path: str) -> Path | None:
    """The file `path` names inside `root`, or None: nothing outside the folder (.., absolute
    paths, symlinks leading out), only regular files."""
    if not path or "\x00" in path or "\\" in path or path.startswith("/"):
        return None
    root = root.resolve()
    try:
        p = (root / path).resolve()
    except (OSError, RuntimeError):
        return None
    if not p.is_relative_to(root) or p == root or not p.is_file():
        return None
    return p


@router.api_route("/media/{path:path}", methods=["GET", "HEAD"])
def media(request: Request, path: str):
    p = media_file(services(request).paths.media, path)
    if p is None:
        raise HTTPException(404, "Not Found")
    m = EVENT_FILE.fullmatch(p.name)
    # one row per person and read per VIEW_DEBOUNCE_S: a page of thumbnails, re-rendered, is cheap
    record(request, "media_view", target=f"event {m.group(1)}" if m else p.name, debounce=VIEW_DEBOUNCE_S)
    return FileResponse(p, headers={"Cache-Control": "private, no-cache"})
