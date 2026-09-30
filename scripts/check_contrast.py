"""Check the web app's colour contrast: every text token, badge and control outline, both themes.

usage: uv run python scripts/check_contrast.py [--markdown]

Everything is read from platescan/static/app.css: the light tokens (every `:root` block),
the dark ones (`:root[data-theme="dark"], .night`), the colours built from them, the badge
mixes (.badge and its tones), the search field's hover (.search-btn:hover), the on switch's
edge (.switch input:checked), the chart bars' opacity (--bar-alpha), the button fills (.btn.primary, .btn.primary.danger and their
hover mixes, the secondary .btn), the alert count (.count) and the alert banner's icon
square (.alert-banner, .alert-banner.is-possible). A small evaluator understands the CSS
these use: hex, rgb(a), transparent, var() and color-mix(in srgb, ...), mixed in
gamma-encoded sRGB with premultiplied alpha, as browsers do. So a change to any of them in
the CSS is checked here; nothing is mirrored by hand.

Surfaces: --bg, --surface, --elevated and --elevated-2, plus what the page puts on them:
the hover --fill and the row --accent-tint on the cards and the page (lists sit on cards,
never on the bare --surface), and the translucent materials (the sidebar, the header, the
tab bar) over the page; the sidebar's hover and --selected grey carry only --text and the
accent icons. Text needs
4.5:1 (--text-3 only 3:1: it is kept for text of 17 px or more and non-essential hints);
control outlines, the focus ring, the sidebar's accent icons and the alert banner's icon
need 3:1. Exits 1 when a required pair falls short.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CSS = Path(__file__).resolve().parent.parent / "platescan" / "static" / "app.css"

RGB = tuple[float, float, float]
RGBA = tuple[float, float, float, float]


def hex_rgb(h: str) -> RGB:
    return rgba_of_hex(h)[:3]  # type: ignore[return-value]


def rgba_of_hex(h: str) -> RGBA:
    h = h.strip().lstrip("#")
    if len(h) in (3, 4):
        h = "".join(ch * 2 for ch in h)
    vals = [int(h[i:i + 2], 16) / 255 for i in range(0, len(h), 2)]
    if len(vals) == 3:
        vals.append(1.0)
    return tuple(vals)  # type: ignore[return-value]


def mix(a: RGB, b: RGB, p: float) -> RGB:
    """color-mix(in srgb, a p, b) for opaque colours"""
    return tuple(x * p + y * (1 - p) for x, y in zip(a, b))  # type: ignore[return-value]


def over(fg: RGBA, bg: RGB) -> RGB:
    """fg composited over an opaque bg"""
    a = fg[3]
    return tuple(f * a + b * (1 - a) for f, b in zip(fg[:3], bg))  # type: ignore[return-value]


def lum(c: RGB) -> float:
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a: RGB, b: RGB) -> float:
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# ---- reading app.css -----------------------------------------------------------------------

def split_top(text: str, sep: str = ",") -> list[str]:
    """Split on `sep` outside parentheses and quotes."""
    out, depth, quote, cur = [], 0, None, []
    for ch in text:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == sep and depth == 0:
            if "".join(cur).strip():
                out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        out.append(tail)
    return out


def declarations(body: str) -> dict[str, str]:
    decls = {}
    for d in split_top(body, ";"):
        if ":" in d:
            k, v = d.split(":", 1)
            decls[k.strip()] = v.strip()
    return decls


def rules(css: str, selector: str) -> dict[str, str]:
    """The declarations of every rule whose selector list includes `selector` exactly,
    merged in source order (media queries included)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out: dict[str, str] = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in (s.strip() for s in split_top(sel.strip())):
            out.update(declarations(body))
    return out


def tokens(decls: dict[str, str]) -> dict[str, str]:
    return {k[2:]: v for k, v in decls.items() if k.startswith("--")}


