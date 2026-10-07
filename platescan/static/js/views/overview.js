// Overview: the home dashboard, in the manner of a Mac summary screen. A summary card of four
// big counts leads, under the range switch that scopes it; under it the reads-over-time chart
// and the most-seen plates follow the same range. Then the latest reads (arriving live over
// the bus), open alerts with Dismiss, and camera stills refreshed every 3 s. Each block is a
// section with its title above a card, as in System Settings. With no reads and no cameras
// the page is a single welcome card instead.
//
// Motion (motion.js; restrained, all of it off under reduced motion, none of it delays data):
// the blocks fade up once on arrival while the counts count up, the chart's columns grow from
// the baseline and the most-seen bars grow out. Afterwards motion only answers data: a new
// read fades in with a soft tint, a count moves on, the current column rises, a new alert's
// row tints once.
import { bus, replaceQuery, setTitle } from '../app.js';
import { get, url } from '../api.js';
import { canOperate, isAdmin } from '../session.js';
import { EASE, countUp, flipIn, headlight, pulse, reducedMotion, reveal, segPill, sequence } from '../motion.js';
import {
  OUTCOMES, ackAlert, alertLabel, btn, confirmDismissAll, emptyState, errMessage, failed, fmtBytes, fmtTime, h, icon, isPossible, listBadge, pairs, pct, plateChip, plateHref, readChip,
  outcomeChoice, sentence, svg, timeAgo, toast, verifyNotice, whereOf,
} from '../ui.js';

const RANGES = [
  { id: '24h', label: 'Today', hero: 'Today', title: 'The last 24 hours', per: 'Per hour', none: 'No plates read in the last 24 hours.' },
  { id: '7d', label: '7 days', hero: 'The last 7 days', title: 'The last 7 days', per: 'Every 6 hours', none: 'No plates read in the last 7 days.' },
  { id: '30d', label: '30 days', hero: 'The last 30 days', title: 'The last 30 days', per: 'Per day', none: 'No plates read in the last 30 days.' },
];
// The summary's four counts. Colour is status only: the alerts count turns red while any
// alert is open; the others stay neutral.
const COUNTS = [
  { key: 'total', label: 'Plates read' },
  { key: 'unique', label: 'Different plates' },
  { key: 'listed', label: 'On your list' },
  { key: 'alerts', label: 'Open alerts' },
];
// The mount sequence, in ms from mount: each block starts a little after the one above it.
const AT = { counts: 80, chart: 160, top: 200, reads: 240 };
const READS_LIMIT = 12;
const CAMERA_EVERY = 3000; // stills and camera state; MJPEG would cost a decoder per tile
const AGO_EVERY = 30000;

const NUM = new Intl.NumberFormat();
const HOUR = new Intl.DateTimeFormat(undefined, { hour: 'numeric' });
const WEEKDAY = new Intl.DateTimeFormat(undefined, { weekday: 'short' });
const MONTH_DAY = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
const CLOCK = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
// A 24-hour clock says "21:00"; a 12-hour one says "9 PM" on the hour.
const H24 = /^h2[34]$/.test(CLOCK.resolvedOptions().hourCycle || '');

const fmtN = n => NUM.format(Number(n) || 0);
const plural = (n, one, many) => `${fmtN(n)} ${n === 1 ? one : many}`;
const rangeById = id => RANGES.find(r => r.id === id) || RANGES[0];

// ---- small builders ------------------------------------------------------------------

function ago(ts, cls) {
  const d = new Date(Number(ts) * 1000);
  return h('time', {
    class: cls, datetime: Number.isNaN(d.getTime()) ? null : d.toISOString(), title: fmtTime(ts), 'data-ago': ts,
  }, timeAgo(ts));
}

/** Grow elements in along one axis (transform only), one after another, as one moment. */
function grow(els, axis, { delay = 0, stagger = 40, duration = 600, from = null } = {}) {
  if (reducedMotion()) return;
  const seq = sequence();
  els.forEach((node, i) => {
    const start = from ? from[i] : 0;
    seq.add(node, [{ transform: `scale${axis}(${start})` }, { transform: `scale${axis}(1)` }], { at: delay + i * stagger, dur: duration });
  });
  seq.play();
}

/** A block's heading row: its title (a heading element, or text for an h2 with `id`), a short
 *  note beside it, and an action at the far end. The block's card follows it. */
function sectionHead(title, { id, sub, action } = {}) {
  const heading = title instanceof Node ? title : h('h2', { id }, title);
  return h('div', { class: 'ov-head' },
    h('div', { class: 'ov-titles' }, heading, sub ? h('span', { class: 'ov-sub' }, sub) : null),
    action || null);
}

function cropThumb(src, plate) {
  return h('span', { class: 'ov-crop' },
    src ? h('img', { src, alt: `Photo of plate ${plate}`, loading: 'lazy', decoding: 'async', width: 96, height: 44 })
      : h('span', { class: 'ov-crop-none', title: 'No photo kept' }, icon('plates')));
}

/** Where a read came from: "Camera <name>" as a labelled pair, else the source by itself. */
function sourceLine(item, cameraName) {
  const where = whereOf(item, cameraName);
  if (item.camera_id != null) return pairs([where]);
  return h('span', { class: 'ov-src' }, where[1]);
}

// ---- chart maths -----------------------------------------------------------------------

/** The smallest "nice" whole-number step at least `raw` (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8 × 10^k). */
function niceStep(raw) {
  if (!(raw > 0)) return 1;
  let k = Math.max(0, Math.floor(Math.log10(raw)));
  for (;;) {
    for (const m of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) {
      const s = m * 10 ** k;
      if (Number.isInteger(s) && s >= raw) return s;
    }
    k += 1;
  }
}

function sameDay(a, b) { return a.toDateString() === b.toDateString(); }

function dayWord(d) {
  const now = new Date();
  if (sameDay(d, now)) return 'Today';
  const y = new Date(now); y.setDate(now.getDate() - 1);
  if (sameDay(d, y)) return 'Yesterday';
  return MONTH_DAY.format(d);
}

const isMidnight = d => d.getHours() === 0 && d.getMinutes() === 0;
/** "9 PM" on the hour ("21:00" on a 24-hour clock), "9:30 PM" otherwise. */
const hourText = d => (H24 || d.getMinutes() ? CLOCK.format(d) : HOUR.format(d));

/** A bucket as people say it. The server's buckets start on the local clock: hours, quarter
 *  days (00, 06, 12, 18) or whole days. "Today 9 PM to 10 PM", "Yesterday 6 PM to midnight",
 *  "Sep 17" for a day; the bucket still running ends "to now" (a day: "Today so far"). */
function bucketLabel(t0, t1, last) {
  const a = new Date(t0 * 1000);
  const b = new Date(t1 * 1000);
  if (isMidnight(a) && isMidnight(b) && t1 - t0 >= 20 * 3600) return last ? `${dayWord(a)} so far` : dayWord(a);
  const start = `${dayWord(a)} ${hourText(a)}`;
  if (last) return `${start} to now`;
  if (sameDay(a, b)) return `${start} to ${hourText(b)}`;
  if (isMidnight(b) && t1 - t0 <= 86400) return `${start} to midnight`;
  return `${start} to ${dayWord(b)} ${hourText(b)}`;
}

