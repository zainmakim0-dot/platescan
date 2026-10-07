"""The SPA's ship-readiness parts, checked on disk: alert outcomes (verify before acting),
legal holds and data-subject requests, Settings -> Compliance and Storage, and the blocked
jurisdiction. Plus a guard that every named import resolves to an export of its module."""
import re
from pathlib import Path

STATIC = Path(__file__).parent.parent / "platescan" / "static"
JS = STATIC / "js"


def _src(rel: str) -> str:
    return (JS / rel).read_text()


def _all_js() -> dict[Path, str]:
    return {p: p.read_text() for p in JS.rglob("*.js")}


def _exports(text: str) -> set[str]:
    names = set(re.findall(r"export\s+(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z_$][\w$]*)", text))
    for group in re.findall(r"export\s*\{([^}]*)\}", text):
        for part in group.split(","):
            part = part.strip()
            if part:
                names.add(part.split(" as ")[-1].strip())
    return names


def test_every_named_import_is_exported():
    for path, text in _all_js().items():
        for names, target in re.findall(r"import\s*\{([^}]*)\}\s*from\s*'([^']+)'", text):
            mod = (path.parent / target).resolve()
            exported = _exports(mod.read_text())
            for name in names.split(","):
                name = name.strip().split(" as ")[0].strip()
                if name:
                    assert name in exported, (path.name, target, name)


# ---- slice 1: alert outcomes ---------------------------------------------------------

def test_only_ui_posts_alert_acks_and_always_with_an_outcome():
    for path, text in _all_js().items():
        if path.name != "ui.js":
            assert "/api/alerts/ack" not in text, path.name
    ui = _src("ui.js")
    assert re.search(r"export function ackAlert\(id, outcome\)", ui)
    assert "{ id, outcome }" in ui
    # several at once only as "dismissed", and only the ids the person saw (F6)
    assert "{ outcome: 'dismissed', ids }" in ui and "{ outcome }" not in ui
    # every call names an outcome the server accepts (or passes one picked in outcomeChoice)
    for path, text in _all_js().items():
        for call in re.findall(r"ackAlert\(([^)]*)\)", text):
            if path.name == "ui.js" and call == "id, outcome":
                continue
            assert "," in call, (path.name, call)
            assert re.search(r"'(confirmed|misread|dismissed)'|outcome", call), (path.name, call)


def test_outcome_choice_offers_the_three_answers():
    ui = _src("ui.js")
    for outcome in ("confirmed", "misread", "dismissed"):
        assert f"'data-outcome': '{outcome}'" in ui
    assert "I checked the photo: it’s this plate" in ui
    assert "Unverified machine read — compare the photo with the plate before acting." in ui


def test_every_alert_display_shows_the_notice_and_the_answers():
    for rel in ("app.js", "views/overview.js", "views/watchlist.js", "views/plate.js"):
        text = _src(rel)
        assert "verifyNotice(" in text, rel
        assert "outcomeChoice(" in text, rel
    for rel in ("views/watchlist.js", "views/plate.js"):
        assert "outcomeLine(" in _src(rel), rel


def test_camera_health_messages_are_handled():
    app = _src("app.js")
    assert "'camera.offline'" in app and "'camera.online'" in app
    assert "bus.on('camera.offline'" in app and "bus.on('camera.online'" in app
    assert "camera.offline" in _src("views/cameras.js")


# ---- slice 2: legal holds and requests from a plate's owner -------------------------

def test_reasons_go_through_the_one_reason_dialog():
    ui = _src("ui.js")
    assert re.search(r"export function askReason\(", ui)
    assert "return askReason({" in ui  # exportWithReason is built on it
    plate = _src("views/plate.js")
    assert plate.count("askReason({") >= 2  # the hold and the deletion request
    assert "hold: on, reason" in plate


def test_plate_page_offers_holds_and_owner_requests():
    plate = _src("views/plate.js")
    assert "/export.zip" in plate and "exportWithReason(" in plate
    assert "send('DELETE', url(`/api/plates/" in plate and "held_back" in plate
    assert "Export everything for this plate" in plate
    assert "Delete every sighting of this plate" in plate
    assert "disabled: Boolean(ev.hold)" in plate
    assert "release the hold before deleting" in plate
    assert "holdBadge(ev)" in plate and "holdBadge(ev)" in _src("views/plates.js")
    assert "On legal hold" in _src("ui.js")


def test_plates_list_filters_by_hold():
    plates = _src("views/plates.js")
    assert "hold: s.hold ? 1 : undefined" in plates
    assert "u.set('hold', '1')" in plates
    assert "'On hold'" in plates


# ---- slice 3: Settings -> Compliance --------------------------------------------------

def test_compliance_settings_cover_every_key():
    src = _src("views/settings-compliance.js")
    for key in ("operator_name", "operator_contact", "operator_website", "jurisdiction", "sharing_statement",
                "signage_confirmed", "blocked_override", "blocked_override_reason"):
        assert key in src, key
    assert "get('/api/compliance')" in src
    assert "askReason({" in src  # the override says why, both ways
    assert "'/privacy'" in src and "'/signage'" in src
    assert "disclaimer" in src and "checklist" in src
    # the policy must be on the operator's own website: /privacy is only on this Mac or the network
    assert "only on this Mac or your local network" in src
    assert "The printed sign links to this address" in src


def test_settings_page_shows_compliance_by_role():
    settings = _src("views/settings.js")
    assert "complianceGroup(" in settings and "complianceNote(" in settings
    assert "compliance.retentionGuide" in settings


def test_live_stops_on_a_refusal():
    live = _src("views/live.js")
    assert "err.status === 409" in live and "stop(refused)" in live