class Env:
    """Resolves colour expressions against one theme's custom properties."""

    def __init__(self, props: dict[str, str]):
        self.props = props

    def with_(self, **extra: str) -> "Env":
        return Env({**self.props, **{k.replace("_", "-"): v for k, v in extra.items()}})

    def var(self, text: str, depth: int) -> str:
        m = re.fullmatch(r"var\(\s*--([a-z0-9-]+)\s*(?:,(.*))?\)", text.strip(), re.S)
        if not m:
            raise ValueError(f"not a var(): {text}")
        name, fallback = m.group(1), m.group(2)
        if name in self.props:
            return self.props[name]
        if fallback is not None:
            return fallback.strip()
        raise KeyError(f"--{name} is not defined")

    def percent(self, text: str, depth: int = 0) -> float:
        text = text.strip()
        if text.startswith("var("):
            return self.percent(self.var(text, depth), depth + 1)
        m = re.fullmatch(r"calc\((.*)\)", text, re.S)
        if m:  # calc(<percent> * <number>)
            a, b = (x.strip() for x in m.group(1).split("*"))
            return self.percent(a, depth + 1) * float(b)
        if text.endswith("%"):
            return float(text[:-1]) / 100
        raise ValueError(f"not a percentage: {text}")

    def color(self, text: str, depth: int = 0) -> RGBA:
        if depth > 20:
            raise ValueError(f"var() loop at {text}")
        t = text.strip()
        if t.startswith("#"):
            return rgba_of_hex(t)
        if t == "transparent":
            return (0.0, 0.0, 0.0, 0.0)
        if t.startswith("var("):
            return self.color(self.var(t, depth), depth + 1)
        m = re.fullmatch(r"rgba?\((.*)\)", t, re.S)
        if m:
            parts = [p.strip() for p in re.split(r"[,\s/]+", m.group(1).strip()) if p.strip()]
            r, g, b = (float(p) / 255 for p in parts[:3])
            a = float(parts[3].rstrip("%")) / (100 if parts[3].endswith("%") else 1) if len(parts) > 3 else 1.0
            return (r, g, b, a)
        m = re.fullmatch(r"color-mix\((.*)\)", t, re.S)
        if m:
            args = split_top(m.group(1))
            if args[0].replace(" ", "") != "insrgb":
                raise ValueError(f"only color-mix(in srgb, ...) is supported: {t}")
            cols, pcts = [], []
            for arg in args[1:3]:
                pieces = split_top(arg, " ")
                # a trailing percentage (or var()/calc() giving one) follows the colour
                pct = None
                if len(pieces) > 1:
                    try:
                        pct = self.percent(pieces[-1], depth)
                        pieces = pieces[:-1]
                    except (ValueError, KeyError):
                        pct = None
                cols.append(self.color(" ".join(pieces), depth + 1))
                pcts.append(pct)
            p1, p2 = pcts
            if p1 is None and p2 is None:
                p1 = p2 = 0.5
            elif p1 is None:
                p1 = 1 - p2
            elif p2 is None:
                p2 = 1 - p1
            total = p1 + p2
            scale = min(1.0, total)  # percentages under 100% in total leave the result translucent
            p1, p2 = p1 / total, p2 / total
            (r1, g1, b1, a1), (r2, g2, b2, a2) = cols
            a = a1 * p1 + a2 * p2
            if a == 0:
                return (0.0, 0.0, 0.0, 0.0)
            rgb = tuple((c1 * a1 * p1 + c2 * a2 * p2) / a for c1, c2 in zip((r1, g1, b1), (r2, g2, b2)))
            return (*rgb, a * scale)  # type: ignore[return-value]
        raise ValueError(f"cannot read colour: {t}")

    def opaque(self, text: str) -> RGB:
        c = self.color(text)
        if abs(c[3] - 1) > 1e-6:
            raise ValueError(f"expected an opaque colour: {text}")
        return c[:3]  # type: ignore[return-value]