/** Axis labels on clock boundaries: every 6 hours (midnight shows the weekday) for 24 h,
 *  midnights for 7 and 30 days, thinned so labels stay at least `gap` px apart. */
function xTicks(range, since, until, plotW, gap = 58) {
  const span = until - since;
  const pxPerSec = plotW / span;
  const ticks = [];
  if (range === '24h') {
    const every = [6, 12].find(hrs => hrs * 3600 * pxPerSec >= gap) || 12;
    const d = new Date(since * 1000);
    d.setMinutes(0, 0, 0);
    d.setHours(d.getHours() + 1);
    while (d.getHours() % every) d.setHours(d.getHours() + 1);
    for (; d.getTime() / 1000 < until; d.setHours(d.getHours() + every)) {
      ticks.push({ t: d.getTime() / 1000, label: d.getHours() === 0 ? WEEKDAY.format(d) : HOUR.format(d) });
    }
    return ticks;
  }
  const every = [1, 2, 7, 14].find(days => days * 86400 * pxPerSec >= gap) || 14;
  const fmt = range === '7d' ? { format: x => `${WEEKDAY.format(x)} ${x.getDate()}` } : MONTH_DAY; // "Thu 17", "Sep 17"
  const d = new Date(until * 1000);
  d.setHours(0, 0, 0, 0); // the latest midnight is always labelled; count back from it
  for (; d.getTime() / 1000 > since; d.setDate(d.getDate() - every)) {
    ticks.unshift({ t: d.getTime() / 1000, label: fmt.format(d) });
  }
  return ticks;
}

/** A column with a 4 px rounded data end and a square foot on the baseline. */
function columnPath(x, y, w, hgt) {
  const r = Math.min(4, w / 2, hgt);
  return `M${x},${y + hgt}V${y + r}A${r},${r} 0 0 1 ${x + r},${y}H${x + w - r}A${r},${r} 0 0 1 ${x + w},${y + r}V${y + hgt}Z`;
}

// ---- the view ------------------------------------------------------------------------

