"""`platescan scan|search|export|web`: the CLI over the same Services (pipeline + history)
the web app uses.

`--help` must stay instant, so Services is only ever built (via `default_services()`) once
argument parsing has succeeded and a command that actually needs it is about to run.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
import time
from pathlib import Path

import cv2

from . import videojobs
from .cameras import VisitRecorder
from .store import Store, csv_cell

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}  # what OpenCV decodes (not HEIC)
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv"}
SUBCOMMANDS = ("scan", "search", "export", "web")
SINCE_CHOICES = ("24h", "7d", "30d", "all")
_SINCE_SECONDS = {"24h": 86400.0, "7d": 7 * 86400.0, "30d": 30 * 86400.0}
CSV_FIELDS = ["file", "plate", "display", "confidence", "listed", "vehicle", "region", "video_ts", "status"]
EXPORT_FIELDS = ["id", "plate", "display", "confidence", "source", "camera_id", "job_id",
                 "first_seen", "last_seen", "region", "record_id", "special_code",
                 "vehicle_type", "vehicle_color", "note"]


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="platescan",
        description="Read license plates from photos, folders, and videos; search and export saved history.",
    )
    sub = ap.add_subparsers(dest="command")

    p_scan = sub.add_parser("scan", help="scan photos, folders, or videos for plates")
    p_scan.add_argument("paths", nargs="+", metavar="PATH", help="image files, video files, or folders")
    fmt = p_scan.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="emit one JSON object per file")
    fmt.add_argument("--csv", action="store_true", help="emit CSV rows, one per plate/vehicle")
    p_scan.add_argument("--save", action="store_true",
                        help="save results (photos and videos) to history; without it nothing is written")
    p_scan.add_argument("--min-confidence", type=float, default=None, metavar="X",
                        help="drop reads below this confidence, 0-1 (default: the app's own setting)")
    p_scan.add_argument("--fast", action="store_true", help="plain read only: skip enhancement passes")

    p_search = sub.add_parser("search", help="search saved plate history")
    p_search.add_argument("pattern", help="plate pattern, e.g. AXJL* or ABC123")
    p_search.add_argument("--since", choices=SINCE_CHOICES, default="7d")
    p_search.add_argument("--camera", help="filter to one camera by name")
    p_search.add_argument("--lookalike", action="store_true", help="also match visually similar characters")
    p_search.add_argument("--limit", type=int, default=50)

    p_export = sub.add_parser("export", help="export plate history")
    p_export.add_argument("--since", choices=SINCE_CHOICES, default="7d")
    p_export.add_argument("--format", choices=("csv", "jsonl"), default="csv")
    p_export.add_argument("-o", "--output", metavar="FILE", help="write to this file (default: stdout)")

    # Real dispatch for "web" happens before argparse ever sees it (it hands its own flags
    # straight to platescan.server:main); this pseudo-subparser exists only so --help lists it.
    sub.add_parser("web", help="run the web app (same as platescan-web)")
    return ap


# -- scan ---------------------------------------------------------------------------------

def _vehicle_text(color, kind) -> str:
    return " ".join(x for x in (color, kind) if x)


def _status_from_match(m) -> str:
    rec = m.record if m else None
    if rec is None:
        return "not on list"
    if rec.special_code is not None:
        return f"id {rec.record_id}  special code {rec.special_code}"
    return f"{rec.status.upper()}: {rec.year} {rec.color} {rec.make} {rec.model} (simulated)"


def _status_from_event(e: dict) -> str:
    if e.get("special_code"):
        return f"id {e['record_id']}  special code {e['special_code']}"
    if e.get("record_id"):
        return f"id {e['record_id']}"
    return "not on list"


def _mmss(seconds: float) -> str:
    m, s = divmod(max(0, int(round(seconds))), 60)
    return f"{m:02d}:{s:02d}"


def _row_from_result(path: Path, r) -> dict:
    v = r.vehicle
    return {"file": str(path), "plate": r.key, "display": r.display,
            "confidence": round(r.read.confidence, 4), "listed": bool(r.match),
            "vehicle": _vehicle_text(v.color if v else None, v.kind if v else None),
            "region": r.region_name or "", "video_ts": "", "status": _status_from_match(r.match)}


def _row_from_event(path: Path, e: dict) -> dict:
    return {"file": str(path), "plate": e["plate"], "display": e["display"],
            "confidence": round(e["confidence"], 4), "listed": bool(e.get("record_id")),
            "vehicle": _vehicle_text(e.get("vehicle_color"), e.get("vehicle_type")),
            "region": e.get("region") or "",
            "video_ts": _mmss(e["video_ts"]) if e.get("video_ts") is not None else "",
            "status": _status_from_event(e)}


def _plain_line(row: dict) -> str:
    parts = [row["file"]]
    if row["video_ts"]:
        parts.append(row["video_ts"])
    parts.append(row["display"])
    parts.append(f"{row['confidence']:.0%} sure")
    parts.append(row["status"])
    if row["vehicle"]:
        parts.append(row["vehicle"])
    if row["region"]:
        parts.append(f"[{row['region']}]")
    return "  ".join(parts)


def _emit(path: Path, rows: list[dict], payload: list[dict], args, writer) -> None:
    if args.json:
        print(json.dumps({"file": str(path), "plates": payload}))
    elif writer is not None:
        for row in rows:
            writer.writerow([csv_cell(row[k]) for k in CSV_FIELDS])
    elif not rows:
        print(f"{path}: no plate found")
    else:
        for row in rows:
            print(_plain_line(row))


def _scan_one_image(path: Path, svc, args, mode: str, writer) -> int:
    img = cv2.imread(str(path)) if path.exists() else None
    if img is None:
        print(f"{path}: could not read image", file=sys.stderr)
        return 1
    results = svc.photo.analyze(img, mode)
    if args.min_confidence is not None:
        results = [r for r in results if r.read.confidence >= args.min_confidence]
    if args.save and results:
        svc.photo.save(svc.store, results, img, "photo")
        for r in results:
            ev = svc.store.get_event(r.event_id)
            svc.alerts.event(ev, "new")
            r.alerts = svc.alerts.check(ev, r.read.chars, [c["plate"] for c in r.candidates])
    _emit(path, [_row_from_result(path, r) for r in results], [r.to_dict() for r in results], args, writer)
    return 0


class _NoAlerts:
    """Stand-in for AlertService on a dry (non---save) video scan.

    Building a real AlertService and passing notifiers=[] is not enough to make a scan
    silent: AlertService.check()/event() always build and consult their own WebhookNotifier
    from the *shared* settings, so a real webhook_url or alert_unlisted setting would still
    fire for a plain `platescan scan clip.mp4` with no --save at all. This object does
    nothing instead, so a dry run can never send a webhook, a macOS notification, or write
    an alert row, regardless of what the shared settings say.
    """

    def check(self, event, chars=(), candidates=()) -> list:
        return []

    def event(self, event, kind: str) -> None:
        return None


def _run_video(path: Path, store, alerts, svc, args, writer) -> int:
    rec = svc.make_frame_recognizer()
    recorder = VisitRecorder(store, rec, alerts, svc.settings, "video", time_base=time.time())
    try:
        videojobs.scan_video(path, rec, recorder, min_confidence=args.min_confidence)
    except ValueError as e:
        print(f"{path}: {e}", file=sys.stderr)
        return 1
    events = [e for e in (store.get_event(eid) for eid in recorder.created) if e]
    if args.min_confidence is not None:
        events = [e for e in events if e["confidence"] >= args.min_confidence]
    _emit(path, [_row_from_event(path, e) for e in events], events, args, writer)
    return 0


def _scan_one_video(path: Path, svc, args, writer) -> int:
    if not path.exists():
        print(f"{path}: no such file", file=sys.stderr)
        return 1
    if args.save:
        return _run_video(path, svc.store, svc.alerts, svc, args, writer)
    # No --save: a video scan confirms through a VisitRecorder, which always writes an event
    # (that's how it tracks revisits) -- so a dry run gets its own throwaway in-memory store and
    # a no-op alerts object instead of the shared ones, and nothing here can touch real history
    # or fire a real notification/webhook.
    with tempfile.TemporaryDirectory(prefix="platescan-scan-") as tmp:
        scratch = Store(":memory:", media_dir=tmp)
        return _run_video(path, scratch, _NoAlerts(), svc, args, writer)


def _expand(raw: str) -> list[Path] | None:
    """A single scan argument -> the files it names. None means "a folder with nothing
    scannable in it", which the caller reports as a failure rather than silently no-op'ing."""
    p = Path(raw)
    if not p.is_dir():
        return [p]
    exts = IMAGE_EXTS | VIDEO_EXTS
    files = sorted(x for x in p.rglob("*") if x.is_file() and x.suffix.lower() in exts)
    return files or None


