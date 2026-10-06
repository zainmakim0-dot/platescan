"""The app's side of accounts, checked on disk: who is signed in, role-aware views, the
admin-only screens, and the reason asked for before every export."""
import re
from pathlib import Path

STATIC = Path(__file__).parent.parent / "platescan" / "static"
JS = STATIC / "js"


def _read(rel: str) -> str:
    return (STATIC / rel).read_text()


def test_session_module_exports_the_account_helpers():
    src = _read("js/session.js")
    for name in ("loadMe", "can", "canOperate", "isAdmin", "changePassword", "changePurpose", "accountPanel",
                 "openAccount"):
        assert re.search(rf"export\s+(async\s+)?(function|const)\s+{name}\b", src), name
    assert "/api/me/password" in src and "/api/me/purpose" in src


def test_shell_loads_the_account_before_any_view():
    app = _read("js/app.js")
    assert app.index("await loadMe()") < app.index("render({ focus: false })")
    html = _read("index.html")
    assert 'id="account-btn"' in html and 'id="sheet-account"' in html


def test_sign_out_posts_to_logout():
    api = _read("js/api.js")
    assert "fetch('/logout', { method: 'POST'" in api
    assert "/login?next=" in api


def test_required_dialog_cannot_be_dismissed():
    ui = _read("js/ui.js")
    assert "required = false" in ui and "addEventListener('cancel'" in ui
