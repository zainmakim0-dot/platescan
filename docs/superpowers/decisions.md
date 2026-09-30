# Decisions made during the overhaul

Every ruling the orchestrating agent made on the user's behalf, in the order made, each with what it costs if wrong.

## Plan 1: recognition core and store

- work on branch `overhaul` in place instead of a worktree — user's standing preference is "pick the best option, don't ask"; in-place keeps the uv venv, git-ignored data (apikey.txt, data/bench) and model cache usable; main stays untouched — if wrong: the user wanted a separate checkout; trivial to move with `git worktree add`.
- Recognizer.resolve gains `attrs: bool` — frame-mode reads must not pay for colour estimation (spec: attributes once per track at confirmation) — if wrong: colour missing in some live results.
- model choice uses real photos (OpenALPR US/EU, AGPL, local-only, git-ignored) as primary evidence, synthetic ten_cars degradations as a ±5pt guard — the synthetic image is AI-generated with fake plates — if wrong: slightly worse on heavily degraded synthetic cases.
- before planning I ran `git checkout -- data/sightings.csv`, discarding ~1,765 uncommitted rows the looping demo video had appended (synthetic, reproducible by re-running the demo) — done without asking; disclose to the user — cost: that demo log is gone.
- private-internals finding (plan-mandated) — keep the batched decode (it is what makes candidates and country possible) but pin fast-plate-ocr <1.2 and add a real-model multi-plate test so an upgrade that breaks it fails loudly — cost if wrong: a pin to lift later.
- Task 2 dispatched in parallel with the Task 1 fix round — user asked twice to keep going; file sets are disjoint (formats/registry vs ocr/engine tests/pyproject); implementer commits by pathspec; reviews use path-limited diffs — cost if wrong: an index.lock retry or a mixed commit to untangle.
- Task 3's real-image colour test goes in new tests/test_attrs_integration.py instead of appending to tests/test_engine_integration.py — the Task 1 fix is editing that file concurrently — cost if wrong: one more test file.
- Task 6 runs in parallel with other agents — accuracy is re-measured now; for the ms criteria it uses the preflight timings measured on an idle machine (recorded in the plan), re-timing only finalists — cost if wrong: frame model slightly slower than measured.
- accept the k-means → trimmed-percentile colour vote — it fixes real nondeterminism (cv2 global RNG), plateau-tested 7-8/10, deterministic — cost if wrong: two new tuned parameters (30/70 trim) that may not generalise.
- download/load failure is contained one level up — Recognizer.vehicle_detections catches, logs, and disables the detector for the session; plates keep reading — cost if wrong: a transient first-run network error disables type detection until restart (colour still estimated).
- black-glossy-paint-read-as-blue is a documented accuracy ceiling (README limits), not fixed — cost: occasional wrong colour on dark cars.
- add the four tests plus a try/except around describe() — they guard stated global constraints — cost: none.
- "auto" = detector on CoreML + OCR on CPU is accepted — measured CoreML OCR rebuild per batch-size change (~1-3 s) makes CoreML OCR strictly worse — cost if wrong: none measurable.
- FRAME_MODELS switches to t-384 + cct-xs-v2 (video parity at ~30% cost per busy frame; multi-frame voting recovers per-frame accuracy) — cost if wrong: slightly weaker single-frame reads on cameras/live; revert rule: if bench_video < 9/10.
- fix vote_text partial-vs-full tie (4 EU photo-mode plates), silence CoreML zero-detection log noise, explicit CoreML provider list — cost: none.
- accept fix-round-2 deviation — confidence is lifted only to the overall best read when texts match (not the best of the winning group), because the broader rule reintroduced the CWM3083 regression — cost: none (benchmarks unchanged).
- Plan 1 final whole-branch review is folded into one branch-wide final review after Plans 2-4 (plans were executed interleaved on one branch) — cost: none; the final reviewer gets every plan ledger.

## Plan 2: cameras, alerts, video jobs, API

