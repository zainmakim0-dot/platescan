"""Check the web app's colour contrast: every text token and control outline, both themes.

usage: uv run python scripts/check_contrast.py [--markdown]

Everything is read from platescan/static/app.css: the base tokens (the night block in
":root, .night", the daylight block in :root[data-theme="light"]), the derived colours (the
*-text mixes, --line-strong, --amber-bar, --glass, --glass-3, --stop-fill, the --beam tones
laid over photos), the atmosphere glows (.glow-*), the badge
mixes (.badge), the alert banner's tones (.alert-banner, .alert-icon) and the solid danger
button (.btn.primary.danger). A small evaluator understands the CSS these use: hex, rgb(a),
transparent, var() and color-mix(in srgb, ...), mixed in gamma-encoded sRGB with
premultiplied alpha, as browsers do. So a change to any of them in the CSS is checked
here; nothing is mirrored by hand.

Surfaces checked: --road, --road-2, --road-3 (the spec's requirement), plus the worst case
the page can produce: the page base under the brightest point of each atmosphere glow, and
glass panels (--glass) and raised glass (--glass-3) over those. Text needs 4.5:1; control
outlines, amber data marks (--amber-bar), the focus ring, the alert banner's border and bell
need 3:1. Exits 1 when a required pair falls short.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CSS = Path(__file__).resolve().parent.parent / "platescan" / "static" / "app.css"

RGB = tuple[float, float, float]
RGBA = tuple[float, float, float, float]

# A button's label sits in the middle: its glyph tops were measured at 34.7% of the height
# or lower (.btn 38.8%, .btn.sm 34.7%, both at 37.8% or lower on coarse pointers). A top
# highlight gradient is checked a little higher, at 30%, where it is stronger.
LABEL_TOP = 0.30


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


def gradient_alpha_white(text: str, y: float) -> float:
    """The alpha of a white linear-gradient(180deg, rgba(255,255,255,a0), ... stop%) at height
    fraction `y`. Stops without a position get 0% (first) and 100% (last)."""
    m = re.fullmatch(r"linear-gradient\((.*)\)", text.strip(), re.S)
    if not m:
        raise ValueError(f"not a linear-gradient: {text}")
    args = split_top(m.group(1))
    if args[0].endswith("deg") or args[0].startswith("to "):
        args = args[1:]
    stops = []
    for i, arg in enumerate(args):
        pieces = split_top(arg, " ")
        pos = float(pieces[-1][:-1]) / 100 if len(pieces) > 1 and pieces[-1].endswith("%") else None
        col = Env({}).color(" ".join(pieces[:-1]) if pos is not None else arg)
        if col[:3] != (1.0, 1.0, 1.0) and col[3] > 0:
            raise ValueError(f"only a white highlight is supported: {arg}")
        if pos is None:
            pos = 0.0 if i == 0 else 1.0  # (the only unpositioned stops here are the first and last)
        stops.append((pos, col[3]))
    if y <= stops[0][0]:
        return stops[0][1]
    for (p0, a0), (p1, a1) in zip(stops, stops[1:]):
        if p0 <= y <= p1:
            return a0 + (a1 - a0) * ((y - p0) / (p1 - p0) if p1 > p0 else 1)
    return stops[-1][1]


def themes(css: str | None = None) -> dict[str, dict]:
    css = CSS.read_text() if css is None else css
    night = tokens(rules(css, ":root"))
    day = {**night, **tokens(rules(css, ':root[data-theme="light"]'))}
    badge = rules(css, ".badge")
    banner = rules(css, ".alert-banner")
    possible = {**banner, **rules(css, ".alert-banner.is-possible")}
    icon = rules(css, ".alert-icon")
    red_icon = rules(css, ".alert-banner:not(.is-possible) .alert-icon")
    danger = rules(css, ".btn.primary.danger")
    out = {}
    for name, props in (("night", night), ("daylight", day)):
        env = Env(props)
        c = {k: env.opaque(f"var(--{k})") for k in ("road", "road-2", "road-3", "line", "ink", "fog", "amber", "amber-fill",
                                                   "amber-ink", "go", "stop", "xenon", "dusk", "plate", "plate-ink")}
        text = {k: env.opaque(f"var(--{k}-text)") for k in ("amber", "go", "stop", "xenon", "dusk")}
        glass, glass3 = env.color("var(--glass)"), env.color("var(--glass-3)")
        # the brightest point of each glow: the radial gradient's first stop
        glows = {}
        for g in ("amber", "xenon", "dusk"):
            bg = rules(css, f".glow-{g}")["background"]
            first = split_top(re.fullmatch(r"radial-gradient\((.*)\)", bg, re.S).group(1))[1]
            glows[g] = env.color(re.sub(r"\s+0%$", "", first))
        bases = {"road": c["road"], **{f"road under {g} glow": over(col, c["road"]) for g, col in glows.items()}}
        extra = {}
        for k, v in bases.items():
            extra[f"glass panel over {k}"] = over(glass, v)
            extra[f"raised glass over {k}"] = over(glass3, v)
        solid = {"road": c["road"], "road-2": c["road-2"], "road-3": c["road-3"]}
        worst = {**bases, "road-2": c["road-2"], "road-3": c["road-3"], **extra}
        badges = {}
        for k in ("amber", "go", "stop", "xenon", "dusk", "fog"):
            benv = env.with_(tone=f"var(--{k})")
            badges[k] = (benv.opaque(badge["color"]), benv.color(badge["background"]))
        # the alert banner is raised glass over whatever the page shows under it
        under = {**solid, **worst}
        banner_surf = {f"banner over {n}": over(env.color(banner["background"]), s) for n, s in under.items()}
        alerts = {}
        for kind, decls, bell_decl in (("alert", banner, red_icon), ("possible match", possible, {})):
            aenv = env.with_(**{"alert-tone": decls["--alert-tone"], "alert-glow": decls["--alert-glow"]})
            tone = aenv.opaque("var(--alert-tone)")
            bell = aenv.opaque(bell_decl.get("color", icon["color"]))
            disc = aenv.color(icon["background"])
            # the border is outside the glass (background-clip: padding-box): it meets the
            # banner's glass on one side and the page on the other
            alerts[kind] = {"border": tone, "bell": bell, "surf": {**banner_surf, **under},
                            "disc": {n: over(disc, s) for n, s in banner_surf.items()}}
        # the solid danger button: its label on the fill, and on the fill under the top
        # highlight where the highlight meets the label
        layers = split_top(danger["background"])
        fill = env.opaque(layers[-1])
        hi = gradient_alpha_white(layers[0], LABEL_TOP) if len(layers) > 1 else 0.0
        danger_btn = {"label": env.opaque(danger["color"]),
                      "surf": {"--stop-fill": fill,
                               f"--stop-fill under the highlight at {LABEL_TOP:.0%}": over((1.0, 1.0, 1.0, hi), fill)}}
        # colours laid over photos: the same in both themes; a box's number tag is --beam-ink
        # on the box's tone
        beams = {k: env.opaque(f"var(--{k})") for k in ("beam", "beam-go", "beam-amber", "beam-stop")}
        out[name] = {"c": c, "text": text, "line_strong": env.opaque("var(--line-strong)"),
                     "amber_bar": env.opaque("var(--amber-bar)"), "beam_ink": env.opaque("var(--beam-ink)"),
                     "beams": beams, "solid": solid, "worst": worst, "badges": badges, "alerts": alerts,
                     "danger": danger_btn}
    return out


def fmt(r: float | None) -> str:
    return "-" if r is None else f"{r:.2f}"


def main(argv: list[str] | None = None, css: str | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    md = "--markdown" in argv
    failures = []
    rows = []

    def check(theme: str, label: str, fg: RGB, surfaces: dict[str, RGB], need: float):
        solid = [ratio(fg, surfaces[k]) if k in surfaces else None for k in ("road", "road-2", "road-3")]
        worst_name, worst = min(((n, ratio(fg, s)) for n, s in surfaces.items()), key=lambda x: x[1])
        ok = worst >= need
        if not ok:
            failures.append(f"{theme} {label}: {worst:.2f} on {worst_name} (needs {need})")
        rows.append((theme, label, *solid, worst, worst_name, need, ok))

    for theme, t in themes(css).items():
        c, text = t["c"], t["text"]
        surf = {**t["solid"], **t["worst"]}
        for k in ("ink", "fog"):
            check(theme, f"--{k}", c[k], surf, 4.5)
        for k in ("amber", "go", "stop", "xenon", "dusk"):
            if theme == "night" and k == "dusk":
                # 4.02 on --road-3: dusk text always uses --dusk-text
                check(theme, "--dusk (raw; not used for text)", c[k], t["solid"], 0)
            else:
                check(theme, f"--{k} (raw token)", c[k], t["solid"], 4.5)
            check(theme, f"--{k}-text", text[k], surf, 4.5)
        for k, (fg, bg) in t["badges"].items():
            check(theme, f"badge text on {k} badge", fg, {n: over(bg, s) for n, s in surf.items()}, 4.5)
        check(theme, "--line-strong (control outlines)", t["line_strong"], surf, 3.0)
        check(theme, "--amber-bar (amber data marks)", t["amber_bar"], surf, 3.0)
        check(theme, "--amber focus ring", c["amber"], surf, 3.0)
        check(theme, "--line (decorative borders)", c["line"], t["solid"], 0)
        check(theme, "--amber-ink on --amber-fill (primary button)", c["amber-ink"], {"--amber-fill": c["amber-fill"]}, 4.5)
        d = t["danger"]
        check(theme, "white label on --stop-fill (solid danger button)", d["label"], d["surf"], 4.5)
        check(theme, "--plate-ink on --plate (plate chip)", c["plate-ink"], {"--plate": c["plate"]}, 4.5)
        check(theme, "--beam-ink on a box's tag (over a photo)", t["beam_ink"], {f"--{k}": v for k, v in t["beams"].items()}, 4.5)
        for kind, a in t["alerts"].items():
            check(theme, f"alert banner border, {kind} (--alert-tone)", a["border"], a["surf"], 3.0)
            check(theme, f"alert banner bell, {kind}, on its disc", a["bell"], a["disc"], 3.0)

    if md:
        print("| Theme | Pair | on --road | on --road-2 | on --road-3 | Worst case | Where | Needs |")
        print("|---|---|---|---|---|---|---|---|")
        for theme, label, r1, r2, r3, worst, where, need, ok in rows:
            needs = f"{need}:1" if need else "none"
            print(f"| {theme} | {label} | {fmt(r1)} | {fmt(r2)} | {fmt(r3)} | {worst:.2f}{'' if ok else ' FAIL'} | {where} | {needs} |")
    else:
        for theme, label, r1, r2, r3, worst, where, need, ok in rows:
            print(f"{'ok  ' if ok else 'FAIL'} {theme:8} {label:52} {fmt(r1):>5} {fmt(r2):>5} {fmt(r3):>5}  worst {worst:5.2f} ({where})")
    if failures:
        print("\n".join(["", "Short of the target:", *failures]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
