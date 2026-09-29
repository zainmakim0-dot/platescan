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
    files = ["app.css", "favicon.svg", "js/app.js", "js/api.js", "js/ui.js", "js/motion.js"]
    files += [f"js/views/{v}.js" for v in VIEWS]
    for rel in files:
        p = STATIC / rel
        assert p.is_file() and p.stat().st_size > 0, rel


def test_views_export_mount():
    for v in VIEWS:
        src = (STATIC / "js" / "views" / f"{v}.js").read_text()
        assert re.search(r"export\s+function\s+mount\s*\(", src), v


MOTION_HELPERS = ("reveal", "countUp", "flipIn", "glint", "scanSweep", "lockOn", "pulse", "routeTransition", "sequence",
                  "springSwitch")


def test_motion_exports_the_helpers():
    src = (STATIC / "js" / "motion.js").read_text()
    for name in MOTION_HELPERS:
        assert re.search(rf"export\s+(async\s+)?function\s+{name}\s*\(", src), name
    # every helper respects reduced motion, and the shell uses the route transition
    assert "prefers-reduced-motion" in src
    assert "routeTransition" in (STATIC / "js" / "app.js").read_text()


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


def _declarations(css: str, selector: str) -> list[str]:
    start = css.index(selector)
    body = css[css.index("{", start) + 1:css.index("}", start)]
    return [d.strip() for d in body.split(";") if d.strip()]


def test_daylight_tokens_match_in_both_blocks():
    # Daylight is defined twice (the system preference, and the toggle's data-theme); they
    # must never drift apart.
    css = (STATIC / "app.css").read_text()
    assert _declarations(css, ':root:not([data-theme="dark"])') == _declarations(css, ':root[data-theme="light"]')


def _contrast_script():
    import importlib.util

    path = Path(__file__).parent.parent / "scripts" / "check_contrast.py"
    spec = importlib.util.spec_from_file_location("check_contrast", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_colour_contrast_meets_targets(capsys):
    assert _contrast_script().main([]) == 0, capsys.readouterr().out


def test_contrast_check_reads_every_colour_from_the_css(capsys):
    # The derived colours (mixes, glows, badges, the banner's tone, the danger fill) are read
    # from app.css, not mirrored by hand: drift in any of them fails the gate.
    mod = _contrast_script()
    css = (STATIC / "app.css").read_text()
    for old, new, reported in (
        ("--dusk-text: color-mix(in srgb, var(--dusk) 85%, var(--ink));",
         "--dusk-text: color-mix(in srgb, var(--dusk) 100%, var(--ink));", "night --dusk-text:"),
        ("background: color-mix(in srgb, var(--tone) 16%, transparent);",
         "background: color-mix(in srgb, var(--tone) 60%, transparent);", "badge text on stop badge:"),
        ("--glow-xenon: 13%;", "--glow-xenon: 70%;", "road under xenon glow"),
        ("--stop-fill: color-mix(in srgb, var(--stop) 76%, #000);",
         "--stop-fill: color-mix(in srgb, var(--stop) 88%, #000);", "night white label on --stop-fill"),
        # the daylight possible-match banner drawn in the bright amber fill: 1.7:1
        (".alert-banner.is-possible { --alert-tone: var(--amber);",
         ".alert-banner.is-possible { --alert-tone: var(--amber-fill);", "daylight alert banner border, possible match"),
        # the daylight current-hour column, too pale to see on a white panel
        ("\n  --amber-bar: color-mix(in srgb, var(--amber-fill) 25%, var(--amber));",
         "\n  --amber-bar: color-mix(in srgb, var(--amber-fill) 70%, var(--amber));", "daylight --amber-bar (amber data marks):"),
    ):
        assert css.count(old) == 1, old
        assert mod.main([], css=css.replace(old, new)) == 1, new
        assert reported in capsys.readouterr().out, new


# Every colour token the night theme sets, base and derived: a .night part of the page (Live's
# viewfinder) must get all of them, or it mixes night colours with daylight ones.
NIGHT_TOKENS = (
    "road", "road-2", "road-3", "line", "ink", "fog", "amber", "amber-fill", "amber-ink", "go", "stop", "xenon",
    "dusk", "plate", "plate-ink", "amber-text", "go-text", "stop-text", "xenon-text", "dusk-text", "line-strong",
    "stop-fill", "amber-bar", "amber-core", "glow-amber", "glow-xenon", "glow-dusk", "hi", "scrim", "emboss",
    "plate-drop", "shadow-dialog", "shadow-float", "beam", "beam-core", "beam-go", "beam-amber", "beam-stop",
    "beam-ink", "tint", "fog-raised", "glass", "glass-3", "glass-bar",
)


def _rule_bodies(css: str) -> list[tuple[list[str], str]]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [([x.strip() for x in sel.split(",")], body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def test_night_scope_is_shared():
    css = (STATIC / "app.css").read_text()
    night = [body for sels, body in _rule_bodies(css) if sorted(sels) == [".night", ":root"]]
    assert len(night) == 1, "app.css needs one `:root, .night { ... }` block with the night colours"
    declared = set(re.findall(r"--([a-z0-9-]+)\s*:", night[0]))
    assert set(NIGHT_TOKENS) <= declared, sorted(set(NIGHT_TOKENS) - declared)
    # Both daylight blocks (the system preference, inside @media (prefers-color-scheme: light),
    # and the toggle's data-theme) reach :root only, so a .night part keeps its night values;
    # and every token either of them changes is one the night scope sets again.
    daylight = (':root:not([data-theme="dark"])', ':root[data-theme="light"]')
    blocks = [(sels, body) for sels, body in _rule_bodies(css) if any(d in sels for d in daylight)]
    assert len(blocks) == 2, [sels for sels, _ in blocks]
    for sels, body in blocks:
        assert not any(".night" in x for x in sels), sels
        changed = set(re.findall(r"--([a-z0-9-]+)\s*:", body))
        assert changed and changed <= declared, (sels, sorted(changed - declared))
    for sels, _ in _rule_bodies(css):
        if any("light" in x for x in sels):
            assert not any(".night" in x for x in sels), sels


def test_live_viewfinder_uses_the_night_scope():
    live_css = (STATIC / "css" / "live.css").read_text()
    for token in ("road", "road-2", "road-3", "line", "ink", "fog", "amber", "go", "stop", "xenon", "dusk", "amber-text",
                  "stop-text", "line-strong", "hi", "emboss"):
        assert not re.search(rf"--{token}\s*:", live_css), f"live.css copies --{token}; use the .night scope"
    assert "'live-stage night'" in (STATIC / "js" / "views" / "live.js").read_text()


def test_pulse_bumps_take_over_instead_of_stacking():
    # A burst of alerts pulses the alert count once per alert; each bump is composite 'add', so
    # bumps left running would multiply (10 alerts made the rail's count 3x its size). pulse()
    # names its bump and a new pulse cancels a running one, carrying on from its scale.
    src = (STATIC / "js" / "motion.js").read_text()
    body = src[src.index("export function pulse("):src.index("export function headlight(")]
    assert "bump.id = BUMP" in body and "a.id !== BUMP" in body and "a.cancel()" in body
    assert ":scope > .pulse-ring" in body  # one ring at a time too
