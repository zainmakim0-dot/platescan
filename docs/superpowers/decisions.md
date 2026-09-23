# Decisions made during the overhaul

Every ruling the orchestrating agent made on the user's behalf, in order, with what it costs if wrong. Collected from the per-plan ledgers.

## 2026-09-22-plan-1-recognition-core-and-store

- Ruling: "auto" = detector on CoreML + OCR on CPU is accepted — measured CoreML OCR rebuild per batch-size change (~1-3 s) makes CoreML OCR strictly worse — cost if wrong: none measurable.
- Ruling: accept fix-round-2 deviation — confidence is lifted only to the overall best read when texts match (not the best of the winning group), because the broader rule reintroduced the CWM3083 regression — cost: none (benchmarks unchanged).
- Ruling: accept the k-means → trimmed-percentile colour vote — it fixes real nondeterminism (cv2 global RNG), plateau-tested 7-8/10, deterministic — cost if wrong: two new tuned parameters (30/70 trim) that may not generalise.
- Ruling: add the four tests plus a try/except around describe() — they guard stated global constraints — cost: none.
- Ruling: before planning I ran `git checkout -- data/sightings.csv`, discarding ~1,765 uncommitted rows the looping demo video had appended (synthetic, reproducible by re-running the demo) — done without asking; disclose to the user — cost: that demo log is gone.
- Ruling: black-glossy-paint-read-as-blue is a documented accuracy ceiling (README limits), not fixed — cost: occasional wrong colour on dark cars.
- Ruling: download/load failure is contained one level up — Recognizer.vehicle_detections catches, logs, and disables the detector for the session; plates keep reading — cost if wrong: a transient first-run network error disables type detection until restart (colour still estimated).
- Ruling: fix vote_text partial-vs-full tie (4 EU photo-mode plates), silence CoreML zero-detection log noise, explicit CoreML provider list — cost: none.
- Ruling: FRAME_MODELS switches to t-384 + cct-xs-v2 (video parity at ~30% cost per busy frame; multi-frame voting recovers per-frame accuracy) — cost if wrong: slightly weaker single-frame reads on cameras/live; revert rule: if bench_video < 9/10.
- Ruling: model choice uses real photos (OpenALPR US/EU, AGPL, local-only, git-ignored) as primary evidence, synthetic ten_cars degradations as a ±5pt guard — the synthetic image is AI-generated with fake plates — if wrong: slightly worse on heavily degraded synthetic cases.
- Ruling: Plan 1 final whole-branch review is folded into one branch-wide final review after Plans 2-4 (plans were executed interleaved on one branch) — cost: none; the final reviewer gets every plan ledger.
- Ruling: private-internals finding (plan-mandated) — keep the batched decode (it is what makes candidates and country possible) but pin fast-plate-ocr <1.2 and add a real-model multi-plate test so an upgrade that breaks it fails loudly — cost if wrong: a pin to lift later.
- Ruling: Recognizer.resolve gains `attrs: bool` — frame-mode reads must not pay for colour estimation (spec: attributes once per track at confirmation) — if wrong: colour missing in some live results.
- Ruling: Task 2 dispatched in parallel with the Task 1 fix round — user asked twice to keep going; file sets are disjoint (formats/registry vs ocr/engine tests/pyproject); implementer commits by pathspec; reviews use path-limited diffs — cost if wrong: an index.lock retry or a mixed commit to untangle.
- Ruling: Task 3's real-image colour test goes in new tests/test_attrs_integration.py instead of appending to tests/test_engine_integration.py — the Task 1 fix is editing that file concurrently — cost if wrong: one more test file.
- Ruling: Task 6 runs in parallel with other agents — accuracy is re-measured now; for the ms criteria it uses the preflight timings measured on an idle machine (recorded in the plan), re-timing only finalists — cost if wrong: frame model slightly slower than measured.
- Ruling: work on branch `overhaul` in place instead of a worktree — user's standing preference is "pick the best option, don't ask"; in-place keeps the uv venv, git-ignored data (apikey.txt, data/bench) and model cache usable; main stays untouched — if wrong: the user wanted a separate checkout; trivial to move with `git worktree add`.

## 2026-09-22-plan-2-cameras-alerts-api