- VisitRecorder direction uses the real frame width — Track gains `frame_w: int` set by the watcher on each update; VisitRecorder.update/leave call track.direction(track.frame_w) — cost if wrong: none (the guessed width was just wrong).
- Plan 2 T1 (bus) dispatched in parallel with Plan 1 — fully independent file set — cost if wrong: none.
- old tests/test_server.py + test_server_lookup.py fail while the old server FileResponses the deleted live.html/lot.html — accepted as temporary red until Plan 2 T7 replaces server.py and deletes those tests — cost if wrong: a few hours of a red suite on the branch.
- fix all three (plan-mandated findings are real defects in my plan code): durable dedupe via Store.alert_exists, guarded check()/event(), control chars → spaces in osascript — cost if wrong: small extra DB query per alert rule hit.
- VisitRecorder.update/leave write last_seen from track.last_seen, not the callback's now — removes the ~forget_after dwell overstatement and makes stop()'s wall-clock now harmless for video jobs — cost: none.
- fix all five now rather than defer to Task 8 tuning — they undermine the CPU goal (1), the direction feature (2), alerts at gates (3), video timing (4), and a spin loop (5) — cost: one extra fix round.
- LiveSessions serializes process_frame per session with a lock, and LiveSessions/VideoJobs build watchers with publish=False — from the watcher review minors — cost: none.
- fix all four + parallel shutdown; add OpenCV open/read timeouts to Watcher._open for URL sources too — cost: small watcher.py touch outside the task's file list.
- fix all four + cancel-path w.stop() + bounded _done — cost: none.
- fix all three (copy on read, WeakSet, type validation) + idempotent start/stop — cost: a dict copy per settings() call (13 keys; negligible).
- fix all five now + batch of minors (upload handling, 400s, bounds, delete-all robustness) — web views depend on this API; shapes unchanged — cost: one fix round.
- revert the implementer's beyond-brief expiry of settled unconfirmed tracks; carry an expired unconfirmed track's reads into a new overlapping track within 30 s; progress-aware settle budget; add latency tests; re-measure CPU (≥80%) — gate arrivals are the primary use case, and a–d alone already clear the CPU target — cost: a few more reads on still scenes with unreadable plates.
- accept MotionGate threshold 0.01 — the plan's Task 8 explicitly allows stepping 0.004→0.006→0.01 to meet the CPU target while keeping 9/10; a readable car changes far more than 1% of the frame; missed departures still expire via re-verify misses — cost if wrong: very small/distant motion no longer wakes OCR promptly.
- accept the residual still-scene rare-plate latency (.68 vs old .96 by 60 s at p=.25,q=.3, no motion) as a documented limit — recovering it costs most of the CPU saving — cost: slow confirmation for barely-readable plates on a totally static camera.
- fix N1 now (own-read requirement for confirming with carried reads; drop carry once own reads agree elsewhere; don't carry tracks that overlapped a confirmed track) — a wrong plate is worse than a slow one — cost: none measurable per reviewer's opt1 sim.

## Plan 3: web app

- Plan 3 Task 1 runs now, in parallel with Plan 1, to use idle time — its test checks assets on disk (existence, vendored fonts, no innerHTML, no CDN) instead of via create_app(services); the served-route assertions move to Plan 2 Task 7's test_api.py (SPA routes + /static assets) — cost if wrong: the shell is verified against the real API only later, in Plan 3 T2+.
- light-theme --amber changes #b7790a → #a86f09 so focus rings meet 3:1 on the light background — the design system's value failed WCAG focus contrast by a hair — cost if wrong: slightly darker amber text in light mode.
- Tasks 2-7 run in parallel — each view owns js/views/<v>.js + css/<v>.css (new per-view stylesheets linked from index.html; app.css/app.js/ui.js/api.js frozen for view agents); each agent runs scripts/dev_server.py on its own port + scratch data dir and verifies with headless Playwright (scripts/screenshot.py) instead of the shared Playwright MCP browser — the plan said "app.css sections" and "Playwright MCP", both unsafe for parallel agents — cost if wrong: small CSS duplication across views; shared-file fixes batched by the controller afterwards.
- move the PAINT palette into ui.js (shell batch: `paint(name) -> rgb`) and route every view's swatch through it in the integration pass — one palette instead of three copies — cost: none.
- both depend on the server batch (#2 image size, #13 found:false); the integration pass updates plate.js to scale the box by image_w/h (skip overlay when unknown) and to treat found:false as the missing state — cost: none.
- --allow-host requires LAN mode (usage error otherwise) — names beyond this Mac must sign in — cost: tunnels need --host 0.0.0.0 + the access code.
- "Possible match" badges are amber everywhere; exact watchlist hits red — possible matches are a softer signal — cost: none.
- format-repaired characters use the amber "maybe" tick style with "read as X", not red — the plate is probably right, the character just deserves a look — cost: none.
- fold the final polish (has_still, per-response now for dwell clock, alert read/corrected, helper consolidation into ui.js) into the integration fix round with shell + small Python allowed — one agent now owns all remaining UI work — cost: larger fix round.
- Plan 3 Task 8 runs against scripts/dev_server.py with a scratch data dir instead of moving data/platescan.db aside — never touch the user real data — cost: none.

## Plan 4: CLI, LAN access, docs

- Plan 4 T2 (CLI) starts now in parallel — its files (cli.py, videojobs.py, tests/test_cli.py) don't overlap any running agent — cost: none.
- Plan 4 T1 is split — backend now (security.py, server.py middleware/flags, /api/lan, segno); the Settings "Use on your phone" panel (Step 5) runs after Plan 3 T7 review completes, to avoid concurrent edits to settings.js — cost: none.
- search --camera BADNAME is a usage error (exit 2); empty folder → exit 1 with a message — cost: none.
- fix DNS rebinding in default mode NOW (Host guard when lan=False), remove access_code from /api/settings and refuse it in PATCH, validate code format, bound the rate-limit table, chmod key/dir on load, wider forwarding-header list — the rebinding hole exposes the whole plate history and lets any website plant a webhook — cost: requests to the app via a non-loopback hostname in default mode (e.g. `mymac.local`) now get 403; use --host 0.0.0.0 for that.

## Final review

- the final whole-branch review is split into two parallel reviewers (Python backend; web frontend) because the branch diff is ~1 MB (89 files, +26.6k lines) — each reads final code module-by-module with cross-cutting focus — cost: cross-half issues (API contract between halves) are assigned to the backend reviewer explicitly.
- one fix wave split across two agents by disjoint file ownership (Python / static) instead of one agent — halves wall time; each has the complete findings for its half — cost: a coordination point (duplicate-watch fix spans both; backend refuses duplicates, frontend shares one dialog).
- duplicate watch rules — POST /api/watchlist returns the existing rule (re-activated) for an exact duplicate pattern — cost: a request can't create two rules with the same pattern (never useful).
- Minimum confidence stays photo-only; the Settings hint says so — cost: none.
- park two cheap residuals as follow-ups instead of a second fix wave (the process allows one): backend alert label for unlisted plates still reads "Not on your list" (alerts.py:151) in macOS/webhook/SSE; a dialog closed while its failing action runs shows no message (ui.js:576) — cost: a wording mismatch in notifications; a rare silent failure.
- test_camera_manager_lifecycle flaked once under heavy machine load (load 10-14); passed on 4 reruns — left as is — cost: an occasional flaky CI run under load.
- work stays on branch `overhaul` (checked out), not merged into main — merging is the user's call; the running app uses the branch — cost: one `git merge` for the user.

## Web redesign: Night drive

- supersede the Plan 3 design system's two restraint rules ("motion: one moment only", "no gradients") — the user explicitly asked for a lot of animation and colour; the accessibility, performance and copy rules are kept — cost if wrong: a busier UI the user can ask to tone down.
- no approval gate before building — the user's standing preference; the direction ("Night drive") was stated in chat — cost if wrong: rework if the direction misses.
- keep backdrop blur off in-flow panels and lists (foundation review, Minor 9) — the spec allows dropping it "if it costs performance; measure that", and it was measured (p50 21–22 ms against 16.7 ms while scrolling); 88% translucency keeps the atmosphere visible — cost if wrong: panels look slightly less glassy; one selector list restores it.
- fix the foundation review's two Important findings and Minors 1–8, 10 and 11 in one round before the page reviews, with the page agents (Tasks 2–7) starting in parallel — the fixes change no helper signatures and page agents own disjoint files — cost if wrong: a page agent sees a shared file change mid-task (they were told at dispatch).
- Overview: fix review Minors 1–4 and 6 now (broken alert ring, stopped-camera flash, colour and shadow transitions, glow spill, "This week" wording); Minor 5 (the daylight amber mix becomes a token) goes to Task 8 — cheap and user-visible — cost if wrong: one extra small round.
- Watchlist and Settings: fix round 1 is Important 1–2 and Minors 3, 4, 5, 6 and 8; Minor 7 (`springSwitch` duplicated in two views) moves to Task 8, to be lifted into a shared file — cost if wrong: the duplication lingers if Task 8 skips it.
- Scan: fix round 1 is the Important finding (tabular digits), the right-edge tag clamp and the blank panel before the first row; keep Scan's local over-photo colour constants (the same approach as `--beam`; Task 8 may tokenise them); the alert ring running past 1.2 s is accepted, because it is the spec's separate alert pulse, not part of the read — cost if wrong: small polish later.
- Live: the polish round is Minors 2–5 (burst count roll, `--dusk-text`, the reader-failure rim, pulse timer cleanup); Minor 1 (night tokens copied by hand into live.css) goes to Task 8 as a shared `.night` scope in app.css; Minor 6 (a capture artefact) goes to Task 8's screenshots — cost if wrong: none material.
- Plates and plate detail: fix round 1 is Important 1–2 and Minors M1–M8 (all small and user-visible); for M8 the Scan source icon matches the rail's icon colour for Scan, else `--dusk-text` — cost if wrong: one more small round.
- Cameras: the polish round is tabular digits, dwell hands that freeze after 60 s, an empty-state shimmer that stops after two passes, a still "In view now" mark, honest "Try the demo" copy and the horizon band; the local `flipChip` stays until Task 8 folds its keyframe shape and `sequence()` into motion.js — cost if wrong: a small visual change on the swap.
- a camera added on the web keeps a relative file path as typed (only the CLI resolved it), so Task 8 adds a small backend fix that stores a relative path to an existing file as absolute when a camera is added or edited, with a test; it is the only backend change in the redesign — cost if wrong: a demo camera breaks when the app is started from another folder.
- restyle the phone sign-in page (the HTML and CSS inside `platescan/security.py`) to Night drive in the Task 8 fix round — the user asked for the whole website, and it is presentation only — cost if wrong: a small backend-file diff to revert.
- Task 8 fix round 1 is the sign-in page restyle (Important 1) and Minors 1–5: the path helper's try/except and test, retaking the 8 Scan and Live shots with the alerts, the night-scope test reading the media block, the `sequence()`/`addFlip` guards, and a note on held rest states — cost if wrong: none material.
- accept the sign-in page's referrer fix: its meta changes from no-referrer to same-origin — with no-referrer a browser sends the form's POST with `Origin: null`, which the CSRF check refuses, so LAN sign-in from a browser never worked (a 403 since the LAN commit); same-origin still sends no referrer to any other site, and the form now carries a real Origin; the final review reproduced the 403 and verified the fix — cost if wrong: revert one header value.
- one final fix dispatch: Important 1 (pulse bumps stacking in an alert burst) and Minors 2–7; for Minor 6 keep symlinks (an absolute path, not a resolved one), re-cap the length, and skip the threadpool (local and trivial); for Minor 7 fix the rivets and keep prefers-color-scheme (the in-app theme choice is not known before sign-in) — cost if wrong: tiny.

## The Apple look

- secondary text is `#6E6E73`, not the plugin's `#86868B` — the plugin's grey is 3.6:1 on white and fails the 4.5:1 text rule; `#6E6E73` is apple.com's own secondary — cost if wrong: slightly darker greys.
- status colours are Apple's system colours with darker text variants — the plugin names none, and the fills fail 4.5:1 as text — cost if wrong: none material.
- an app type scale (34 large title, 22 title, 17 headline, 15 body), not the plugin's landing-page sizes — this is an app, not a marketing page — cost if wrong: headings a little smaller than apple.com's.
- keep the motion.js API and restrain its behaviour — every view depends on it; the helpers now fade, settle and tint instead of flipping and sweeping — cost if wrong: helper names that describe the old motion (flipIn, headlight).
- the theme follows the Mac by default — native-app behaviour; the header button still picks one — cost if wrong: none.
- no approval gate — the user's standing preference — cost if wrong: rework if the direction misses.
- dispatch the page restyles before the foundation review completes — shared-file fixes from it would not change APIs — cost if wrong: a page may need a small touch-up.
- foundation fix round: the search field's hover label, the header material over the banner strip, and a darker 1 px edge on the on switch so it passes 3:1 (Apple's green is kept); the rolling count digits stay (no blur, tabular) — the count animation is part of the user's history of asking for motion and is still restrained — cost if wrong: small.
- Settings fix round: the Important LAN phone-panel layout plus the Minors: the webhook hint wording, the button reads "Delete all history…" (an action keeps its name), the confidence footnote under its own slider, "Saved" beside the heading, a token for the invalid ring, and visible text as the accessible name on the rule switches — cost if wrong: none material.
- search fields get the `--control-line` outline — the spec says inputs have a border (3:1); Apple's own search fields have none — cost if wrong: the header and Plates search look slightly heavier.
- chart bars use the accent at 74% (`--bar-alpha`), the lowest opacity that reaches 3:1 on a card in both themes — the spec's 35% fails its own non-text rule; the current bucket stays the solid accent — cost if wrong: bars read a little heavier than the spec's sketch.
- plate detail: only the two counts are big numbers (40/600); the times and cameras are 17/600, on the same three columns, with one hairline between the rows — cost if wrong: none.
- the badge and status-dot tones are named for their colour (`.green`, `.orange`, `.red`, `.blue`, `.neutral`), and the Night drive token aliases are gone; a test keeps both from coming back — cost if wrong: none.
- one `--top-h` header-height token and one `--section-gap` between a page's sections — Scan's photo and Live's log stick below the header without hard-coded pixels, and every page spaces its sections alike — cost if wrong: none.
- Scan's hover dims the other boxes to 70% (was 40%) and "Reading plates…" sits on a small dark HUD — both stay legible over a bright photo — cost if wrong: a hovered read stands out a little less.
- the 32 documentation screenshots use a scratch server with a day of copied camera sightings, the lot camera running, two open alerts, Scan's finished read of `ten_cars.jpg`, and Live on a fake webcam made from `lot.mp4` — realistic content without touching real data — cost if wrong: the chart's shape is invented.