def themes(css: str | None = None) -> dict[str, dict]:
    css = CSS.read_text() if css is None else css
    light = tokens(rules(css, ":root"))
    dark = {**light, **tokens(rules(css, ':root[data-theme="dark"]'))}
    badge = rules(css, ".badge")
    tones = {k: {**badge, **rules(css, f".badge.{k}")} for k in ("green", "orange", "red", "blue", "neutral")}
    btn = rules(css, ".btn")
    btn_hover = rules(css, ".btn:hover")
    primary = rules(css, ".btn.primary")
    primary_hover = rules(css, ".btn.primary:hover")
    danger = rules(css, ".btn.primary.danger")
    danger_hover = rules(css, ".btn.primary.danger:hover")
    count = rules(css, ".count")
    banner = rules(css, ".alert-banner")
    possible = {**banner, **rules(css, ".alert-banner.is-possible")}
    alert_icon = rules(css, ".alert-icon")
    search_hover = rules(css, ".search-btn:hover")
    switch_on = rules(css, ".switch input:checked")
    out = {}
    for name, props in (("light", light), ("dark", dark)):
        env = Env(props)
        op = lambda k: env.opaque(f"var(--{k})")  # noqa: E731
        solid = {k: op(k) for k in ("bg", "surface", "elevated", "elevated-2")}
        # what the page lays on those surfaces
        layered = {}
        for s_name, s_col in solid.items():
            if s_name == "surface":  # lists sit on cards, never on the bare --surface
                continue
            layered[f"hover --fill on --{s_name}"] = over(env.color("var(--fill)"), s_col)
            layered[f"--accent-tint row on --{s_name}"] = over(env.color("var(--accent-tint)"), s_col)
        sidebar = over(env.color("var(--material-surface)"), solid["bg"])
        layered["sidebar material"] = sidebar
        selected = over(env.color("var(--selected)"), sidebar)
        sidebar_hover = over(env.color("var(--fill)"), sidebar)
        for s_name in ("bg", "elevated"):
            layered[f"header material over --{s_name}"] = over(env.color("var(--material)"), solid[s_name])
        surfaces = {**solid, **layered}
        text = {k: op(k) for k in ("text", "text-2", "text-3", "accent-text", "green-text", "orange-text", "red-text")}
        badges = {}
        for k, decls in tones.items():
            benv = env.with_(tone=decls["--tone"], tone_text=decls["--tone-text"])
            badges[k] = (benv.opaque(decls["color"]), benv.color(decls["background"]))
        fills = {
            "white on .btn.primary": (env.opaque(primary["color"]), {
                "fill": env.opaque(primary["background"]), "hover": env.opaque(primary_hover["background"])}),
            "white on .btn.primary.danger": (env.opaque(danger["color"]), {
                "fill": env.opaque(danger["background"]), "hover": env.opaque(danger_hover["background"])}),
            "white on .count (the alert count)": (env.opaque(count["color"]), {"fill": env.opaque(count["background"])}),
            "accent text on .btn (secondary)": (env.opaque(btn["color"]), {
                "fill": env.opaque(btn["background"]), "hover": env.opaque(btn_hover["background"])}),
            "--plate-ink on --plate (plate chip)": (op("plate-ink"), {"--plate": op("plate")}),
            "the search field's label on its hover fill": (env.opaque(search_hover["color"]), {
                "hover": env.opaque(search_hover["background"])}),
        }
        for k in ("box-yellow", "box-green", "box-orange", "box-red"):
            fills.setdefault("--box-ink on a box's label (over a photo)", (op("box-ink"), {}))[1][f"--{k}"] = op(k)
        alerts = {}
        for kind, decls in (("alert", banner), ("possible match", possible)):
            aenv = env.with_(alert_fill=decls["--alert-fill"])
            alerts[kind] = (aenv.opaque(alert_icon["color"]), aenv.opaque(alert_icon["background"]))
        # the on switch: its edge (the last colour in its box-shadow) against the page and cards
        switch_edge = env.opaque(split_top(switch_on["box-shadow"], " ")[-1])
        out[name] = {"switch_edge": switch_edge, "solid": solid, "surfaces": surfaces, "text": text, "badges": badges, "fills": fills,
                     "alerts": alerts, "accent": op("accent"),
                     "bar": (*op("accent"), env.percent("var(--bar-alpha)")), "sidebar_selected": selected, "sidebar_hover": sidebar_hover,
                     "control_line": {n: over(env.color("var(--control-line)"), c) for n, c in solid.items()},
                     "hairline": {n: over(env.color("var(--hairline)"), c) for n, c in solid.items()}}
    return out


