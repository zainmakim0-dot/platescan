"""Screenshot pages with headless Chromium and print console errors.

usage: uv run python scripts/screenshot.py URL OUT.png WIDTH HEIGHT
           [--user NAME --password PW [--purpose WHY]] [--theme light|dark] [--full]
           [--also PATH=OUT.png ...] [--wait MS] [--click SELECTOR ...]

With --user the browser signs in first (POST /login on URL's origin), so app pages show
instead of the sign-in page. --theme sets the app's stored theme before load (default: the
system's, which headless Chromium reports as light). --also screenshots more pages of the
same origin in the same signed-in browser.
"""
import argparse
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("out")
ap.add_argument("width", type=int)
ap.add_argument("height", type=int)
ap.add_argument("--user")
ap.add_argument("--password")
ap.add_argument("--purpose", default="Other")
ap.add_argument("--theme", choices=("light", "dark"))
ap.add_argument("--full", action="store_true")
ap.add_argument("--also", action="append", default=[], help="PATH=OUT.png")
ap.add_argument("--wait", type=int, default=800)
ap.add_argument("--click", action="append", default=[], help="a CSS selector to click before the first screenshot")
args = ap.parse_args()

u = urlparse(args.url)
origin = f"{u.scheme}://{u.netloc}"
with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": args.width, "height": args.height},
                        color_scheme=args.theme or "light")
    if args.theme:
        ctx.add_init_script(f"try {{ localStorage.setItem('platescan.theme', '{args.theme}') }} catch (e) {{}}")
    if args.user:
        r = ctx.request.post(urljoin(origin, "/login"), form={
            "username": args.user, "password": args.password or "", "purpose": args.purpose,
            "purpose_other": "Screenshots" if args.purpose == "Other" else "", "next": "/"}, max_redirects=0)
        if r.status != 303:
            print("sign-in failed:", r.status)
    pg = ctx.new_page()
    errors = []
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    for i, (url, out) in enumerate([(args.url, args.out)] + [(urljoin(origin, a.split("=", 1)[0]), a.split("=", 1)[1])
                                                              for a in args.also]):
        pg.goto(url, wait_until="networkidle")
        pg.wait_for_timeout(args.wait)
        for sel in args.click if i == 0 else []:
            pg.click(sel)
            pg.wait_for_timeout(500)
        pg.screenshot(path=out, full_page=args.full)
        print("saved", out)
    print("console errors:", errors)
    b.close()
