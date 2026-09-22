# Plan 3: The web app

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the three separate pages with one fast, offline, single-page app over
Plan 2's API. The app has seven views: Overview, Scan (photos, batches, and videos), Live
(webcam), Cameras, Plates (search and per-plate history), Watchlist, and Settings. It also
has live alerts over SSE, a global plate search, and light and dark themes, and it works
from 390 px phones to 1440 px desktops.

**Architecture:** No build step and no framework, to match the project.
- `static/index.html` is the shell.
- `static/app.css` holds the design tokens and components.
- `static/js/app.js` holds the router, SSE, toasts, alerts, search, and theme.
- `static/js/api.js` is the fetch layer.
- `static/js/ui.js` holds the DOM helpers and the plate chip.
- `static/js/views/*.js` each export `mount(root, params) -> unmount`.
- The server already serves `index.html` for the SPA routes (Plan 2, Task 7) and
  `/static/*`.

**Tech stack:** HTML, CSS custom properties, ES modules, `EventSource` (SSE),
`getUserMedia`, Canvas, inline SVG charts, and Barlow and Barlow Condensed (OFL, vendored
woff2).

**Spec:** `docs/superpowers/specs/2026-09-22-platescan-overhaul-design.md` (the Web app
section).

## Global constraints

- **Offline.** No CDN at runtime. Fonts are vendored under `static/fonts/`, together with
  `OFL.txt`.
- **No build step, no npm, no framework.** Use plain ES modules loaded with
  `<script type="module">`.
- **Accessibility:**
  - Every control is keyboard reachable with a visible focus ring
    (`outline: 2px solid var(--amber)`).
  - Colour is never the only signal; each status also has a text label.
  - `prefers-reduced-motion` disables animation.
  - Hit targets are at least 40 px on touch.
- **Layout:**
  - At 900 px or wider: a left rail nav 208 px wide.
  - Under 900 px: a bottom tab bar with Overview, Scan, Cameras, Plates, and More. More
    opens a sheet with Live, Watchlist, and Settings.
  - Content is left-aligned, max-width 1240 px.
  - No horizontal scrolling at 390 px, except inside tables, which scroll within their
    own container.
- **Themes:** they follow `prefers-color-scheme`, with a toggle stored in `localStorage`
  (`platescan.theme` = `light|dark|system`), wrapped in try/catch.
