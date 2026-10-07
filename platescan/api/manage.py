"""Watchlist, alerts, settings, phone access info, the plate list, notifications, and data deletion."""
from __future__ import annotations

import csv
import io
import os
import tempfile
import threading
import time
import weakref

import segno
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool

from .. import formats, security
from ..accounts import role_at_least
from ..alerts import OUTCOMES, _pattern_key
from ..audit import VIEW_DEBOUNCE_S, record
from ..compliance import is_blocked
from ..formats import region_choices
from ..normalize import clean_plate, plate_key, plate_pattern
from ..redact import is_webhook_echo, webhook_shown
from ..registry import CsvRegistry
from ..vehicle import provider_name
from .deps import ADMIN, OPERATOR, VIEWER, bool_field, clean_reason, json_body, read_limited, services, str_field

router = APIRouter(dependencies=[VIEWER])
LIST_COLUMNS = {"id", "plate", "special_code"}
STORAGE_TTL = 30.0  # seconds: walking the media folder on every settings read is wasteful
# Shown to administrators only: a webhook address often carries a token.
ADMIN_SETTINGS = ("webhook_url",)


def _shown(svc, rule: dict) -> dict:
    """A rule with `display`: an exact plate as every other view writes it (RCKW386 ->
    RCKW-386, from the plate list or a home-region shape, never changing a character); a
    pattern with * or ? as typed."""
    p = rule["pattern"]
    display = p
    if not any(ch in p for ch in "*?"):
        rec = svc.registry.lookup_exact(p) if svc.registry is not None else None
        if rec is not None:
            display = rec.plate
        else:
            r = formats.resolve(p, (1.0,) * len(p), svc.settings()["home_regions"])
            display = r.display if r.key == p else p
    return {**rule, "display": display}


@router.get("/api/watchlist")
def watchlist(request: Request):
    svc = services(request)
    return [_shown(svc, w) for w in svc.store.list_watch()]


@router.post("/api/watchlist", dependencies=[OPERATOR])
async def add_watch(request: Request):
    svc = services(request)
    body = await json_body(request)
    raw = body.get("pattern", "")
    if not isinstance(raw, str):
        raise HTTPException(400, "pattern must be text.")
    try:
        pattern = plate_pattern(raw)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    # an existing rule for this pattern comes back (on again) instead of a duplicate; it keeps
    # its label or fuzzy flag when the request leaves them out
    label = str_field(body, "label", max_len=80) if "label" in body else None
    fuzzy = bool_field(body, "fuzzy") if "fuzzy" in body else None

    def add():
        # a rule stored before patterns were normalised (full-width characters) is the same rule
        same = next((w["pattern"] for w in svc.store.list_watch() if _pattern_key(w["pattern"]) == pattern), pattern)
        wid = svc.store.add_or_reuse_watch(same, label, fuzzy)
        rule = _shown(svc, next(w for w in svc.store.list_watch() if w["id"] == wid))
        record(request, "watchlist_add", target=f"rule {wid}", query=pattern,
               detail={"label": rule["label"], "fuzzy": rule["fuzzy"]})
        return rule

    return await run_in_threadpool(add)


@router.patch("/api/watchlist/{watch_id}", dependencies=[OPERATOR])
async def patch_watch(request: Request, watch_id: int):
    svc = services(request)
    body = await json_body(request)
    fields = {}
    if "label" in body:
        fields["label"] = str_field(body, "label", max_len=80)
    for k in ("fuzzy", "active"):
        if k in body:
            fields[k] = bool_field(body, k)

    def patch():
        svc.store.update_watch(watch_id, **fields)
        return next((w for w in svc.store.list_watch() if w["id"] == watch_id), None)

    w = await run_in_threadpool(patch)
    if w is None:
        raise HTTPException(404, "No such rule.")
    record(request, "watchlist_change", target=f"rule {watch_id}", query=w["pattern"], detail=fields)
    return _shown(svc, w)


@router.delete("/api/watchlist/{watch_id}", dependencies=[OPERATOR])
def delete_watch(request: Request, watch_id: int):
    store = services(request).store
    rule = next((w for w in store.list_watch() if w["id"] == watch_id), None)
    if rule is None or not store.delete_watch(watch_id):
        raise HTTPException(404, "No such rule.")
    record(request, "watchlist_delete", target=f"rule {watch_id}", query=rule["pattern"])
    return {"ok": True}