def _cmd_scan(args, svc) -> int:
    mode = "plain" if args.fast else "photo"
    writer = None
    if args.csv:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(CSV_FIELDS)
    failed = 0
    for raw in args.paths:
        files = _expand(raw)
        if files is None:
            print(f"no images or videos found in {raw}", file=sys.stderr)
            failed += 1
            continue
        for path in files:
            if path.suffix.lower() in VIDEO_EXTS:
                failed += _scan_one_video(path, svc, args, writer)
            else:
                failed += _scan_one_image(path, svc, args, mode, writer)
    return 1 if failed else 0


# -- search ---------------------------------------------------------------------------------

def _since_seconds(spec: str) -> float | None:
    return None if spec == "all" else time.time() - _SINCE_SECONDS[spec]


def _search_line(e: dict) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["first_seen"]))
    parts = [when, e["display"], f"{e['confidence']:.0%} sure", e["source"]]
    if e.get("camera_id") is not None:
        parts.append(f"camera {e['camera_id']}")
    parts.append(_status_from_event(e))
    return "  ".join(parts)


def _cmd_search(args, svc) -> int:
    camera_id = None
    if args.camera:
        cameras = svc.store.list_cameras()
        camera_id = next((c["id"] for c in cameras if c["name"] == args.camera), None)
        if camera_id is None:
            known = ", ".join(sorted(c["name"] for c in cameras)) or "(none configured)"
            print(f"no camera named {args.camera!r}; known cameras: {known}", file=sys.stderr)
            return 2
    items, _total = svc.store.search(q=args.pattern, lookalike=args.lookalike,
                                     since=_since_seconds(args.since), camera_id=camera_id, limit=args.limit)
    for e in items:
        print(_search_line(e))
    return 0


