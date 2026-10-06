"""The single-page app's shell and assets, checked on disk.

The served-route checks (SPA routes returning index.html, /static/* mounted) belong with
the JSON API's tests; these guard the files themselves: the shell's references, every
module the router loads, the vendored plate font, the design tokens, and the no-HTML-strings
rule.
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
    files = ["app.css", "favicon.svg", "js/app.js", "js/api.js", "js/ui.js", "js/motion.js", "js/session.js"]
    files += [f"js/views/{v}.js" for v in VIEWS]
    for rel in files:
        p = STATIC / rel
        assert p.is_file() and p.stat().st_size > 0, rel


def test_views_export_mount():
    for v in VIEWS:
        src = (STATIC / "js" / "views" / f"{v}.js").read_text()
        assert re.search(r"export\s+function\s+mount\s*\(", src), v


MOTION_HELPERS = ("reveal", "countUp", "flipIn", "scanSweep", "lockOn", "pulse", "routeTransition", "sequence", "segPill")


def test_motion_exports_the_helpers():
    src = (STATIC / "js" / "motion.js").read_text()
    for name in MOTION_HELPERS:
        assert re.search(rf"export\s+(async\s+)?function\s+{name}\s*\(", src), name
    # every helper respects reduced motion, and the shell uses the route transition
    assert "prefers-reduced-motion" in src
    assert "routeTransition" in (STATIC / "js" / "app.js").read_text()


def test_fonts_are_vendored_with_licence():
    # The Apple look sets everything in the system font; only the plate face keeps its font.
    fonts = sorted(p.name for p in (STATIC / "fonts").glob("*.woff2"))
    assert fonts == ["barlow-condensed-700.woff2"], fonts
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


def test_dark_tokens_match_in_both_blocks():
    # Dark is defined twice (the system preference, and the toggle's data-theme with the
    # .night scope); they must never drift apart.
    css = (STATIC / "app.css").read_text()
    a = _declarations(css, ':root:not([data-theme="light"])')
    assert a and a == _declarations(css, ':root[data-theme="dark"], .night')


def test_shell_has_no_night_drive_layers():
    html = (STATIC / "index.html").read_text()
    css = (STATIC / "app.css").read_text()
    for gone in ("atmos", "glow-", "nav-lane", "tabs-lane"):
        assert gone not in html, gone
    for gone in (".atmos", ".glow", ".nav-lane", ".tabs-lane", "alert-beacon", "feTurbulence", "streak", "drift-"):
        assert gone not in css, gone
    assert "alert-beacon" not in (STATIC / "js" / "app.js").read_text()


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
    # The tokens and the colours built from them (badge mixes, button fills, the banner's
    # icon square, the row tint) are read from app.css, not mirrored by hand: drift in any of
    # them fails the gate.
    mod = _contrast_script()
    css = (STATIC / "app.css").read_text()
    for old, new, reported in (
        # the plugin's secondary text: 3.6:1 on white
        ("--text-2: #6E6E73;", "--text-2: #86868B;", "light --text-2:"),
        # the spec's first outline value: 1.7:1
        ("--control-line: rgba(0, 0, 0, .42);", "--control-line: rgba(0, 0, 0, .22);", "light --control-line"),
        ("background: color-mix(in srgb, var(--tone) 12%, transparent);",
         "background: color-mix(in srgb, var(--tone) 60%, transparent);", "badge text on .badge.red:"),
        # white on the dark theme's bright blue: 3.0:1
        ("--accent-fill: #0071E3;", "--accent-fill: #2997FF;", "white on .btn.primary:"),
        # the spec's first chart bars: the accent at 35% is 1.6:1 on a card
        ("--bar-alpha: 74%;", "--bar-alpha: 35%;", "chart bars"),
        (".alert-banner.is-possible { --alert-fill: #C93400;", ".alert-banner.is-possible { --alert-fill: var(--orange);",
         "light alert banner icon, possible match"),
        # (the dark block the toggle and .night read; the media block must equal it, above)
        ("\n  --accent-tint: rgba(41, 151, 255, .12);", "\n  --accent-tint: rgba(41, 151, 255, .3);", "dark --accent-text:"),
    ):
        assert css.count(old) == 1, old
        assert mod.main([], css=css.replace(old, new)) == 1, new
        assert reported in capsys.readouterr().out, new


def _rule_bodies(css: str) -> list[tuple[list[str], str]]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [([x.strip() for x in sel.split(",")], body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


# The Night drive's token names. The Apple look replaced them; none may come back, defined or used.
OLD_TOKENS = (
    "road", "road-2", "road-3", "line", "line-strong", "ink", "fog", "fog-raised", "tint", "amber", "amber-fill",
    "amber-text", "amber-ink", "amber-bar", "amber-core", "go", "go-text", "stop", "stop-text", "stop-fill", "xenon",
    "xenon-text", "dusk", "dusk-text", "beam", "beam-core", "beam-go", "beam-amber", "beam-stop", "beam-ink", "glass",
    "glass-3", "glass-bar", "hi", "emboss", "glow-amber", "glow-xenon", "glow-dusk", "grain", "plate-drop",
    "shadow-dialog", "shadow-float", "font-body", "font-display", "ease-out", "ease-spring", "t-fast", "t", "t-slow",
    "t-hero", "blur",
)
# ...and its badge and status-dot tone classes, renamed for the colour they show
OLD_TONES = ("go", "amber", "stop", "xenon", "dusk", "fog")


def test_night_scope_is_shared():
    # A .night part of the page (Live's viewfinder) stays dark in both themes: it must get
    # every colour the dark theme sets, and every colour built from them must be worked out
    # again inside it (a custom property is computed where it is declared).
    css = (STATIC / "app.css").read_text()
    bodies = _rule_bodies(css)
    light = [body for sels, body in bodies if sels == [":root"] and "--bg:" in body]
    dark = [body for sels, body in bodies if sels == [':root[data-theme="dark"]', ".night"]]
    built = [body for sels, body in bodies if sels == [":root", ".night"]]
    assert len(light) == 1 and len(dark) == 1 and len(built) == 1
    names = lambda body: set(re.findall(r"--([a-z0-9-]+)\s*:", body))  # noqa: E731
    assert names(light[0]) == names(dark[0]), sorted(names(light[0]) ^ names(dark[0]))
    assert not set(OLD_TOKENS) & names(built[0]), sorted(set(OLD_TOKENS) & names(built[0]))
    for sels, _ in bodies:
        if any("light" in x for x in sels):
            assert not any(".night" in x for x in sels), sels


def test_no_night_drive_tokens_or_tone_classes_are_left():
    sources = [*STATIC.rglob("*.css"), *(STATIC / "js").rglob("*.js")]
    for path in sources:
        text = path.read_text()
        for name in OLD_TOKENS:
            assert not re.search(rf"--{re.escape(name)}\s*[:),]", text), f"{path.name} uses --{name}"
    css = "".join(p.read_text() for p in STATIC.rglob("*.css"))
    for tone in OLD_TONES:
        assert not re.search(rf"\.(badge|dot)\.{tone}\b", css), tone
        assert f".tone-{tone}" not in css, tone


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
    assert ":scope > .pulse-tint" in body  # one tint at a time too
