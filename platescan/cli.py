"""`platescan scan|search|export|users|service|web`: the CLI over the same Services (pipeline + history)
the web app uses.

The CLI reads the database directly, so it is as trusted as whoever can open the data folder:
search and export still ask for a reason and are written to the audit log as `cli:<OS user>`.

`--help` must stay instant, so Services is only ever built (via `default_services()`) once
argument parsing has succeeded and a command that actually needs it is about to run.
"""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

import cv2

from . import videojobs
from . import __version__
from .accounts import ROLES
from .compliance import JURISDICTIONS, is_blocked
from .normalize import SEARCH_NEEDS, searchable
from .cameras import VisitRecorder
from .store import Store, csv_cell

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}  # what OpenCV decodes (not HEIC)
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv"}
SUBCOMMANDS = ("scan", "search", "export", "users", "service", "web")
MAX_REASON = 200  # the web app's limit (api/deps.py)
MAX_SEARCH = 10_000
SINCE_CHOICES = ("24h", "7d", "30d", "all")
_SINCE_SECONDS = {"24h": 86400.0, "7d": 7 * 86400.0, "30d": 30 * 86400.0}
CSV_FIELDS = ["file", "plate", "display", "confidence", "listed", "vehicle", "region", "video_ts", "status"]
EXPORT_FIELDS = ["id", "plate", "display", "confidence", "source", "camera_id", "job_id",
                 "first_seen", "last_seen", "region", "record_id", "special_code",
                 "vehicle_type", "vehicle_color", "note"]


DATA_HELP = ("the data folder (default: $PLATESCAN_DATA, else data/ in a source checkout, "
             "else ~/Library/Application Support/platescan)")


def _split_data(argv: list[str]) -> tuple[str | None, list[str]]:
    """A leading `--data DIR` (or `--data=DIR`), taken off before the subcommand."""
    if argv and argv[0] == "--data" and len(argv) > 1:
        return argv[1], argv[2:]
    if argv and argv[0].startswith("--data="):
        return argv[0].split("=", 1)[1], argv[1:]
    return None, argv


def _reason(v: str) -> str:
    """--reason: what the web app asks for (1 to MAX_REASON characters, whitespace collapsed)."""
    reason = " ".join(v.split())
    if not reason or len(reason) > MAX_REASON:
        raise argparse.ArgumentTypeError(f"say why, in 1 to {MAX_REASON} characters")
    return reason


def _confidence(v: str) -> float:
    try:
        x = float(v)
    except ValueError:
        x = math.nan
    if not (0.0 <= x <= 1.0):  # also refuses nan
        raise argparse.ArgumentTypeError("a confidence is a number from 0 to 1")
    return x