# -- export ---------------------------------------------------------------------------------

def _cmd_export(args, svc) -> int:
    items, _total = svc.store.search(since=_since_seconds(args.since), limit=1_000_000)
    f = None
    if args.output:
        try:
            f = open(args.output, "w", newline="")
        except OSError as e:
            print(f"{args.output}: {e.strerror or e}", file=sys.stderr)
            return 1
    out = f if f is not None else sys.stdout
    try:
        if args.format == "jsonl":
            for e in items:
                print(json.dumps(e, default=str), file=out)
        else:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(EXPORT_FIELDS)
            for e in items:
                writer.writerow([csv_cell(e.get(k)) for k in EXPORT_FIELDS])  # the web export's formula guard
    finally:
        if f is not None:
            f.close()
    return 0


# -- web ---------------------------------------------------------------------------------

def _cmd_web(rest: list[str]) -> int:
    """Same flags as `platescan-web`: delegate to server.main() by sys.argv rather than
    reaching into server.py (edited concurrently elsewhere for this same plan)."""
    from . import server

    old_argv = sys.argv
    sys.argv = ["platescan-web", *rest]
    try:
        server.main()
    finally:
        sys.argv = old_argv
    return 0


# -- main ---------------------------------------------------------------------------------

def main(argv: list[str] | None = None, services=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "web":
        return _cmd_web(argv[1:])
    if argv and argv[0] not in SUBCOMMANDS and argv[0] not in ("-h", "--help"):
        argv = ["scan", *argv]  # `platescan photo.jpg` == `platescan scan photo.jpg`

    ap = _build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2

    if args.command is None:
        ap.print_help()
        return 2

    owns_services = services is None
    if owns_services:
        from .services import default_services
        services = default_services()
    try:
        if args.command == "scan":
            return _cmd_scan(args, services)
        if args.command == "search":
            return _cmd_search(args, services)
        return _cmd_export(args, services)
    finally:
        if owns_services:
            services.stop()


if __name__ == "__main__":
    sys.exit(main())
