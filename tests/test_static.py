"""The single-page app's shell and assets, checked on disk.

The served-route checks (SPA routes returning index.html, /static/* mounted) belong with
the JSON API's tests; these guard the files themselves: the shell's references, every
module the router loads, the vendored fonts, and the no-HTML-strings rule.
"""
import re
from pathlib import Path

STATIC = Path(__file__).parent.parent / "platescan" / "static"
VIEWS = ("overview", "scan", "live", "cameras", "plates", "plate", "watchlist", "settings")


def test_shell_references_local_assets_only():
    html = (STATIC / "index.html").read_text()
    assert '<script type="module" src="/static/js/app.js"' in html
    assert 'href="/static/app.css"' in html
    assert 'href="/static/favicon.svg"' in html
    assert "fonts.googleapis" not in html and "fonts.gstatic" not in html
    for hook in ('id="view"', 'id="title"', 'id="conn"', 'id="toasts"', 'id="alert-banner"',
                 'class="rail"', 'class="tabs"', 'class="skip"'):
        assert hook in html, hook


def test_every_asset_exists():
    files = ["app.css", "favicon.svg", "js/app.js", "js/api.js", "js/ui.js"]
    files += [f"js/views/{v}.js" for v in VIEWS]
    for rel in files:
        p = STATIC / rel
        assert p.is_file() and p.stat().st_size > 0, rel


def test_views_export_mount():
    for v in VIEWS:
        src = (STATIC / "js" / "views" / f"{v}.js").read_text()
        assert re.search(r"export\s+function\s+mount\s*\(\s*root\s*,\s*params\s*\)", src), v


def test_fonts_are_vendored_with_licence():
    fonts = sorted(p.name for p in (STATIC / "fonts").glob("*.woff2"))
    assert len(fonts) >= 4, fonts
    for p in (STATIC / "fonts").glob("*.woff2"):
        assert p.read_bytes()[:4] == b"wOF2", p.name
    assert "SIL Open Font License" in (STATIC / "fonts" / "OFL.txt").read_text()
    css = (STATIC / "app.css").read_text()
    for name in fonts:
        assert f"/static/fonts/{name}" in css, name
    assert "fonts.googleapis" not in css and "fonts.gstatic" not in css


def test_old_pages_are_gone():
    assert not (STATIC / "live.html").exists()
    assert not (STATIC / "lot.html").exists()


def test_no_innerhtml_in_app_code():
    for js in (STATIC / "js").rglob("*.js"):
        text = js.read_text()
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            assert banned not in text, (js.name, banned)