def _limit(v: str) -> int:
    try:
        n = int(v)
    except ValueError:
        n = 0
    if not 1 <= n <= MAX_SEARCH:
        raise argparse.ArgumentTypeError(f"a limit is a whole number from 1 to {MAX_SEARCH}")
    return n


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="platescan",
        description="Read license plates from photos, folders, and videos; search and export saved history.",
    )
    ap.add_argument("--data", metavar="DIR", help=DATA_HELP)
    ap.add_argument("--version", action="version", version=f"platescan {__version__}")
    sub = ap.add_subparsers(dest="command")

    p_scan = sub.add_parser("scan", help="scan photos, folders, or videos for plates")
    p_scan.add_argument("paths", nargs="+", metavar="PATH", help="image files, video files, or folders")
    fmt = p_scan.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="emit one JSON object per file")
    fmt.add_argument("--csv", action="store_true", help="emit CSV rows, one per plate/vehicle")
    p_scan.add_argument("--save", action="store_true",
                        help="save results (photos and videos) to history; without it nothing is written")
    p_scan.add_argument("--min-confidence", type=_confidence, default=None, metavar="X",
                        help="drop reads below this confidence, 0-1 (default: the app's own setting)")
    p_scan.add_argument("--fast", action="store_true", help="plain read only: skip enhancement passes")

    p_search = sub.add_parser("search", help="search saved plate history")
    p_search.add_argument("pattern", help="plate pattern, e.g. AXJL* or ABC123")
    p_search.add_argument("--since", choices=SINCE_CHOICES, default="7d")
    p_search.add_argument("--camera", help="filter to one camera by name")
    p_search.add_argument("--lookalike", action="store_true", help="also match visually similar characters")
    p_search.add_argument("--limit", type=_limit, default=50, help=f"at most this many reads, 1-{MAX_SEARCH}")
    p_search.add_argument("--reason", required=True, type=_reason, help="why you are searching (written to the audit log)")

    p_export = sub.add_parser("export", help="export plate history")
    p_export.add_argument("--reason", required=True, type=_reason, help="why you are exporting (written to the audit log)")
    p_export.add_argument("--since", choices=SINCE_CHOICES, default="7d")
    p_export.add_argument("--format", choices=("csv", "jsonl"), default="csv")
    p_export.add_argument("-o", "--output", metavar="FILE", help="write to this file (default: stdout)")

    p_users = sub.add_parser("users", help="manage who can sign in to the web app")
    usub = p_users.add_subparsers(dest="users_command", required=True)
    u_add = usub.add_parser("add", help="add a user")
    u_add.add_argument("username")
    u_add.add_argument("--role", choices=ROLES, default="viewer", help="what they may do (default: viewer)")
    u_add.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
    usub.add_parser("list", help="list users")
    u_role = usub.add_parser("set-role", help="change a user's role (signs them out)")
    u_role.add_argument("username")
    u_role.add_argument("role", choices=ROLES)
    u_reset = usub.add_parser("reset-password", help="set a new password (signs them out)")
    u_reset.add_argument("username")
    u_reset.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
    for name, what in (("disable", "stop a user signing in (signs them out)"), ("enable", "let a disabled user sign in again")):
        usub.add_parser(name, help=what).add_argument("username")

    p_service = sub.add_parser("service", help="run the web app in the background, at every login")
    ssub = p_service.add_subparsers(dest="service_command", required=True)
    s_inst = ssub.add_parser("install", help="install (or replace) the LaunchAgent and start it now")
    s_inst.add_argument("--host", help="as for platescan-web (default 127.0.0.1)")
    s_inst.add_argument("--port", type=int, help="as for platescan-web (default 8765)")
    s_inst.add_argument("--https", action="store_true", help="serve HTTPS with a self-signed certificate")
    s_inst.add_argument("--cert", metavar="PATH", help="your own TLS certificate (PEM); needs --key")
    s_inst.add_argument("--key", metavar="PATH", help="the private key for --cert (PEM)")
    s_inst.add_argument("--insecure-http", action="store_true",
                        help="allow plain HTTP with a network --host (not recommended)")
    ssub.add_parser("uninstall", help="stop the service and remove the LaunchAgent")
    ssub.add_parser("status", help="say whether the service is installed and running")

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
    if rec.special_code:
        return f"id {rec.record_id}  special code {rec.special_code}"
    return f"id {rec.record_id}" if rec.record_id else "on list"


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
    if any(not raw.strip() for raw in args.paths):
        print("an empty path names no file (to scan this folder, say .)", file=sys.stderr)
        return 2
    if args.save:
        settings = svc.settings()
        if is_blocked(settings):  # the same rule as the web app's cameras and video jobs
            label = (JURISDICTIONS.get(settings.get("jurisdiction") or "") or {}).get("label", "your jurisdiction")
            print(f"Nothing scanned or saved: private plate readers are not allowed in {label}, so reads "
                  "can't be kept. Scan without --save to read plates without keeping them.", file=sys.stderr)
            return 1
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
    if not searchable(args.pattern):
        print(SEARCH_NEEDS, file=sys.stderr)
        return 2
    camera_id = None
    if args.camera:
        cameras = svc.store.list_cameras()
        camera_id = next((c["id"] for c in cameras if c["name"] == args.camera), None)
        if camera_id is None:
            known = ", ".join(sorted(c["name"] for c in cameras)) or "(none configured)"
            print(f"no camera named {args.camera!r}; known cameras: {known}", file=sys.stderr)
            return 2
    items, total = svc.store.search(q=args.pattern, lookalike=args.lookalike,
                                    since=_since_seconds(args.since), camera_id=camera_id, limit=args.limit)
    filters = {k: v for k, v in (("since", args.since), ("camera", args.camera), ("lookalike", args.lookalike)) if v}
    _audit(svc, "search", query=args.pattern, purpose=args.reason, detail={"filters": filters, "results": total})
    for e in items:
        print(_search_line(e))
    return 0


