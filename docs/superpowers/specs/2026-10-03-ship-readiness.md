# Ship readiness: accounts, audit, compliance, hardening

The user asked (2026-10-03) whether platescan is ready to ship to many sites "and work 100%,
and I wouldn't get sued", and to fix whatever isn't. Three read-only audits (security,
licences, ALPR law) found it isn't. This spec is the set of fixes; decisions were made on the
user's behalf (standing preference). Branch `ship-ready`.

Nothing here makes the product "lawsuit-proof" or 100% accurate; it makes lawful operation
achievable for a customer and closes the defects found. Legal documents are templates for a
lawyer to review.

## 1. Accounts, sessions, roles (replaces the shared access code)

- Tables: `users(id, username UNIQUE COLLATE NOCASE, pw_hash, role, active, created_at,
  last_login, must_change)`, `sessions(token_hash PK, user_id, created_at, expires_at,
  last_seen, ip, user_agent, purpose)`.
- Passwords: `hashlib.scrypt` (n=2**14, r=8, p=1, 16-byte salt), stored as
  `scrypt$n$r$p$salt_b64$hash_b64`; constant-time compare; minimum 12 characters.
- Session cookie `ps_session`: random 32-byte token, only its SHA-256 stored. HttpOnly,
  SameSite=Lax, Secure under HTTPS. Absolute life 7 days, idle timeout 12 hours. Sign-out
  deletes the row. Disabling a user, changing their role or password deletes their sessions.
- Roles: `viewer` (overview, live view, cameras view, plates search/plate pages, alerts list);
  `operator` (viewer + scan photos/videos, live scanning, correct/note reads, ack alerts, edit
  watchlist); `admin` (everything: settings, cameras, users, audit log, exports, deletes,
  plate list import, webhook, compliance). The API enforces roles; the UI only hides controls.
- **Everyone signs in, on this Mac too.** Before any user exists the app is in setup mode:
  only a browser on this Mac (security.from_this_mac) may open `/setup`, which creates the
  first admin and records acceptance of the acceptable-use terms. Every other request gets
  503 "not set up" (API) or the setup page / a "finish setup on the Mac" page.
- Sign-in page: username, password, and **reason for access** (purpose) — a select of the
  configured purposes plus "Other" with text. Required when `require_purpose` (default true).
  Stored on the session; the header shows it and lets the user change it (logged).
- Login throttling: per address (IPv6 /64) 10 tries / 5 min, and per username 10 failures /
  15 min then locked for 15 min. No global hard stop (it let one client lock everyone out).
- The CLI (`platescan`) reads the DB directly; `search` and `export` require `--reason` and are
  audited as `cli:<OS user>`. New `platescan users add|list|set-role|reset-password|disable`.
- `--new-code` and the access code go away (settings key ignored/removed on migration).

## 2. Audit log (California Civ. Code 1798.90.52 and general accountability)

- Table `audit(id, at, username, role, ip, action, target, query, purpose, detail, prev_hash,
  hash)`; `hash = sha256(prev_hash + canonical JSON of the row)` (tamper-evident chain);
  `verify_audit()` walks the chain.
- Logged: sign-in/out/failed sign-in, purpose change, every plate search (query+filters),
  plate page view, event view, export (CSV/JSONL/zip, with reason), correction, note, delete,
  data-subject export/delete, legal hold on/off, watchlist add/change/delete, alert ack (with
  outcome), settings change (keys changed, never secret values), camera add/edit/remove, user
  admin actions, plate-list import, delete-all, webhook test, CLI search/export.
- Admin-only `GET /api/audit` (paged, filters) and `GET /api/audit.csv` (itself logged);
  `GET /api/audit/verify`.
- Kept `audit_retention_days` (default 730, range 365–3650), independent of plate retention.

## 3. Retention, deletion, storage

- `PRAGMA secure_delete=ON` so deleted rows are overwritten, not left in free pages.
- Events gain `hold INTEGER DEFAULT 0` (legal hold): never pruned by retention or the storage
  cap; admin toggles it with a reason.
- `max_storage_gb` setting (default 20, 0 = no cap): the janitor deletes the oldest unheld
  events (and their images) until media+DB fit. A free-disk floor (2 GB): below it, new reads
  are saved without images and Settings/notifications warn.
- Data-subject requests (admin, reason required): `GET /api/plates/{plate}/export.zip` (every
  sighting, alert, image, as JSON + JPEGs) and `DELETE /api/plates/{plate}` (all unheld
  sightings and their alerts/images; reports how many were held back).
- Schema version 3 with an idempotent migration from v2.

## 4. Compliance settings and pages

