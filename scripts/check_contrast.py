"""Check the web app's colour contrast: every text token and control outline, both themes.

usage: uv run python scripts/check_contrast.py [--markdown]

The base tokens and the atmosphere's glow strengths are read from platescan/static/app.css
(the night block in :root, the daylight block in :root[data-theme="light"]). The derived
colours (the *-text mixes, --line-strong, badge text) are mirrored here from the same file;
change both together. Mixes are done in gamma-encoded sRGB, as CSS color-mix(in srgb) does.

Surfaces checked: --road, --road-2, --road-3 (the spec's requirement), plus the worst case
the page can produce: the page base under the brightest point of each atmosphere glow, and
glass panels (--road-2 at 88%, --road-3 at 92%) over those. Text needs 4.5:1; control
outlines and focus rings need 3:1. Exits 1 when a required pair falls short.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

CSS = Path(__file__).resolve().parent.parent / "platescan" / "static" / "app.css"

RGB = tuple[float, float, float]


def hex_rgb(h: str) -> RGB:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def mix(a: RGB, b: RGB, p: float) -> RGB:
    """color-mix(in srgb, a p, b)"""
    return tuple(x * p + y * (1 - p) for x, y in zip(a, b))  # type: ignore[return-value]


def lum(c: RGB) -> float:
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a: RGB, b: RGB) -> float:
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def block(css: str, selector: str) -> str:
    start = css.index(selector)
    return css[start:css.index("}", start)]


def tokens(text: str) -> dict[str, str]:
    return dict(re.findall(r"--([a-z0-9-]+):\s*([^;]+);", text))


def themes() -> dict[str, dict]:
    css = CSS.read_text()
    night = tokens(block(css, ":root {"))
    day = {**night, **tokens(block(css, ':root[data-theme="light"] {'))}
    out = {}
    for name, t, text_k in (("night", night, None), ("daylight", day, 0.92)):
        c = {k: hex_rgb(t[k]) for k in ("road", "road-2", "road-3", "line", "ink", "fog", "amber", "amber-fill",
                                        "amber-ink", "go", "stop", "xenon", "dusk", "plate", "plate-ink")}
        glow = {k: float(t[f"glow-{k}"].rstrip("%")) / 100 for k in ("amber", "xenon", "dusk")}
        # derived colours, as app.css defines them for this theme
        if name == "night":
            text = {"amber": c["amber"], "go": c["go"], "xenon": c["xenon"],
                    "stop": mix(c["stop"], c["ink"], 0.90), "dusk": mix(c["dusk"], c["ink"], 0.85)}
            line_strong = mix(c["fog"], c["line"], 0.58)
        else:
            text = {k: mix(c[k], c["ink"], text_k) for k in ("amber", "go", "stop", "xenon")}
            text["dusk"] = c["dusk"]
            line_strong = mix(c["fog"], c["line"], 0.72)
        glow_colour = {"amber": c["amber-fill"], "xenon": c["xenon"], "dusk": c["dusk"]}
        bases = {"road": c["road"], **{f"road under {g} glow": mix(glow_colour[g], c["road"], a) for g, a in glow.items()}}
        extra = {}
        for k, v in bases.items():
            extra[f"glass panel over {k}"] = mix(c["road-2"], v, 0.88)
            extra[f"raised glass over {k}"] = mix(c["road-3"], v, 0.92)
        out[name] = {"c": c, "text": text, "line_strong": line_strong,
                     "solid": {"road": c["road"], "road-2": c["road-2"], "road-3": c["road-3"]},
                     "worst": {**bases, "road-2": c["road-2"], "road-3": c["road-3"], **extra}}
    return out


def fmt(r: float | None) -> str:
    return "-" if r is None else f"{r:.2f}"


def main() -> int:
    md = "--markdown" in sys.argv
    failures = []
    rows = []

    def check(theme: str, label: str, fg: RGB, surfaces: dict[str, RGB], need: float):
        solid = [ratio(fg, surfaces[k]) if k in surfaces else None for k in ("road", "road-2", "road-3")]
        worst_name, worst = min(((n, ratio(fg, s)) for n, s in surfaces.items()), key=lambda x: x[1])
        ok = worst >= need
        if not ok:
            failures.append(f"{theme} {label}: {worst:.2f} on {worst_name} (needs {need})")
        rows.append((theme, label, *solid, worst, worst_name, need, ok))

    for theme, t in themes().items():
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
        for k in ("amber", "go", "stop", "xenon", "dusk", "fog"):
            fg = mix(c[k], c["ink"], 0.70)
            check(theme, f"badge text on {k} badge", fg, {n: mix(c[k], s, 0.16) for n, s in surf.items()}, 4.5)
        check(theme, "--line-strong (control outlines)", t["line_strong"], surf, 3.0)
        check(theme, "--amber focus ring", c["amber"], surf, 3.0)
        check(theme, "--line (decorative borders)", c["line"], t["solid"], 0)
        check(theme, "--amber-ink on --amber-fill (primary button)", c["amber-ink"], {"--amber-fill": c["amber-fill"]}, 4.5)
        check(theme, "--plate-ink on --plate (plate chip)", c["plate-ink"], {"--plate": c["plate"]}, 4.5)

    if md:
        print("| Theme | Pair | on --road | on --road-2 | on --road-3 | Worst case | Where | Needs |")
        print("|---|---|---|---|---|---|---|---|")
        for theme, label, r1, r2, r3, worst, where, need, ok in rows:
            needs = f"{need}:1" if need else "none"
            print(f"| {theme} | {label} | {fmt(r1)} | {fmt(r2)} | {fmt(r3)} | {worst:.2f}{'' if ok else ' FAIL'} | {where} | {needs} |")
    else:
        for theme, label, r1, r2, r3, worst, where, need, ok in rows:
            print(f"{'ok  ' if ok else 'FAIL'} {theme:8} {label:46} {fmt(r1):>5} {fmt(r2):>5} {fmt(r3):>5}  worst {worst:5.2f} ({where})")
    if failures:
        print("\n".join(["", "Short of the target:", *failures]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