def fmt(r: float | None) -> str:
    return "-" if r is None else f"{r:.2f}"


SOLID = ("bg", "surface", "elevated", "elevated-2")


def main(argv: list[str] | None = None, css: str | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    md = "--markdown" in argv
    failures = []
    rows = []

    def check(theme: str, label: str, fg: RGB | dict, surfaces: dict[str, RGB], need: float):
        """fg is a colour, or {surface name: colour} when the colour itself depends on the
        surface (a translucent outline composited on it)."""
        pair = lambda n: ratio(fg[n] if isinstance(fg, dict) else fg, surfaces[n])  # noqa: E731
        solid = [pair(k) if k in surfaces else None for k in SOLID]
        worst_name, worst = min(((n, pair(n)) for n in surfaces), key=lambda x: x[1])
        ok = worst >= need
        if not ok:
            failures.append(f"{theme} {label}: {worst:.2f} on {worst_name} (needs {need})")
        rows.append((theme, label, *solid, worst, worst_name, need, ok))

    for theme, t in themes(css).items():
        surf = t["surfaces"]
        for k, col in t["text"].items():
            check(theme, f"--{k}", col, surf, 3.0 if k == "text-3" else 4.5)
        for k, (fg, bg) in t["badges"].items():
            check(theme, f"badge text on .badge.{k}", fg, {n: over(bg, s) for n, s in t["solid"].items()}, 4.5)
        for label, (fg, fills) in t["fills"].items():
            check(theme, label, fg, fills, 4.5)
        for kind, (fg, bg) in t["alerts"].items():
            check(theme, f"alert banner icon, {kind}, on its square", fg, {"square": bg}, 3.0)
        check(theme, "--accent (focus ring, focused field outline)", t["accent"], t["solid"], 3.0)
        check(theme, "--text on the sidebar's --selected and hover", t["text"]["text"],
              {"sidebar --selected": t["sidebar_selected"], "sidebar hover": t["sidebar_hover"]}, 4.5)
        check(theme, "--accent icon on the sidebar's --selected", t["accent"], {"sidebar --selected": t["sidebar_selected"]}, 3.0)
        check(theme, "the on switch's edge (.switch input:checked)", t["switch_edge"], t["solid"], 3.0)
        check(theme, "chart bars (--accent at --bar-alpha) on their card", {n: over(t["bar"], c) for n, c in t["solid"].items()},
              {k: t["solid"][k] for k in ("bg", "elevated", "elevated-2")}, 3.0)
        check(theme, "--control-line (outlines of fields, switches)", t["control_line"], t["solid"], 3.0)
        check(theme, "--hairline (decorative dividers)", t["hairline"], t["solid"], 0)

    if md:
        print("| Theme | Pair | on --bg | on --surface | on --elevated | on --elevated-2 | Worst case | Where | Needs |")
        print("|---|---|---|---|---|---|---|---|---|")
        for theme, label, r1, r2, r3, r4, worst, where, need, ok in rows:
            needs = f"{need}:1" if need else "none"
            print(f"| {theme} | {label} | {fmt(r1)} | {fmt(r2)} | {fmt(r3)} | {fmt(r4)} | {worst:.2f}{'' if ok else ' FAIL'} | {where} | {needs} |")
    else:
        for theme, label, r1, r2, r3, r4, worst, where, need, ok in rows:
            print(f"{'ok  ' if ok else 'FAIL'} {theme:5} {label:48} {fmt(r1):>5} {fmt(r2):>5} {fmt(r3):>5} {fmt(r4):>5}  worst {worst:5.2f} ({where})")
    if failures:
        print("\n".join(["", "Short of the target:", *failures]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
