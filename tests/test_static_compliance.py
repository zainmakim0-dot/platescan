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
    assert "{ outcome }" in ui and "{ id, outcome }" in ui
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
