// Plates: every sighting, searchable by plate or pattern (with lookalikes), filtered by time,
// source, camera, list status and alerts, 50 to a page, exportable as CSV or JSONL.
// The filters live in the URL query, so a search can be shared and Back returns to it.
// The URL is updated with replaceQuery (not navigate()), because navigate() would remount
// the view on every keystroke and drop focus from the search field.
import { get, url } from '../api.js';
import { bus, navigate, replaceQuery, setTitle } from '../app.js';
import {
  debounce, emptyState, fmtDuration, fmtTime, h, icon, pct, plateChip, swatch, timeAgo, uid,
} from '../ui.js';

// ---- helpers shared with the plate detail view (plate.js imports these) -------------

export const SOURCE_NAMES = { photo: 'Photo scan', live: 'Live camera', camera: 'Camera', video: 'Video' };
export const DIRECTIONS = {
  parked: 'Parked', approaching: 'Approaching', leaving: 'Leaving',
  'left-to-right': 'Left to right', 'right-to-left': 'Right to left',
};
const cap = s => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '');

/** Letters and digits only, upper case: the key the server files a plate under. */
export function plateKey(text) {
  return String(text ?? '').toUpperCase().replace(/[^A-Z0-9]/g, '');
}

/** An ISO timestamp for a <time datetime>, or null when the time is unusable. */
export function isoTime(ts) {
  const d = new Date(Number(ts) * 1000);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

export function plateHref(plate) {
  return `/plates/${encodeURIComponent(plate)}`;
}

/** "Gray car", "Car", "Gray vehicle", or '' when nothing is known. */
export function vehicleText(type, color) {
  if (!type && !color) return '';
  if (!type) return `${cap(color)} vehicle`;
  return color ? `${cap(color)} ${type}` : cap(type);
}

/** A swatch plus the words, or a muted "Not identified". The swatch is the measured paint
 *  (`rgb`, [r, g, b]) when the sighting has it, else the shell's tone for the colour's name. */
export function vehicleNode(type, color, rgb) {
  const text = vehicleText(type, color);
  if (!text) return h('span', { class: 'muted' }, 'Not identified');
  return h('span', { class: 'ps-vehicle' }, color ? swatch(rgb, color) : null, text);
}

export function hasDwell(ev) {
  return ev && ['camera', 'live', 'video'].includes(ev.source);
}

/** Where a sighting came from: the camera's name, else the kind of source. */
export function whereOf(ev, cameraNames) {
  if (ev.camera_id !== null && ev.camera_id !== undefined) {
    return ['Camera', (cameraNames && cameraNames.get(ev.camera_id)) || `Camera ${ev.camera_id}`];
  }
  return ['Source', SOURCE_NAMES[ev.source] || cap(ev.source) || 'Unknown'];
}

const ALERT_REASONS = { watchlist: 'On your watchlist', 'watchlist-possible': 'A lookalike of a watched plate', unlisted: 'Not on your list' };

/** A red badge when the sighting raised alerts: "Alert", or "Possible match" when every one
 *  of them was a lookalike read of a watched plate. Null when it raised none. */
export function alertBadge(ev) {
  const reasons = Array.isArray(ev && ev.alert_reasons) ? ev.alert_reasons : [];
  if (!(Number(ev && ev.alert_count) > 0) && !reasons.length) return null;
  const possible = reasons.length > 0 && reasons.every(r => r === 'watchlist-possible');
  const why = reasons.map(r => ALERT_REASONS[r] || r).join(', ');
  return h('span', { class: 'badge stop ps-alert', title: why || null }, icon('bell'), possible ? 'Possible match' : 'Alert');
}

/** The list status as a badge: on your list, a near match, or not on your list. */
export function listBadge(ev) {
  if (!ev.record_id) return h('span', { class: 'badge fog' }, 'Not on your list');
  if (ev.match_kind && ev.match_kind !== 'exact') return h('span', { class: 'badge amber' }, 'Near match');
  return h('span', { class: 'badge go' }, 'On your list');
}

// ---- how a plate was read (shared with Live, Cameras and Overview) --------------------

const SEP = new Set(['-', ' ']); // what plateChip draws without a tick

/** How each character of `display` was read, one {ch, conf, read} per character that has a
 *  tick (plateChip skips "-" and spaces). `chars` are the confidences of `read`, the text the
 *  reader saw, which can differ from the plate shown: a match to your list or a repaired
 *  format. A character read as something else gets `read` (what was seen there); a read of
 *  another length leaves every character with `read` set to the whole read and no confidence.
 *  With no `read` at all, `chars` are taken as the display's own when the lengths agree. */
export function glyphsOf(display, read, chars) {
  const shown = [...String(display ?? '')].filter(ch => !SEP.has(ch)).map(ch => ch.toUpperCase());
  const got = read === undefined || read === null ? shown.join('') : plateKey(read);
  const conf = Array.isArray(chars) && chars.length === got.length ? chars : [];
  const aligned = got.length === shown.length;
  return shown.map((ch, i) => ({
    ch,
    conf: aligned && typeof conf[i] === 'number' && Number.isFinite(conf[i]) ? conf[i] : null,
    read: !got || (aligned && got[i] === ch) ? null : aligned ? got[i] : got,
  }));
}

/** The lane marking under a character, as plateChip draws it: 'sure', 'maybe' or 'unsure'.
 *  A character read as something else is 'unsure' (look again); a read of another length
 *  leaves every character 'maybe'. */
export function tickKind(g) {
  if (g.read) return g.conf === null && g.read.length > 1 ? 'maybe' : 'unsure';
  if (g.conf === null) return 'sure';
  return g.conf >= 0.95 ? 'sure' : g.conf >= 0.8 ? 'maybe' : 'unsure';
}

/** The read laid out like the display ("AXJL555" like "AXJL-595" gives "AXJL-555"). */
export function likeDisplay(read, display) {
  const got = plateKey(read);
  const text = String(display ?? '');
  if (got.length !== [...text].filter(ch => !SEP.has(ch)).length) return got;
  let i = 0;
  return [...text].map(ch => (SEP.has(ch) ? ch : got[i++])).join('');
}

/** The reader saw something other than the plate shown. */
export function readDiffers(display, read) {
  return Boolean(read) && plateKey(read) !== plateKey(display);
}

/** A plate chip whose ticks come from the read behind it: plateChip's options plus `read`
 *  and `corrected`. A character read as something else gets a red "look again" tick that
 *  says what was read. A plate a person corrected has no reader's marks: every tick is solid. */
export function readChip({ display, read, chars, corrected = false, ...rest }) {
  if (corrected) return plateChip({ display, ...rest });
  const glyphs = glyphsOf(display, read, chars);
  const chip = plateChip({ display, chars: glyphs.map(g => g.conf), ...rest });
  const ticks = chip.querySelectorAll('.tick');
  glyphs.forEach((g, i) => {
    if (!g.read || !ticks[i]) return;
    ticks[i].className = `tick ${tickKind(g)}`;
    ticks[i].title = g.read.length > 1 ? `Read as ${likeDisplay(read, display)}` : `${g.ch}: read as ${g.read}`;
  });
  return chip;
}

/** Run fn once, ms after the first of a burst of calls. Unlike a debounce, a steady stream
 *  of calls cannot postpone it forever. Has .cancel(). */
export function coalesce(fn, ms) {
  let t = null;
  const c = () => { if (t === null) t = setTimeout(() => { t = null; fn(); }, ms); };
  c.cancel = () => { clearTimeout(t); t = null; };
  return c;
}

/** A muted dash for a cell or value that does not apply. */
export function none(label = 'None') {
  return h('span', { class: 'muted', title: label }, '–', h('span', { class: 'sr-only' }, label));
}

export async function loadCameraNames(signal) {
  const names = new Map();
  try {
    const cams = await get('/api/cameras', null, { signal });
    for (const c of Array.isArray(cams) ? cams : []) names.set(c.id, c.name);
  } catch { /* names fall back to "Camera <id>" */ }
  return names;
}

// ---- filter state <-> URL -----------------------------------------------------------

const PRESETS = [['today', 'Today'], ['24h', '24 h'], ['7d', '7 days'], ['30d', '30 days'], ['all', 'All'], ['custom', 'Custom']];
const SOURCES = [['', 'All'], ['photo', 'Photos'], ['live', 'Live'], ['camera', 'Cameras'], ['video', 'Videos']];
const LISTS = [['', 'All'], ['1', 'On your list'], ['0', 'Not on your list']];
const PRESET_KEYS = new Set(PRESETS.map(p => p[0]));
const SOURCE_KEYS = new Set(SOURCES.map(s => s[0]).filter(Boolean));
const CAMERA_SOURCES = new Set(['', 'camera']); // a camera filter only makes sense for these
const PAGE_SIZE = 50;
const DAY = 86400;

const truthy = v => ['1', 'true', 'yes', 'on'].includes(String(v ?? '').toLowerCase());
const falsy = v => ['0', 'false', 'no', 'off'].includes(String(v ?? '').toLowerCase());
const isDate = v => /^\d{4}-\d{2}-\d{2}$/.test(v || '') && !Number.isNaN(new Date(`${v}T00:00`).getTime());
const intIn = (v, lo, hi, dflt) => {
  const n = Number.parseInt(v, 10);
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : dflt;
};

function readState(query) {
  const from = isDate(query.get('from')) ? query.get('from') : '';
  const to = isDate(query.get('to')) ? query.get('to') : '';
  let range = query.get('range');
  if (!PRESET_KEYS.has(range)) range = from || to ? 'custom' : 'all';
  const source = SOURCE_KEYS.has(query.get('source')) ? query.get('source') : '';
  const camera = /^\d+$/.test(query.get('camera_id') || '') && CAMERA_SOURCES.has(source) ? query.get('camera_id') : '';
  const listed = query.get('listed');
  const limit = intIn(query.get('limit'), 1, 500, PAGE_SIZE);
  const page = query.has('page') ? intIn(query.get('page'), 1, 1e6, 1)
    : Math.floor(intIn(query.get('offset'), 0, 1e9, 0) / limit) + 1;
  return {
    q: (query.get('q') || '').trim().toUpperCase(),
    lookalike: truthy(query.get('lookalike')),
    range, from, to, source, camera,
    listed: truthy(listed) ? '1' : falsy(listed) ? '0' : '',
    alerts: truthy(query.get('alerts_only')),
    page, limit,
  };
}

function toQuery(s) {
  const u = new URLSearchParams();
  if (s.q) u.set('q', s.q);
  if (s.lookalike) u.set('lookalike', '1');
  if (s.range !== 'all') u.set('range', s.range);
  if (s.range === 'custom') {
    if (s.from) u.set('from', s.from);
    if (s.to) u.set('to', s.to);
  }
  if (s.source) u.set('source', s.source);
  if (s.camera) u.set('camera_id', s.camera);
  if (s.listed) u.set('listed', s.listed);
  if (s.alerts) u.set('alerts_only', '1');
  if (s.limit !== PAGE_SIZE) u.set('limit', String(s.limit));
  if (s.page > 1) u.set('page', String(s.page));
  return u.toString();
}

const localDay = iso => new Date(`${iso}T00:00`).getTime() / 1000;
const isoDay = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

/** The time window as Unix seconds; relative presets are measured from now. */
function timeWindow(s) {
  const now = Date.now() / 1000;
  switch (s.range) {
    case 'today': { const d = new Date(); d.setHours(0, 0, 0, 0); return { since: d.getTime() / 1000 }; }
    case '24h': return { since: now - DAY };
    case '7d': return { since: now - 7 * DAY };
    case '30d': return { since: now - 30 * DAY };
    case 'custom': {
      let [a, b] = [s.from, s.to];
      if (a && b && a > b) [a, b] = [b, a];
      const w = {};
      if (a) w.since = localDay(a);
      if (b) { const end = new Date(`${b}T00:00`); end.setDate(end.getDate() + 1); w.until = end.getTime() / 1000; }
      return w;
    }
    default: return {};
  }
}

/** The API filters (no paging): the same set drives the table and both exports. */
function apiFilters(s) {
  const w = timeWindow(s);
  return {
    q: s.q || undefined,
    lookalike: s.q && s.lookalike ? 1 : undefined,
    since: w.since === undefined ? undefined : Math.floor(w.since),
    until: w.until === undefined ? undefined : Math.floor(w.until),
    source: s.source || undefined,
    camera_id: s.camera && CAMERA_SOURCES.has(s.source) ? s.camera : undefined,
    listed: s.listed || undefined,
    alerts_only: s.alerts ? 1 : undefined,
  };
}

const filtersActive = s => Boolean(s.q || s.range !== 'all' || s.source || s.camera || s.listed || s.alerts);

// ---- the view -----------------------------------------------------------------------

export function mount(root, params) {
  setTitle('Plates');
  let state = readState(params.query);
  let alive = true;
  let seq = 0;
  let loadCtl = null; // the table request in flight: a newer one, or leaving, aborts it
  const life = new AbortController();
  let cameraNames = new Map();
  let shown = new Map(); // event id -> the event rendered in the table
  const offs = [];

  const ids = { q: uid('plates-q'), hint: uid('plates-hint'), count: uid('plates-count'), row: uid('plates-filters') };

  // -- controls --
  const qInput = h('input', {
    id: ids.q, type: 'search', class: 'pl-q-input', placeholder: 'All plates',
    autocomplete: 'off', spellcheck: 'false', autocapitalize: 'characters', enterkeyhint: 'search',
    'aria-describedby': ids.hint, value: state.q,
  });
  const lookalike = h('input', { type: 'checkbox', role: 'switch', checked: state.lookalike });
  const rangeName = uid('plates-range'); // one name: the presets are one radio group
  const presetInputs = PRESETS.map(([key, label]) => {
    const input = h('input', { type: 'radio', name: rangeName, value: key, checked: state.range === key });
    return { key, input, el: h('label', { class: 'pl-seg-item' }, input, h('span', null, label)) };
  });
  const today = isoDay(new Date());
  const fromInput = h('input', { type: 'date', max: today, value: state.from });
  const toInput = h('input', { type: 'date', max: today, value: state.to });
  const customBox = h('div', { class: 'pl-custom', hidden: state.range !== 'custom' },
    h('label', { class: 'pl-mini' }, h('span', null, 'From'), fromInput),
    h('label', { class: 'pl-mini' }, h('span', null, 'To'), toInput));
  const sourceSel = h('select', { value: state.source }, SOURCES.map(([v, l]) => h('option', { value: v }, l)));
  const cameraSel = h('select', null);
  const cameraField = h('label', { class: 'pl-mini' }, h('span', null, 'Camera'), cameraSel);
  const listSel = h('select', { value: state.listed }, LISTS.map(([v, l]) => h('option', { value: v }, l)));
  const alertsOnly = h('input', { type: 'checkbox', role: 'switch', checked: state.alerts });
  // On phones the filters below the search fold away behind this button.
  const moreLabel = h('span', null, 'Filters');
  const moreBtn = h('button', {
    type: 'button', class: 'btn sm pl-more', 'aria-expanded': 'false', 'aria-controls': ids.row,
    onClick: () => {
      const open = !filters.classList.contains('is-open');
      filters.classList.toggle('is-open', open);
      moreBtn.setAttribute('aria-expanded', String(open));
    },
  }, icon('settings'), moreLabel);

  const filters = h('section', { class: 'pl-filters', role: 'search', 'aria-label': 'Filter sightings' },
    h('div', { class: 'pl-search' },
      h('div', { class: 'field pl-q' },
        h('label', { for: ids.q }, 'Plate or pattern'),
        h('div', { class: 'pl-q-box' }, icon('search'), qInput),
        h('p', { class: 'hint', id: ids.hint }, 'Use * for any run of characters and ? for one, like AXJL* or ?XJL-5?5')),
      h('label', { class: 'switch pl-lookalike' }, lookalike, h('span', null, 'Include lookalikes (O/0, B/8, S/5…)')),
      moreBtn),
    h('div', { class: 'pl-row', id: ids.row },
      h('fieldset', { class: 'pl-when' },
        h('legend', null, 'When'),
        h('div', { class: 'pl-seg' }, presetInputs.map(p => p.el)),
        customBox),
      h('div', { class: 'pl-selects' },
        h('label', { class: 'pl-mini' }, h('span', null, 'Source'), sourceSel),
        cameraField,
        h('label', { class: 'pl-mini' }, h('span', null, 'List'), listSel),
        h('label', { class: 'switch pl-alerts' }, alertsOnly, h('span', null, 'Only alerts')))));

  // -- results --
  const countText = h('span', null, ' ');
  const count = h('h2', { id: ids.count, class: 'pl-count' }, countText);
  const status = h('p', { class: 'sr-only', role: 'status' }); // announces each result count
  const csv = h('a', { class: 'btn sm ghost', download: 'platescan-events.csv', href: '/api/events.csv' }, icon('download'), 'Download CSV');
  const jsonl = h('a', { class: 'btn sm ghost', download: 'platescan-events.jsonl', href: '/api/events.jsonl' }, icon('download'), 'Download JSONL');
  const exportsBox = h('div', { class: 'pl-exports' }, csv, jsonl);
  const newer = h('button', { type: 'button', class: 'btn sm', hidden: true, onClick: () => setPage(1) }, 'Show new sightings');
  const range = h('span', { class: 'pl-range tabular' });
  const prev = h('button', { type: 'button', class: 'btn sm', onClick: () => setPage(state.page - 1) }, icon('chevron-left'), 'Previous');
  const next = h('button', { type: 'button', class: 'btn sm', onClick: () => setPage(state.page + 1) }, 'Next', icon('chevron-right'));
  const pager = h('nav', { class: 'pl-pager', 'aria-label': 'Pages' }, range, prev, next);
  const head = h('header', { class: 'pl-head' }, h('div', { class: 'pl-head-main' }, count, exportsBox), h('div', { class: 'pl-head-side' }, newer, pager));
  const tbody = h('tbody');
  const table = h('div', { class: 'table-wrap pl-table-wrap' },
    h('table', { class: 'table pl-table', 'aria-labelledby': ids.count },
      h('thead', null, h('tr', null,
        h('th', { scope: 'col', class: 'c-crop' }, h('span', { class: 'sr-only' }, 'Crop')),
        h('th', { scope: 'col' }, 'Plate'),
        h('th', { scope: 'col' }, 'When'),
        h('th', { scope: 'col' }, 'Source'),
        h('th', { scope: 'col', class: 'num' }, 'Time in view'),
        h('th', { scope: 'col' }, 'Vehicle'),
        h('th', { scope: 'col' }, 'List'),
        h('th', { scope: 'col', class: 'num' }, 'Confidence'))),
      tbody));
  const body = h('div', { class: 'pl-body' });
  const results = h('section', { class: 'pl-results', 'aria-labelledby': ids.count }, head, body);
  const view = h('div', { class: 'v-plates' }, filters, results, status);
  root.append(view);

  // -- state changes --
  function writeUrl() {
    replaceQuery(toQuery(state));
  }

  function syncControls() {
    if (qInput.value.trim().toUpperCase() !== state.q) qInput.value = state.q;
    lookalike.checked = state.lookalike;
    for (const p of presetInputs) p.input.checked = p.key === state.range;
    customBox.hidden = state.range !== 'custom';
    fromInput.value = state.from;
    toInput.value = state.to;
    sourceSel.value = state.source;
    listSel.value = state.listed;
    alertsOnly.checked = state.alerts;
    fillCameras();
    countFilters();
  }

  function countFilters() {
    const n = [state.range !== 'all', state.source, state.camera, state.listed, state.alerts].filter(Boolean).length;
    moreLabel.textContent = n ? `Filters (${n} on)` : 'Filters';
  }

  function fillCameras() {
    const opts = [h('option', { value: '' }, 'All cameras')];
    const known = [...cameraNames.entries()].sort((a, b) => String(a[1]).localeCompare(String(b[1])));
    for (const [id, name] of known) opts.push(h('option', { value: String(id) }, name));
    if (state.camera && !cameraNames.has(Number(state.camera))) opts.push(h('option', { value: state.camera }, `Camera ${state.camera}`));
    cameraSel.replaceChildren(...opts);
    cameraSel.value = state.camera;
    cameraField.hidden = !CAMERA_SOURCES.has(state.source) || (!cameraNames.size && !state.camera);
  }

  function update(patch, { now = true } = {}) {
    state = { ...state, page: 1, ...patch };
    if (!CAMERA_SOURCES.has(state.source)) state.camera = '';
    customBox.hidden = state.range !== 'custom';
    cameraField.hidden = !CAMERA_SOURCES.has(state.source) || (!cameraNames.size && !state.camera);
    countFilters();
    if (now) { typed.cancel(); writeUrl(); load(); } else typed();
  }
  const typed = debounce(() => { writeUrl(); load(); }, 250);

  function setPage(page) {
    state = { ...state, page: Math.max(1, page) };
    writeUrl();
    load({ top: true });
  }

  qInput.addEventListener('input', () => update({ q: qInput.value.trim().toUpperCase() }, { now: false }));
  qInput.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); update({ q: qInput.value.trim().toUpperCase() }); }
  });
  lookalike.addEventListener('change', () => update({ lookalike: lookalike.checked }));
  for (const p of presetInputs) {
    p.input.addEventListener('change', () => {
      if (!p.input.checked) return;
      const patch = { range: p.key };
      if (p.key === 'custom' && !state.from && !state.to) {
        const start = new Date();
        start.setDate(start.getDate() - 6);
        patch.from = isoDay(start);
        patch.to = isoDay(new Date());
        fromInput.value = patch.from;
        toInput.value = patch.to;
      }
      update(patch);
    });
  }
  fromInput.addEventListener('change', () => update({ from: isDate(fromInput.value) ? fromInput.value : '' }));
  toInput.addEventListener('change', () => update({ to: isDate(toInput.value) ? toInput.value : '' }));
  sourceSel.addEventListener('change', () => update({ source: sourceSel.value }));
  cameraSel.addEventListener('change', () => update({ camera: cameraSel.value }));
  listSel.addEventListener('change', () => update({ listed: listSel.value }));
  alertsOnly.addEventListener('change', () => update({ alerts: alertsOnly.checked }));

  function clearFilters() {
    state = { ...readState(new URLSearchParams()), limit: state.limit };
    syncControls();
    writeUrl();
    load();
    qInput.focus();
  }

  // Exports carry the same filters. Relative presets are re-measured at the moment of the click.
  function exportHref(path) { return url(path, apiFilters(state)); }
  function refreshExports() { csv.href = exportHref('/api/events.csv'); jsonl.href = exportHref('/api/events.jsonl'); }
  csv.addEventListener('click', () => { csv.href = exportHref('/api/events.csv'); });
  jsonl.addEventListener('click', () => { jsonl.href = exportHref('/api/events.jsonl'); });

  // -- rows --
  function row(ev, { arrived = false } = {}) {
    const href = plateHref(ev.plate);
    const chip = readChip({
      display: ev.display || ev.plate, read: ev.read, chars: ev.chars, corrected: ev.corrected, size: 'sm', href,
    });
    chip.tabIndex = -1; // the row is the tab stop; the link still works with a mouse or a middle click
    const [, where] = whereOf(ev, cameraNames);
    return h('tr', { class: ['pl-hit', arrived && 'arrive'], tabindex: 0, 'data-id': ev.id, 'data-href': href },
      h('td', { class: 'c-crop' }, ev.crop_url
        ? h('img', { class: 'pl-crop', src: ev.crop_url, alt: '', loading: 'lazy', decoding: 'async' })
        : h('span', { class: 'pl-crop pl-crop-none', title: 'No crop saved' })),
      h('td', { class: 'c-plate' }, chip),
      h('td', { class: 'c-when' },
        h('time', { datetime: isoTime(ev.first_seen) }, fmtTime(ev.first_seen)),
        h('span', { class: 'pl-ago' }, timeAgo(ev.first_seen))),
      h('td', { class: 'c-where' }, where, ev.source === 'video' && ev.video_ts !== null && ev.video_ts !== undefined
        ? h('span', { class: 'pl-ago' }, `at ${clock(ev.video_ts)}`) : null),
      h('td', { class: 'num' }, hasDwell(ev) ? fmtDuration(ev.dwell) : none('Not measured for photos')),
      h('td', null, vehicleNode(ev.vehicle_type, ev.vehicle_color, ev.vehicle_rgb)),
      h('td', null, h('span', { class: 'pl-badges' }, listBadge(ev), alertBadge(ev))),
      h('td', { class: 'num' }, pct(ev.confidence)));
  }

  tbody.addEventListener('click', e => {
    const tr = e.target instanceof Element ? e.target.closest('tr[data-href]') : null;
    if (!tr || e.target.closest('a')) return; // the chip link navigates by itself
    if (window.getSelection && String(window.getSelection()).length) return; // selecting text, not opening
    navigate(tr.dataset.href);
  });
  tbody.addEventListener('keydown', e => {
    const tr = e.target instanceof Element ? e.target.closest('tr[data-href]') : null;
    if (!tr || e.target !== tr) return;
    if (e.key === 'Enter') { e.preventDefault(); navigate(tr.dataset.href); }
    else if (e.key === 'ArrowDown' && tr.nextElementSibling) { e.preventDefault(); tr.nextElementSibling.focus(); }
    else if (e.key === 'ArrowUp' && tr.previousElementSibling) { e.preventDefault(); tr.previousElementSibling.focus(); }
  });

  function focusedRowId() {
    const a = document.activeElement;
    const tr = a && tbody.contains(a) ? a.closest('tr[data-id]') : null;
    return tr ? tr.dataset.id : null;
  }

  // -- rendering --
  function renderResults(r, anyData, { arrivedFrom } = {}) {
    const items = Array.isArray(r.items) ? r.items : [];
    const total = Number(r.total) || 0;
    const active = filtersActive(state);
    filters.hidden = !anyData && !active;
    head.hidden = total === 0;
    newer.hidden = true;
    countText.textContent = `${total.toLocaleString()} ${total === 1 ? 'sighting' : 'sightings'}`;
    refreshExports();

    if (total === 0) {
      shown = new Map();
      body.replaceChildren(!anyData
        ? emptyState({
          icon: 'plates', title: 'Nothing read yet',
          body: 'Every plate a scan or a camera reads is kept here, searchable by plate or pattern.',
          action: [
            { label: 'Scan a photo', href: '/scan', kind: 'primary', icon: 'scan' },
            { label: 'Add camera', href: '/cameras', icon: 'camera' },
          ],
        })
        : emptyState({
          icon: 'search', title: 'No sightings match these filters',
          body: state.q && !state.lookalike
            ? 'Try including lookalikes, a wider time range, or fewer filters.'
            : 'Try a wider time range or fewer filters.',
          action: [
            { label: 'Clear filters', fn: clearFilters, kind: 'primary' },
            state.q && !state.lookalike
              ? { label: 'Include lookalikes', fn: () => { lookalike.checked = true; update({ lookalike: true }); } }
              : null,
          ],
        }));
      countText.textContent = anyData ? 'No sightings' : 'Nothing read yet';
      status.textContent = anyData ? 'No sightings match these filters' : 'Nothing read yet';
      return;
    }

    const first = (state.page - 1) * state.limit + 1;
    const last = first + items.length - 1;
    range.textContent = `${first.toLocaleString()}–${last.toLocaleString()} of ${total.toLocaleString()}`;
    status.textContent = total > items.length ? `${countText.textContent}, showing ${range.textContent}` : countText.textContent;
    prev.disabled = state.page <= 1;
    next.disabled = last >= total;
    pager.hidden = total <= state.limit && state.page === 1;

    const keep = focusedRowId();
    shown = new Map(items.map(ev => [ev.id, ev]));
    tbody.replaceChildren(...items.map(ev => row(ev, { arrived: arrivedFrom ? !arrivedFrom.has(ev.id) : false })));
    if (!table.isConnected) body.replaceChildren(table);
    if (keep) { const tr = tbody.querySelector(`tr[data-id="${CSS.escape(keep)}"]`); if (tr) tr.focus({ preventScroll: true }); }
  }

  function renderError(err) {
    head.hidden = true;
    status.textContent = 'Sightings did not load';
    shown = new Map();
    body.replaceChildren(emptyState({
      icon: 'x', title: 'Sightings did not load',
      body: sentence(err && err.message ? err.message : err),
      action: { label: 'Try again', fn: () => load(), kind: 'primary' },
    }));
  }

  async function load({ top = false, arrived = false } = {}) {
    const mine = ++seq;
    if (loadCtl) loadCtl.abort();
    const ctl = new AbortController();
    loadCtl = ctl;
    const { signal } = ctl;
    results.setAttribute('aria-busy', 'true');
    const f = apiFilters(state);
    try {
      const r = await get('/api/events', { ...f, limit: state.limit, offset: (state.page - 1) * state.limit }, { signal });
      if (!alive || mine !== seq) return;
      const items = r && Array.isArray(r.items) ? r.items : [];
      const total = r ? Number(r.total) || 0 : 0;
      if (!items.length && total > 0 && state.page > 1) { // past the end, e.g. after deletions
        state = { ...state, page: Math.max(1, Math.ceil(total / state.limit)) };
        writeUrl();
        load({ top });
        return;
      }
      let anyData = total > 0;
      if (!anyData && filtersActive(state)) {
        const all = await get('/api/events', { limit: 1 }, { signal });
        if (!alive || mine !== seq) return;
        anyData = Boolean(all && all.total);
      }
      const before = arrived ? new Set(shown.keys()) : null;
      renderResults({ items, total }, anyData, { arrivedFrom: before && before.size ? before : null });
      if (top) table.scrollTop = 0;
    } catch (err) {
      if (!alive || mine !== seq) return;
      renderError(err);
    } finally {
      if (alive && mine === seq) results.removeAttribute('aria-busy');
      if (loadCtl === ctl) loadCtl = null;
    }
  }

  // -- live updates --
  const arrive = coalesce(() => { if (alive) load({ arrived: true }); }, 1000);
  offs.push(bus.on('event.new', () => {
    if (state.page === 1) arrive();
    else newer.hidden = false;
  }));
  offs.push(bus.on('event.update', data => {
    const ev = data && data.event;
    if (!ev || !shown.has(ev.id)) return;
    const was = shown.get(ev.id);
    if (was.plate !== ev.plate || was.record_id !== ev.record_id) { arrive(); return; } // a correction can move it out of the filter
    shown.set(ev.id, ev);
    const old = tbody.querySelector(`tr[data-id="${ev.id}"]`);
    if (!old) return;
    const hadFocus = document.activeElement === old;
    const fresh = row(ev);
    old.replaceWith(fresh);
    if (hadFocus) fresh.focus({ preventScroll: true });
  }));
  offs.push(bus.on('data.cleared', () => load()));

  // -- start --
  fillCameras();
  countFilters();
  writeUrl(); // normalise the address (e.g. offset= becomes page=)
  load();
  loadCameraNames(life.signal).then(names => {
    if (!alive) return;
    cameraNames = names;
    fillCameras();
    for (const tr of tbody.querySelectorAll('tr[data-id]')) { // fill in camera names
      const ev = shown.get(Number(tr.dataset.id));
      if (ev && ev.camera_id !== null && ev.camera_id !== undefined) tr.replaceWith(row(ev));
    }
  });

  return () => {
    alive = false;
    typed.cancel();
    arrive.cancel();
    for (const off of offs) off();
    if (loadCtl) loadCtl.abort();
    life.abort();
  };
}

/** Server text as a sentence: capitalised, with one full stop at the end. */
export function sentence(text) {
  const s = String(text ?? '').trim();
  if (!s) return '';
  const t = s.charAt(0).toUpperCase() + s.slice(1);
  return /[.!?…]$/.test(t) ? t : `${t}.`;
}

/** Seconds into a clip as m:ss (or h:mm:ss). */
export function clock(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, '0');
  return hh ? `${hh}:${String(mm).padStart(2, '0')}:${ss}` : `${mm}:${ss}`;
}