MAX_BULK = 1000


@router.get("/api/alerts")
def alerts(request: Request, open: bool = False, limit: int = 100, plate: str = ""):
    key = None
    if plate:
        key, lost = plate_key(plate)
        if lost or not key or len(key) > 10:
            raise HTTPException(400, "plate is 1 to 10 letters A\u2013Z or digits.")
    if key:
        # a plate's alerts are a plate lookup: one row per plate (repeats within 10 s merge),
        # like the plate page, never folded into the 10-minute alerts_view row
        record(request, "plate_view", target=key, query=key, detail={"source": "alerts", "open": open},
               debounce=True)
    else:
        record(request, "alerts_view", detail={"open": open}, debounce=VIEW_DEBOUNCE_S)
    return services(request).store.list_alerts(unacked_only=open, limit=min(500, max(1, limit)), plate=key)


@router.post("/api/alerts/ack", dependencies=[OPERATOR])
async def ack(request: Request):
    """{"id": n, "outcome": ...} answers one alert. {"outcome": "dismissed", "ids": [...]}
    dismisses the open alerts among those ids (the ones the person saw), and only "dismissed":
    "confirmed" means someone compared that alert's photo with the plate. The outcome says what
    the person found: "confirmed", "misread" or "dismissed" (required)."""
    svc = services(request)
    body = await json_body(request) if await request.body() else {}
    alert_id, ids = body.get("id"), body.get("ids")
    if alert_id is not None and (isinstance(alert_id, bool) or not isinstance(alert_id, int)):
        raise HTTPException(400, "id must be an alert number.")
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        raise HTTPException(400, "Say what you found: outcome must be confirmed (you compared the photo and it "
                                 "matches), misread, or dismissed.")
    if alert_id is None and ids is None:
        raise HTTPException(400, "Say which alerts: id for one, or ids (the alerts shown) to dismiss several.")
    if alert_id is not None and ids is not None:
        raise HTTPException(400, "Send id or ids, not both.")
    user = request.state.user
    if ids is not None:
        if outcome != "dismissed":
            raise HTTPException(400, "Only dismiss alerts all at once. To mark one confirmed or misread, "
                                     "compare its photo with the plate and answer that alert.")
        if (not isinstance(ids, list) or not ids or len(ids) > MAX_BULK
                or any(isinstance(i, bool) or not isinstance(i, int) for i in ids)):
            raise HTTPException(400, f"ids must be a list of 1 to {MAX_BULK} alert numbers.")
        done = await run_in_threadpool(svc.store.dismiss_alerts, sorted(set(ids)), user.get("username", ""))
        record(request, "alert_ack", target=f"{len(done)} alerts", detail={"acked": len(done), "outcome": outcome,
                                                                          "ids": done})
        svc.bus.publish("alerts.ack", {"id": None, "ids": done, "outcome": outcome})
        return {"acked": len(done), "outcome": outcome, "ids": done}
    n = await run_in_threadpool(lambda: svc.store.ack_alert(alert_id, outcome, user.get("username", "")))
    record(request, "alert_ack", target=f"alert {alert_id}", detail={"acked": n, "outcome": outcome})
    svc.bus.publish("alerts.ack", {"id": alert_id, "outcome": outcome})
    return {"acked": n, "outcome": outcome}