export function mount(root, params = {}) {
  setTitle('Overview');
  const query = params.query instanceof URLSearchParams ? params.query : new URLSearchParams();

  const state = {
    range: rangeById(query.get('range')).id,
    stats: null,
    reads: [],
    readsTotal: 0,
    alerts: [],
    openAlerts: 0,
    cameras: [],
    mode: null, // 'welcome' | 'dash' | 'error'
    table: false,
    active: null, // the chart bucket that keeps the chart's one tab stop
    alertsShown: false, // once the alerts panel has shown, it stays (saying "No open alerts") until reload
  };

  let disposed = false;
  let loadToken = 0;
  let statsToken = 0;
  // Requests in flight: a newer load (or a range change) aborts the older one of its kind,
  // and leaving the page aborts them all.
  const life = new AbortController();
  const ctls = { all: null, stats: null, alerts: null };
  let alertsToken = 0; // bumped by each alerts request: only the newest one's answer is shown
  const fresh = kind => {
    if (ctls[kind]) ctls[kind].abort();
    ctls[kind] = new AbortController();
    return ctls[kind].signal;
  };
  const opts = { signal: life.signal };
  let camsBusy = false;
  const offs = [];
  const pendingStills = new Map(); // camera id -> Image being loaded
  const el = {};

  const page = h('div', { class: 'v-overview' });
  root.append(page);

  // ---- administrator notices: things only an administrator can fix, above everything --
  // Fetched once on load (not polled); the page is rebuilt around them, so they stay put.
  const notices = h('div', { class: 'ov-notices', hidden: true });
  const notice = { blocked: null, disk: null };
  function renderNotices() {
    const items = [notice.blocked, notice.disk].filter(Boolean);
    notices.hidden = !items.length;
    notices.replaceChildren(...items);
  }
  function noticeBox(title, detail, link) {
    return h('div', { class: 'ov-notice', role: 'status' }, icon('warn'),
      h('div', { class: 'ov-notice-text' }, h('p', { class: 'ov-notice-title' }, title), h('p', null, detail, link ? [' ', link] : null)));
  }
  async function loadNotices() {
    if (!isAdmin()) return;
    get('/api/compliance', null, opts).then(c => {
      if (disposed || !c || !c.blocked) return;
      const where = c.jurisdiction ? c.jurisdiction.label : 'this jurisdiction';
      notice.blocked = noticeBox(`Cameras are off: private plate readers are not allowed in ${where}.`,
        'Photo scans still work. An administrator can confirm legal advice that this use is allowed.',
        h('a', { href: '/settings#s-compliance' }, 'Open Compliance settings'));
      renderNotices();
    }).catch(() => { /* a nicety; Settings and Cameras say the same */ });
    try {
      const r = await get('/api/settings', null, opts);
      const st = r && r.storage;
      if (disposed || !st || !st.low_disk) return;
      const free = Number(st.free_bytes);
      notice.disk = noticeBox(Number.isFinite(free) ? `The disk is almost full: ${fmtBytes(free)} free.` : 'The disk is almost full.',
        'New sightings are saved without photos until there is room.',
        h('a', { href: '/settings#s-storage' }, 'Open Storage settings'));
      renderNotices();
    } catch { /* the notice is a nicety; Settings says the same */ }
  }

  const cameraName = id => {
    const cam = state.cameras.find(c => c.id === id);
    return cam ? cam.name : `Camera ${id}`;
  };

  // ---- loading -----------------------------------------------------------------------

  async function loadAll() {
    const token = ++loadToken;
    const signal = fresh('all');
    const alertsMine = ++alertsToken;
    page.setAttribute('aria-busy', 'true');
    try {
      const [stats, reads, alerts, cameras] = await Promise.all([
        get('/api/stats', { range: state.range }, { signal }),
        get('/api/events', { limit: READS_LIMIT }, { signal }),
        get('/api/alerts', { open: 'true' }, { signal }),
        get('/api/cameras', null, { signal }),
      ]);
      if (disposed || token !== loadToken) return;
      statsToken += 1; // this answer beats any range fetch still in flight
      state.stats = stats;
      state.openAlerts = stats.open_alerts || 0;
      state.reads = (reads.items || []).slice(0, READS_LIMIT);
      state.readsTotal = reads.total || 0;
      if (alertsMine === alertsToken) state.alerts = Array.isArray(alerts) ? alerts : []; // else a newer list is in
      state.cameras = Array.isArray(cameras) ? cameras : [];
      const mode = state.readsTotal === 0 && state.cameras.length === 0 ? 'welcome' : 'dash';
      if (mode !== state.mode) build(mode);
      else if (mode === 'dash') refreshDash();
      if (mode === 'dash') refreshStills();
    } catch (err) {
      if (disposed || token !== loadToken) return;
      if (state.mode === 'dash' || state.mode === 'welcome') {
        toast(failed('The overview', 'refresh', err), { kind: 'error' });
      } else {
        showError(err);
      }
    } finally {
      if (!disposed && token === loadToken) page.removeAttribute('aria-busy');
    }
  }

  async function loadStats({ quiet = false } = {}) {
    if (state.mode !== 'dash') return;
    const token = ++statsToken;
    const signal = fresh('stats');
    if (!quiet) setStale(true);
    try {
      const stats = await get('/api/stats', { range: state.range }, { signal });
      if (disposed || token !== statsToken) return;
      state.stats = stats;
      state.openAlerts = stats.open_alerts || 0;
      renderStats();
    } catch (err) {
      if (disposed || token !== statsToken) return;
      if (!quiet) toast(failed('The counts', 'load', err), { kind: 'error' });
    } finally {
      if (!disposed && token === statsToken) setStale(false);
    }
  }
  // A throttle, not a debounce: a running camera sends updates every few seconds, and a
  // debounce that restarts on each one would never fire.
  let statsTimer = null;
  const statsSoon = () => {
    if (statsTimer || disposed) return;
    statsTimer = setTimeout(() => { statsTimer = null; loadStats({ quiet: true }); }, 1500);
  };

  async function loadAlerts() {
    if (state.mode !== 'dash') return;
    // One per alert on the stream: a newer request aborts the older, so a slow answer never
    // replaces a newer list.
    const mine = ++alertsToken;
    const signal = fresh('alerts');
    try {
      const alerts = await get('/api/alerts', { open: 'true' }, { signal });
      if (disposed || state.mode !== 'dash' || mine !== alertsToken) return;
      state.alerts = Array.isArray(alerts) ? alerts : [];
      if (state.alerts.length > state.openAlerts) { // show the new count now; the stats refresh confirms it
        state.openAlerts = state.alerts.length;
        if (state.stats) renderCounts();
      }
      renderAlerts();
    } catch { /* the next alert, ack or reconnect tries again */ }
  }

  async function pollCameras() {
    if (disposed || camsBusy || document.hidden || (state.mode !== 'dash' && state.mode !== 'welcome')) return;
    camsBusy = true;
    try {
      const cameras = await get('/api/cameras', null, opts);
      if (disposed) return;
      if (state.mode === 'welcome') { if (Array.isArray(cameras) && cameras.length) loadAll(); return; }
      if (state.mode !== 'dash') return;
      state.cameras = Array.isArray(cameras) ? cameras : [];
      renderCameras();
      refreshStills();
    } catch { /* keep the last tiles; the shell shows the connection state */ } finally {
      camsBusy = false;
    }
  }

  function setStale(on) {
    for (const node of [el.counts, el.chart, el.top]) {
      if (!node) continue;
      node.classList.toggle('is-stale', on);
      if (on) node.setAttribute('aria-busy', 'true');
      else node.removeAttribute('aria-busy');
    }
  }

  // ---- skeletons -----------------------------------------------------------------------

  function teardown() {
    if (el.resize) el.resize.disconnect();
    if (el.pill) el.pill.destroy();
    for (const k of Object.keys(el)) delete el[k];
  }

  function build(mode) {
    state.mode = mode;
    teardown();
    page.replaceChildren();
    if (mode === 'welcome') {
      const w = welcome();
      page.append(notices, w);
      reveal(page);
      flipIn(w.querySelector('.ov-key > .plate'), { delay: 200 });
      return;
    }

    el.rangeBox = rangeSwitch();
    el.alerts = h('section', { class: 'ov-sec ov-alerts', 'aria-labelledby': 'ov-alerts-h', hidden: true, 'data-reveal': '' });
    el.hero = hero();
    el.chart = h('section', { class: 'ov-sec ov-chart', 'aria-labelledby': 'ov-chart-h', 'data-reveal': '' });
    el.top = h('section', { class: 'ov-sec ov-top', 'aria-labelledby': 'ov-top-h', 'data-reveal': '' });
    el.reads = h('section', { class: 'ov-sec ov-reads', 'aria-labelledby': 'ov-reads-h', 'data-reveal': '' });
    el.cams = h('section', { class: 'ov-sec ov-cams', 'aria-labelledby': 'ov-cams-h', 'data-reveal': '' });
    // Open alerts lead (they need action and ignore the range); the summary holds the range
    // switch, which scopes exactly the blocks from there on: the counts, the chart and the
    // most-seen plates.
    page.append(notices, el.alerts, el.hero, h('div', { class: 'ov-grid' }, el.chart, el.top, el.reads, el.cams));
    el.pill = segPill(el.rangeBox);
    // The whole page arrives as one sequence (see AT): the blocks' own entrances below are
    // timed against these reveals.
    el.growChart = true;
    el.growTop = true;
    el.entering = true;
    buildChartPanel();
    refreshDash();
    el.entering = false;
    el.alertsSettled = true; // from now on a new alert rings (none were open, or they all were)
    reveal(page, '[data-reveal]', { stagger: 40 });
  }

  function refreshDash() {
    // The lists first, so the page has its full height (and scrollbar) before the chart
    // measures its width.
    renderAlerts();
    renderReads();
    renderCameras();
    renderStats();
  }

  function showError(err) {
    state.mode = 'error';
    page.replaceChildren(emptyState({
      icon: 'x',
      title: 'The overview did not load',
      body: sentence(errMessage(err)),
      action: { label: 'Try again', kind: 'primary', fn: () => { state.mode = null; loadAll(); } },
    }));
  }

  // ---- first run -----------------------------------------------------------------------

  function welcome() {
    const keyItem = (ch, conf, text) => h('li', null,
      plateChip({ display: ch, chars: [conf], size: 'sm', title: null }), h('span', null, text));
    return h('section', { class: 'panel ov-welcome', 'aria-labelledby': 'ov-welcome-h', 'data-reveal': '' },
      h('div', { class: 'ov-welcome-main' },
        h('h2', { id: 'ov-welcome-h' }, canOperate() ? 'Start by scanning a photo or adding a camera.' : 'No plates read yet.'),
        h('p', null, 'Every plate platescan reads lands here, next to the photo it came from, so you can check it at a glance.'),
        canOperate() ? h('div', { class: 'actions' },
          btn({ label: 'Scan a photo', kind: 'primary', icon: 'scan', href: '/scan' }),
          isAdmin() ? btn({ label: 'Add a camera', icon: 'camera', href: '/cameras' }) : null)
          : h('p', null, 'An operator or an administrator scans photos and sets up cameras; what they read shows up here.')),
      h('aside', { class: 'ov-key', 'aria-labelledby': 'ov-key-h' },
        h('h3', { id: 'ov-key-h' }, 'Reading a plate'),
        plateChip({ display: 'ABCD-123', chars: [0.99, 0.99, 0.98, 0.99, 0.99, 0.9, 0.62], size: 'md' }),
        h('ul', null,
          keyItem('A', 0.99, 'A solid line: the reader is sure.'),
          keyItem('2', 0.9, 'A broken line: look again.'),
          keyItem('3', 0.62, 'A red broken line: the reader is unsure.'))));
  }

  // ---- range switch --------------------------------------------------------------------

  // The shared segmented control's markup (app.css .seg), with its sliding pill (segPill).
  function rangeSwitch() {
    const name = 'ov-range';
    return h('fieldset', { class: 'seg ov-range' },
      h('legend', { class: 'sr-only' }, 'Time range'),
      RANGES.map(r => h('label', { class: 'seg-item', title: r.title },
        h('input', {
          type: 'radio', name, value: r.id, checked: r.id === state.range,
          onChange: e => { if (e.target.checked) setRange(r.id); },
        }),
        h('span', null, r.label))));
  }

  function setRange(id) {
    if (id === state.range) return;
    state.range = id;
    // The range still applies when the browser refuses the address change.
    const u = new URLSearchParams(location.search);
    if (id === RANGES[0].id) u.delete('range');
    else u.set('range', id);
    replaceQuery(u);
    state.active = null;
    // The new range's columns and bars grow in again when its numbers land.
    el.growChart = true;
    el.growTop = true;
    loadStats();
  }

  // ---- the summary ---------------------------------------------------------------------

  /** The summary: the range's title and the range switch above one card of four big counts,
   *  split by hairlines. The card is the page's focal point. */
  function hero() {
    el.heroTitle = h('h2', { id: 'ov-hero-h' }, rangeById(state.range).hero);
    el.heroSub = h('span', { class: 'ov-sub' }, heroSub());
    el.nums = {};
    el.shown = {};
    el.counts = h('dl', { class: 'panel ov-counts' }, COUNTS.map(c => {
      const num = h('span', { class: 'ov-num' }, '0');
      el.nums[c.key] = num;
      let value = num;
      let extra = null;
      if (c.key === 'alerts') {
        // The number is the link; its ::after stretches over the whole cell (overview.css).
        el.alertsLink = h('a', { href: '/watchlist', class: 'ov-num-link' }, num);
        value = el.alertsLink;
      } else if (c.key === 'listed') {
        el.share = h('span', { class: 'ov-share' });
        extra = el.share;
      }
      const cell = h('div', { class: ['ov-count', `ov-count-${c.key}`] },
        h('dt', null, c.label), h('dd', null, value, extra));
      if (c.key === 'alerts') el.alertsCell = cell;
      return cell;
    }));
    return h('section', { class: 'ov-sec ov-summary', 'aria-labelledby': 'ov-hero-h', 'data-reveal': '' },
      h('div', { class: 'ov-head' }, h('div', { class: 'ov-titles' }, el.heroTitle, el.heroSub), el.rangeBox),
      el.counts);
  }

  /** Beside the summary's title, the exact window: "The last 24 hours" beside "Today", and
   *  "Since Sep 21" beside the longer ranges, whose title already says how long. */
  function heroSub() {
    const range = rangeById(state.range);
    const since = state.stats && Number(state.stats.since);
    if (range.id === '24h' || !(since > 0)) return range.title;
    return `Since ${MONTH_DAY.format(new Date(since * 1000))}`;
  }

  // ---- counts --------------------------------------------------------------------------

  function renderStats() {
    if (state.mode !== 'dash' || !state.stats) return;
    renderCounts();
    renderChart();
    renderTop();
  }

  /** The four counts keep their elements, so each one rolls on from the value it showed:
   *  from 0 on mount (one after another), from the old value on a new range or a new read. */
  function renderCounts() {
    if (!el.counts) return;
    const s = state.stats;
    const range = rangeById(state.range);
    if (el.heroTitle.textContent !== range.hero) el.heroTitle.textContent = range.hero;
    el.heroSub.textContent = heroSub();
    const total = s.total || 0;
    const open = state.openAlerts;
    const values = { total, unique: s.unique || 0, listed: s.listed || 0, alerts: open };
    COUNTS.forEach((c, i) => {
      const v = values[c.key];
      const was = el.shown[c.key];
      if (was === v) return;
      el.shown[c.key] = v;
      const num = el.nums[c.key];
      if (was === undefined) countUp(num, v, { format: fmtN, delay: AT.counts + i * 40 });
      else countUp(num, v, { from: was, format: fmtN, duration: 600 });
    });
    el.share.textContent = total ? `${pct((s.listed || 0) / total)} of plates read` : '';
    el.share.hidden = !total;
    el.alertsLink.setAttribute('aria-label', `${plural(open, 'open alert', 'open alerts')}. Open the watchlist`);
    // Above 0 the count is red (overview.css): the one status colour in the summary. It has
    // just counted up to its new value, and the new alert's own row tints, so it does not pulse.
    el.alertsCell.classList.toggle('is-hot', open > 0);
  }

  // ---- chart ---------------------------------------------------------------------------

  function buildChartPanel() {
    el.chartSub = h('span', { class: 'ov-sub' });
    el.tableBtn = h('button', {
      type: 'button', class: 'btn sm plain', 'aria-controls': 'ov-chart-body',
      onClick: () => {
        state.table = !state.table;
        if (!state.table) el.growChart = true; // back to the chart: its columns grow again
        el.drawn = null;
        renderChart();
      },
    }, 'Show table');
    el.chartBox = h('div', { class: 'ov-chart-box', id: 'ov-chart-body' });
    el.chart.append(
      h('div', { class: 'ov-head' },
        h('div', { class: 'ov-titles' }, h('h2', { id: 'ov-chart-h' }, 'Reads over time'), el.chartSub),
        el.tableBtn),
      h('div', { class: 'panel ov-card' }, el.chartBox));
    el.resize = new ResizeObserver(entries => {
      const w = Math.round(entries[0].contentRect.width);
      if (w && w !== el.chartW && !state.table) renderChart();
    });
    el.resize.observe(el.chartBox);
  }

  function renderChart() {
    const s = state.stats;
    if (!s || !el.chartBox) return;
    const range = rangeById(state.range);
    el.chartSub.textContent = range.per;
    const series = Array.isArray(s.series) ? s.series : [];
    const empty = !(s.total > 0) || !series.length;
    el.tableBtn.hidden = empty;
    el.tableBtn.textContent = state.table ? 'Show chart' : 'Show table';
    if (empty) {
      el.chartBox.replaceChildren(h('div', { class: 'ov-chart-empty' }, h('p', null, range.none)));
      el.drawn = null;
      el.growChart = false;
      return;
    }
    const width = Math.round(el.chartBox.clientWidth);
    const n = series.length;
    const since = Number(s.since);
    const until = Number(s.until);
    // Each bucket ends where the next begins: a day across a DST change is 23 or 25 hours.
    const edges = [...series.map(b => Number(b.t)), until];
    const buckets = series.map((b, i) => {
      const last = i === n - 1;
      return { n: Number(b.n) || 0, label: bucketLabel(edges[i], edges[i + 1], last), last };
    });
    if (state.table) { el.chartBox.replaceChildren(chartTable(buckets, range)); el.growChart = false; return; }
    if (!width) return; // not laid out yet; the ResizeObserver draws it
    el.chartW = width;
    const plot = drawChart(buckets, range, edges, width);
    el.chartBox.replaceChildren(plot.node);
    // How the columns arrive: all of them grow up from the baseline (mount, a new range,
    // back from the table), or, on a live refresh of the same buckets, the ones that went
    // up rise from their old height. A redraw for a new width moves nothing.
    const was = el.drawn;
    el.drawn = { t0: edges[0], ns: buckets.map(b => b.n) };
    // A redraw while the columns are still growing (the page settling its width) grows
    // the new ones on, rather than cutting the entrance short.
    if (el.growChart || (el.growEnds && performance.now() < el.growEnds)) {
      el.growChart = false;
      const cols = plot.cols.filter(Boolean);
      const step = cols.length > 1 ? Math.min(16, 300 / (cols.length - 1)) : 0;
      const delay = el.entering ? AT.chart : 40;
      grow(cols, 'Y', { delay, stagger: step, duration: 500 });
      el.growEnds = performance.now() + delay + step * Math.max(0, cols.length - 1) + 500;
    } else if (was && was.t0 === edges[0] && was.ns.length === buckets.length) {
      const risen = [];
      const from = [];
      buckets.forEach((b, i) => {
        if (b.n > was.ns[i] && plot.cols[i]) { risen.push(plot.cols[i]); from.push(was.ns[i] / b.n); }
      });
      grow(risen, 'Y', { stagger: 0, duration: 300, from });
    }
  }

  function chartTable(buckets, range) {
    return h('div', { class: 'table-wrap' },
      h('table', { class: 'table' },
        h('caption', { class: 'sr-only' }, `Plates read, ${range.per.toLowerCase()}`),
        h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Time'), h('th', { scope: 'col', class: 'num' }, 'Plates read'))),
        h('tbody', null, buckets.map(b => h('tr', null, h('td', null, b.label), h('td', { class: 'num' }, fmtN(b.n)))))));
  }

  function drawChart(buckets, range, edges, width) {
    const since = edges[0];
    const until = edges[edges.length - 1];
    const narrow = width < 520;
    const H = narrow ? 188 : 224;
    const padT = 10;
    const axisH = 28;
    const top = niceStep(Math.max(...buckets.map(b => b.n)) / 3) * 3;
    const labelW = Math.max(18, String(fmtN(top)).length * 8 + 10);
    const padL = labelW;
    const padR = 2;
    const plotW = width - padL - padR;
    const plotH = H - padT - axisH;
    const base = padT + plotH;
    const yOf = v => base - (v / top) * plotH;
    const n = buckets.length;
    const band = plotW / n;
    const barW = Math.max(2, Math.min(24, Math.round(band * 0.72)));
    // Columns are evenly spaced, so a time is placed within its own bucket.
    const xOf = t => {
      for (let i = 0; i < n; i += 1) {
        if (t >= edges[i] && t <= edges[i + 1]) return padL + (i + (t - edges[i]) / Math.max(1, edges[i + 1] - edges[i])) * band;
      }
      return padL + ((t - since) / Math.max(1, until - since)) * plotW;
    };
    if (state.active == null || state.active >= n) state.active = n - 1;

    const grid = [];
    for (let k = 0; k <= 3; k += 1) {
      const v = (top / 3) * k;
      const y = Math.round(yOf(v)) + 0.5;
      grid.push(svg('line', { class: k ? 'ov-grid-line' : 'ov-base', x1: padL, x2: width - padR, y1: y, y2: y }));
      grid.push(svg('text', { class: 'ov-ytick', x: padL - 8, y: y + 4, 'text-anchor': 'end' }, fmtN(v)));
    }

    const ticks = xTicks(range.id, since, until, plotW).map(t => ({ ...t, x: xOf(t.t) }))
      .filter(t => t.x >= padL + 16 && t.x <= width - padR - 16);
    const xAxis = ticks.map(t => svg('g', { class: 'ov-xtick' },
      svg('line', { x1: Math.round(t.x) + 0.5, x2: Math.round(t.x) + 0.5, y1: base + 1, y2: base + 5 }),
      svg('text', { x: Math.round(t.x), y: base + 20, 'text-anchor': 'middle' }, t.label)));

    const tip = h('div', { class: 'ov-tip', 'aria-hidden': 'true', hidden: true },
      h('strong', { class: 'ov-tip-value' }), h('span', { class: 'ov-tip-label' }));
    const bars = [];
    const hits = [];
    const uidBase = `ov-b${Math.random().toString(36).slice(2, 7)}`;
    // Columns are the accent at --bar-alpha (74%, 3:1 on the card); the bucket still running is the solid accent. A pointed
    // or focused column deepens (overview.css).
    const cols = [];
    buckets.forEach((b, i) => {
      const x0 = padL + i * band;
      const x = Math.round(x0 + (band - barW) / 2);
      const hgt = b.n > 0 ? Math.max(2, Math.round(base - yOf(b.n))) : 0;
      const id = `${uidBase}-${i}`;
      const text = `${b.label}: ${b.n === 0 ? 'no plates read' : plural(b.n, 'plate read', 'plates read')}`;
      const col = svg('path', {
        class: ['ov-col', b.last && 'is-now'], d: hgt ? columnPath(x, base - hgt, barW, hgt) : null, 'aria-hidden': 'true',
      }, svg('title', { id }, text));
      bars.push(col);
      cols.push(hgt ? col : null);
      hits.push(svg('rect', {
        class: 'ov-hit', x: x0 + 0.5, y: padT, width: Math.max(1, band - 1), height: plotH, rx: 3,
        tabindex: i === state.active ? 0 : -1, role: 'img', 'aria-labelledby': id, 'data-i': i,
      }));
    });

    const chart = svg('svg', {
      // tabindex -1: Chrome otherwise makes the <svg> itself a tab stop before the bars.
      class: 'ov-svg', viewBox: `0 0 ${width} ${H}`, width, height: H, role: 'group', tabindex: -1,
      'aria-label': `Plates read, ${range.per.toLowerCase()}, ${range.title.toLowerCase()}. Use the arrow keys to move between bars.`,
    }, svg('g', null, grid), svg('g', null, bars), svg('g', null, xAxis), svg('g', null, hits));

    let hot = -1;
    const lit = (i, on) => { bars[i].classList.toggle('is-hot', on); };
    const show = (i, fromFocus) => {
      if (hot >= 0) lit(hot, false);
      hot = i;
      if (i < 0) { tip.hidden = true; return; }
      lit(i, true);
      const b = buckets[i];
      tip.firstChild.textContent = b.n === 0 ? 'No plates read' : plural(b.n, 'plate read', 'plates read');
      tip.lastChild.textContent = b.label;
      tip.hidden = false;
      const cx = padL + (i + 0.5) * band;
      const tw = tip.offsetWidth;
      const th = tip.offsetHeight;
      const barTop = b.n > 0 ? yOf(b.n) : base;
      let left = Math.min(Math.max(0, cx - tw / 2), width - tw);
      let topPx = Math.min(barTop, base - 24) - th - 10;
      if (topPx < 0) { // no room above a tall bar: sit beside it instead of over it
        topPx = Math.max(0, barTop);
        const right = cx + barW / 2 + 8;
        left = right + tw <= width ? right : Math.max(0, cx - barW / 2 - 8 - tw);
      }
      tip.style.left = `${Math.round(left)}px`;
      tip.style.top = `${Math.round(topPx)}px`;
      tip.classList.toggle('is-focus', !!fromFocus);
    };
    const idx = e => {
      const t = e.target instanceof Element ? e.target.closest('.ov-hit') : null;
      return t ? Number(t.dataset.i) : -1;
    };
    chart.addEventListener('pointerover', e => { const i = idx(e); if (i >= 0) show(i, false); });
    chart.addEventListener('pointerleave', () => {
      const f = document.activeElement;
      show(f && f.classList && f.classList.contains('ov-hit') && chart.contains(f) ? Number(f.dataset.i) : -1, true);
    });
    chart.addEventListener('focusin', e => { const i = idx(e); if (i >= 0) { state.active = i; show(i, true); } });
    chart.addEventListener('focusout', e => { if (!chart.contains(e.relatedTarget)) show(-1); });
    chart.addEventListener('keydown', e => {
      const i = idx(e);
      if (i < 0) return;
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: n - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      const j = Math.max(0, Math.min(n - 1, next));
      hits[i].setAttribute('tabindex', '-1');
      hits[j].setAttribute('tabindex', '0');
      hits[j].focus();
    });

    return { node: h('div', { class: 'ov-plot', style: { height: `${H}px` } }, chart, tip), cols };
  }

  // ---- most seen -----------------------------------------------------------------------

  /** The most-seen plates, each with a bar drawn like the chart's columns (the accent at
   *  35%). They grow out on mount and on a new range. */
  function renderTop() {
    const list = Array.isArray(state.stats.top) ? state.stats.top : [];
    const max = Math.max(1, ...list.map(p => p.n || 0));
    const fills = [];
    el.top.replaceChildren(
      sectionHead('Most seen', { id: 'ov-top-h', sub: 'Reads per plate' }),
      h('div', { class: 'panel ov-card' }, list.length
        ? h('ol', { class: 'ov-top-list' }, list.map(p => {
          const share = Math.max(2, (p.n / max) * 100);
          const bar = h('span', { class: 'ov-top-fill', style: { width: `${share}%` } });
          fills.push(bar);
          return h('li', null,
            plateChip({ display: p.display || p.plate, size: 'sm', href: plateHref(p.plate) }),
            h('span', { class: 'ov-top-track', 'aria-hidden': 'true' }, bar),
            h('span', { class: 'ov-top-n' }, fmtN(p.n), h('span', { class: 'sr-only' }, p.n === 1 ? ' read' : ' reads')));
        }))
        : h('p', { class: 'ov-quiet' }, 'No plates in this range yet.')));
    if (el.growTop) {
      el.growTop = false;
      grow(fills, 'X', { delay: el.entering ? AT.top : 40, stagger: 30, duration: 500 });
    }
  }

  // ---- open alerts ---------------------------------------------------------------------

  function renderAlerts({ focusAfter } = {}) {
    const list = state.alerts;
    if (focusAfter === undefined && el.alerts.contains(document.activeElement)) {
      const row = document.activeElement.closest('[data-alert]');
      focusAfter = row && list.some(a => String(a.id) === row.dataset.alert) ? Number(row.dataset.alert) : 'heading';
    }
    if (!list.length && !state.alertsShown) { el.alerts.hidden = true; el.alerts.replaceChildren(); return; }
    state.alertsShown = true;
    el.alerts.hidden = false;
    const heading = h('h2', { id: 'ov-alerts-h', tabindex: '-1' }, 'Open alerts');
    // The count is the server's (stats), like the Open alerts tile; the list holds the newest.
    const total = Math.max(state.openAlerts, list.length);
    const head = sectionHead(heading, {
      sub: list.length ? plural(total, 'needs a look', 'need a look') + (total > list.length ? `, newest ${fmtN(list.length)} here` : '') : null,
      action: list.length > 1 && canOperate() ? btn({ label: 'Dismiss all', kind: 'sm plain', fn: dismissAll }) : null,
    });
    const rows = list.map(alertRow);
    const body = list.length
      ? h('div', { class: 'rows ov-list' }, rows)
      : h('p', { class: 'panel ov-card ov-quiet ov-clear' }, icon('check'), 'No open alerts.');
    el.alerts.replaceChildren(head, body);
    // An alert that was not here before fades up; once the page has settled (a new alert,
    // not one open on arrival) its row also tints once, red, or orange for a possible match.
    // Rows rebuilt for a refresh or a dismissal stay still.
    const seen = el.alertSeen || new Set();
    const fresh = rows.filter(r => !seen.has(r.dataset.alert));
    el.alertSeen = new Set(rows.map(r => r.dataset.alert));
    if (fresh.length) {
      reveal(fresh, null, { stagger: 40 });
      if (el.alertsSettled) fresh.forEach(ring);
    }
    if (focusAfter === 'heading') heading.focus();
    else if (focusAfter != null) {
      const b = el.alerts.querySelector(`[data-alert="${focusAfter}"] .outcome-choice button`);
      if (b) b.focus(); else heading.focus();
    }
  }

  /** A new alert's row tints once in its status colour (motion.js pulse: opacity only). */
  function ring(row) {
    pulse(row, { tone: row.classList.contains('is-possible') ? 'var(--orange)' : 'var(--red)' });
  }

  function alertRow(a) {
    const possible = isPossible(a.reason); // a lookalike read of a watched plate: orange, not red
    return h('div', { class: ['row', 'ov-alert', possible && 'is-possible'], 'data-alert': a.id },
      cropThumb(a.crop_url, a.display || a.plate),
      readChip({
        display: a.display || a.plate, read: a.read, chars: a.chars, match: a.match_kind, corrected: a.corrected, size: 'sm',
        href: plateHref(a.plate),
      }),
      h('div', { class: 'details' },
        h('div', { class: 'ov-alert-head' },
          h('span', { class: 'ov-alert-label' }, icon('bell'), h('span', null, alertLabel(a))),
          possible && a.label ? h('span', { class: 'badge orange' }, 'Possible match') : null),
        pairs([['Seen', ago(a.created_at || a.first_seen)], whereOf(a, cameraName)]),
        verifyNotice(a.notice, { compact: true }),
        canOperate() ? outcomeChoice({ display: a.display || a.plate, onPick: outcome => answer(a.id, outcome) }) : null));
  }

  // Busy buttons use aria-disabled, not disabled: a disabled button drops keyboard focus to
  // <body> before the row goes, and focus could not move on to the next alert.
  const busy = b => b.getAttribute('aria-disabled') === 'true';
  const setBusy = (b, on) => { if (on) b.setAttribute('aria-disabled', 'true'); else b.removeAttribute('aria-disabled'); };

  async function answer(id, outcome) {
    try {
      await ackAlert(id, outcome);
      if (disposed) return;
      removeAlert(id);
      toast(OUTCOMES[outcome].done, { kind: 'ok' });
    } catch (err) {
      if (disposed) return;
      toast(failed('Answering the alert', 'work', err), { kind: 'error' });
    }
  }

  async function dismissAll(e) {
    const button = e.currentTarget;
    if (busy(button)) return;
    // Only the alerts on screen: one arriving while the question is open stays open.
    const ids = state.alerts.map(a => a.id);
    if (!ids.length) return;
    setBusy(button, true);
    const r = await confirmDismissAll(ids); // errors are shown in the dialog
    if (disposed) return;
    setBusy(button, false);
    if (!r) return;
    removeAlert(ids);
    const n = Number.isFinite(Number(r.acked)) ? Number(r.acked) : ids.length;
    toast(n ? `Dismissed ${plural(n, 'alert', 'alerts')}.` : 'Those alerts were already answered.', { kind: 'ok' });
  }

  /** Drop one alert (an id) or several (an array of ids) and keep keyboard focus on a
   *  sensible neighbour. */
  function removeAlert(id) {
    if (state.mode !== 'dash') return;
    const before = state.alerts;
    const drop = new Set(Array.isArray(id) ? id : [id]);
    const i = before.findIndex(a => drop.has(a.id));
    if (i < 0) return;
    const hadFocus = el.alerts.contains(document.activeElement);
    state.alerts = before.filter(a => !drop.has(a.id));
    const gone = before.length - state.alerts.length;
    state.openAlerts = Math.max(0, state.openAlerts - gone);
    let focusAfter;
    if (hadFocus) {
      const next = state.alerts[Math.min(Math.max(i, 0), state.alerts.length - 1)];
      focusAfter = next ? next.id : 'heading';
    }
    renderAlerts({ focusAfter });
    if (state.stats) renderCounts();
    statsSoon();
  }

  // ---- latest reads --------------------------------------------------------------------

  function renderReads() {
    const rows = state.reads.map(ev => readRow(ev));
    el.readsList = h('div', { class: 'rows ov-list ov-read-list' }, rows);
    el.reads.replaceChildren(
      sectionHead('Latest reads', {
        id: 'ov-reads-h', sub: 'Updates as plates are read',
        action: state.reads.length ? btn({ label: 'All reads', kind: 'sm plain', href: '/plates' }) : null,
      }),
      state.reads.length ? el.readsList
        : h('p', { class: 'panel ov-card ov-quiet' }, 'Nothing read yet. Plates your cameras read show here as they happen.'));
    // On mount every row rises with its plate flipping in, top to bottom. On a later
    // refresh (back online, history cleared) only reads that were not showing arrive.
    const seen = el.readSeen;
    el.readSeen = new Set(state.reads.map(ev => String(ev.id)));
    if (el.entering || !seen) enterReads(rows, AT.reads);
    else enterReads(rows.filter(r => !seen.has(r.dataset.event)), 0);
  }

  /** The rows fade up one after another, each plate settling in as it comes (motion.js
   *  flipIn: a fade from .97). The whole list lands within about 0.7 s. */
  function enterReads(rows, delay) {
    if (!rows.length || reducedMotion()) return;
    const step = rows.length > 1 ? Math.min(30, 240 / (rows.length - 1)) : 0;
    const seq = sequence(); // one moment: every row and plate starts in the same frame
    rows.forEach((row, i) => {
      const at = delay + i * step;
      reveal(row, null, { delay: at, seq });
      flipIn(row.querySelector('.plate'), { delay: at + 40, seq });
    });
    seq.play();
  }

  function readRow(ev) {
    return h('a', { class: ['row', 'ov-read'], href: plateHref(ev.plate), 'data-event': ev.id },
      cropThumb(ev.crop_url, ev.display || ev.plate),
      readChip({
        display: ev.display || ev.plate, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected, size: 'sm',
      }),
      h('div', { class: 'details' }, sourceLine(ev, cameraName),
        listBadge(ev.match_kind, ev.display || ev.plate, ev.corrected ? null : ev.read)),
      h('div', { class: 'meta' }, ago(ev.first_seen, 'ov-ago'), h('span', { class: 'ov-clock' }, fmtTime(ev.first_seen))));
  }

  /** A read that just happened: it fades in on top and holds a soft accent tint that fades
   *  out (motion.js headlight). A photo scan saves several reads at once; they land one after
   *  another rather than all together. */
  let burst = { t: -Infinity, n: 0 };
  function arrive(row) {
    const now = performance.now();
    burst = now - burst.t < 120 ? { t: now, n: burst.n + 1 } : { t: now, n: 0 };
    const delay = Math.min(burst.n, 6) * 60;
    enterReads([row], delay);
    headlight(row, { delay });
  }

  function onNewEvent(data) {
    const ev = data && data.event;
    if (!ev || ev.id == null) return;
    if (state.mode === 'welcome') { loadAll(); return; }
    if (state.mode !== 'dash') return;
    statsSoon();
    const at = state.reads.findIndex(r => r.id === ev.id);
    if (at >= 0) { replaceRead(ev); return; }
    state.reads = [ev, ...state.reads].slice(0, READS_LIMIT);
    state.readsTotal += 1;
    if (el.readSeen) el.readSeen.add(String(ev.id));
    if (!el.readsList || !el.readsList.isConnected) {
      renderReads();
      const first = el.readsList.firstElementChild;
      if (first) arrive(first);
      return;
    }
    const row = readRow(ev);
    el.readsList.prepend(row);
    while (el.readsList.children.length > READS_LIMIT) el.readsList.lastElementChild.remove();
    arrive(row);
  }

  function replaceRead(ev) {
    const at = state.reads.findIndex(r => r.id === ev.id);
    if (at < 0) return;
    state.reads[at] = ev;
    const old = el.readsList && el.readsList.querySelector(`[data-event="${ev.id}"]`);
    if (!old) return;
    const hadFocus = old === document.activeElement;
    const was = old.querySelector('.plate');
    const row = readRow(ev);
    old.replaceWith(row);
    if (hadFocus) row.focus();
    // A corrected plate flips to its new characters; a revisit changes nothing you see.
    const chip = row.querySelector('.plate');
    if (was && chip && was.getAttribute('aria-label') !== chip.getAttribute('aria-label')) flipIn(chip);
  }

  // ---- cameras -------------------------------------------------------------------------

  function camStatus(cam) {
    if (!cam.enabled || !cam.running) return { tone: 'neutral', label: 'Stopped' };
    if (cam.connected) return { tone: 'green', label: 'Watching' };
    return { tone: 'orange', label: 'Connecting', detail: cam.error || null };
  }

  function renderCameras() {
    const cams = state.cameras;
    const sig = cams.map(c => `${c.id}:${c.name}`).join('|');
    if (el.camSig === sig && el.camTiles) { cams.forEach(updateTile); return; }
    el.camSig = sig;
    el.camTiles = null;
    const head = sectionHead('Cameras', {
      id: 'ov-cams-h', action: cams.length ? btn({ label: 'All cameras', kind: 'sm plain', href: '/cameras' }) : null,
    });
    if (!cams.length) {
      el.cams.replaceChildren(head, h('p', { class: 'panel ov-card ov-quiet ov-nocams' }, icon('camera'), 'No cameras.',
        isAdmin() ? [' ', h('a', { href: '/cameras' }, 'Add one')] : null));
      return;
    }
    el.camTiles = h('div', { class: 'ov-cam-grid' }, cams.map(camTile));
    el.cams.replaceChildren(head, el.camTiles);
    cams.forEach(updateTile);
  }

  /** A camera tile, like an album in Photos: its latest still with rounded corners, and
   *  under it the name and state. While the camera is watching, a small "Live" label sits
   *  on the picture. Nothing loops. */
  function camTile(cam) {
    return h('a', { class: 'ov-cam', href: '/cameras', 'data-cam': cam.id },
      h('span', { class: 'ov-still' },
        h('span', { class: 'ov-frame' }, stillPlaceholder('No picture yet')),
        h('span', { class: 'ov-live', 'aria-hidden': 'true' }, 'Live')),
      h('span', { class: 'ov-cam-foot' },
        h('span', { class: 'ov-cam-name' }, cam.name),
        h('span', { class: 'ov-cam-state' }, h('span', { class: 'dot' }), h('span', { class: 'ov-cam-label' })),
        h('span', { class: 'ov-cam-view' })));
  }

  function stillPlaceholder(text) {
    return h('span', { class: 'ov-still-none' }, icon('camera'), h('span', null, text));
  }

  function updateTile(cam) {
    const tile = el.camTiles && el.camTiles.querySelector(`[data-cam="${cam.id}"]`);
    if (!tile) return;
    const st = camStatus(cam);
    tile.querySelector('.dot').className = `dot ${st.tone}`;
    tile.querySelector('.ov-cam-label').textContent = st.label;
    const stateEl = tile.querySelector('.ov-cam-state');
    if (st.detail) stateEl.title = st.detail; else stateEl.removeAttribute('title');
    const inView = Array.isArray(cam.in_view) ? cam.in_view.length : 0;
    const running = cam.enabled && cam.running;
    tile.classList.toggle('is-stopped', !running); // a kept still is dimmed: it is not live
    tile.classList.toggle('is-live', Boolean(running && cam.connected)); // the Live label
    tile.querySelector('.ov-cam-view').textContent = running ? (inView ? `${fmtN(inView)} in view` : 'Nothing in view') : '';
    const frame = tile.querySelector('.ov-frame');
    if (!cam.has_still && frame.querySelector('img')) { // its picture is gone (all history deleted)
      frame.replaceChildren(stillPlaceholder('No picture yet'));
      delete tile.dataset.still;
    }
    if (!running && !frame.querySelector('img')) {
      const none = frame.querySelector('.ov-still-none span');
      if (none) none.textContent = 'Stopped';
    }
    tile.setAttribute('aria-label', `${cam.name}: ${st.label}${running ? `, ${tile.querySelector('.ov-cam-view').textContent.toLowerCase()}` : ''}. Open cameras`);
  }

  /** Put a decoded still in the frame. The new picture fades in over the old one (opacity
   *  only), then the old one goes: the tile never flashes empty. It fades up to the opacity
   *  the tile gives it, so a stopped camera's dimmed still never flashes to full brightness. */
  function showStill(frame, img) {
    const old = [...frame.children];
    frame.append(img);
    const done = () => { for (const o of old) o.remove(); };
    if (!old.length || reducedMotion() || typeof img.animate !== 'function') { done(); return; }
    const to = getComputedStyle(img).opacity;
    img.animate([{ opacity: 0 }, { opacity: to }], { duration: 300, easing: EASE.out })
      .finished.then(done, done);
  }

  function refreshStills() {
    if (disposed || state.mode !== 'dash' || !el.camTiles || document.hidden) return;
    for (const cam of state.cameras) {
      // has_still: frame.jpg has a picture. Asking otherwise is a 404, which the browser logs
      // as a console error. A stopped camera's still does not change: it is fetched once.
      if (!cam.has_still || pendingStills.has(cam.id)) continue;
      const tile = el.camTiles.querySelector(`[data-cam="${cam.id}"]`);
      if (!tile) continue;
      const running = cam.enabled && cam.running;
      if (!running && tile.dataset.still === 'kept') continue;
      const img = new Image();
      img.alt = `Latest picture from ${cam.name}`;
      img.decoding = 'async';
      pendingStills.set(cam.id, img);
      img.onload = () => {
        pendingStills.delete(cam.id);
        if (disposed || !tile.isConnected) return;
        showStill(tile.querySelector('.ov-frame'), img); // swap only once decoded: no flicker
        tile.dataset.still = running ? 'live' : 'kept';
      };
      img.onerror = () => { pendingStills.delete(cam.id); }; // "No frame yet": keep what shows
      img.src = url(`/api/cameras/${cam.id}/frame.jpg`, { t: Date.now() });
    }
  }

  // ---- live wiring ---------------------------------------------------------------------

  offs.push(bus.on('event.new', onNewEvent));
  offs.push(bus.on('event.update', data => {
    if (state.mode !== 'dash' || !data || !data.event) return;
    replaceRead(data.event);
    if (data.event.corrected) statsSoon(); // a correction can change the counts; a revisit cannot
  }));
  offs.push(bus.on('alert', data => {
    if (!data || data.test || state.mode !== 'dash') return;
    loadAlerts();
    statsSoon();
  }));
  offs.push(bus.on('alerts.ack', data => {
    if (data && Array.isArray(data.ids)) removeAlert(data.ids.map(Number));
    else if (data && data.id != null) removeAlert(Number(data.id));
    else { loadAlerts(); statsSoon(); } // answered in bulk elsewhere: ask which are still open
  }));
  offs.push(bus.on('data.cleared', () => { state.alertsShown = false; loadAll(); }));
  offs.push(bus.on('camera.offline', () => pollCameras()));
  offs.push(bus.on('camera.online', () => pollCameras()));
  let wasOffline = false;
  offs.push(bus.on('connection', ({ online } = {}) => {
    if (!online) { wasOffline = true; return; }
    if (wasOffline) { wasOffline = false; loadAll(); } // catch up on what arrived while away
  }));

  const camTimer = setInterval(pollCameras, CAMERA_EVERY);
  const agoTimer = setInterval(() => {
    for (const t of page.querySelectorAll('time[data-ago]')) t.textContent = timeAgo(Number(t.dataset.ago));
  }, AGO_EVERY);
  // The range ends at "now": slide it along once a minute even when nothing new is read.
  const slideTimer = setInterval(() => { if (!document.hidden) loadStats({ quiet: true }); }, 60000);
  const onVisible = () => { if (!document.hidden) pollCameras(); };
  document.addEventListener('visibilitychange', onVisible);

  loadAll();
  loadNotices();

  return () => {
    disposed = true;
    life.abort();
    for (const c of Object.values(ctls)) if (c) c.abort();
    for (const off of offs) off();
    clearInterval(camTimer);
    clearInterval(agoTimer);
    clearTimeout(statsTimer);
    clearInterval(slideTimer);
    document.removeEventListener('visibilitychange', onVisible);
    teardown();
    for (const img of pendingStills.values()) { img.onload = null; img.onerror = null; img.src = ''; }
    pendingStills.clear();
  };
}
