// Plates: every sighting, searchable by plate or pattern (with lookalikes), filtered by time,
// source, camera, list status and alerts, 50 to a page, exportable as CSV or JSONL.
// The filters live in the URL query, so a search can be shared and Back returns to it.
// The URL is updated with replaceQuery (not navigate()), because navigate() would remount
// the view on every keystroke and drop focus from the search field.
// The look is a Finder-style list: a clean filter bar (a search field and one row of
// controls, no card), then the count and the table on a single card.
// Motion (restrained): the time presets' thumb slides, the count counts up, and a new set of
// results (a filter, a preset, a page, Enter) fades up row after row while the plates settle
// in and the confidence meters fill. While you type, rows that stay put stay still and only
// rows new to the list fade in. A row that arrives live fades in and tints once. The text is
// in the DOM before any of it moves.
import { get, url } from '../api.js';
import { bus, navigate, pushQuery, replaceQuery, setTitle } from '../app.js';
import { canOperate, isAdmin } from '../session.js';
import { countUp, flipIn, pulse, reducedMotion, reveal, segPill, sequence } from '../motion.js';
import {
  alertBadge, coalesce, holdBadge, debounce, emptyState, errMessage, exportWithReason, fmtClock, fmtDuration, fmtTime, h, icon, isoTime, listBadge, pct,
  plateHref, readChip, sentence, timeAgo, uid, vehicleNode, whereOf,
} from '../ui.js';

// ---- helpers shared with the plate detail view (plate.js imports these) -------------

/** Time in view is measured for cameras, Live and videos, not for photos. */
export function hasDwell(ev) {
  return ev && ['camera', 'live', 'video'].includes(ev.source);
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
const SOURCE_FILTERS = [['', 'All'], ['photo', 'Photos'], ['live', 'Live'], ['camera', 'Cameras'], ['video', 'Videos']];
const LISTS = [['', 'All'], ['1', 'On your list'], ['0', 'Not on your list']];
const PRESET_KEYS = new Set(PRESETS.map(p => p[0]));
const SOURCE_KEYS = new Set(SOURCE_FILTERS.map(s => s[0]).filter(Boolean));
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
    hold: truthy(query.get('hold')),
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
  if (s.hold) u.set('hold', '1');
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
    hold: s.hold ? 1 : undefined,
  };
}

const filtersActive = s => Boolean(s.q || s.range !== 'all' || s.source || s.camera || s.listed || s.alerts || s.hold);

// ---- row parts ------------------------------------------------------------------------

/** Each source with the line icon of its page in the sidebar (in --text-2: colour is status only). */
const SOURCE_ICONS = { photo: 'scan', live: 'live', camera: 'camera', video: 'video' };

/** Where a sighting came from, with its source's icon (and the moment in a video). */
function whereNodes(ev, cameraNames) {
  const [, where] = whereOf(ev, cameraNames);
  return [
    h('span', { class: 'pl-src', 'data-source': SOURCE_ICONS[ev.source] ? ev.source : null },
      icon(SOURCE_ICONS[ev.source] || 'plates'), h('span', null, where)),
    ev.source === 'video' && ev.video_ts !== null && ev.video_ts !== undefined
      ? h('span', { class: 'pl-ago' }, `at ${fmtClock(ev.video_ts)}`) : null,
  ];
}

/** The confidence as a number with a short meter: the accent when sure (95% or more), orange
 *  for look again (80% or more), red when unsure. The number carries the meaning; the meter
 *  only makes a column of them easy to scan. */
function confNode(c) {
  const v = Number(c);
  if (c === null || c === undefined || !Number.isFinite(v)) return '';
  const tone = v >= 0.95 ? 'sure' : v >= 0.8 ? 'maybe' : 'unsure';
  return h('span', { class: `pl-conf ${tone}` },
    h('span', { class: 'pl-conf-bar', 'aria-hidden': 'true' },
      h('i', { style: { transform: `scaleX(${Math.max(0.02, Math.min(1, v))})` } })),
    h('span', { class: 'pl-conf-n' }, pct(v)));
}

// ---- the view -----------------------------------------------------------------------