# -- settings ---------------------------------------------------------------------
def _dir_bytes(path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


_storage: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # Services -> (monotonic time, sizes)
_storage_lock = threading.Lock()


def _storage_sizes(svc) -> dict:
    now = time.monotonic()
    with _storage_lock:
        hit = _storage.get(svc)
    if hit is not None and now - hit[0] < STORAGE_TTL:
        return hit[1]
    db = svc.store.path
    db_bytes = 0
    for p in db.parent.glob(db.name + "*"):  # the database plus its -wal and -shm files
        try:
            db_bytes += p.stat().st_size
        except OSError:
            pass
    sizes = {"db_bytes": db_bytes, "media_bytes": _dir_bytes(svc.store.media_dir)}
    with _storage_lock:
        _storage[svc] = (now, sizes)
    return sizes


def _forget_storage(svc) -> None:
    with _storage_lock:
        _storage.pop(svc, None)


def _settings_payload(svc, admin: bool = True) -> dict:
    """Settings as responses show them: the webhook address only to administrators, and to them
    only as scheme://host/… with `webhook_set` (its path and query usually hold a token)."""
    shown = {k: v for k, v in svc.settings().items() if admin or k not in ADMIN_SETTINGS}
    if admin:
        shown["webhook_set"] = bool(shown.get("webhook_url"))
        shown["webhook_url"] = webhook_shown(shown.get("webhook_url"))
    out = {"settings": shown, "regions": region_choices(),
           "vehicle_lookup": {"provider": provider_name(svc.vehicle_lookup), "error": svc.vehicle_lookup_error},
           "storage": {**_storage_sizes(svc), "events": svc.store.search(limit=1)[1], **svc.disk.status()}}
    if admin:  # {pending, dead, dropped, last_error}: last_error is a plain sentence, never the address
        out["webhook_status"] = svc.alerts.outbox.status()
    return out


@router.get("/api/settings")
def get_settings(request: Request):
    """Everyone signed in reads settings (the app needs regions and notification choices);
    only administrators see the webhook address, and only they change anything."""
    return _settings_payload(services(request), role_at_least(request.state.user["role"], "admin"))


@router.patch("/api/settings", dependencies=[ADMIN])
async def patch_settings(request: Request):
    svc = services(request)
    patch = await json_body(request)
    patch.pop("webhook_set", None)  # shown, not stored
    override_reason = patch.pop("blocked_override_reason", None)

    def apply():
        before = svc.settings()
        if "webhook_url" in patch and is_webhook_echo(patch["webhook_url"], before.get("webhook_url")):
            del patch["webhook_url"]  # the masked address came back unchanged: keep the stored one
        reason = None
        override = patch.get("blocked_override")
        code = patch.get("jurisdiction", before.get("jurisdiction")) or ""
        if override is True and before.get("blocked_override") and before.get("blocked_override_for") == code:
            del patch["blocked_override"]  # already attested for this place: nothing changes
        elif isinstance(override, bool) and (override or before.get("blocked_override")):
            # an attestation that use is lawful despite a ban (for this jurisdiction: a stale one
            # is made again), or its withdrawal: said why, and on the record
            reason = clean_reason(override_reason, "changing the camera override")
        elif override is False:
            del patch["blocked_override"]
        try:
            after = svc.update_settings(patch)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))
        changed = sorted(k for k in after if before.get(k) != after.get(k))
        if changed:  # the keys only: never a value (the webhook address can hold a token)
            record(request, "settings_change", detail={"keys": changed})
        if reason is not None and {"blocked_override", "blocked_override_for"} & set(changed):
            record(request, "override_on" if after["blocked_override"] else "override_off",
                   target=after.get("jurisdiction") or "", detail={"reason": reason})
        was, now = is_blocked(before), is_blocked(after)
        if now and not was:
            svc.cameras.stop_all()
        elif was and not now:
            svc.cameras.start_all()
        svc.bus.publish("settings", {})
        return _settings_payload(svc)

    return await run_in_threadpool(apply)


@router.get("/api/lan")
def lan_info(request: Request):
    """How to reach platescan from a phone: its addresses and a QR code of the first one. Empty
    unless the server accepts connections from other devices (who then sign in as anyone does)."""
    state = request.app.state
    lan, https = bool(getattr(state, "lan", False)), bool(getattr(state, "https", False))
    if not lan:
        return {"lan": False, "https": https, "urls": [], "qr_svg": None}
    server = request.scope.get("server") or (None, None)
    port = server[1] or request.url.port or 8765  # the port this server is listening on
    addresses = security.lan_addresses()
    if (hosts := getattr(state, "lan_hosts", None)) is not None:
        hosts.refresh(addresses)  # the addresses shown here are always ones the server answers at
    urls = security.lan_urls(https, port, addresses)
    qr = segno.make(urls[0]).svg_inline(scale=4, dark="#1f3b8f", light="#f2eee0") if urls else None
    return {"lan": True, "https": https, "urls": urls, "qr_svg": qr}