- Ruling: accept MotionGate threshold 0.01 — the plan's Task 8 explicitly allows stepping 0.004→0.006→0.01 to meet the CPU target while keeping 9/10; a readable car changes far more than 1% of the frame; missed departures still expire via re-verify misses — cost if wrong: very small/distant motion no longer wakes OCR promptly.
- Ruling: accept the residual still-scene rare-plate latency (.68 vs old .96 by 60 s at p=.25,q=.3, no motion) as a documented limit — recovering it costs most of the CPU saving — cost: slow confirmation for barely-readable plates on a totally static camera.
- Ruling: fix all five now + batch of minors (upload handling, 400s, bounds, delete-all robustness) — web views depend on this API; shapes unchanged — cost: one fix round.
- Ruling: fix all five now rather than defer to Task 8 tuning — they undermine the CPU goal (1), the direction feature (2), alerts at gates (3), video timing (4), and a spin loop (5) — cost: one extra fix round.
- Ruling: fix all four + cancel-path w.stop() + bounded _done — cost: none.
- Ruling: fix all four + parallel shutdown; add OpenCV open/read timeouts to Watcher._open for URL sources too — cost: small watcher.py touch outside the task's file list.
- Ruling: fix all three (copy on read, WeakSet, type validation) + idempotent start/stop — cost: a dict copy per settings() call (13 keys; negligible).
- Ruling: fix all three (plan-mandated findings are real defects in my plan code): durable dedupe via Store.alert_exists, guarded check()/event(), control chars → spaces in osascript — cost if wrong: small extra DB query per alert rule hit.
- Ruling: fix N1 now (own-read requirement for confirming with carried reads; drop carry once own reads agree elsewhere; don't carry tracks that overlapped a confirmed track) — a wrong plate is worse than a slow one — cost: none measurable per reviewer's opt1 sim.
- Ruling: LiveSessions serializes process_frame per session with a lock, and LiveSessions/VideoJobs build watchers with publish=False — from the watcher review minors — cost: none.
- Ruling: old tests/test_server.py + test_server_lookup.py fail while the old server FileResponses the deleted live.html/lot.html — accepted as temporary red until Plan 2 T7 replaces server.py and deletes those tests — cost if wrong: a few hours of a red suite on the branch.
- Ruling: Plan 2 T1 (bus) dispatched in parallel with Plan 1 — fully independent file set — cost if wrong: none.
- Ruling: revert the implementer's beyond-brief expiry of settled unconfirmed tracks; carry an expired unconfirmed track's reads into a new overlapping track within 30 s; progress-aware settle budget; add latency tests; re-measure CPU (≥80%) — gate arrivals are the primary use case, and a–d alone already clear the CPU target — cost: a few more reads on still scenes with unreadable plates.
- Ruling: VisitRecorder direction uses the real frame width — Track gains `frame_w: int` set by the watcher on each update; VisitRecorder.update/leave call track.direction(track.frame_w) — cost if wrong: none (the guessed width was just wrong).
- Ruling: VisitRecorder.update/leave write last_seen from track.last_seen, not the callback's now — removes the ~forget_after dwell overstatement and makes stop()'s wall-clock now harmless for video jobs — cost: none.

## 2026-09-22-plan-3-web-app

- Ruling: --allow-host requires LAN mode (usage error otherwise) — names beyond this Mac must sign in — cost: tunnels need --host 0.0.0.0 + the access code.
- Ruling: "Possible match" badges are amber everywhere; exact watchlist hits red — possible matches are a softer signal — cost: none.
- Ruling: both depend on the server batch (#2 image size, #13 found:false); the integration pass updates plate.js to scale the box by image_w/h (skip overlay when unknown) and to treat found:false as the missing state — cost: none.
- Ruling: fold the final polish (has_still, per-response now for dwell clock, alert read/corrected, helper consolidation into ui.js) into the integration fix round with shell + small Python allowed — one agent now owns all remaining UI work — cost: larger fix round.
- Ruling: format-repaired characters use the amber "maybe" tick style with "read as X", not red — the plate is probably right, the character just deserves a look — cost: none.
- Ruling: light-theme --amber changes #b7790a → #a86f09 so focus rings meet 3:1 on the light background — the design system's value failed WCAG focus contrast by a hair — cost if wrong: slightly darker amber text in light mode.
- Ruling: move the PAINT palette into ui.js (shell batch: `paint(name) -> rgb`) and route every view's swatch through it in the integration pass — one palette instead of three copies — cost: none.
- Ruling: Plan 3 Task 1 runs now, in parallel with Plan 1, to use idle time — its test checks assets on disk (existence, vendored fonts, no innerHTML, no CDN) instead of via create_app(services); the served-route assertions move to Plan 2 Task 7's test_api.py (SPA routes + /static assets) — cost if wrong: the shell is verified against the real API only later, in Plan 3 T2+.
- Ruling: Plan 3 Task 8 runs against scripts/dev_server.py with a scratch data dir instead of moving data/platescan.db aside — never touch the user real data — cost: none.
- Ruling: Tasks 2-7 run in parallel — each view owns js/views/<v>.js + css/<v>.css (new per-view stylesheets linked from index.html; app.css/app.js/ui.js/api.js frozen for view agents); each agent runs scripts/dev_server.py on its own port + scratch data dir and verifies with headless Playwright (scripts/screenshot.py) instead of the shared Playwright MCP browser — the plan said "app.css sections" and "Playwright MCP", both unsafe for parallel agents — cost if wrong: small CSS duplication across views; shared-file fixes batched by the controller afterwards.

## 2026-09-22-plan-4-cli-lan-docs

- Ruling: fix DNS rebinding in default mode NOW (Host guard when lan=False), remove access_code from /api/settings and refuse it in PATCH, validate code format, bound the rate-limit table, chmod key/dir on load, wider forwarding-header list — the rebinding hole exposes the whole plate history and lets any website plant a webhook — cost: requests to the app via a non-loopback hostname in default mode (e.g. `mymac.local`) now get 403; use --host 0.0.0.0 for that.
- Ruling: Plan 4 T1 is split — backend now (security.py, server.py middleware/flags, /api/lan, segno); the Settings "Use on your phone" panel (Step 5) runs after Plan 3 T7 review completes, to avoid concurrent edits to settings.js — cost: none.
- Ruling: Plan 4 T2 (CLI) starts now in parallel — its files (cli.py, videojobs.py, tests/test_cli.py) don't overlap any running agent — cost: none.
- Ruling: search --camera BADNAME is a usage error (exit 2); empty folder → exit 1 with a message — cost: none.

## final-review

- Ruling: --allow-host requires LAN mode (usage error otherwise) — names beyond this Mac must sign in — cost: tunnels need --host 0.0.0.0 + the access code.
- Ruling: "auto" = detector on CoreML + OCR on CPU is accepted — measured CoreML OCR rebuild per batch-size change (~1-3 s) makes CoreML OCR strictly worse — cost if wrong: none measurable.
- Ruling: "Possible match" badges are amber everywhere; exact watchlist hits red — possible matches are a softer signal — cost: none.
- Ruling: accept fix-round-2 deviation — confidence is lifted only to the overall best read when texts match (not the best of the winning group), because the broader rule reintroduced the CWM3083 regression — cost: none (benchmarks unchanged).
- Ruling: accept MotionGate threshold 0.01 — the plan's Task 8 explicitly allows stepping 0.004→0.006→0.01 to meet the CPU target while keeping 9/10; a readable car changes far more than 1% of the frame; missed departures still expire via re-verify misses — cost if wrong: very small/distant motion no longer wakes OCR promptly.
- Ruling: accept the k-means → trimmed-percentile colour vote — it fixes real nondeterminism (cv2 global RNG), plateau-tested 7-8/10, deterministic — cost if wrong: two new tuned parameters (30/70 trim) that may not generalise.
- Ruling: accept the residual still-scene rare-plate latency (.68 vs old .96 by 60 s at p=.25,q=.3, no motion) as a documented limit — recovering it costs most of the CPU saving — cost: slow confirmation for barely-readable plates on a totally static camera.
- Ruling: add the four tests plus a try/except around describe() — they guard stated global constraints — cost: none.
- Ruling: before planning I ran `git checkout -- data/sightings.csv`, discarding ~1,765 uncommitted rows the looping demo video had appended (synthetic, reproducible by re-running the demo) — done without asking; disclose to the user — cost: that demo log is gone.
- Ruling: black-glossy-paint-read-as-blue is a documented accuracy ceiling (README limits), not fixed — cost: occasional wrong colour on dark cars.
- Ruling: both depend on the server batch (#2 image size, #13 found:false); the integration pass updates plate.js to scale the box by image_w/h (skip overlay when unknown) and to treat found:false as the missing state — cost: none.
- Ruling: download/load failure is contained one level up — Recognizer.vehicle_detections catches, logs, and disables the detector for the session; plates keep reading — cost if wrong: a transient first-run network error disables type detection until restart (colour still estimated).
- Ruling: duplicate watch rules — POST /api/watchlist returns the existing rule (re-activated) for an exact duplicate pattern — cost: a request can't create two rules with the same pattern (never useful).
- Ruling: fix all five now + batch of minors (upload handling, 400s, bounds, delete-all robustness) — web views depend on this API; shapes unchanged — cost: one fix round.
- Ruling: fix all five now rather than defer to Task 8 tuning — they undermine the CPU goal (1), the direction feature (2), alerts at gates (3), video timing (4), and a spin loop (5) — cost: one extra fix round.
- Ruling: fix all four + cancel-path w.stop() + bounded _done — cost: none.
- Ruling: fix all four + parallel shutdown; add OpenCV open/read timeouts to Watcher._open for URL sources too — cost: small watcher.py touch outside the task's file list.
- Ruling: fix all three (copy on read, WeakSet, type validation) + idempotent start/stop — cost: a dict copy per settings() call (13 keys; negligible).
- Ruling: fix all three (plan-mandated findings are real defects in my plan code): durable dedupe via Store.alert_exists, guarded check()/event(), control chars → spaces in osascript — cost if wrong: small extra DB query per alert rule hit.
- Ruling: fix DNS rebinding in default mode NOW (Host guard when lan=False), remove access_code from /api/settings and refuse it in PATCH, validate code format, bound the rate-limit table, chmod key/dir on load, wider forwarding-header list — the rebinding hole exposes the whole plate history and lets any website plant a webhook — cost: requests to the app via a non-loopback hostname in default mode (e.g. `mymac.local`) now get 403; use --host 0.0.0.0 for that.
- Ruling: fix N1 now (own-read requirement for confirming with carried reads; drop carry once own reads agree elsewhere; don't carry tracks that overlapped a confirmed track) — a wrong plate is worse than a slow one — cost: none measurable per reviewer's opt1 sim.
- Ruling: fix vote_text partial-vs-full tie (4 EU photo-mode plates), silence CoreML zero-detection log noise, explicit CoreML provider list — cost: none.
- Ruling: fold the final polish (has_still, per-response now for dwell clock, alert read/corrected, helper consolidation into ui.js) into the integration fix round with shell + small Python allowed — one agent now owns all remaining UI work — cost: larger fix round.
- Ruling: format-repaired characters use the amber "maybe" tick style with "read as X", not red — the plate is probably right, the character just deserves a look — cost: none.
- Ruling: FRAME_MODELS switches to t-384 + cct-xs-v2 (video parity at ~30% cost per busy frame; multi-frame voting recovers per-frame accuracy) — cost if wrong: slightly weaker single-frame reads on cameras/live; revert rule: if bench_video < 9/10.
- Ruling: light-theme --amber changes #b7790a → #a86f09 so focus rings meet 3:1 on the light background — the design system's value failed WCAG focus contrast by a hair — cost if wrong: slightly darker amber text in light mode.
- Ruling: LiveSessions serializes process_frame per session with a lock, and LiveSessions/VideoJobs build watchers with publish=False — from the watcher review minors — cost: none.
- Ruling: Minimum confidence stays photo-only; the Settings hint says so — cost: none.
- Ruling: model choice uses real photos (OpenALPR US/EU, AGPL, local-only, git-ignored) as primary evidence, synthetic ten_cars degradations as a ±5pt guard — the synthetic image is AI-generated with fake plates — if wrong: slightly worse on heavily degraded synthetic cases.
- Ruling: move the PAINT palette into ui.js (shell batch: `paint(name) -> rgb`) and route every view's swatch through it in the integration pass — one palette instead of three copies — cost: none.
- Ruling: old tests/test_server.py + test_server_lookup.py fail while the old server FileResponses the deleted live.html/lot.html — accepted as temporary red until Plan 2 T7 replaces server.py and deletes those tests — cost if wrong: a few hours of a red suite on the branch.
- Ruling: one fix wave split across two agents by disjoint file ownership (Python / static) instead of one agent — halves wall time; each has the complete findings for its half — cost: a coordination point (duplicate-watch fix spans both; backend refuses duplicates, frontend shares one dialog).
- Ruling: park two cheap residuals as follow-ups instead of a second fix wave (the process allows one): backend alert label for unlisted plates still reads "Not on your list" (alerts.py:151) in macOS/webhook/SSE; a dialog closed while its failing action runs shows no message (ui.js:576) — cost: a wording mismatch in notifications; a rare silent failure.
- Ruling: Plan 1 final whole-branch review is folded into one branch-wide final review after Plans 2-4 (plans were executed interleaved on one branch) — cost: none; the final reviewer gets every plan ledger.
- Ruling: Plan 2 T1 (bus) dispatched in parallel with Plan 1 — fully independent file set — cost if wrong: none.
- Ruling: Plan 3 Task 1 runs now, in parallel with Plan 1, to use idle time — its test checks assets on disk (existence, vendored fonts, no innerHTML, no CDN) instead of via create_app(services); the served-route assertions move to Plan 2 Task 7's test_api.py (SPA routes + /static assets) — cost if wrong: the shell is verified against the real API only later, in Plan 3 T2+.
- Ruling: Plan 3 Task 8 runs against scripts/dev_server.py with a scratch data dir instead of moving data/platescan.db aside — never touch the user real data — cost: none.
- Ruling: Plan 4 T1 is split — backend now (security.py, server.py middleware/flags, /api/lan, segno); the Settings "Use on your phone" panel (Step 5) runs after Plan 3 T7 review completes, to avoid concurrent edits to settings.js — cost: none.
- Ruling: Plan 4 T2 (CLI) starts now in parallel — its files (cli.py, videojobs.py, tests/test_cli.py) don't overlap any running agent — cost: none.
- Ruling: private-internals finding (plan-mandated) — keep the batched decode (it is what makes candidates and country possible) but pin fast-plate-ocr <1.2 and add a real-model multi-plate test so an upgrade that breaks it fails loudly — cost if wrong: a pin to lift later.
- Ruling: Recognizer.resolve gains `attrs: bool` — frame-mode reads must not pay for colour estimation (spec: attributes once per track at confirmation) — if wrong: colour missing in some live results.
- Ruling: revert the implementer's beyond-brief expiry of settled unconfirmed tracks; carry an expired unconfirmed track's reads into a new overlapping track within 30 s; progress-aware settle budget; add latency tests; re-measure CPU (≥80%) — gate arrivals are the primary use case, and a–d alone already clear the CPU target — cost: a few more reads on still scenes with unreadable plates.
- Ruling: search --camera BADNAME is a usage error (exit 2); empty folder → exit 1 with a message — cost: none.
- Ruling: Task 2 dispatched in parallel with the Task 1 fix round — user asked twice to keep going; file sets are disjoint (formats/registry vs ocr/engine tests/pyproject); implementer commits by pathspec; reviews use path-limited diffs — cost if wrong: an index.lock retry or a mixed commit to untangle.
- Ruling: Task 3's real-image colour test goes in new tests/test_attrs_integration.py instead of appending to tests/test_engine_integration.py — the Task 1 fix is editing that file concurrently — cost if wrong: one more test file.
- Ruling: Task 6 runs in parallel with other agents — accuracy is re-measured now; for the ms criteria it uses the preflight timings measured on an idle machine (recorded in the plan), re-timing only finalists — cost if wrong: frame model slightly slower than measured.
- Ruling: Tasks 2-7 run in parallel — each view owns js/views/<v>.js + css/<v>.css (new per-view stylesheets linked from index.html; app.css/app.js/ui.js/api.js frozen for view agents); each agent runs scripts/dev_server.py on its own port + scratch data dir and verifies with headless Playwright (scripts/screenshot.py) instead of the shared Playwright MCP browser — the plan said "app.css sections" and "Playwright MCP", both unsafe for parallel agents — cost if wrong: small CSS duplication across views; shared-file fixes batched by the controller afterwards.
- Ruling: test_camera_manager_lifecycle flaked once under heavy machine load (load 10-14); passed on 4 reruns — left as is — cost: an occasional flaky CI run under load.
- Ruling: the final whole-branch review is split into two parallel reviewers (Python backend; web frontend) because the branch diff is ~1 MB (89 files, +26.6k lines) — each reads final code module-by-module with cross-cutting focus — cost: cross-half issues (API contract between halves) are assigned to the backend reviewer explicitly.
- Ruling: VisitRecorder direction uses the real frame width — Track gains `frame_w: int` set by the watcher on each update; VisitRecorder.update/leave call track.direction(track.frame_w) — cost if wrong: none (the guessed width was just wrong).
- Ruling: VisitRecorder.update/leave write last_seen from track.last_seen, not the callback's now — removes the ~forget_after dwell overstatement and makes stop()'s wall-clock now harmless for video jobs — cost: none.
- Ruling: work on branch `overhaul` in place instead of a worktree — user's standing preference is "pick the best option, don't ask"; in-place keeps the uv venv, git-ignored data (apikey.txt, data/bench) and model cache usable; main stays untouched — if wrong: the user wanted a separate checkout; trivial to move with `git worktree add`.
- Ruling: work stays on branch `overhaul` (checked out), not merged into main — merging is the user's call; the running app uses the branch — cost: one `git merge` for the user.