# -- export ---------------------------------------------------------------------------------

def cli_user() -> str:
    """How the audit log names someone using the CLI: their macOS account."""
    try:
        return f"cli:{getpass.getuser()}"
    except Exception:  # no login name (some service accounts): still say it was the CLI
        return "cli:unknown"


def _audit(svc, action: str, **fields) -> None:
    svc.audit.write(action, cli_user(), role="cli", **fields)


def _cmd_export(args, svc) -> int:
    """Every matching read, streamed a page at a time like the web export (no cap, memory
    bounded). The output is opened before the export is audited: a file that can't be written
    exports nothing. The audit row counts the rows the export holds."""
    f = None
    if args.output:
        try:
            f = open(args.output, "w", newline="")
        except OSError as e:
            print(f"{args.output}: {e.strerror or e}", file=sys.stderr)
            return 1
    out = f if f is not None else sys.stdout
    try:
        filters = {"since": _since_seconds(args.since)}
        upto, total = svc.store.export_snapshot(**filters)
        _audit(svc, "export", target=f"cli {args.format}", purpose=args.reason,
               detail={"reason": args.reason, "rows": total, "filters": {"since": args.since}})
        items = svc.store.iter_events(upto, **filters)
        if args.format == "jsonl":
            for e in items:
                print(json.dumps(e, default=str), file=out)
        else:
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(EXPORT_FIELDS)
            for e in items:
                writer.writerow([csv_cell(e.get(k)) for k in EXPORT_FIELDS])  # the web export's formula guard
        out.flush()
    except BrokenPipeError:  # `platescan export ... | head`: the reader has all it wanted
        _quiet_stdout()
    finally:
        if f is not None:
            f.close()
    return 0


