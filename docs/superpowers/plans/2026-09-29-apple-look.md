# The Apple look: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development.

**Goal:** Restyle the whole web app in Apple's design language (the user's apple-design plugin),
with no loss of function, accessibility or performance.

**Spec:** `docs/superpowers/specs/2026-09-29-apple-look.md` (binding), with the plugin at
`~/.claude/plugins/cache/apple-design-marketplace/apple-design/1.0.0/skills/apple-design/`
(read SKILL.md, then references/tokens.md, components.md, dark-mode.md, animations.md, and
layouts.md / responsive.md / iconography.md as needed).

**Architecture:** Task 1 swaps the foundation (tokens, shared components, motion.js restraint,
fonts, sign-in page). Tasks 2–4 restyle the pages in parallel, each owning only its views and
view stylesheets. Task 5 is the consistency, cleanup and screenshots pass.

## Global constraints
- Vanilla ES modules, no framework, no build, no CDN, no `innerHTML`. Copy rules unchanged.
- Animate only transform, opacity, filter, clip/mask (the theme colour cross-fade excepted).
  Honour `prefers-reduced-motion`. Loops pause when the tab is hidden.
- Text ≥ 4.5:1, non-text ≥ 3:1 in both themes; `scripts/check_contrast.py` passes.
- Zero console errors; no horizontal scroll at 390 px; keyboard focus always visible.
- `uv run pytest -q` green. `tests/test_static.py` kept in step with added/removed assets.
- Verify with headless Playwright (Python) against your own dev server:
  `VEHICLE_PROVIDER=none uv run python scripts/dev_server.py --port <N> --data /tmp/ps-<N> --seed [--camera samples/lot.mp4 --loop]`.
  Turn OFF Mac notifications and sound on that server first (`PATCH /api/settings`
  `{"notify_macos": false, "notify_sound": false}` with an `Origin: http://127.0.0.1:<N>`
  header) — the default store has them on and they pop up on the user's Mac. For live
  camera traffic you may also run the fake lot: `uv run python scripts/fake_camera.py --port <M>`
  and add `http://127.0.0.1:<M>/entrance` as a camera. Never port 8765 or 8090 (the user's),
  never the real `data/`, never the Playwright MCP tools.
- Commit by explicit pathspec on branch `apple`, messages ending with
  `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`. Never `git add -A`,
  stash, reset or checkout other files (others work in parallel).
- Do not dispatch subagents.

## Task 1: Foundation
- **Files:** `platescan/static/app.css`, `platescan/static/index.html`, `platescan/static/js/app.js`,
  `platescan/static/js/ui.js`, `platescan/static/js/motion.js`, `platescan/static/fonts/*`
  (remove unused), `scripts/check_contrast.py`, `tests/test_static.py`,
  `platescan/security.py` (`LOGIN_CSS` and login markup only), `tests/test_security.py` if needed.
- **Deliverables:** the spec's tokens (both themes, following the Mac by default; the existing
  theme toggle still works), type, every shared component per the spec's Layout and components
  section (sidebar, phone tab bar and More sheet, header and search, buttons, segmented,
  toggles, inputs, tables/lists, badges, plate chip, dialogs, toasts, alert banner, empty
  states, status dots), motion.js restrained per the spec with its API unchanged, the removed
  Night-drive layers (atmosphere, grain, lane indicator, underline streak, beacon), and the
  sign-in page restyled.
- **Transition aid:** keep the old token names (`--road*`, `--ink`, `--fog`, `--amber*`,
  `--go*`, `--stop*`, `--xenon*`, `--dusk*`, `--beam*`, `--line*`…) as aliases mapped onto the
  new tokens, so every page still renders sensibly before Tasks 2–4. List the aliases in the
  report; Task 5 removes them.
- **Acceptance:** all 8 routes plus sign-in screenshotted at 1440 and 390, light and dark; the
  contrast script passes; tests green; a short report at the report path documenting the new
  tokens, component classes and any motion.js behaviour change page agents must know.

## Task 2: Overview, Plates and plate detail
- **Files:** `views/overview.js`, `css/overview.css`, `views/plates.js`, `views/plate.js`, `css/plates.css`.

## Task 3: Scan and Live
- **Files:** `views/scan.js`, `css/scan.css`, `views/live.js`, `css/live.css`.

## Task 4: Cameras, Watchlist and Settings
- **Files:** `views/cameras.js`, `css/cameras.css`, `views/watchlist.js`, `css/watchlist.css`,
  `views/settings.js`, `css/settings.css`.

**Acceptance for Tasks 2–4:** each page reads as a native Mac app screen per the spec
(no Night-drive leftovers: glows, lane dashes, scanlines, dark-only stages except the Live
viewfinder, amber as the primary accent), uses the new tokens directly (no old aliases),
keeps every control and flow working (re-run them), 1440/390 × light/dark screenshots, zero
console errors, reduced motion complete.

## Task 5: Consistency, cleanup, screenshots
- Walk every page and the shell in both themes for consistency; fix differences.
- Remove the old token aliases and any dead CSS; the contrast script and tests pass.
- Idle CPU check on Overview and Cameras.
- Refresh the 32 files in `docs/screenshots/` (same names); README's description of the look;
  `docs/superpowers/decisions.md` entries for this spec's rulings.
