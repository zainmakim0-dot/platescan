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


def test_views_check_the_role_before_offering_changes():
    # Each view that changes something asks the session what the role may do.
    for view, helper in (("overview", "canOperate"), ("scan", "canOperate"), ("live", "canOperate"),
                         ("cameras", "isAdmin"), ("plate", "canOperate"), ("plates", "isAdmin"),
                         ("watchlist", "canOperate")):
        src = _read(f"js/views/{view}.js")
        assert "from '../session.js'" in src and f"{helper}()" in src, view


def test_masked_camera_source_is_not_sent_back_unedited():
    src = _read("js/views/cameras.js")
    assert "delete payload.source" in src
    assert "camera_id: cam.id" in src


def test_settings_has_no_access_code_any_more():
    src = _read("js/views/settings.js") + _read("css/settings.css")
    for gone in ("access_code", "--new-code", "access code", "s-code-chip"):
        assert gone not in src, gone


def test_settings_manage_users_and_reasons_for_administrators():
    src = _read("js/views/settings-accounts.js")
    for call in ("'/api/users'", "`/api/users/${u.id}`", "purposes: next"):
        assert call in src, call
    settings = _read("js/views/settings.js")
    assert "audit_retention_days" in settings and "require_purpose" in src
    assert "usersGroup(kit)" in settings and "accessGroup(kit)" in settings


def test_audit_page_is_routed_and_admin_only():
    assert (STATIC / "js" / "views" / "audit.js").is_file() and (STATIC / "css" / "audit.css").is_file()
    src = _read("js/views/audit.js")
    assert re.search(r"export\s+function\s+mount\s*\(", src)
    assert "isAdmin()" in src and "'/api/audit'" in src and "'/api/audit/verify'" in src and "/api/audit.csv" in src
    assert "view: 'audit'" in _read("js/app.js")
    html = _read("index.html")
    assert 'href="/static/css/audit.css"' in html and 'data-route="audit"' in html


def test_every_export_asks_for_a_reason():
    assert "export function exportWithReason" in _read("js/ui.js")
    for rel in ("js/views/plates.js", "js/views/settings.js", "js/views/audit.js"):
        src = _read(rel)
        assert "exportWithReason(" in src, rel
        # no bare download links to an export: each goes through the reason dialog
        assert not re.search(r"href: '/api/(events\.csv|events\.jsonl|export/corrections\.zip|audit\.csv)'", src), rel