def _quiet_stdout() -> None:
    """After a broken pipe, point stdout at /dev/null so Python's exit flush stays silent."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass


# -- users ---------------------------------------------------------------------------------

def _read_password(args) -> str | None:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password (at least 12 characters): ")
    if getpass.getpass("Password again: ") != first:
        print("The two passwords are not the same.", file=sys.stderr)
        return None
    return first


def _cmd_users(args, svc) -> int:
    accounts, store = svc.accounts, svc.store
    cmd = args.users_command
    if cmd == "list":
        users = store.list_users()
        if not users:
            print("No users yet. Add the first administrator with: platescan users add NAME --role admin")
        for u in users:
            last = time.strftime("%Y-%m-%d %H:%M", time.localtime(u["last_login"])) if u["last_login"] else "never"
            print(f"{u['username']}  {u['role']}  {'active' if u['active'] else 'disabled'}  last sign-in {last}")
        return 0
    if cmd == "add":
        password = _read_password(args)
        if password is None:
            return 1
        try:
            u = accounts.add_user(args.username, password, args.role)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        _audit(svc, "user_add", target=u["username"], detail={"role": u["role"]})
        print(f"Added {u['username']} ({u['role']}).")
        return 0
    u = store.get_user(username=args.username)
    if u is None:
        print(f"There is no user called {args.username!r}. See them with: platescan users list", file=sys.stderr)
        return 1
    try:
        if cmd == "set-role":
            accounts.update_user(u["id"], role=args.role)
            detail, done = {"role": args.role}, f"{u['username']} is now {args.role}."
        elif cmd == "reset-password":
            password = _read_password(args)
            if password is None:
                return 1
            accounts.update_user(u["id"], password=password, must_change=False)
            detail, done = {"password": "reset"}, f"New password set for {u['username']}."
        else:
            active = cmd == "enable"
            accounts.update_user(u["id"], active=active)
            detail, done = {"active": active}, f"{u['username']} is {'active' if active else 'disabled'}."
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    _audit(svc, "user_change", target=u["username"], detail=detail)
    print(done)
    return 0


def _account_services(paths):
    """Just the database, for `platescan users`: no models are loaded."""
    from types import SimpleNamespace

    from .accounts import Accounts
    from .audit import AuditLog
    store = Store(paths.db, paths.media)
    return SimpleNamespace(store=store, accounts=Accounts(store), audit=AuditLog(store), stop=store.close)


# -- service ---------------------------------------------------------------------------------

def _cmd_service(args, data: Path, agent=None) -> int:
    from .launchagent import LaunchAgent, server_args, sign_in_url

    agent = agent or LaunchAgent()
    cmd = args.service_command
    if cmd == "status":
        st = agent.status()
        if not st["installed"] and not st["loaded"]:
            print("The platescan service is not installed. Install it with: platescan service install")
            return 0
        print(f"LaunchAgent: {st['plist'] if st['installed'] else 'missing (but still loaded in launchd)'}")
        if not st["loaded"]:
            print("Not loaded: launchd is not running it. Reinstall with: platescan service install")
        elif st["pid"]:
            print(f"Running (pid {st['pid']}).")
        else:
            print(f"Loaded, but not running right now. Its logs are in {st['logs']}")
        return 0
    if cmd == "uninstall":
        if agent.uninstall():
            print("The platescan service is stopped and removed.")
        else:
            print("The platescan service was not installed.")
        return 0
    try:
        extra = server_args(args.host, args.port, args.https, args.cert, args.key, args.insecure_http)
        agent.install(data, extra)
    except (ValueError, RuntimeError, OSError) as e:
        print(f"platescan: {e}", file=sys.stderr)
        return 1
    url = sign_in_url(args.host, args.port, args.https or bool(args.cert))
    print(f"The platescan service is installed and starts at every login: {agent.plist_path}")
    print(f"data folder: {data}")
    print(f"logs: {agent.log_dir}")
    print(f"Sign in at {url}")
    print(f"If no one has an account yet, open {url}/setup on this Mac to create the administrator.")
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

def main(argv: list[str] | None = None, services=None, agent=None) -> int:
    """`services` and `agent` (a launchagent.LaunchAgent) are for tests; normally both are built here."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["--data"] and len(argv) == 1:
        print("platescan: --data needs a folder", file=sys.stderr)
        return 2
    data, argv = _split_data(argv)
    if data is not None and not data.strip():
        print("platescan: --data needs a folder", file=sys.stderr)
        return 2
    if data is not None and Path(data).expanduser().exists() and not Path(data).expanduser().is_dir():
        print(f"platescan: --data {data}: not a folder", file=sys.stderr)
        return 2
    if argv and argv[0] == "web":
        return _cmd_web((["--data", data] if data else []) + argv[1:])
    if argv and argv[0] not in SUBCOMMANDS and argv[0] not in ("-h", "--help", "--version"):
        argv = ["scan", *argv]  # `platescan photo.jpg` == `platescan scan photo.jpg`

    ap = _build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2

    if args.command is None:
        ap.print_help()
        return 2

    if args.command == "service":
        from .services import data_dir
        return _cmd_service(args, data_dir(data or args.data), agent=agent)

    owns_services = services is None
    if owns_services:
        from .services import Paths, data_dir
        paths = Paths(data_dir(data or args.data))
    if owns_services and args.command == "users":
        services = _account_services(paths)
    elif owns_services:
        from .services import default_services
        services = default_services(paths)
    from .models import ModelIntegrityError
    try:
        if args.command == "scan":
            return _cmd_scan(args, services)
        if args.command == "search":
            return _cmd_search(args, services)
        if args.command == "users":
            return _cmd_users(args, services)
        return _cmd_export(args, services)
    except ModelIntegrityError as e:
        print(f"platescan: {e}", file=sys.stderr)
        return 1
    finally:
        if owns_services:
            services.stop()


if __name__ == "__main__":
    sys.exit(main())
