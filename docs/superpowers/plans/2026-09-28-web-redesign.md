# Web redesign ("Night drive") implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development.

**Goal:** A colourful, animated, polished web app (night-road palette, "the read" signature
animation) with no loss of function, accessibility, or performance.

**Spec:** `docs/superpowers/specs/2026-09-28-web-redesign.md` (it binds every task).

**Architecture:** Task 1 builds the foundation: tokens, the atmosphere layer, every shared
component, `motion.js` and the route transition. Tasks 2–7 then restyle and animate one page
each, in parallel, and each owns only its view module and view stylesheet. Task 8 is a
consistency, performance and screenshot pass over the whole app.

## Global constraints
- No framework, no build step, no CDN; this is vanilla ES modules. No `innerHTML`.
- Animate only transform, opacity, filter, and clip or mask. Honour `prefers-reduced-motion`.
- Zero console errors; no horizontal scroll at 390 px; focus always visible. The copy rules
  from `design-context.md` still apply.
- Run `uv run pytest -q` green. `tests/test_static.py` must pass, and new assets go in its
  list if they're required.
- Verify with headless Playwright scripts under `/tmp` against your own dev server. The
  command is `VEHICLE_PROVIDER=none uv run python scripts/dev_server.py --port <N> --data /tmp/ps-<N> --seed [--camera samples/lot.mp4 --loop]`.
  Never use the real `data/` folder, and never use the Playwright MCP tools.
- Load `frontend-design:frontend-design` before designing. The Overview chart also needs the
  `dataviz` skill.
- Commit by explicit pathspec with `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`.
- Work happens on branch `redesign`.

## Task 1: Foundation
- **Files:** `platescan/static/app.css`, `platescan/static/index.html`,
  `platescan/static/js/app.js`, `platescan/static/js/ui.js`, and the new
  `platescan/static/js/motion.js`, plus `tests/test_static.py`.
- **Deliverables:**
  - The token table for both themes, the atmosphere layer (glows plus grain) and glassy
    panels.
  - Every shared component restyled per the spec's Components section: rail with the
    sliding lane indicator, header, buttons, panels, badges, plate chip sheen and tick
    draw-in, tables, inputs, switches, segmented control with sliding pill, toasts, dialogs,
    the alert banner with beacon, status pulses, and the empty-state road illustration.
  - `motion.js` with `reveal`, `countUp`, `flipIn`, `glint`, `scanSweep`, `lockOn`, `pulse`
    and `routeTransition`, all reduced-motion aware and documented.
  - The route transition wired into `app.js`.
  - A contrast-check script run over every token pair in both themes, with the ratios listed
    in the report.
  - A demo page, `/static/motion-demo.html`, that exercises every helper. It is used for
    review and screenshots and may be deleted in Task 8.
- **Acceptance:**
  - Every existing view still renders correctly with the new tokens, before any per-view
    work. Check by screenshotting all 8 routes.
  - `tests/test_static.py` covers `motion.js` existing and exporting the eight helpers.

## Tasks 2–7: Pages (run in parallel after Task 1)
Each task owns only `platescan/static/js/views/<view>.js` and `platescan/static/css/<view>.css`,
and applies the spec's "Per-page upgrades" for its page using the Task 1 helpers. Don't edit
the shared files; if a shared helper is missing or broken, report it.

| Task | Page | Files | Port |
|---|---|---|---|
| 2 | Overview | overview.js/css | 8902 |
| 3 | Scan | scan.js/css | 8903 |
| 4 | Live | live.js/css | 8904 |
| 5 | Cameras | cameras.js/css | 8905 |
| 6 | Plates + plate detail | plates.js, plate.js, plates.css | 8906 |
| 7 | Watchlist + Settings | watchlist.js/css, settings.js/css | 8907 |

**Acceptance for each:**
- The page's signature motion works and is reduced-motion safe.
- Screenshots at 1440×900 and 390×844 in both themes.
- A short screen recording is optional. You can capture a frame sequence with Playwright,
  e.g. 6 screenshots 150 ms apart during the signature animation, to show motion to
  reviewers.
- Zero console errors, and no function lost. Re-run the page's existing flows.

## Task 8: Consistency, performance, screenshots
- Walk every page for cross-page consistency (motion timings, badge and colour use,
  spacing) and fix what differs.
- Measure idle CPU on Overview and Cameras after entrances finish. Keep rAF and animation
  work minimal, and pause loops when the tab is hidden.
- Delete the motion demo page unless it is referenced.
- Refresh the 32 screenshots in `docs/screenshots/`.
- Run the full test suite.