export function mount(root, params) {
  setTitle('Plates');
  let state = readState(params.query);
  let alive = true;
  let seq = 0;
  let loadCtl = null; // the table request in flight: a newer one, or leaving, aborts it
  let busyTimer = 0; // marks the results .is-loading once a load has taken 150 ms
  const life = new AbortController();
  let cameraNames = new Map();
  let shown = new Map(); // event id -> the event rendered in the table
  const offs = [];

  const ids = { q: uid('plates-q'), hint: uid('plates-hint'), count: uid('plates-count'), row: uid('plates-filters') };

  // -- controls --
  const qInput = h('input', {
    id: ids.q, type: 'search', class: 'pl-q-input', placeholder: 'Search plates or patterns',
    autocomplete: 'off', spellcheck: 'false', autocapitalize: 'characters', enterkeyhint: 'search',
    'aria-describedby': ids.hint, value: state.q,
  });
  const lookalike = h('input', { type: 'checkbox', role: 'switch', checked: state.lookalike });
  const rangeName = uid('plates-range'); // one name: the presets are one radio group
  const presetInputs = PRESETS.map(([key, label]) => {
    const input = h('input', { type: 'radio', name: rangeName, value: key, checked: state.range === key });
    return { key, input, el: h('label', { class: 'seg-item pl-seg-item' }, input, h('span', null, label)) };
  });
  const rangeSeg = h('div', { class: 'seg pl-seg' }, presetInputs.map(p => p.el));
  const today = isoDay(new Date());
  const fromInput = h('input', { type: 'date', max: today, value: state.from });
  const toInput = h('input', { type: 'date', max: today, value: state.to });
  const customBox = h('div', { class: 'pl-custom', hidden: state.range !== 'custom' },
    h('label', { class: 'pl-mini' }, h('span', null, 'From'), fromInput),
    h('label', { class: 'pl-mini' }, h('span', null, 'To'), toInput));
  const sourceSel = h('select', { value: state.source }, SOURCE_FILTERS.map(([v, l]) => h('option', { value: v }, l)));
  const cameraSel = h('select', null);
  const cameraField = h('label', { class: 'pl-mini' }, h('span', null, 'Camera'), cameraSel);
  const listSel = h('select', { value: state.listed }, LISTS.map(([v, l]) => h('option', { value: v }, l)));
  const alertsOnly = h('input', { type: 'checkbox', role: 'switch', checked: state.alerts });
  const holdOnly = h('input', { type: 'checkbox', role: 'switch', checked: state.hold });
  // On phones the filters below the search fold away behind this button.
  const moreLabel = h('span', null, 'Filters');
  const moreBtn = h('button', {
    type: 'button', class: 'btn sm pl-more', 'aria-expanded': 'false', 'aria-controls': ids.row,
    onClick: () => {
      const open = !filters.classList.contains('is-open');
      filters.classList.toggle('is-open', open);
      moreBtn.setAttribute('aria-expanded', String(open));
      if (open) reveal(filterRow.children, null, { again: true, stagger: 30 });
    },
  }, icon('settings'), moreLabel);

  const filterRow = h('div', { class: 'pl-row', id: ids.row },
    h('fieldset', { class: 'pl-when' },
      h('legend', { class: 'sr-only' }, 'When'),
      rangeSeg,
      customBox),
    h('div', { class: 'pl-selects' },
      h('label', { class: 'pl-mini' }, h('span', null, 'Source'), sourceSel),
      cameraField,
      h('label', { class: 'pl-mini' }, h('span', null, 'List'), listSel),
      h('label', { class: 'switch pl-alerts' }, alertsOnly, h('span', null, 'Only alerts')),
      h('label', { class: 'switch pl-alerts' }, holdOnly, h('span', null, 'On hold'))));
  const filters = h('section', { class: 'pl-filters', role: 'search', 'aria-label': 'Filter sightings', 'data-reveal': '' },
    h('div', { class: 'pl-search' },
      h('div', { class: 'field pl-q' },
        h('label', { for: ids.q, class: 'sr-only' }, 'Plate or pattern'),
        h('div', { class: 'pl-q-box' }, icon('search'), qInput),
        h('p', { class: 'hint', id: ids.hint }, 'Use * for any run of characters and ? for one, like AXJL* or ?XJL-5?5')),
      h('label', { class: 'switch pl-lookalike' }, lookalike, h('span', null, 'Include lookalikes (O/0, B/8, S/5…)')),
      moreBtn),
    filterRow);

  // -- results --
  const countNum = h('span', { class: 'pl-count-n' });
  const countWord = h('span', { class: 'pl-count-word' }, ' ');
  const count = h('h2', { id: ids.count, class: 'pl-count' }, countNum, countWord);
  let countShown = null; // the total the heading shows (or is rolling to)
  // Says the result count after a change of filters or page; rows arriving live update the
  // count heading but are not read out.
  const status = h('p', { class: 'sr-only', role: 'status' });
  // Exports carry the same filters, and ask why first (the audit log keeps the reason).
  const csv = h('button', {
    type: 'button', class: 'btn sm plain',
    onClick: () => exportWithReason({ href: exportHref('/api/events.csv'), file: 'platescan-events.csv', what: 'these sightings as CSV' }),
  }, icon('download'), 'Download CSV');
  const jsonl = h('button', {
    type: 'button', class: 'btn sm plain',
    onClick: () => exportWithReason({ href: exportHref('/api/events.jsonl'), file: 'platescan-events.jsonl', what: 'these sightings as JSONL' }),
  }, icon('download'), 'Download JSONL');
  const exportsBox = h('div', { class: 'pl-exports', hidden: !isAdmin() }, csv, jsonl); // exports: administrators
  const newer = h('button', { type: 'button', class: 'btn sm primary', hidden: true, onClick: () => setPage(1) }, 'Show new sightings');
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
  // A small activity spinner over the results while they load (after a short wait, so a
  // quick answer never flashes it; hidden, it costs nothing).
  const beam = h('span', { class: 'pl-beam spinner spin', 'aria-hidden': 'true' },
    Array.from({ length: 8 }, () => h('i')));
  const body = h('div', { class: 'pl-body' }, beam);
  const results = h('section', { class: 'pl-results', 'aria-labelledby': ids.count }, head, body);
  const view = h('div', { class: 'v-plates' }, filters, results, status);
  root.append(view);
  const pill = segPill(rangeSeg, { item: '.seg-item' });
  reveal(view);

  // -- state changes --
  // A filter rewrites the current entry; a page of results is a new one, so Back returns to
  // the page before.
  function writeUrl({ push = false } = {}) {
    if (push) pushQuery(toQuery(state));
    else replaceQuery(toQuery(state));
  }

  function syncControls() {
    if (qInput.value.trim().toUpperCase() !== state.q) qInput.value = state.q;
    lookalike.checked = state.lookalike;
    for (const p of presetInputs) p.input.checked = p.key === state.range; // the pill follows (segPill)
    customBox.hidden = state.range !== 'custom';
    fromInput.value = state.from;
    toInput.value = state.to;
    sourceSel.value = state.source;
    listSel.value = state.listed;
    alertsOnly.checked = state.alerts;
    holdOnly.checked = state.hold;
    fillCameras();
    countFilters();
  }

  function countFilters() {
    const n = [state.range !== 'all', state.source, state.camera, state.listed, state.alerts, state.hold].filter(Boolean).length;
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
  const typed = debounce(() => { writeUrl(); load({ typing: true }); }, 250);

  function setPage(page) {
    const was = state.page;
    state = { ...state, page: Math.max(1, page) };
    writeUrl({ push: state.page !== was });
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
  holdOnly.addEventListener('change', () => update({ hold: holdOnly.checked }));

  function clearFilters() {
    state = { ...readState(new URLSearchParams()), limit: state.limit };
    syncControls();
    writeUrl();
    load();
    qInput.focus();
  }

  // Relative presets are re-measured at the moment of the click.
  function exportHref(path) { return url(path, apiFilters(state)); }

  // -- rows --
  function row(ev, { arrived = false } = {}) {
    const href = plateHref(ev.plate);
    const chip = readChip({
      display: ev.display || ev.plate, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected,
      size: 'sm', href,
    });
    chip.tabIndex = -1; // the row is the tab stop; the link still works with a mouse or a middle click
    const display = ev.display || ev.plate;
    const alert = alertBadge(ev);
    return h('tr', {
      class: ['pl-hit', arrived && 'arrive', alert && 'has-alert', alert && alert.classList.contains('orange') && 'is-possible'],
      tabindex: 0, 'data-id': ev.id, 'data-href': href,
      'aria-label': `Open ${display}, seen ${fmtTime(ev.first_seen)}`,
    },
      h('td', { class: 'c-crop' }, ev.crop_url
        ? h('img', { class: 'pl-crop', src: ev.crop_url, alt: '', loading: 'lazy', decoding: 'async' })
        : h('span', { class: 'pl-crop pl-crop-none', title: 'No crop saved' })),
      h('td', { class: 'c-plate' }, chip),
      h('td', { class: 'c-when' },
        h('time', { datetime: isoTime(ev.first_seen) }, fmtTime(ev.first_seen)),
        h('span', { class: 'pl-ago' }, timeAgo(ev.first_seen))),
      h('td', { class: 'c-where' }, whereNodes(ev, cameraNames)),
      h('td', { class: 'num' }, hasDwell(ev) ? fmtDuration(ev.dwell) : none('Not measured for photos')),
      h('td', null, vehicleNode({ type: ev.vehicle_type, color: ev.vehicle_color, rgb: ev.vehicle_rgb })),
      h('td', null, h('span', { class: 'badges' },
        listBadge(ev.match_kind, display, ev.corrected ? null : ev.read), alert, holdBadge(ev))),
      h('td', { class: 'num c-conf' }, confNode(ev.confidence)));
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
  function renderResults(r, anyData, { arrivedFrom, announce = true, typing = false } = {}) {
    const items = Array.isArray(r.items) ? r.items : [];
    const total = Number(r.total) || 0;
    const active = filtersActive(state);
    filters.hidden = !anyData && !active;
    head.hidden = total === 0;
    newer.hidden = true;
    const countLabel = `${total.toLocaleString()} ${total === 1 ? 'sighting' : 'sightings'}`;

    if (total === 0) {
      shown = new Map();
      body.replaceChildren(beam, !anyData
        ? emptyState({
          icon: 'plates', title: 'Nothing read yet',
          body: 'Every plate a scan or a camera reads is kept here, searchable by plate or pattern.',
          // Only what this account can do: an operator scans, an administrator adds cameras.
          action: [
            canOperate() ? { label: 'Scan a photo', href: '/scan', kind: 'primary', icon: 'scan' } : null,
            isAdmin() ? { label: 'Add camera', href: '/cameras', icon: 'camera' } : null,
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
      countNum.textContent = '';
      countWord.textContent = anyData ? 'No sightings' : 'Nothing read yet';
      countShown = 0;
      if (announce) status.textContent = anyData ? 'No sightings match these filters' : 'Nothing read yet';
      return;
    }

    const first = (state.page - 1) * state.limit + 1;
    const last = first + items.length - 1;
    range.textContent = `${first.toLocaleString()}–${last.toLocaleString()} of ${total.toLocaleString()}`;
    if (announce) status.textContent = total > items.length ? `${countLabel}, showing ${range.textContent}` : countLabel;
    showCount(total);
    prev.disabled = state.page <= 1;
    next.disabled = last >= total;
    pager.hidden = total <= state.limit && state.page === 1;

    const keep = focusedRowId();
    const was = shown;
    shown = new Map(items.map(ev => [ev.id, ev]));
    const rows = items.map(ev => row(ev, { arrived: arrivedFrom ? !arrivedFrom.has(ev.id) : false }));
    tbody.replaceChildren(...rows);
    if (!table.isConnected) body.replaceChildren(beam, table);
    if (keep) { const tr = tbody.querySelector(`tr[data-id="${CSS.escape(keep)}"]`); if (tr) tr.focus({ preventScroll: true }); }
    reveal(head, null);
    if (arrivedFrom) arriving(rows.filter(tr => tr.classList.contains('arrive')));
    else if (typing) narrowing(rows.filter((tr, i) => !was.has(items[i].id)));
    else board(rows);
  }

  /** While you type, the list narrows or widens under your eyes: rows that were already
   *  there stay still (they are rebuilt, identical), and only rows new to the list fade in. */
  function narrowing(fresh) {
    for (const tr of fresh) tr.dataset.reveal = 'fade';
    reveal(fresh, null, { stagger: 20, max: 8, duration: 260 });
  }

  /** The heading's count: the real number goes in first, then it rolls from what it showed. */
  function showCount(total) {
    countWord.textContent = total === 1 ? ' sighting' : ' sightings';
    if (countShown === total && countNum.textContent) return; // unchanged (or rolling to it already)
    const from = countShown || 0;
    countShown = total;
    countNum.textContent = total.toLocaleString();
    countUp(countNum, total, { from });
  }

  /** A new set of results fades up row after row, the plates on screen settle in, and the
   *  confidence meters fill. About 0.7 s in all. */
  function board(rows) {
    if (reducedMotion() || !rows.length) return;
    const step = 20;
    const seq = sequence(); // the whole list is one moment (cheap on the main thread)
    reveal(rows, null, { stagger: step, max: 14, seq });
    rows.slice(0, 12).forEach((tr, i) => {
      flipIn(tr.querySelector('.plate'), { delay: 40 + i * step, seq });
    });
    rows.slice(0, 14).forEach((tr, i) => {
      const bar = tr.querySelector('.pl-conf-bar i');
      if (bar) seq.add(bar, [{ transform: 'scaleX(0)' }, { transform: bar.style.transform }], { at: 120 + i * step, dur: 500 });
    });
    seq.play();
  }

  /** Sightings that arrived while you watch: they fade up (.arrive), their plates settle in,
   *  and the row tints once: red for an alert, orange for a possible match, else the accent. */
  function arriving(rows) {
    const seq = sequence();
    rows.forEach((tr, i) => {
      flipIn(tr.querySelector('.plate'), { delay: 40 + i * 40, seq });
      const tone = !tr.classList.contains('has-alert') ? 'var(--accent)'
        : tr.classList.contains('is-possible') ? 'var(--orange)' : 'var(--red)';
      pulse(tr, { tone });
    });
    seq.play();
  }

  function renderError(err) {
    head.hidden = true;
    status.textContent = 'Sightings did not load';
    shown = new Map();
    body.replaceChildren(beam, emptyState({
      icon: 'x', title: 'Sightings did not load',
      body: sentence(errMessage(err)),
      action: { label: 'Try again', fn: () => load(), kind: 'primary' },
    }));
  }

  async function load({ top = false, arrived = false, typing = false } = {}) {
    const mine = ++seq;
    if (loadCtl) loadCtl.abort();
    const ctl = new AbortController();
    loadCtl = ctl;
    const { signal } = ctl;
    results.setAttribute('aria-busy', 'true');
    // The dim and the reader beam show only for a load that takes a while (a class from a
    // timer, so a quick answer never flashes them, reduced motion included).
    clearTimeout(busyTimer);
    busyTimer = setTimeout(() => { if (alive && mine === seq) results.classList.add('is-loading'); }, 150);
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
      renderResults({ items, total }, anyData, { arrivedFrom: before && before.size ? before : null, announce: !arrived, typing });
      if (top) table.scrollTop = 0;
    } catch (err) {
      if (!alive || mine !== seq) return;
      renderError(err);
    } finally {
      if (alive && mine === seq) {
        results.removeAttribute('aria-busy');
        clearTimeout(busyTimer);
        results.classList.remove('is-loading');
      }
      if (loadCtl === ctl) loadCtl = null;
    }
  }

  // -- live updates --
  const arrive = coalesce(() => { if (alive) load({ arrived: true }); }, 1000);
  offs.push(bus.on('event.new', () => {
    if (state.page === 1) arrive();
    else if (newer.hidden) {
      newer.hidden = false;
      pulse(newer, { tone: 'var(--accent)' });
    }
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
    for (const tr of tbody.querySelectorAll('tr[data-id]')) { // fill in camera names, in place (rows may be arriving)
      const ev = shown.get(Number(tr.dataset.id));
      const cell = tr.querySelector('td.c-where');
      if (cell && ev && ev.camera_id !== null && ev.camera_id !== undefined) cell.replaceChildren(...whereNodes(ev, cameraNames).filter(Boolean));
    }
  });

  return () => {
    alive = false;
    pill.destroy();
    clearTimeout(busyTimer);
    typed.cancel();
    arrive.cancel();
    for (const off of offs) off();
    if (loadCtl) loadCtl.abort();
    life.abort();
  };
}