- **Copy:**
  - Sentence case, plain verbs, and no apology in errors.
  - Buttons say exactly what happens ("Scan photo", "Add camera", "Save", "Watch this
    plate").
  - No all-caps labels, no `→` arrows on links, and no "A · B · C" middle-dot meta
    strings: use labelled pairs.
- **Security:** never assign server or user text to `innerHTML`. Build DOM with the
  `h()` helper or `textContent`.
- **Zero console errors** on every view, including when the API returns empty data.
- Commit after each task, ending the message with
  `Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>`.

## Design system (decided; implement exactly)

**Subject:** a personal plate-recognition console. The operator's job is to see what was
read, trust it (the evidence sits next to the read), find a plate fast, and hear about the
plates they care about.

**The one bold element: the plate chip.** Every plate reading renders as a physical plate:
- A cream face (`--plate`) with blue embossed Barlow Condensed 700 characters
  (`--plate-ink`).
- A 6 px radius, a 2 px inset rim, and two small rivet dots.
- Under each character, a **confidence tick**:
  - A solid 3 px bar when the character is at least 0.95.
  - A dashed bar when it is 0.80–0.95.
  - A red (`--stop`) dashed bar when it is below 0.80.
  These read like lane markings: solid means sure, dashed means look again.
- Sizes: `sm` (18 px text), `md` (28 px), `lg` (56–92 px, fluid).

Everything else stays quiet.

**Colour tokens:**

| Token | Dark ("night road", default) | Light ("daylight") | Use |
|---|---|---|---|
| `--road` | `#1a2029` | `#e4e7ea` | page background |
| `--road-2` | `#212a35` | `#f3f4f6` | panels, rows |
| `--road-3` | `#2a3542` | `#ffffff` | raised: inputs, dialogs, hover |
| `--line` | `#334152` | `#cdd3da` | borders, dividers |
| `--ink` | `#dde2e9` | `#18202a` | text |
| `--fog` | `#8e99a8` | `#5a6573` | secondary text |
| `--plate` | `#f2eee0` | `#f2eee0` | plate face |
| `--plate-ink` | `#1f3b8f` | `#1f3b8f` | plate characters |
| `--amber` | `#f2b33d` | `#b7790a` | focus, primary buttons (dark text on the fill), attention |
| `--amber-fill` | `#f2b33d` | `#f2b33d` | primary button fill in both themes (text `#1a1405`) |
| `--go` | `#45c07a` | `#1f8a4c` | on your list, connected |
| `--stop` | `#ef5b5f` | `#c9383d` | alerts, errors, unsure characters |

**Type:**
- Barlow Condensed 600/700 for plates, headings, and numbers (tabular). Barlow 400/500
  for body text.
- Scale: 13 / 15 / 17 / 22 / 30 / 44 px. Body is 15 px with line-height 1.5, and line
  length is at most 72ch.
- Headings are Barlow Condensed 600, sentence case, letter-spacing .01em.

**Shape and depth:**
- Radii by hierarchy: plates 6 px, buttons and inputs 8 px, panels 12 px, dialogs 14 px.
- No drop shadows except the plate's emboss and dialogs (`0 20px 50px rgba(0,0,0,.35)`).
- No gradients except the plate rivets.

**Motion:** one moment only. A newly confirmed plate slides into a log, taking 180 ms
(translateY 8 px → 0, opacity 0 → 1). An alert banner pulses its left border twice. All
of it is disabled under reduced motion.

**Icons:** a small inline SVG set (24 px, 1.75 px stroke, `currentColor`), defined in
`ui.js`: overview, scan, live, camera, plates, watch, settings, search, upload, video,
check, x, bell, download, play, stop, edit, trash, more.

**Wireframes:**

```
Desktop (≥900px)
┌──────────┬───────────────────────────────────────────────┐
│ platescan│  [page title]                  [⌘K search] ◐ │
│          │                                               │
│ Overview │  view content (left-aligned, ≤1240px)         │
│ Scan     │                                               │
│ Live     │                                               │
│ Cameras  │                                               │
│ Plates   │                                               │
│ Watchlist│                                               │
│ Settings │                                               │
│          │                                               │
│ ● Live   │ ← SSE connection state (dot + label)          │
└──────────┴───────────────────────────────────────────────┘
Phone (<900px)
┌───────────────────────────┐
│ [title]          [🔍] [◐] │
│ content                   │
│                           │
├───────────────────────────┤
│ Overview Scan Cameras Plates More │
└───────────────────────────┘
```

---

### Task 1: App shell, design system, and core modules

**Files:**
- Create: `platescan/static/index.html`, `platescan/static/app.css`,
  `platescan/static/favicon.svg`, `platescan/static/fonts/` (Barlow 400 and 500, Barlow
  Condensed 600 and 700 as woff2, plus `OFL.txt`), `platescan/static/js/app.js`,
  `platescan/static/js/api.js`, `platescan/static/js/ui.js`, and
  `platescan/static/js/views/{overview,scan,live,cameras,plates,plate,watchlist,settings}.js`
  (each a stub view that renders its title for now).
- Delete: `platescan/static/live.html`, `platescan/static/lot.html`, and the old
  `platescan/static/index.html`, which this task replaces.
- Test: `tests/test_static.py`

**Interfaces:**
- Produces:
  - `api.js`: `export async function get(path, params)`,
    `export async function send(method, path, body)`,
    `export function upload(path, field, file, {onProgress, params}) -> Promise<json>`,
    and `export class ApiError extends Error { status }`. Errors carry the server's
    `detail` text.
  - `ui.js`:
    - DOM and icons: `h(tag, attrs, ...children)` (attributes plus `on*` listeners; never
      innerHTML), `icon(name)`.
    - The chip: `plateChip({display, chars, size, href})`, where `chars` are confidences
      aligned to the characters of `display` with separators skipped.
    - Formatting: `fmtTime(ts)`, `fmtDate(ts)`, `timeAgo(ts)`, `fmtDuration(seconds)`,
      `fmtBytes(n)`, `pct(x)`.
    - UI parts: `swatch(rgb, name)`, `emptyState({title, body, action})`,
      `dialog({title, body, actions}) -> {close}`, `toast(message, {kind, action})`.
    - Listeners: `debounce(fn, ms)`, and `onKey(combo, fn) -> off`.
  - `app.js`:
    - The router: `navigate(path)`.
    - Event bus: `bus.on(type, fn) -> off`. It re-emits SSE messages with types `alert`,
      `event.new`, `event.update`, `alerts.ack`, `settings`, `list`, `data.cleared`, and
      also `connection` with `{online: bool}`.
    - `setTitle(text)`.
  - Every view module exports `export function mount(root, params) { ...; return () => {/* cleanup */} }`.
    `params` holds route params (for example `{plate}`) and `URLSearchParams`.
  - Routes:
    - `/` → overview, `/scan` → scan, `/live` → live, `/cameras` → cameras.
    - `/plates` → plates, `/plates/:plate` → plate.
    - `/watchlist` → watchlist, `/settings` → settings.
    - Unknown paths show the overview with a toast.

- [ ] **Step 1: Write the failing static test** in `tests/test_static.py`:

```python
from pathlib import Path

from fastapi.testclient import TestClient

from platescan.server import create_app
from platescan.services import Paths, Services

STATIC = Path(__file__).parent.parent / "platescan" / "static"


def client(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=None, frame_reader_factory=None, vehicles=None, notifiers=[],
                 start_threads=False)
    return TestClient(create_app(s))


def test_shell_and_assets_served(tmp_path):
    c = client(tmp_path)
    html = c.get("/cameras").text
    assert '<script type="module" src="/static/js/app.js"' in html
    assert 'href="/static/app.css"' in html and "fonts.googleapis" not in html
    for path in ["/static/app.css", "/static/js/app.js", "/static/js/api.js", "/static/js/ui.js",
                 "/static/favicon.svg"] + [f"/static/js/views/{v}.js" for v in
                                           ("overview", "scan", "live", "cameras", "plates", "plate", "watchlist", "settings")]:
        assert c.get(path).status_code == 200, path
    fonts = list((STATIC / "fonts").glob("*.woff2"))
    assert len(fonts) >= 4 and (STATIC / "fonts" / "OFL.txt").exists()


def test_no_innerhtml_in_app_code():
    for js in (STATIC / "js").rglob("*.js"):
        assert "innerHTML" not in js.read_text(), js
```

- [ ] **Step 2: Run the test and watch it fail**

Run: `uv run pytest tests/test_static.py -q`
Expected: FAIL (the assets are missing)

- [ ] **Step 3: Vendor the fonts.** Fetch the Google Fonts CSS with a modern user agent,
  then download the woff2 files it lists (latin subset only):

```bash
cd platescan/static && mkdir -p fonts && cd fonts
UA="Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
curl -s -A "$UA" "https://fonts.googleapis.com/css2?family=Barlow:wght@400;500&family=Barlow+Condensed:wght@600;700&display=swap" > gf.css
# the /* latin */ blocks: one per family/weight; download each and name it by family and weight
```

  Save the four files as `barlow-400.woff2`, `barlow-500.woff2`,
  `barlow-condensed-600.woff2`, and `barlow-condensed-700.woff2`, then delete `gf.css`.
  Save the SIL Open Font License text (from
  `https://raw.githubusercontent.com/google/fonts/main/ofl/barlow/OFL.txt`) as `OFL.txt`.

- [ ] **Step 4: Write `index.html`.** It contains:
  - `<meta name="viewport" content="width=device-width, initial-scale=1">`.
  - `<meta name="color-scheme" content="light dark">`.
  - `<title>platescan</title>`.
  - `<link rel="icon" href="/static/favicon.svg">` and
    `<link rel="stylesheet" href="/static/app.css">`.
  - A `<body>` with:
    - `<a class="skip" href="#view">Skip to content</a>`.
    - `<nav class="rail" aria-label="Main">`: the wordmark, then links built by
      `app.js` (the markup can carry them statically, with `data-route`), then
      `<p class="conn" id="conn">`.
    - `<header class="top">` containing `<h1 id="title">`, a search button, and a theme
      button.
    - `<main id="view" tabindex="-1">`.
    - `<nav class="tabs" aria-label="Main">` for phones.
    - `<div id="toasts" aria-live="polite">`.
    - `<div id="alert-banner" role="alert" hidden>`.
  - Finally, `<script type="module" src="/static/js/app.js"></script>`.

  `favicon.svg` is a 32×32 plate: a cream rounded rect, a blue "P", and two rivets.

- [ ] **Step 5: Write `app.css`.**
  - `@font-face` rules for the four vendored fonts (`font-display: swap`).
  - The token table above as custom properties:
    - `:root` holds the dark theme.
    - `@media (prefers-color-scheme: light) { :root:not([data-theme="dark"]) { …light… } }`
      and `:root[data-theme="light"] { …light… }` override it.
    - `:root[data-theme="dark"]` restates the dark values, so an explicit choice wins
      over the system.
  - Base: `body { background: var(--road); color: var(--ink); font: 15px/1.5 Barlow, ... }`.
  - Layout: the rail grid (at 900 px or wider `grid-template-columns: 208px 1fr`), the
    phone tab bar (fixed bottom, 64 px, safe-area padding), and `main` padding
    24px/16px.
  - Components:
    - `.plate` with sizes `.plate.sm/.md/.lg`, rivets from `::before`/`::after`, and
      `.ticks` spans (solid, dashed, and `.unsure` in red).
    - Buttons: `.btn`, `.btn.primary` (amber fill, dark text), `.btn.ghost`,
      `.btn.danger`, and `.icon-btn`.
    - Form controls: `input`, `select`, `textarea`, `.field` (label above control), and
      `.switch` (a checkbox styled as a toggle).
    - `.panel` (road-2, 12 px radius, 16 px padding).
    - Rows and tables: `.row` (a plate row: grid of thumb, chip, details, meta) and
      `.table` (dense, sticky header, `overflow-x: auto` wrapper).
    - Status and feedback: `.badge` with `.go/.stop/.amber/.fog`, `.dot`, `.toast`,
      `.alert-banner`, and `.empty`.
    - Overlays: `.dialog` (native `<dialog>` styling) and `.sheet` (the phone More
      menu).
    - `.skip`, and `:focus-visible` outlines.
  - Motion: `.arrive` keyframes as specified, and
    `@media (prefers-reduced-motion: reduce) { *, *::before, *::after { animation: none !important; transition: none !important; } }`.

- [ ] **Step 6: Write `api.js`** (complete code):

```js
// Thin fetch layer: JSON in and out, server error text surfaced as ApiError.message.
export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

async function handle(r) {
  if (r.ok) {
    const type = r.headers.get('content-type') || '';
    return type.includes('application/json') ? r.json() : r.text();
  }
  let detail = r.statusText;
  try { const j = await r.json(); detail = j.detail || detail; } catch { /* not JSON */ }
  throw new ApiError(typeof detail === 'string' ? detail : JSON.stringify(detail), r.status);
}

function qs(params) {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : '';
}

export async function get(path, params) {
  return handle(await fetch(path + qs(params), { headers: { Accept: 'application/json' } }));
}

export async function send(method, path, body) {
  return handle(await fetch(path, {
    method, headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  }));
}

export function upload(path, field, file, { onProgress, params } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path + qs(params));
    xhr.responseType = 'json';
    if (onProgress) xhr.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response);
      else reject(new ApiError((xhr.response && xhr.response.detail) || `Upload failed (${xhr.status})`, xhr.status));
    };
    xhr.onerror = () => reject(new ApiError('Could not reach platescan. Is the server running?', 0));
    const fd = new FormData();
    fd.append(field, file, file.name || 'upload');
    xhr.send(fd);
  });
}

export function url(path, params) { return path + qs(params); }
```

- [ ] **Step 7: Write `ui.js`.** Requirements:
  - `h(tag, attrs, ...children)` creates an element and sets attributes. `class`,
    `for`, `aria-*`, and `data-*` are set as attributes. `on<Event>` keys add listeners.
    `style` accepts an object. Children that are strings become text nodes; arrays are
    flattened; null and false are skipped.
  - `plateChip({display, chars = [], size = 'md', href, title})` returns
    `<a|span class="plate md">` containing `<span class="plate-text">` (one `<span>` per
    character; separators `-` and space get `class="sep"`) and `<span class="ticks">`,
    with one tick per non-separator character:
    - `class="tick sure"` when the confidence is at least 0.95 (or missing).
    - `class="tick maybe"` for 0.80–0.95.
    - `class="tick unsure"` below 0.80.
    Each tick's `title` attribute is `"<char>: <pct>% sure"`. The chip's `aria-label` is
    `"Plate <display>"`.
  - The formatters use `Intl.DateTimeFormat` / `Intl.RelativeTimeFormat` with the
    browser's locale.
    - `fmtDuration(s)` reads `"45 s"`, `"12 min"`, `"3 h 05 min"`, or `"2 d 4 h"`.
    - `pct(x)` reads `"97%"`.
  - `toast(message, {kind: 'info'|'ok'|'error'|'alert', action: {label, fn}, timeout = 5000})`
    appends to `#toasts`, and an alert toast stays until it is dismissed.
  - `dialog({title, body, actions: [{label, kind, fn}]})` uses `<dialog>` with
    `showModal()`, closes on Escape, restores focus, and returns `{el, close}`.

- [ ] **Step 8: Write `app.js`.** Requirements:
  - Routing uses the History API. Intercept clicks on `a[href^="/"]` that aren't
    `download`/`target`, call `history.pushState`, and handle `popstate`. On every
    change:
    - Unmount the current view (call its cleanup).
    - Clear `#view` and dynamically `import()` the view module.
    - Call `mount(viewEl, params)`, set `aria-current="page"` on matching nav links,
      set `document.title = "<Title> · platescan"`, and move focus to `#view`.
  - SSE: `new EventSource('/api/stream')`.
    - Listeners for each type re-emit on an internal `bus` (a tiny `Map<type, Set<fn>>`).
    - On `error`, show "Reconnecting…" in `#conn` with a `--fog` dot. `EventSource`
      retries on its own. On `open`, show "Live" with a `--go` dot.
  - Alerts: on `alert`, show `#alert-banner`. It contains the plate chip (`sm`), the
    label ("Stolen"), the camera or source, the time, and the buttons "Open plate" (to
    `/plates/<plate>`) and "Dismiss". "Dismiss" calls `POST /api/alerts/ack` with
    `{id}`. The alert also:
    - Plays a short two-tone chime through WebAudio (880 Hz then 660 Hz, 120 ms each,
      gain 0.15) when `settings.notify_sound` is on. Settings are fetched once at start
      and refreshed on the `settings` event.
    - Raises a browser Notification when `settings.notify_browser` is on and permission
      is granted.
    - Updates a count badge on the Watchlist nav item. Its initial value comes from
      `GET /api/alerts?open=true`, and it is re-fetched on `alerts.ack`.
  - Global search:
    - `⌘K` / `Ctrl+K`, or `/` when not typing in a field, opens a dialog with one input.
    - Typing (debounced 150 ms) calls `GET /api/events?q=<text>&limit=8` and lists
      unique plates as chips with their last seen time.
    - Enter or click navigates to `/plates/<plate>`. An empty result offers "Search all
      plates for "<q>"", which goes to `/plates?q=<q>`.
  - Theme: the button cycles system → light → dark and sets
    `document.documentElement.dataset.theme` (removing it for system). It is stored in
    `localStorage` inside try/catch, and its icon and `aria-label` reflect the current
    choice.
  - Phone More sheet: a `<dialog class="sheet">` with the three secondary links.
  - Export `navigate`, `bus`, and `setTitle`.

- [ ] **Step 9: Write the stub views.** Each file in `static/js/views/` exports `mount`,
  which sets the title and renders an `emptyState` naming the view. Later tasks replace
  them.

- [ ] **Step 10: Run the tests and look at it**

Run: `uv run pytest tests/test_static.py tests/test_api.py -q`, and expect both files to
pass. Then run the app against a scratch data dir:
`uv run python -c "from platescan.server import create_app; ..."`, or just
`uv run platescan-web --port 8799`. Open `http://127.0.0.1:8799/` with the Playwright
MCP tools at 1440×900 and at 390×844, in both themes. Check:
- Every nav link routes, and back/forward works.
- The ⌘K dialog opens and closes, and focus rings show.
- Zero console errors.

Take screenshots and fix whatever looks off before committing.

- [ ] **Step 11: Commit**

```bash
git add -A platescan/static tests/test_static.py
git commit -m "Web app shell: design system, vendored fonts, router, SSE alerts, global search, themes"
```

---

### Task 2: Scan view (photos, batches, and videos)

**Files:**
- Modify: `platescan/static/js/views/scan.js`, and `app.css` (scan-specific styles in a
  `/* scan */` section)

**Behaviour:**
- **Intake.** A drop zone fills the empty state:
  - Title "Drop photos or a video".
  - Body text: "Plates are read on this Mac. Photos are saved to your history with the
    plate crop; nothing leaves the computer."
  - Buttons "Choose photos" (`multiple`, `accept="image/*"`) and "Choose a video"
    (`accept="video/*"`).
  - Paste (⌘V) of an image also works anywhere on the view, as does dragging files
    anywhere on the view (outline the drop zone amber while dragging).
  - **This drop zone must be clickable:** no overlay may sit above its buttons. This is
    the old home-page bug.
- **Photos:**
  - Each file is resized client-side to at most 2000 px (JPEG q=0.9, via canvas) and
    posted to `POST /api/scan?save=true` one at a time. A batch strip at the top shows
    each photo's thumbnail with a spinner, then its plate count ("3 plates") or "No
    plate".
  - Clicking a thumbnail selects that photo. The most recent is selected automatically.
- **Selected photo:** the image, with numbered boxes over each plate (amber, 3 px) drawn
  on an overlay canvas that is `pointer-events: none`. The numbers run left to right by
  `box[0]`.
  - Hovering a row highlights its box, and clicking a box scrolls to its row.
- **Result rows**, one per plate, in the same order. Each row has:
  - The number badge, and the saved plate crop (`crop_url`, 120 px wide, rounded 6 px).
  - `plateChip({display, chars, size: 'md', href: '/plates/<plate>'})`.
  - A details column:
    - **Vehicle:** a colour swatch plus the text `"<color> <kind>"` (for example "Red
      car"), with a hint "(estimated)" on the colour. When `lookup` has make/model, show
      `"<year> <make> <model>"`. When there's no vehicle, show "Vehicle not identified".
    - **Region:** the region name ("Ontario format"), else the country ("Canada",
      <country_conf %>), else nothing.
    - **List:**
      - `record` with `match == 'exact'` shows a green badge "On your list" plus
        "Special code <code>" and the record id.
      - `corrected`/`near` shows an amber badge "Matched to <record.plate>", with the
        text "Read as <text>; one character differs".
      - No record shows a fog badge "Not on your list".
    - **Alerts:** each `alerts[]` item shows a red badge "<label>" (for example
      "Stolen"), and "Possible match" for `watchlist-possible`.
    - **Candidates:** a disclosure "Could also be" listing up to 3 candidate chips (`sm`)
      with their `pct(score)`, plus "on your list" when `listed`.
  - A confidence column: "`pct(confidence)` sure" in tabular numerals.
  - Actions:
    - "Copy" writes the display text to the clipboard, with a toast "Copied AXJL-595".
    - "Correct" opens a dialog with an input prefilled with the display text; Save
      calls `PATCH /api/events/<event_id>` with `{plate}` and re-renders the row with
      the new display and record (toast "Saved AXJL-596").
    - "Watch" opens a dialog with a label input (placeholder "What is this plate?") and
      a "Also alert on lookalike reads" switch that is on by default. It calls
      `POST /api/watchlist` with `{pattern: plate, label, fuzzy}`, and the toast says
      "Watching AXJL-595".
- **Video.** The file is uploaded with `upload('/api/videos', 'video', file, {onProgress})`,
  with an upload progress bar labelled "Uploading clip.mp4 (42%)". Then the view polls
  `GET /api/videos/<id>` every 1 s:
  - While it runs: a progress bar labelled "Reading clip.mp4: 37%, 4 plates so far".
  - When it's done: a timeline list, one row per event: the video timestamp
    (`mm:ss` from `video_ts`), the crop, the chip, the vehicle, and the list badge.
  - The job can be cancelled while running (`DELETE /api/videos/<id>`).
  - Stop polling on unmount.
- **Recent videos:** a small list under the intake with `GET /api/videos`: name, status,
  plates, and duration. Clicking one opens its timeline.
- **Errors:** a failed scan shows the server's message in the batch strip item and as an
  error toast. `lookup_error` shows once as an info toast: "Vehicle lookup is off:
  <message>".
- **Empty result:** "No plate found in this photo. Plates smaller than about 40 pixels
  wide are hard to read: try a closer shot."

- [ ] **Step 1:** Implement per the behaviour above.
- [ ] **Step 2:** Verify with Playwright MCP against a running server (default data dir):
  - Upload `samples/ten_cars.jpg` and see 10 rows numbered left to right with crops.
    `AXJL555` shows "Matched to AXJL-595" or "Not on your list" (whichever the pipeline
    returns). Colours show.
  - Upload `samples/car1.png`.
  - Correct a plate, add one to the watchlist, and check the alert toast appears on the
    next scan of the same photo.
  - Upload `samples/lot.mp4` and see the progress bar, then the timeline.
  - Check at 390 px and in both themes, with zero console errors.
- [ ] **Step 3: Commit**

```bash
git add platescan/static
git commit -m "Scan view: multi-photo batches, video jobs, evidence crops, corrections, watch, candidates"
```

---

### Task 3: Live view (browser webcam)

**Files:**
- Modify: `platescan/static/js/views/live.js` and `app.css` (a `/* live */` section)

**Behaviour:**
- **Controls:** a camera picker (`enumerateDevices`, labels shown after permission),
  "Start camera" / "Stop camera", and a status line: "Reading <fps> frames a second,
  <ms> ms each".
- **Loop:** a session id is generated per mount with `crypto.randomUUID()`. Each frame is
  drawn from `<video>` to a canvas, downscaled to at most 1280 px wide, JPEG q=0.8, and
  posted to `POST /api/live/<session>`. **The next frame is sent only after the previous
  response returns**, which makes the rate adaptive. Nothing is sent while
  `document.hidden` is true.
- **Overlay:** each `in_view` item draws its box on an overlay canvas that is
  `pointer-events: none`: amber for confirmed tracks and fog for pending ones, with the
  display text above the box.
- **Readout panel:** the most confident confirmed plate in view, as a `lg` plate chip,
  with the list badge, the special code, the vehicle, and "In view for <fmtDuration>".
- **Log:** each response's `new_events` are prepended to the "Seen this session" log
  (crop, chip `sm`, time, list badge), using the `.arrive` animation. The log also
  listens to `bus` `alert` events for alert badges.
- **Permission handling:** if the camera is denied, show "Camera access is blocked. Allow
  it in the browser's site settings, then start again." Over plain HTTP on a non-local
  host, show "Browsers only allow the camera on https or on this Mac. Start platescan
  with --https to use a phone." (that flag is Plan 4).
- **Cleanup:** on unmount, stop the tracks, cancel the loop, and release the canvas.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Verify with Playwright MCP, launching Chromium with fake-media flags if
  the tool allows. Otherwise at minimum check that it renders idle, that the error paths
  show text, and that `/api/live` works with a posted canvas frame via
  `browser_evaluate`. Also check 390 px and zero console errors.
- [ ] **Step 3: Commit**

```bash
git add platescan/static
git commit -m "Live view: adaptive webcam loop through live sessions, overlay, readout, session log"
```

---

### Task 4: Cameras view

**Files:**
- Modify: `platescan/static/js/views/cameras.js` and `app.css` (a `/* cameras */`
  section)

**Behaviour:**
- **Grid:** one panel per camera from `GET /api/cameras`, refreshed every 2 s while
  mounted. The panels are two columns at 1100 px or wider, and one column below that.
- **Each panel shows:**
  - A header with the name, a status dot and label ("Watching" in go, "Connecting" in
    amber with the error text, "Stopped" in fog), and a menu with Edit, Stop/Start, and
    Remove. Remove asks for confirmation in a dialog.
  - Video: `<img src="/api/cameras/<id>/stream.mjpg">` while running, with `alt` "Live
    view of <name>". When stopped it shows a still from `frame.jpg`, or a placeholder.
    Clicking the image opens it full-size in a dialog.
  - A stats line: "<fps> fps, <frame_ms> ms per frame, idle <skipped/frames %> of the
    time", written with labelled pairs.
  - "In view now (<n>)": a list of `in_view` items with a chip (`sm`, plus the pending
    style when not confirmed), the dwell as a live-ticking `fmtDuration` (the client
    ticks every second from `first_seen`), the direction as text ("Arriving", "Leaving",
    "Passing left to right", "Parked"), and the list badge.
  - "Recent visits": the last 5 events for this camera
    (`GET /api/events?camera_id=<id>&limit=5`), re-fetched on `event.new`/`event.update`
    bus messages for this camera.
- **Add camera:** a dialog with:
  - Name.
  - Source: a text input with helper text: "A USB camera number like 0, a stream address
    like rtsp://user:pass@192.168.1.20/stream, or a video file path".
  - "Loop a video file" (a switch), a "Test connection" button
    (`POST /api/cameras/probe`) whose result shows inline ("Connected: 1920×1080" or the
    error), and advanced settings: "Minimum plate width (pixels)" and "Frames per second"
    (1–30).
  - Save calls `POST /api/cameras`.
- **Edit:** the same dialog prefilled; Save calls `PATCH`. It includes **Detection
  zone**:
  - It shows the camera's current still. The user drags a rectangle on it (with
    pointer events) and gets `zone` fractions back.
  - "Clear zone" removes the zone.
  - The zone renders as a translucent amber rectangle.
- **Empty state:** "No cameras yet", with the body "Add a USB webcam, an IP camera's RTSP
  address, or a video file to watch it continuously." and the action "Add camera".
  Include the demo hint: "Try the demo: add samples/lot.mp4 with Loop on."

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Verify with Playwright MCP. Add camera "Demo lot" with source
  `samples/lot.mp4` (the absolute path) and Loop on. Then check:
  - The MJPEG shows, and "In view" fills with confirmed plates within about 10 s, with
    dwell ticking.
  - Edit sets a zone and the frame shows the zone rectangle.
  - Stop/Start works, and Remove works.
  - Check 390 px and zero console errors.
- [ ] **Step 3: Commit**

```bash
git add platescan/static
git commit -m "Cameras view: live MJPEG, in-view list with dwell and direction, add/edit/test, detection zone"
```

---

### Task 5: Plates search and plate detail

**Files:**
- Modify: `platescan/static/js/views/plates.js`, `platescan/static/js/views/plate.js`,
  and `app.css` (a `/* plates */` section)

**Plates (`/plates`):**
- **Filter bar** (the state lives in the URL query, so a filter can be shared and back
  works):
  - Search input "Plate or pattern", with the helper "Use * for any run of characters and
    ? for one, like AXJL* or ?XJL-5?5".
  - A "Include lookalikes (O/0, B/8, S/5…)" switch.
  - Time presets: Today, 24 h, 7 days, 30 days, All, and a Custom range (two date
    inputs).
  - Source: All, Photos, Live, Cameras, Videos. Camera: all, or a specific camera.
  - List: All, On your list, Not on your list. Plus an "Only alerts" switch.
- **Results:** a `.table`, 50 per page, with columns: crop thumb (64 px), plate (a `sm`
  chip linking to the detail), when (`fmtTime` plus `timeAgo`), source or camera name,
  dwell (for camera, live, and video), vehicle (swatch plus text), list, and confidence.
  - Rows are keyboard focusable, and Enter opens the plate.
  - The header shows "<total> sightings" and the pagination (Previous / Next,
    "51–100 of 342").
- **Export:** "Download CSV" and "Download JSONL" link to `/api/events.csv?...` and
  `/api/events.jsonl?...` with the same filters, using the `download` attribute.
- **Empty states:** with no data at all, "Nothing read yet" with actions "Scan a photo"
  and "Add camera". With active filters, "No sightings match these filters" with a
  "Clear filters" action.

**Plate detail (`/plates/:plate`):**
- **Header:** a `lg` chip, then the facts as labelled pairs: first seen, last seen,
  visits, average time in view, cameras.
- **List record panel:** "On your list: record 00440, special code 84CRO", or "Not on
  your list".
- **Watch panel:** when a rule matches, "Watched: <label> (pattern AXJL*)" with "Stop
  watching" (deactivates the rule via `PATCH active:false`). Otherwise a "Watch this
  plate" button with the same dialog as Scan.
- **Vehicle:** the latest known type and colour.
- **Timeline:** every event, newest first. Each shows:
  - Its frame thumbnail (click to open full-size in a dialog, with the plate box drawn
    on a canvas overlay from `box`), the crop, when, source or camera, dwell, direction,
    confidence, and note.
  - "Corrected from <original>" when corrected.
  - Actions: "Correct read" (PATCH plate), "Add note" (PATCH note), and "Delete" (with
    a confirm dialog).
- **Not found:** a 404 shows "Never seen <plate>, and it is not on your list." with
  "Watch this plate" (so the user can pre-register a plate to alert on) and "Search
  similar" (to `/plates?q=<plate>&lookalike=1`).

- [ ] **Step 1:** Implement both views.
- [ ] **Step 2:** Verify with Playwright MCP after scanning the ten-car photo twice:
  - Search `AXJL`, with and without lookalikes.
  - Walk the presets. Paginate after setting the limit to 5 via the URL (`?limit=5` is
    honoured).
  - Download a CSV and check the file starts with the header.
  - Open a plate: correct it, add a note, watch and unwatch, and delete an event.
  - Check a 404 plate, 390 px, and zero console errors.
- [ ] **Step 3: Commit**

```bash
git add platescan/static
git commit -m "Plates: filtered search with wildcards and lookalikes, exports, per-plate history with corrections and notes"
```

---

### Task 6: Overview dashboard

**Files:**
- Modify: `platescan/static/js/views/overview.js` and `app.css` (an `/* overview */`
  section)

Before writing the chart, load the `dataviz` skill and follow it: form heuristic, colour
formula, and mark specs. The chart uses the theme tokens (bars `--fog`, the current hour
`--amber`, gridlines `--line`), and every bar has an accessible `<title>`.

**Behaviour:**
- **Range switch:** "Today" (24 h), "7 days", "30 days", calling
  `GET /api/stats?range=24h|7d|30d`.
- **Counts row** (not identical cards: one panel with four labelled counts in
  Barlow Condensed 30 px): "Plates read", "Different plates", "On your list" (as a count
  plus a % of plates read), and "Open alerts" (red when above 0; it links to
  `/watchlist`).
- **Reads over time:** an inline SVG bar chart of `series`. The x-axis has hour labels
  every 6 buckets (24 h) or day labels. The y-axis has 3 gridlines with nice-rounded
  maxima. It gets its own empty state when the total is 0.
- **Cameras strip:** one tile per camera. Each shows the `frame.jpg` still, refreshed
  every 3 s (not MJPEG, to save CPU), the name, the status dot, and "<n> in view". It
  links to `/cameras`. When there are no cameras, it shows a one-line "No cameras. Add
  one" link.
- **Latest reads:** the last 12 events (`GET /api/events?limit=12`) as rows (crop, chip,
  when, source, list badge). New events arrive via `bus` `event.new` with the `.arrive`
  animation, without a refetch.
- **Open alerts:** `GET /api/alerts?open=true` as rows with "Dismiss" and "Dismiss all".
- **Top plates:** the `top` list, shown as chips with their counts.
- **First run:** with zero events and zero cameras, the page leads with a single welcome
  panel. It reads "Start by scanning a photo or adding a camera." with two primary
  actions, "Scan a photo" and "Add a camera".

- [ ] **Step 1:** Load the dataviz skill, then implement.
- [ ] **Step 2:** Verify with Playwright MCP: first run on an empty data dir, then with
  data after scans and the demo camera. Switch ranges, dismiss alerts, and watch a new
  event appear live. Check 390 px, both themes, and zero console errors.
- [ ] **Step 3: Commit**

```bash
git add platescan/static
git commit -m "Overview: counts, reads-over-time chart, camera stills, live latest reads, open alerts, first-run welcome"
```

---

### Task 7: Watchlist and Settings views

**Files:**
- Modify: `platescan/static/js/views/watchlist.js`,
  `platescan/static/js/views/settings.js`, and `app.css`

**Watchlist:**
- **Add form:** Plate or pattern, Label, and "Also alert on lookalike reads" (on by
  default), with the button "Add to watchlist".
- **Rules table:**
  - Columns: pattern (a chip when there are no wildcards, otherwise the pattern text in
    Barlow Condensed), label, lookalikes on/off, active switch (`PATCH`), hits, last hit
    (`timeAgo`), and delete.
- **Alert history:** `GET /api/alerts`. Each alert shows crop, chip, reason ("Watchlist",
  "Possible match", "Not on your list"), label, time, and whether it was dismissed, plus
  "Dismiss all".
- **"Alert on any plate not on my list":** a switch mirroring the `alert_unlisted`
  setting, with the help text "For a lot where only listed vehicles belong."

**Settings** is grouped panels, each saved with `PATCH /api/settings`, showing "Saved"
inline and the 400 message inline on error.
- **Recognition:**
  - Home regions: a checkbox list from `regions`, each with its example plate
    rendered as an `sm` chip. The help text: "Plates are formatted and repaired using
    these regions' shapes."
  - Minimum confidence: a slider from 0.3 to 0.9, showing its %.
  - "Estimate vehicle type and colour" (`vehicle_attrs`).
- **Camera visits:** "Count a return within … minutes as the same visit"
  (`revisit_gap_s` / 60, a number input).
- **Storage:**
  - "Save photos with each read" (`save_images`).
  - "Keep history for … days (0 keeps everything)" (`retention_days`).
  - Usage: "<events> sightings, database <fmtBytes>, images <fmtBytes>".
  - "Delete all history" in danger style, behind a confirm dialog that requires typing
    DELETE; it calls `DELETE /api/data`.
- **Notifications:** "Sound", "Mac notifications", "Browser notifications" (enabling it
  calls `Notification.requestPermission()`), "Webhook address", "Send to webhook: only
  alerts / every read", and "Send test alert" (`POST /api/notify/test`), which shows the
  webhook result inline.
- **Plate list:** "<count> plates on your list" with the first 5 as chips, and "Replace
  list…" (a CSV file input, posting to `POST /api/list`). The help text: "A CSV with the
  columns id, plate, special_code."
- **Vehicle lookup:** the provider name or "Off". The help text explains that Auto.dev
  or CarsXE keys go in `apikey.txt` / `carsxe_key.txt` and that online lookups need a
  paid plan.
- **Data export:** "Download all history (CSV)", "Download corrections for training
  (ZIP)".
- **About:** the version and the models (`GET /api/health`).

- [ ] **Step 1:** Implement both views.
- [ ] **Step 2:** Verify with Playwright MCP:
  - Add, toggle, and delete rules. Toggle unlisted alerts.
  - Change regions and check that a new scan displays per the new region.
  - Change retention, save the webhook with a bad URL (inline error), then a good one.
  - Replace the list with a 2-row CSV, then restore `data/plates.csv` by uploading the
    original file back.
  - Check 390 px, both themes, and zero console errors.
- [ ] **Step 3: Commit**

```bash
git add platescan/static
git commit -m "Watchlist and Settings views"
```

---

### Task 8: Whole-app UI verification pass

- [ ] **Step 1:** Start from a fresh data dir: `PLATESCAN_DATA` is not a feature, so
  temporarily move `data/platescan.db*` and `data/media` aside, and restore them at the
  end. Run `uv run platescan-web --camera samples/lot.mp4 --loop`.
- [ ] **Step 2:** With the Playwright MCP tools, walk every view at 1440×900 and 390×844,
  in dark and light, taking a screenshot of each (16 screenshots in
  `docs/screenshots/`). Along the way:
  - Scan the ten-car photo and a video, watch a plate, and see the alert banner fire from
    the camera.
  - Search, correct, export, and change settings.
- [ ] **Step 3:** Fix every visual defect, broken flow, and console error found. For each
  fix, re-take the affected screenshot.
- [ ] **Step 4:** Check keyboard-only use: Tab through Overview, Scan, and Plates (focus
  is visible and the order is logical), ⌘K search, and Escape closing dialogs.
- [ ] **Step 5:** Commit the screenshots and fixes.

```bash
git add -A platescan/static docs/screenshots
git commit -m "UI verification pass: screenshots at desktop and phone widths in both themes; fixes"
```

---

## Self-review

- **Spec coverage.**
  - The Web app section, view by view:
    - Overview (Task 6).
    - Scan, covering batch, video, per-character confidence, region, vehicle, list
      status, watchlist hit, candidates, and the copy/correct/watch/history actions
      (Task 2).
    - Live (Task 3).
    - Cameras, with the zone (Task 4).
    - Plates and the plate detail (Task 5).
    - Watchlist and Settings (Task 7).
  - The shell: search, SSE status, toasts, themes, and offline fonts (Task 1).
  - Problem list: #2 the dead button (Task 2 intake rule), #5 the vehicle panel (Scan
    rows now show local attributes), #7 offline, dark-only, and no favicon (Task 1).
- **Consistency.** Every API path used here exists in Plan 2 Task 7, including
  `/api/live/<session>`, `/api/videos`, `/api/cameras/probe`, `/api/notify/test`,
  `/api/export/corrections.zip`, `/api/data`, and `/api/list`. `?limit=` on
  `/api/events` is honoured up to 500.