- Settings: `operator_name`, `operator_contact`, `jurisdiction` (code list in compliance.py),
  `purposes` (list of strings, default ["Parking enforcement", "Access control", "Security
  incident investigation"]), `sharing_statement`, `signage_confirmed` (bool),
  `blocked_override` (bool: admin attests to legal advice that use is lawful),
  `require_purpose`.
- `platescan/compliance.py`: per-jurisdiction rules {label, blocked, max_retention_days,
  notes, sources}. Blocked for private operators: US-NH, US-ME, US-VT; restricted: US-AR
  (parking/access/security only), US-NE, US-MT (parking/access control); retention guidance:
  US-UT ≤30 (warrant rule), US-CT 21, US-WA 21; US-CA: public policy + access log required;
  CA-* and EU/UK: signage, purpose limitation, access requests, DPIA (QC/EU/UK).
  `status(settings, env)` returns a checklist with ok/warn/fail items: admin exists,
  operator name/contact filled, policy page published, retention within jurisdiction cap,
  signage confirmed, LAN mode uses HTTPS, FileVault on (`fdesetup status`), webhook sends
  reads off-site (warn), blocked jurisdiction without override (fail).
- In a blocked jurisdiction without `blocked_override`, camera watchers don't start and the
  API refuses to start/add cameras (409 with the reason). Photo scans still work.
- `GET /privacy` — public, no sign-in (CA 1798.90.51 requires a public policy): the usage and
  privacy policy generated from settings (operator, purposes, who has access = roles,
  retention, sharing, security measures, contact, access-request procedure, accuracy notice).
- `GET /signage` (admin): printable sign text (EN + FR) from settings.
- `GET /api/compliance` (admin): rules for the jurisdiction + checklist.

## 5. Alerts: verify before acting

- Every alert notification (macOS, webhook, SSE, UI) carries: "Unverified machine read —
  compare the photo with the plate before acting." Webhook payload adds `"verified": false`
  and `"notice"`.
- Acking an alert takes an outcome: `confirmed` (a person compared the photo) | `misread` |
  `dismissed`; stored on the alert (`outcome`, `acked_by`, `acked_at`) and audited.
- Camera health: a camera that has been failing for 2 minutes raises a "camera offline" alert
  (notifiers + webhook), once per outage, and "back online" when it recovers.
- Optional heartbeat: `heartbeat_minutes` (0 = off) posts `{"type":"heartbeat"}` to the
  webhook so a remote monitor notices a dead site.

## 6. Hardening

- Body size limits enforced while streaming (ASGI middleware, before parsing): JSON/other 1 MB,
  `/api/scan` and `/scan` 26 MB, `/api/live/*` 10 MB, `/api/videos` 501 MB, `/api/list` 20 MB,
  `/login` 4 KB. Content-Length over the limit → 413 at once.
- Video jobs: at most 5 queued/running; 429 beyond.
- Secrets never leave the server: camera sources come back with the password masked
  (`rtsp://admin:•••@host/…`), webhook URL as `scheme://host/…` plus `webhook_set`; a PATCH
  that sends the masked value back keeps the stored one.
- Camera sources: only admins; file paths and device indexes only from this Mac's browser or
  the CLI; URL sources must be rtsp/rtsps/http/https and not link-local (169.254/16, fe80::/10).
- Webhook outbox: persistent `outbox` table, one worker, retries with backoff (10 s → 1 h,
  give up after 24 h), bounded (oldest dropped past 10k); replaces a thread per send.
- anyio thread limiter raised to 200 so MJPEG viewers can't starve the API.
- CSV/JSONL exports stream every matching row (no silent 100k cut).
- LAN mode requires HTTPS: `--host 0.0.0.0` without `--https` exits with an error unless
  `--insecure-http`. `--cert/--key` use a real certificate instead of the self-signed one.
- Data folder: `--data DIR` / `PLATESCAN_DATA`; default the checkout's `data/` when run from a
  source checkout, else `~/Library/Application Support/platescan`.
- Logs: `--log-file` with rotation (10 MB × 5); no secrets or access codes printed.
- Service: `platescan service install|uninstall|status` writes a LaunchAgent
  (`~/Library/LaunchAgents/com.platescan.web.plist`, RunAtLoad, KeepAlive) that runs the server
  under `/usr/bin/caffeinate -is` with logs in `~/Library/Logs/platescan/`.
- Model integrity: SHA-256 of each model file checked before loading; mismatch refuses to
  load with a clear error.

## 7. Documents

- `LICENSE` (proprietary EULA template: customer is the operator/controller and responsible
  for lawful use, signage, policy; no warranty of accuracy; human verification required; no
  stalking/unlawful tracking; limitation of liability; indemnity) — marked for lawyer review.
- `THIRD_PARTY_NOTICES.md`, generated by `scripts/third_party_notices.py` from installed
  dist-info, plus model weights and the font.
- `docs/compliance/`: deployment checklist, legal landscape summary (with sources, not legal
  advice), privacy policy template, signage templates (EN/FR), DPIA/PIA template, breach
  response runbook, licensing risks (below).

## Not fixed in code (blockers to resolve before selling)

- macOS `opencv-python-headless` wheels bundle a GPL-3.0 FFmpeg build; distributing them to
  customers triggers GPL obligations. Options: ship on Linux wheels (LGPL FFmpeg), build OpenCV
  against an LGPL FFmpeg, or accept GPL terms for that component on counsel's advice.
- The plate detector weights (yolo-v9-t-384) were trained with GPL-3.0 code on undocumented
  web-scraped data. Needs counsel's opinion or a retrained detector (MIT/Apache trainer, data
  with known rights).
- Vehicle make/model lookups: Auto.dev terms forbid resale/shared keys — each site needs its
  own key (bring your own); CarsXE terms unverified.
- Accuracy is ~89–94% on real photos: no setting makes it 100%, hence §5.
