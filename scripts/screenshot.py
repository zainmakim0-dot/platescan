"""Screenshot one URL with headless Chromium and print console errors.

usage: uv run python scripts/screenshot.py URL OUT.png WIDTH HEIGHT
"""
import sys
from playwright.sync_api import sync_playwright
url, out, w, h = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": w, "height": h})
    errors = []
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.goto(url, wait_until="networkidle")
    pg.wait_for_timeout(800)
    pg.screenshot(path=out, full_page=False)
    print("console errors:", errors)
    b.close()