@router.delete("/api/data", dependencies=[ADMIN])
def delete_data(request: Request):
    """All history except reads on legal hold: {"ok": true, "held_kept": n}."""
    svc = services(request)
    total, held = svc.store.search(limit=1)[1], svc.store.search(limit=1, hold=True)[1]
    record(request, "delete_all", detail={"events": total - held, "held_kept": held})
    kept = 0
    try:
        kept = svc.store.delete_all()
    finally:
        svc.cameras.forget_stills()  # a stopped camera's last picture is data too
        svc.paths.media.mkdir(parents=True, exist_ok=True)  # /media is served from it
        _forget_storage(svc)
        svc.bus.publish("data.cleared", {})
    return {"ok": True, "held_kept": kept}


# -- the plate list -------------------------------------------------------------------
def _list_payload(reg) -> dict:
    if reg is None:
        return {"count": 0, "sample": []}
    return {"count": len(reg), "sample": [r.to_dict() for r in list(reg.records())[:5]]}


@router.get("/api/list")
def plate_list(request: Request):
    return _list_payload(services(request).registry)


def _duplicate_plates(text: str) -> list[tuple[str, list[int]]]:
    """[(plate key, the file's line numbers that hold it)] for plates listed more than once,
    as the registry would see them (ABC-123, abc 123 and ABC123 are one plate)."""
    lines: dict[str, list[int]] = {}
    reader = csv.DictReader(io.StringIO(text))
    try:
        for row in reader:
            key = clean_plate(row.get("plate") or "")
            if key:
                lines.setdefault(key, []).append(reader.line_num)
    except csv.Error:
        return []  # the registry's own load reports an unreadable file
    return [(k, v) for k, v in lines.items() if len(v) > 1]


def _replace_list(svc, data: bytes, request: Request | None = None) -> dict:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "The list must be a UTF-8 CSV file.")
    try:
        reader = csv.DictReader(io.StringIO(text))
        columns = set(reader.fieldnames or [])
        first = next(reader, None) if LIST_COLUMNS <= columns else None
    except csv.Error:
        raise HTTPException(400, "That file is not a readable CSV.")
    if not LIST_COLUMNS <= columns:
        raise HTTPException(400, "The CSV needs the columns id, plate, special_code.")
    if first is None:
        raise HTTPException(400, "The CSV has the right columns but no plates.")
    dupes = _duplicate_plates(text)
    if dupes:
        shown = "; ".join(f"{key} on lines {', '.join(map(str, lines))}" for key, lines in dupes[:10])
        more = f" (and {len(dupes) - 10} more)" if len(dupes) > 10 else ""
        raise HTTPException(400, f"Each plate can be on the list once. These are listed more than once "
                                 f"(spaces, dashes and letter case don't make a plate different): {shown}{more}.")
    target = svc.paths.plates_csv
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".csv")
    try:
        with os.fdopen(fd, "w", newline="") as f:
            f.write(text)
        # Load it before it replaces the old list: a file the registry can't read would
        # otherwise also stop the next startup.
        CsvRegistry(tmp)
    except Exception:
        os.unlink(tmp)
        raise HTTPException(400, "Could not read the list: every row needs an id, a plate and a special_code.")
    os.replace(tmp, target)
    svc.reload_registry()
    out = _list_payload(svc.registry)
    if request is not None:
        record(request, "list_import", detail={"plates": out["count"]})
    svc.bus.publish("list", {"count": out["count"]})
    return out


@router.post("/api/list", dependencies=[ADMIN])
async def replace_list(request: Request, file: UploadFile = File(...)):
    svc = services(request)
    data = await read_limited(file, 20 * 1024 * 1024)
    return await run_in_threadpool(_replace_list, svc, data, request)


@router.post("/api/notify/test", dependencies=[ADMIN])
def notify_test(request: Request):
    svc = services(request)
    record(request, "webhook_test")
    payload = {"test": True, "time": time.time()}
    web = svc.alerts.webhook.test_sync("platescan test", "If you can read this, alerts reach you.", payload) \
        if svc.alerts.webhook.enabled() else None
    mac = False
    for n in svc.alerts.notifiers:
        if n.enabled():
            n.send("platescan test", "If you can read this, alerts reach you.", payload)
            mac = True
    svc.bus.publish("alert", {"test": True, "label": "Test alert", "event": {"display": "TEST-123", "plate": "TEST123"}})
    return {"webhook": list(web) if web else None, "macos": mac}
