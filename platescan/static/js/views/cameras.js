// Cameras: every camera platescan watches, as a live panel. Each panel streams MJPEG while
// the camera runs, lists what is in view now (dwell ticks every second) and the last five
// visits, and has a menu for Edit, Stop/Start and Remove. The add/edit dialog tests the
// connection and, when editing, lets the user drag a detection zone over the current picture.
//
// Motion (Night drive): a live picture switches on like a monitor when its first frame
// arrives and a slow xenon shimmer rolls down it while it streams; plates slide into "In
// view now" from the left and out to the right; a plate's characters flip in when it is
// read; each dwell time has a stopwatch whose hand ticks every second for the first minute
// (then it stops at twelve: a parked plate carries no news); a camera that was just added
// rises in and glows once. Every update is made in place and only when something changed,
// and every loop runs on the compositor, so the page idles cheaply.
import { get, send } from '../api.js';
import { bus, setTitle } from '../app.js';
import { EASE, countUp, pulse, reducedMotion } from '../motion.js';
import {
  DIRECTIONS, alertBadge, btn, debounce, dialog, emptyState, failed, fmtDuration, fmtTime, glyphsOf, h, icon, isoTime, listBadge,
  pairs, plateHref, readChip, svg, tickKind, timeAgo, toast, uid,
} from '../ui.js';

const POLL_MS = 2000;
const TICK_MS = 1000;
const RECENT_LIMIT = 5;
const SOURCE_HINT = 'A USB camera number like 0, a stream address like rtsp://user:pass@192.168.1.20/stream, '
  + 'or a video file path';
const DEFAULT_FPS = 8;
const DEMO = { name: 'Parking lot', source: 'samples/lot.mp4', loop: true };
const ONE = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const WHOLE = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

// ---- small local helpers ---------------------------------------------------------------

const isAbort = err => err && err.name === 'AbortError';
/** The tick under each character of an in-view plate, so its chip is rebuilt when one changes. */
const ticksOf = t => glyphsOf(t.display || t.plate, t.read, t.chars, t.match).map(tickKind).join('');
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const round3 = v => Math.round(v * 1000) / 1000;
const pctText = v => `${Math.round(v * 100)}%`;
/** Milliseconds a frame took: "12 ms", or "under 1 ms" rather than "0 ms". */
const frameMs = ms => {
  const v = Number(ms) || 0;
  return v < 1 ? 'under 1 ms' : `${WHOLE.format(v)} ms`;
};

/** Hide stream passwords anywhere in a text: rtsp://user:secret@host -> rtsp://user:•••@host.
 *  Sources and the server's error messages both carry them. */
function safeText(text) {
  return String(text ?? '').replace(/([a-z][a-z0-9+.-]*:\/\/[^\s/:@'"]*):[^\s@/'"]*@/gi, '$1:•••@');
}

/** A short label for a source: the file name for a path, the address for a stream, the
 *  device number for a USB camera. */
function sourceLabel(source) {
  const s = safeText(source).trim();
  if (/^\d+$/.test(s)) return `USB camera ${s}`;
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(s)) return s;
  const parts = s.split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : s;
}

/** What the camera is doing, as a status badge plus an optional line of detail. `state`
 *  colours the panel: its top edge glows green while watching, amber while connecting. */
function statusOf(cam) {
  const error = cam.error ? safeText(cam.error) : null;
  if (cam.running && cam.connected) return { tone: 'go', label: 'Watching', state: 'watching', detail: error };
  if (cam.running) return { tone: 'amber', label: 'Connecting', state: 'connecting', detail: error };
  let detail = null;
  if (cam.enabled) detail = error || (cam.frames > 0 ? 'The video reached its end. Start it again, or turn on Loop.' : null);
  return { tone: 'fog', label: 'Stopped', state: 'stopped', detail };
}

/** 'stream' while a running camera has pictures; 'still' when frame.jpg has one (a camera
 *  turned off, a video without Loop that reached its end, or a restarted camera before its
 *  first new frame); otherwise 'none'. The server says which with has_still, so the view
 *  never asks for a picture that is not there (a 404, which the browser logs as an error). */
function mediaModeOf(cam) {
  if (cam.running && cam.frames > 0) return 'stream';
  if (cam.has_still) return 'still';
  return 'none';
}

function validZone(z) {
  return Array.isArray(z) && z.length === 4 && z.every(v => Number.isFinite(Number(v)))
    && z[0] < z[2] && z[1] < z[3];
}

function zoneStyle(z) {
  return {
    left: `${z[0] * 100}%`, top: `${z[1] * 100}%`,
    width: `${(z[2] - z[0]) * 100}%`, height: `${(z[3] - z[1]) * 100}%`,
  };
}

function zoneSentence(z) {
  if (!validZone(z)) return 'Plates are read anywhere in the picture.';
  return `Plates are read only inside the zone: ${pctText(z[0])} to ${pctText(z[2])} across, `
    + `${pctText(z[1])} to ${pctText(z[3])} down.`;
}

// Set text, hidden and attributes only when they change: the page redraws every two seconds,
// and an unchanged write still costs a style and layout pass.
function setText(el, text) {
  const t = String(text ?? '');
  if (el.textContent !== t) el.textContent = t;
}
function setHidden(el, hide) {
  if (el.hidden !== Boolean(hide)) el.hidden = Boolean(hide);
}
function setAttr(el, name, value) {
  if (el.getAttribute(name) !== value) el.setAttribute(name, value);
}

// ---- motion ------------------------------------------------------------------------------
//
// This page moves whenever the camera sees something, so its motion has to stay off the
// main thread. Chromium runs an animation on the compositor only when its keyframes are all
// explicit (an implicit end, as in [{opacity: 0, offset: 0}], is ticked on the main thread
// every frame), and every animation that starts at its own moment (a delay, a stagger) costs
// main-thread frames of its own. So each moment here is one sequence: every animation in it
// starts in the same frame and lasts the whole sequence, holding its first keyframe until
// its turn. Measured on one plate's flip: about 10 main-thread frames instead of about 40.

const moving = () => !reducedMotion();

/** A set of animations that start together (see above). add(el, frames, {at, dur, easing,
 *  fill}) plays `frames` (explicit keyframes; offsets optional) from `at` to `at + dur` ms;
 *  then(fn) runs once all have finished; play() starts them. Under reduced motion nothing
 *  plays and then() runs at once. */
function sequence() {
  const jobs = [];
  const after = [];
  const finish = () => { for (const fn of after.splice(0)) fn(); };
  return {
    add(el, frames, { at = 0, dur = 380, easing = EASE.out, fill = 'none' } = {}) {
      if (el && frames.length > 1) jobs.push({ el, frames, at: Math.max(0, at), dur, easing, fill });
      return this;
    },
    then(fn) { after.push(fn); return this; },
    play() {
      if (!jobs.length || !moving()) { finish(); return; }
      const total = Math.max(...jobs.map(j => j.at + j.dur));
      const anims = jobs.map(({ el, frames, at, dur, easing, fill }) => {
        const a = at / total;
        const z = (at + dur) / total;
        const n = frames.length - 1;
        const kf = frames.map((f, i) => ({ ...f, offset: a + (f.offset ?? i / n) * (z - a), easing }));
        if (a > 0) kf.unshift({ ...frames[0], offset: 0, easing: 'linear' });
        if (z < 1) kf.push({ ...frames[n], offset: 1, easing: 'linear' });
        return el.animate(kf, { duration: total, fill });
      });
      Promise.all(anims.map(an => an.finished.catch(() => {}))).then(finish);
    },
  };
}

/** Rise into place, one after another (the view's reveal). */
function rise(seq, els, { at = 0, stagger = 45, dur = 420, y = 10 } = {}) {
  [...els].filter(Boolean).forEach((el, i) => {
    seq.add(el, [{ opacity: 0, transform: `translateY(${y}px)` }, { opacity: 1, transform: 'none' }],
      { at: at + Math.min(i, 12) * stagger, dur });
  });
  return seq;
}

/** The badges in `row` pop in with the spring, last, like the end of a read. */
function popBadges(seq, row, at) {
  row.querySelectorAll('.badge').forEach((b, k) => {
    seq.add(b, [{ opacity: 0, transform: 'scale(.6)' }, { opacity: 1, transform: 'none' }],
      { at: at + k * 50, dur: 320, easing: EASE.spring });
  });
  return seq;
}

/** A plate being read, split-flap style (motion.js flipIn, as one sequence): for each
 *  character, left to right, a blank card drops and the character lands on it; then the
 *  confidence ticks draw in from the left like lane lines. */
function flipChip(seq, chip, at = 0, stagger = 40) {
  if (!chip) return seq;
  const fs = parseFloat(getComputedStyle(chip).fontSize) || 18;
  const p = `perspective(${Math.round(fs * 7)}px)`;
  const D = 300;
  const cards = [];
  let i = 0;
  for (const g of chip.querySelectorAll('.plate-text > span:not(.flip-card)')) {
    const t = at + i * stagger;
    if (g.classList.contains('sep')) {
      seq.add(g, [{ opacity: 0 }, { opacity: 1 }], { at: t, dur: 140, easing: 'linear' });
      continue;
    }
    i += 1;
    const card = h('span', { class: 'flip-card', 'aria-hidden': 'true', style: { gridArea: `1 / ${g.style.gridColumnStart || i}` } });
    g.before(card);
    cards.push(card);
    seq.add(card, [
      { transform: `${p} rotateX(-90deg)`, opacity: 1 },
      { transform: `${p} rotateX(0deg)`, opacity: 1, offset: 0.38 },
      { transform: `${p} rotateX(0deg)`, opacity: 1, offset: 0.55 },
      { transform: `${p} rotateX(0deg)`, opacity: 0, offset: 0.8 },
      { transform: `${p} rotateX(0deg)`, opacity: 0, offset: 1 },
    ], { at: t, dur: D, easing: 'linear', fill: 'forwards' });
    seq.add(g, [
      { transform: `${p} rotateX(-95deg)`, opacity: 0 },
      { transform: `${p} rotateX(-95deg)`, opacity: 0, offset: 0.42 },
      { transform: `${p} rotateX(10deg)`, opacity: 1, offset: 0.82 },
      { transform: `${p} rotateX(0deg)`, opacity: 1, offset: 1 },
    ], { at: t, dur: D });
  }
  const landed = at + Math.max(0, i - 1) * stagger + D * 0.8;
  chip.querySelectorAll('.tick').forEach((tk, k) => {
    seq.add(tk, [{ transform: 'scaleX(0)' }, { transform: 'scaleX(1)' }], { at: landed - 120 + k * 28, dur: 200 });
  });
  return seq.then(() => { for (const c of cards) c.remove(); });
}

/** Plates that came into view slide in from the left, one after another, and their badges
 *  pop last. `flip(row)` says whether a plate's characters flip in too (the page arriving,
 *  or a plate that was already read when it came into view). At most about 1.1 s. */
function slideIn(rows, { at = 0, flip = () => false } = {}) {
  if (!rows.length || !moving()) return;
  const seq = sequence();
  const step = rows.length > 1 ? Math.min(60, 300 / (rows.length - 1)) : 0;
  rows.forEach((row, i) => {
    const t = at + i * step;
    seq.add(row, [{ opacity: 0, transform: 'translateX(-22px)' }, { opacity: 1, transform: 'none' }], { at: t, dur: 380 });
    if (flip(row)) flipChip(seq, row.querySelector('.plate'), t + 60);
    popBadges(seq, row, t + 400);
  });
  seq.play();
}

/** Move the rows of `list` with a FLIP after `mutate` changes it (a row leaving closes its
 *  gap smoothly instead of jumping). Transform only. */
function flipRows(list, mutate) {
  if (!moving()) { mutate(); return; }
  const before = new Map();
  for (const el of list.children) before.set(el, el.getBoundingClientRect().top);
  mutate();
  const seq = sequence();
  for (const el of list.children) {
    const top = before.get(el);
    if (top === undefined) continue;
    const dy = top - el.getBoundingClientRect().top;
    if (Math.abs(dy) >= 1) seq.add(el, [{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { dur: 320 });
  }
  seq.play();
}

/** A live count moving on (the page rolled it up once already): the new number nudges in
 *  from the side it moved to, up for more and down for fewer. One animation, no odometer:
 *  these counts change every few seconds on a busy camera. */
function setLive(el, value, prev) {
  el.textContent = Number(value).toLocaleString();
  if (!moving()) return;
  const dy = value > prev ? '35%' : '-35%';
  sequence().add(el, [{ opacity: 0.3, transform: `translateY(${dy})` }, { opacity: 1, transform: 'none' }], { dur: 300 }).play();
}

/** A monitor switching on: a xenon line flashes across the middle of the frame and the
 *  picture opens out of it (scaleY, so it runs on the compositor). Plays when a stream's
 *  first frame arrives. */
function switchOn(frame, img) {
  if (!moving() || !frame.isConnected) return;
  const beam = h('span', { class: 'cam-beam', 'aria-hidden': 'true' });
  frame.append(beam);
  sequence()
    .add(img, [
      { transform: 'scaleY(.008)', filter: 'brightness(2.6) saturate(.3)' },
      { transform: 'scaleY(1)', filter: 'brightness(1.3) saturate(.8)', offset: 0.62 },
      { transform: 'none', filter: 'none' },
    ], { at: 150, dur: 520 })
    .add(beam, [
      { transform: 'scaleX(0)', opacity: 1 },
      { transform: 'scaleX(1)', opacity: 1, offset: 0.4 },
      { transform: 'scaleX(1) scaleY(.4)', opacity: 0 },
    ], { dur: 520 })
    .then(() => beam.remove())
    .play();
}

/** The "open full size" mark in a frame's corner (shown on hover and focus). */
function expandMark() {
  return svg('svg', {
    class: 'icon cam-expand', viewBox: '0 0 24 24', width: 24, height: 24, fill: 'none', stroke: 'currentColor',
    'stroke-width': 1.75, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false',
  }, svg('path', { d: 'M4.5 9V4.5H9M15 4.5h4.5V9M19.5 15v4.5H15M9 19.5H4.5V15' }));
}

/** The "Live" tag in a streaming frame's corner. */
const liveTag = () => h('span', { class: 'cam-live', 'aria-hidden': 'true' }, h('span', { class: 'dot pulse' }), 'Live');

// ---- the view --------------------------------------------------------------------------

export function mount(root) {
  setTitle('Cameras');

  let alive = true;
  let pollTimer = null;
  let pollCtl = null;
  let loaded = false;
  let skewMs = 0; // the server's clock minus this browser's, from the cameras' `now`
  const panels = new Map(); // camera id -> panel
  const dialogs = new Set(); // open dialogs, closed on unmount
  const offs = [];

  const serverNow = () => (Date.now() + skewMs) / 1000;

  // Page parts ------------------------------------------------------------------------
  const counts = {}; // the summary's last numbers, so each rolls on from where it was
  const watchDot = h('span', { class: 'dot go', 'aria-hidden': 'true' });
  const summaryList = pairs([
    ['Cameras', '0'],
    [[watchDot, 'Watching'], '0'],
    ['Plates in view', '0'],
  ]);
  const [camCount, watchCount, viewCount] = summaryList.querySelectorAll('dd');
  const [, watchItem, viewItem] = summaryList.children;
  watchItem.classList.add('cam-sum-watching');
  viewItem.classList.add('cam-sum-view');
  const summary = h('div', { class: 'cam-summary' }, summaryList);
  const addBtn = btn({ label: 'Add camera', kind: 'primary', icon: 'camera', fn: () => cameraDialog() });
  const bar = h('div', { class: 'cam-bar', hidden: true }, summary, addBtn);
  const notice = h('p', { class: 'cam-notice', role: 'status', hidden: true });
  const loading = h('p', { class: 'cam-loading' }, 'Loading cameras…');
  const grid = h('div', { class: 'cam-grid' });
  const empty = emptyCameras();
  empty.hidden = true;
  const view = h('div', { class: 'v-cameras' }, bar, notice, loading, empty, grid);
  root.append(view);

  /** No cameras: an empty monitor with the road running into it, and the two ways to fill it. */
  function emptyCameras() {
    const el = emptyState({
      icon: 'camera',
      title: 'No cameras yet',
      body: h('p', null, 'Add a USB webcam, an IP camera’s RTSP address, or a video file to watch it continuously.'),
      action: [
        { label: 'Add camera', kind: 'primary', icon: 'camera', fn: () => cameraDialog() },
        { label: 'Fill in the demo camera', kind: 'ghost', icon: 'play', fn: () => cameraDialog(null, DEMO) },
      ],
    });
    el.classList.add('cam-empty');
    const art = el.querySelector('.empty-art');
    const screen = h('div', { class: 'cam-empty-screen', 'aria-hidden': 'true' },
      h('span', { class: 'cam-scanlines' }), h('span', { class: 'cam-shimmer' }),
      h('span', { class: 'cam-corners' }, h('i'), h('i'), h('i'), h('i')));
    if (art) screen.prepend(art);
    const copy = h('div', { class: 'cam-empty-copy' }, [...el.children].filter(n => n !== art),
      h('p', { class: 'cam-demo' }, 'It fills in the form with ', h('code', null, DEMO.source),
        ', a parking lot video from the platescan folder, with Loop on. Then choose Add camera.'));
    el.replaceChildren(screen, copy);
    return el;
  }

  function showEmpty(show) {
    const was = !empty.hidden;
    setHidden(empty, !show);
    if (!show || was || !moving()) return;
    // The empty monitor switches on as the card rises.
    rise(sequence(), [empty], { dur: 480 })
      .add(empty.querySelector('.cam-empty-screen'), [
        { transform: 'scaleY(.01)', filter: 'brightness(1.8)' },
        { transform: 'none', filter: 'none' },
      ], { at: 160, dur: 520 })
      .play();
  }

  function openDialog(opts) {
    let d = null;
    d = dialog({
      ...opts,
      onClose: () => {
        dialogs.delete(d);
        if (opts.onClose) opts.onClose();
      },
    });
    dialogs.add(d);
    return d;
  }

  // Polling ---------------------------------------------------------------------------
  async function poll() {
    clearTimeout(pollTimer);
    pollTimer = null;
    if (!alive) return;
    if (pollCtl) pollCtl.abort();
    if (document.hidden) { pollCtl = null; return; } // resumes on visibilitychange
    const ctl = new AbortController();
    pollCtl = ctl;
    try {
      const data = await get('/api/cameras', null, { signal: ctl.signal });
      if (!alive || ctl !== pollCtl) return;
      const list = Array.isArray(data) ? data : [];
      const stamped = list.find(c => Number.isFinite(Number(c.now)));
      if (stamped) skewMs = Number(stamped.now) * 1000 - Date.now();
      setHidden(notice, true);
      render(list);
    } catch (err) {
      if (isAbort(err) || !alive || ctl !== pollCtl) return;
      notice.textContent = loaded ? failed('Camera status', 'refresh', err) : failed('Cameras', 'load', err);
      notice.hidden = false;
      loading.hidden = true;
    } finally {
      if (alive && ctl === pollCtl) {
        pollCtl = null;
        pollTimer = setTimeout(poll, POLL_MS);
      }
    }
  }

  /** A summary number: it rolls up from 0 the first time, then on from its last value. */
  function setCount(el, key, value) {
    const prev = counts[key];
    if (prev === value) return;
    counts[key] = value;
    if (prev === undefined) countUp(el, value, { duration: 800 });
    else setLive(el, value, prev);
  }

  function render(list) {
    const first = !loaded;
    loaded = true;
    setHidden(loading, true);
    if (!list.length) {
      for (const p of panels.values()) p.destroy();
      panels.clear();
      grid.replaceChildren();
      setHidden(bar, true);
      showEmpty(true);
      return;
    }
    showEmpty(false);
    const barWasHidden = bar.hidden;
    setHidden(bar, false);
    const watching = list.filter(c => c.running && c.connected).length;
    const inView = list.reduce((n, c) => n + (c.running ? (c.in_view || []).length : 0), 0);
    setCount(camCount, 'cameras', list.length);
    setCount(watchCount, 'watching', watching);
    setCount(viewCount, 'inView', inView);
    watchItem.classList.toggle('is-on', watching > 0);
    watchDot.classList.toggle('pulse', watching > 0);

    const seen = new Set();
    const added = [];
    list.forEach(cam => {
      seen.add(cam.id);
      let p = panels.get(cam.id);
      if (!p) {
        p = makePanel(cam, { entering: first });
        panels.set(cam.id, p);
        added.push(p);
      }
      p.update(cam);
    });
    for (const [id, p] of panels) {
      if (!seen.has(id)) { p.destroy({ animate: true }); panels.delete(id); }
    }
    // Keep DOM order equal to the server's order without moving nodes that are in place
    // (moving a node would drop keyboard focus inside it). Panels on their way out stay put.
    const order = list.map(c => panels.get(c.id).el);
    const current = [...grid.children].filter(el => !el.classList.contains('is-leaving'));
    if (order.length !== current.length || order.some((el, i) => el !== current[i])) {
      const leaving = [...grid.children].filter(el => el.classList.contains('is-leaving'));
      grid.replaceChildren(...order, ...leaving);
    }

    if (first) {
      // The page arriving: the summary and the panels rise in one after another.
      rise(sequence(), [bar, ...order], { stagger: 70 }).play();
    } else {
      if (barWasHidden) rise(sequence(), [bar]).play();
      for (const p of added) p.arrive(); // a camera that was just added
    }
  }

  // Panels ----------------------------------------------------------------------------
  function makePanel(initial, { entering = false } = {}) {
    const id = initial.id;
    let cam = initial;
    let mode = null; // current media mode
    let modeKey = null; // the mode, whether a still is a stopped camera's last picture, and the source
    let stillBroken = null; // the mode key whose still did not load: show the placeholder until it changes
    let mediaImg = null;
    let streamFailedAt = 0;
    let recentCtl = null;
    let recentLoaded = false;
    let inViewReady = false; // false until the first list is drawn: those rows arrive with the panel
    let statusKey = null;
    let statsKey = null;
    let zoneKey = null;
    let count = null;
    const trackRows = new Map(); // track id -> {li, sig, dwell, shown, item}
    const recentRows = new Map(); // event id -> {li, sig}

    const nameId = uid('cam-name');
    const nameEl = h('h2', { class: 'cam-name', id: nameId });
    const sourceEl = h('p', { class: 'cam-source' });
    const statusDot = h('span', { class: 'dot' });
    const statusLabel = h('span', null);
    const statusBadge = h('span', { class: 'badge' }, statusDot, statusLabel);
    const statusEl = h('p', { class: 'cam-status' }, statusBadge);
    const menu = makeMenu(() => cam);
    const detailEl = h('p', { class: 'cam-detail', hidden: true });
    const media = h('div', { class: 'cam-media' });
    const statsEl = h('div', { class: 'cam-stats' });
    const countEl = h('span', { class: 'cam-count num' }, '0');
    const inViewTitle = h('h3', { class: 'cam-inview-title' },
      h('span', { class: 'cam-inview-mark', 'aria-hidden': 'true' }), 'In view now', ' ', countEl);
    const inViewList = h('ul', { class: 'cam-list', 'aria-label': 'Plates in view now' });
    const inViewEmpty = h('p', { class: 'cam-none', hidden: true });
    const recentList = h('ul', { class: 'cam-list', 'aria-label': 'Recent visits' });
    const recentEmpty = h('p', { class: 'cam-none', hidden: true }, 'No visits recorded yet.');

    const el = h('section', { class: 'panel cam', 'aria-labelledby': nameId },
      h('header', { class: 'cam-head' },
        h('div', { class: 'cam-title' }, nameEl, sourceEl),
        statusEl,
        menu.el),
      detailEl,
      h('div', { class: 'cam-body' },
        h('div', { class: 'cam-main' }, media, statsEl),
        h('div', { class: 'cam-section cam-inview' }, inViewTitle, h('div', { class: 'cam-scroll' }, inViewList), inViewEmpty),
        h('div', { class: 'cam-section cam-recent' }, h('h3', null, 'Recent visits'), recentList, recentEmpty)));
    // Each panel's shimmer runs at its own phase, so a wall of cameras never pulses together.
    el.style.setProperty('--shimmer-at', `${-((id * 2.3) % 6.5).toFixed(2)}s`);

    // Media: the MJPEG stream, a still, or a placeholder --------------------------------
    function stopImg(img) {
      if (!img) return;
      img.onerror = null;
      img.onload = null;
      img.src = ''; // ends the multipart connection; removing the element alone may not
      img.removeAttribute('src');
      img.remove();
    }

    function placeholder(text, { busy = false } = {}) {
      return h('div', { class: ['cam-frame', 'cam-placeholder', busy && 'is-busy'] },
        busy ? h('span', { class: 'cam-shimmer', 'aria-hidden': 'true' }) : null,
        h('span', { class: 'cam-placeholder-icon', 'aria-hidden': 'true' }, icon('camera')),
        h('p', null, text));
    }

    function renderMedia(force = false) {
      let want = mediaModeOf(cam);
      if (want === 'stream' && document.hidden) want = 'paused';
      if (want === 'stream' && streamFailedAt && Date.now() - streamFailedAt < 10000) want = 'failed';
      const ratio = cam.width > 0 && cam.height > 0 ? `${cam.width} / ${cam.height}` : '16 / 9';
      if (media.style.getPropertyValue('--ratio') !== ratio) media.style.setProperty('--ratio', ratio);
      const key = [want, want === 'still' && !cam.running, cam.source].join('|');
      if (want === 'still' && stillBroken === key) want = 'none';
      if (key === modeKey && !force) {
        if (mediaImg) setAttr(mediaImg, 'alt', mode === 'still' ? `Last picture from ${cam.name}` : `Live view of ${cam.name}`);
        renderZone();
        return;
      }
      mode = want;
      modeKey = key;
      zoneKey = null;
      stopImg(mediaImg);
      mediaImg = null;

      if (want === 'stream' || want === 'still') {
        // A still is asked for afresh each time the mode changes (stop, start, stop again), so
        // the browser never shows an earlier stop's picture from its cache.
        const src = want === 'stream'
          ? `/api/cameras/${id}/stream.mjpg`
          : `/api/cameras/${id}/frame.jpg?t=${Date.now()}`;
        const img = h('img', { alt: `Live view of ${cam.name}`, src, decoding: 'async' });
        if (want === 'still') img.alt = `Last picture from ${cam.name}`;
        img.onerror = () => {
          if (img !== mediaImg) return;
          if (want === 'still') stillBroken = key; // gone since the last poll (history deleted, say)
          else streamFailedAt = Date.now();
          renderMedia(true);
        };
        mediaImg = img;
        const kept = want === 'still' && !cam.running;
        const live = want === 'stream';
        const frame = h('button', {
          type: 'button', class: ['cam-frame', live && 'is-live'], title: 'Open full size',
          onClick: () => openFull(),
        }, img,
        live ? [h('span', { class: 'cam-scanlines', 'aria-hidden': 'true' }), h('span', { class: 'cam-shimmer', 'aria-hidden': 'true' }),
          liveTag()] : null,
        kept ? h('span', { class: 'cam-still-note' }, 'Last picture') : null,
        h('span', { class: 'cam-expand-wrap', 'aria-hidden': 'true' }, expandMark()),
        h('span', { class: 'sr-only' }, ', open full size'));
        // The first frame switches the monitor on; a still fades up.
        img.addEventListener('load', () => {
          if (img !== mediaImg) return;
          if (live) switchOn(frame, img);
          else if (moving()) {
            img.animate([{ opacity: 0 }, { opacity: getComputedStyle(img).opacity }], { duration: 420, easing: EASE.out });
          }
        }, { once: true });
        media.replaceChildren(frame);
      } else if (want === 'paused') {
        media.replaceChildren(placeholder('Paused while this tab is in the background.'));
      } else if (want === 'failed') {
        media.replaceChildren(placeholder('The picture is not available right now. Trying again shortly.', { busy: true }));
      } else {
        let text = 'No picture yet.';
        if (cam.running) text = 'Connecting to the camera…';
        else if (!cam.enabled) text = 'Stopped. Start the camera to see the picture.';
        media.replaceChildren(placeholder(text, { busy: cam.running }));
      }
      renderZone();
    }

    let zoneEl = null;
    function renderZone() {
      const z = cam.config && cam.config.zone;
      const frame = media.querySelector('button.cam-frame'); // a picture, not a placeholder
      if (!validZone(z) || !frame) {
        if (zoneEl) zoneEl.remove();
        zoneEl = null;
        zoneKey = null;
        return;
      }
      const key = z.join(',');
      if (zoneEl && key === zoneKey && zoneEl.parentNode === frame) return;
      zoneKey = key;
      if (!zoneEl) zoneEl = h('span', { class: 'cam-zone', 'aria-hidden': 'true' });
      Object.assign(zoneEl.style, zoneStyle(z));
      if (zoneEl.parentNode !== frame) frame.insertBefore(zoneEl, frame.children[1] || null);
    }

    function openFull() {
      const still = mode !== 'stream';
      const img = h('img', {
        alt: still ? `Last picture from ${cam.name}` : `Live view of ${cam.name}`,
        src: still ? `/api/cameras/${id}/frame.jpg?t=${Date.now()}` : `/api/cameras/${id}/stream.mjpg`,
      });
      openDialog({
        title: cam.name,
        className: 'v-cameras-dialog cam-full',
        body: h('div', { class: ['cam-full-media', !still && 'is-live'], style: { '--ratio': media.style.getPropertyValue('--ratio') } },
          img, still ? null : [h('span', { class: 'cam-scanlines', 'aria-hidden': 'true' }), liveTag()]),
        onClose: () => stopImg(img),
      });
    }

    // In view now ------------------------------------------------------------------------
    function dwellOf(item) {
      const live = serverNow() - Number(item.first_seen);
      const base = Number(item.dwell) || 0;
      return Number.isFinite(live) ? Math.max(base, live) : base;
    }

    /** The dwell time, written only when the text changes (every second for the first
     *  minute, then once a minute). Past a minute the stopwatch hand stops. */
    function setDwell(row, seconds) {
      const text = fmtDuration(seconds);
      if (row.shown === text) return;
      row.shown = text;
      row.dwell.textContent = text;
      row.dial.classList.toggle('is-still', seconds >= 60);
    }

    function trackRow(item) {
      const dwell = h('span', { class: 'cam-big num' });
      // A stopwatch whose hand ticks once a second for the first minute (CSS, on the
      // compositor; setDwell stops it after that), set to this plate's seconds in view.
      const dial = h('span', {
        class: 'cam-dial', 'aria-hidden': 'true',
        style: { '--dial-at': `${-(Math.floor(dwellOf(item)) % 60)}s` },
      });
      const sub = [];
      if (!item.confirmed) sub.push('Still reading');
      else if (DIRECTIONS[item.direction]) sub.push(DIRECTIONS[item.direction]);
      if (item.confirmed && item.special_code) sub.push(`Special code ${item.special_code}`);
      const chip = readChip({
        display: item.display || item.plate || '?', read: item.read, chars: item.chars, match: item.match, size: 'sm',
        href: item.confirmed && item.plate ? plateHref(item.plate) : undefined,
        title: item.confirmed ? `Open ${item.display}` : 'Not confirmed yet: still reading this plate',
      });
      if (!item.confirmed) {
        // Not confirmed yet: the lane-marking ticks all turn dashed ("look again"), and a
        // xenon reader line keeps passing over the plate.
        chip.classList.add('pending');
        for (const t of chip.querySelectorAll('.tick.sure')) t.classList.replace('sure', 'maybe');
        chip.append(h('span', { class: 'cam-reading', 'aria-hidden': 'true' }));
      }
      const li = h('li', { class: ['cam-item', !item.confirmed && 'is-pending'] },
        chip,
        h('div', { class: 'cam-when' },
          h('span', { class: 'cam-dwell' }, dial, h('span', { class: 'sr-only' }, 'In view for '), dwell),
          sub.length ? h('span', { class: 'cam-sub' }, sub.join('. ')) : null),
        item.confirmed ? listBadge(item.match, item.display || item.plate, item.read) : null);
      return { li, dwell, dial, shown: null };
    }

    /** Rows whose plates left the picture slide out to the right, one after another; then
     *  the rows below close the gap. They are hidden from assistive tech and inert as they go. */
    function slideOut(lis) {
      if (!lis.length) return;
      const seq = sequence();
      lis.forEach((li, i) => {
        li.classList.add('is-leaving');
        li.inert = true;
        li.setAttribute('aria-hidden', 'true');
        seq.add(li, [{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateX(26px)' }],
          { at: Math.min(i, 8) * 40, dur: 280, easing: 'cubic-bezier(.4,0,1,1)', fill: 'forwards' });
      });
      seq.then(() => {
        const gone = lis.filter(li => li.parentNode === inViewList);
        if (gone.length) flipRows(inViewList, () => { for (const li of gone) li.remove(); });
        syncInViewEmpty();
      }).play();
    }

    function syncInViewEmpty() {
      const rows = inViewList.childElementCount;
      setHidden(inViewList, rows === 0);
      setHidden(inViewEmpty, rows > 0);
    }

    function renderInView() {
      const items = cam.running ? (cam.in_view || []) : [];
      if (count !== items.length) {
        const prev = count;
        count = items.length;
        if (prev === null) countUp(countEl, count, { duration: 700 });
        else setLive(countEl, count, prev);
        countEl.classList.toggle('is-zero', count === 0);
      }
      const keep = new Set();
      const arrived = [];
      const ordered = items.map(item => {
        keep.add(item.track);
        const sig = [item.display, item.confirmed, item.match, item.direction, item.special_code, item.read,
          ticksOf(item)].join('|');
        const read = `${item.confirmed ? 1 : 0}|${item.display}`;
        let row = trackRows.get(item.track);
        if (!row || row.sig !== sig) {
          const built = trackRow(item);
          if (row) {
            row.li.replaceWith(built.li);
            // A plate that is now read (confirmed, or read as another plate) flips in where
            // it stands. Finer changes (a tick, a direction) redraw quietly.
            if (moving() && inViewReady && row.read !== read) {
              const seq = sequence();
              flipChip(seq, built.li.querySelector('.plate'), 0, 45);
              popBadges(seq, built.li, 380).play();
            }
          } else {
            arrived.push(built.li);
          }
          row = { ...built, sig, read };
          trackRows.set(item.track, row);
        }
        row.item = item;
        setDwell(row, dwellOf(item));
        return row.li;
      });
      const leaving = [];
      for (const [t, row] of trackRows) {
        if (!keep.has(t)) { trackRows.delete(t); leaving.push(row.li); }
      }
      slideOut(leaving);
      const current = [...inViewList.children].filter(li => !li.classList.contains('is-leaving'));
      if (ordered.length !== current.length || ordered.some((li, i) => li !== current[i])) {
        // Usually the rows only gain new ones (appended, or put in their place); rows on
        // their way out keep their place until they have gone.
        let j = 0;
        for (const li of ordered) if (li === current[j]) j += 1;
        if (j === current.length) {
          let next = null;
          for (let i = ordered.length - 1; i >= 0; i -= 1) {
            const li = ordered[i];
            if (li.parentNode !== inViewList) inViewList.insertBefore(li, next ? next : null);
            next = li;
          }
        } else {
          inViewList.replaceChildren(...ordered, ...[...inViewList.children].filter(li => li.classList.contains('is-leaving')));
        }
      }
      setText(inViewEmpty, cam.running ? 'Nothing in view right now.' : 'Start the camera to see plates in view.');
      syncInViewEmpty();
      // The first rows arrive with the panel, their plates flipping in; later ones slide in as
      // their plates come into view (a plate still being read flips in once it is read).
      const firstDraw = !inViewReady;
      slideIn(arrived, {
        at: firstDraw ? (entering ? 260 : 120) : 0,
        flip: row => firstDraw || !row.classList.contains('is-pending'),
      });
      inViewReady = true;
    }

    function tick() {
      if (document.hidden) return;
      for (const row of trackRows.values()) setDwell(row, dwellOf(row.item));
    }

    // Recent visits ----------------------------------------------------------------------
    function visitText(ev) {
      const sub = [];
      if (ev.dwell > 0) sub.push(`Stayed ${fmtDuration(ev.dwell)}`);
      if (DIRECTIONS[ev.direction]) sub.push(DIRECTIONS[ev.direction]);
      if (ev.special_code) sub.push(`Special code ${ev.special_code}`);
      return sub.join('. ');
    }

    function visitRow(ev) {
      const sub = h('span', { class: 'cam-sub' }, visitText(ev));
      const li = h('li', { class: 'cam-item cam-visit' },
        ev.crop_url
          ? h('img', { class: 'cam-crop', src: ev.crop_url, alt: '', loading: 'lazy', width: 72, height: 36 })
          : h('span', { class: 'cam-crop', 'aria-hidden': 'true' }),
        readChip({
          display: ev.display, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected, size: 'sm',
          href: plateHref(ev.plate),
        }),
        h('div', { class: 'cam-when' },
          h('time', { class: 'cam-big num', datetime: isoTime(ev.first_seen), title: timeAgo(ev.first_seen) },
            fmtTime(ev.first_seen)),
          sub),
        h('span', { class: 'badges cam-badges' },
          listBadge(ev.match_kind, ev.display, ev.corrected ? null : ev.read), alertBadge(ev)));
      return { li, sub };
    }

    async function loadRecent() {
      if (recentCtl) recentCtl.abort();
      const ctl = new AbortController();
      recentCtl = ctl;
      try {
        const data = await get('/api/events', { camera_id: id, limit: RECENT_LIMIT }, { signal: ctl.signal });
        if (!alive || ctl !== recentCtl) return;
        const items = (data && data.items) || [];
        const keep = new Set();
        const fresh = [];
        const ordered = items.map(ev => {
          keep.add(ev.id);
          // A visit still going on changes its "Stayed" line every few seconds: that line is
          // updated in place; the row is rebuilt only when the plate, its read or a badge changes.
          const sig = [ev.display, ev.read, glyphsOf(ev.display, ev.read, ev.chars, ev.match_kind).map(tickKind).join(''),
            ev.match_kind, ev.corrected, ev.crop_url, ev.alert_count, (ev.alert_reasons || []).join(',')].join('|');
          let row = recentRows.get(ev.id);
          if (!row || row.sig !== sig) {
            const built = visitRow(ev);
            if (!row) fresh.push(built.li);
            row = { ...built, sig };
            recentRows.set(ev.id, row);
          } else {
            setText(row.sub, visitText(ev));
          }
          return row.li;
        });
        for (const [eid, row] of recentRows) if (!keep.has(eid)) { row.li.remove(); recentRows.delete(eid); }
        const current = [...recentList.children];
        if (ordered.length !== current.length || ordered.some((li, i) => li !== current[i])) recentList.replaceChildren(...ordered);
        setHidden(recentList, !items.length);
        setHidden(recentEmpty, !!items.length);
        if (fresh.length) {
          const seq = sequence();
          if (!recentLoaded) {
            rise(seq, fresh, { stagger: 40, at: entering ? 360 : 0 });
          } else {
            // A new visit rises in and its badges pop. Its plate already flipped in above, in
            // "In view now", when it was read.
            fresh.forEach((li, i) => { rise(seq, [li], { at: i * 60 }); popBadges(seq, li, i * 60 + 300); });
          }
          seq.play();
        }
        recentLoaded = true;
      } catch (err) {
        if (isAbort(err) || !alive || ctl !== recentCtl) return;
        recentEmpty.textContent = failed('Recent visits', 'load', err);
        recentEmpty.hidden = false;
      } finally {
        if (ctl === recentCtl) recentCtl = null;
      }
    }
    const reloadRecent = debounce(loadRecent, 300);

    // Header, stats ----------------------------------------------------------------------
    function renderStatus() {
      const st = statusOf(cam);
      const key = `${st.tone}|${st.label}`;
      if (key !== statusKey) {
        const was = statusKey;
        statusKey = key;
        statusBadge.className = `badge ${st.tone}`;
        statusDot.className = `dot ${st.tone}${st.state === 'stopped' ? '' : ' pulse'}`;
        statusLabel.textContent = st.label;
        el.dataset.state = st.state;
        if (was && moving()) {
          statusBadge.animate([{ transform: 'scale(.82)', opacity: 0.4 }, { transform: 'none', opacity: 1 }],
            { duration: 380, easing: EASE.spring });
        }
      }
      setText(detailEl, st.detail || '');
      setHidden(detailEl, !st.detail);
      detailEl.classList.toggle('is-error', Boolean(cam.error));
    }

    function renderStats() {
      if (cam.running && cam.frames > 0) {
        const idle = cam.frames > 0 ? cam.skipped / cam.frames : 0;
        const items = [
          ['Speed', `${ONE.format(cam.fps || 0)} fps`],
          ['Per frame', frameMs(cam.frame_ms)],
          ['Idle', `${pctText(clamp(idle, 0, 1))} of the time`],
        ];
        if (cam.width > 0 && cam.height > 0) items.push(['Picture', `${cam.width}×${cam.height}`]);
        if (validZone(cam.config && cam.config.zone)) items.push(['Zone', 'Part of the picture']);
        const key = items.map(i => i[0]).join('|');
        if (key !== statsKey) {
          statsKey = key;
          statsEl.replaceChildren(pairs(items));
        } else {
          statsEl.querySelectorAll('dd').forEach((dd, i) => setText(dd, items[i][1]));
        }
      } else {
        const key = cam.running ? 'wait' : 'off';
        if (key !== statsKey) {
          statsKey = key;
          statsEl.replaceChildren(h('p', { class: 'cam-none' },
            cam.running ? 'No frames yet.' : 'Not reading frames while stopped.'));
        }
      }
    }

    function update(next) {
      cam = next;
      setText(nameEl, cam.name);
      setText(sourceEl, sourceLabel(cam.source));
      setAttr(sourceEl, 'title', safeText(cam.source));
      renderStatus();
      renderStats();
      renderMedia();
      renderInView();
      menu.refresh();
    }

    /** A camera that was just added: its panel rises in and glows green once. */
    function arrive() {
      const r = el.getBoundingClientRect();
      if (r.top > innerHeight || r.bottom < 0) el.scrollIntoView({ block: 'nearest', behavior: moving() ? 'smooth' : 'auto' });
      if (!moving()) return;
      el.animate([{ opacity: 0, transform: 'translateY(18px) scale(.97)' }, { opacity: 1, transform: 'none' }],
        { duration: 520, easing: EASE.out });
      setTimeout(() => { if (el.isConnected) pulse(el, { tone: 'var(--go)', times: 1 }); }, 360);
    }

    function destroy({ animate = false } = {}) {
      if (recentCtl) recentCtl.abort();
      reloadRecent.cancel();
      menu.destroy();
      stopImg(mediaImg);
      mediaImg = null;
      if (!animate || !moving() || !el.isConnected) { el.remove(); return; }
      el.classList.add('is-leaving');
      el.inert = true;
      const a = el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.97)' }],
        { duration: 240, easing: 'cubic-bezier(.4,0,1,1)', fill: 'forwards' });
      a.finished.then(() => el.remove(), () => el.remove());
    }

    loadRecent();
    return {
      el, update, tick, destroy, reloadRecent, arrive,
      visibility: () => renderMedia(),
      get cam() { return cam; },
    };
  }

  // The panel menu: Edit, Stop/Start, Remove ------------------------------------------
  function makeMenu(getCam) {
    const listId = uid('cam-menu');
    const trigger = h('button', {
      type: 'button', class: 'icon-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-controls': listId,
    }, icon('more'));
    const list = h('div', { class: 'cam-menu-list', role: 'menu', id: listId, hidden: true });
    const el = h('div', { class: 'cam-menu' }, trigger, list);
    let open = false;

    const items = () => [...list.querySelectorAll('[role="menuitem"]')];
    const onDocDown = e => { if (!el.contains(e.target)) close(false); };

    function refresh() {
      const cam = getCam();
      setAttr(trigger, 'aria-label', `Options for ${cam.name}`);
      setAttr(list, 'aria-label', `Options for ${cam.name}`);
    }

    function build() {
      const cam = getCam();
      const running = cam.enabled && cam.running;
      const entries = [
        { label: 'Edit', icon: 'edit', tone: 'xenon', fn: () => cameraDialog(getCam()) },
        running
          ? { label: 'Stop', icon: 'stop', tone: 'amber', fn: () => setEnabled(getCam(), false) }
          : { label: 'Start', icon: 'play', tone: 'go', fn: () => setEnabled(getCam(), true) },
        { label: 'Remove', icon: 'trash', tone: 'stop', fn: () => confirmRemove(getCam()), danger: true },
      ];
      list.replaceChildren(...entries.map(item => h('button', {
        type: 'button', role: 'menuitem', tabindex: '-1', class: ['cam-menu-item', item.danger && 'danger'], 'data-tone': item.tone,
        // Focus goes back to the trigger first, so a dialog opened by the item returns there.
        onClick: () => { close(); item.fn(); },
      }, icon(item.icon), item.label)));
    }

    function show() {
      if (open) return;
      open = true;
      build();
      list.hidden = false;
      trigger.setAttribute('aria-expanded', 'true');
      const seq = sequence().add(list, [{ opacity: 0, transform: 'translateY(-6px) scale(.96)' }, { opacity: 1, transform: 'none' }], { dur: 200 });
      items().forEach((b, i) => seq.add(b, [{ opacity: 0, transform: 'translateX(6px)' }, { opacity: 1, transform: 'none' }],
        { at: 40 + i * 35, dur: 220 }));
      seq.play();
      items()[0].focus();
      document.addEventListener('pointerdown', onDocDown, true);
    }

    function close(focusTrigger = true) {
      if (!open) return;
      open = false;
      list.hidden = true;
      trigger.setAttribute('aria-expanded', 'false');
      document.removeEventListener('pointerdown', onDocDown, true);
      if (focusTrigger) trigger.focus();
    }

    trigger.addEventListener('click', () => (open ? close() : show()));
    trigger.addEventListener('keydown', e => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); show(); }
    });
    list.addEventListener('keydown', e => {
      const all = items();
      const i = all.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') { e.preventDefault(); all[(i + 1) % all.length].focus(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); all[(i - 1 + all.length) % all.length].focus(); }
      else if (e.key === 'Home') { e.preventDefault(); all[0].focus(); }
      else if (e.key === 'End') { e.preventDefault(); all[all.length - 1].focus(); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === 'Tab') close(false);
    });
    list.addEventListener('focusout', e => {
      if (open && e.relatedTarget && !el.contains(e.relatedTarget)) close(false);
    });

    return {
      el, refresh,
      destroy: () => { close(false); },
    };
  }

  // Actions ---------------------------------------------------------------------------
  async function setEnabled(cam, enabled) {
    try {
      await send('PATCH', `/api/cameras/${cam.id}`, { enabled });
      toast(enabled ? `Started ${cam.name}` : `Stopped ${cam.name}`, { kind: 'ok' });
    } catch (err) {
      toast(failed(`${enabled ? 'Starting' : 'Stopping'} ${cam.name}`, 'work', err), { kind: 'error' });
    }
    if (alive) poll();
  }

  function confirmRemove(cam) {
    openDialog({
      title: `Remove ${cam.name}?`,
      className: 'v-cameras-dialog',
      body: 'It stops watching and leaves this page. Visits it already recorded stay in your history.',
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Remove camera', kind: 'danger', icon: 'trash', failed: ['Removing the camera', 'work'],
          fn: async () => {
            await send('DELETE', `/api/cameras/${cam.id}`);
            toast(`Removed ${cam.name}`, { kind: 'ok' });
            if (alive) poll();
          },
        },
      ],
    });
  }

  // The add/edit dialog ---------------------------------------------------------------
  function field({ label, input, hint, id }) {
    const hintId = hint ? `${id}-hint` : null;
    const errId = `${id}-error`;
    input.id = id;
    if (hintId) input.setAttribute('aria-describedby', hintId);
    const err = h('p', { class: 'error', id: errId, hidden: true });
    const wrap = h('div', { class: 'field' },
      h('label', { for: id }, label),
      input,
      hint ? h('p', { class: 'hint', id: hintId }, hint) : null,
      err);
    const setError = msg => {
      err.textContent = msg || '';
      err.hidden = !msg;
      input.setAttribute('aria-invalid', msg ? 'true' : 'false');
      input.setAttribute('aria-describedby', [hintId, msg ? errId : null].filter(Boolean).join(' '));
    };
    return { el: wrap, setError };
  }

  /** Add a camera (no `cam`), or edit one. `preset` fills a new camera's form ({name,
   *  source, loop}): the empty page's "Fill in the demo camera". */
  function cameraDialog(cam, preset = null) {
    const editing = !!cam;
    const cfg = (cam && cam.config) || {};
    const base = uid('cam-form');
    const fill = editing ? { name: cam.name, source: cam.source, loop: !!cam.loop } : (preset || { name: '', source: '', loop: false });

    const nameIn = h('input', {
      type: 'text', maxlength: 60, autocomplete: 'off', placeholder: 'Driveway', value: fill.name,
    });
    const sourceIn = h('input', {
      type: 'text', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', value: fill.source,
    });
    const loopIn = h('input', { type: 'checkbox', role: 'switch', checked: fill.loop });
    const minIn = h('input', {
      type: 'number', min: 0, max: 4000, step: 1, inputmode: 'numeric',
      value: String(cfg.min_plate_px ?? 0),
    });
    const fpsIn = h('input', {
      type: 'number', min: 1, max: 30, step: 1, inputmode: 'numeric',
      value: String(cfg.max_fps ?? DEFAULT_FPS),
    });

    const nameF = field({ label: 'Name', input: nameIn, id: `${base}-name` });
    const sourceF = field({ label: 'Source', input: sourceIn, hint: SOURCE_HINT, id: `${base}-source` });
    const minF = field({
      label: 'Minimum plate width (pixels)', input: minIn, id: `${base}-min`,
      hint: 'Plates narrower than this are ignored. 0 reads every size.',
    });
    const fpsF = field({
      label: 'Frames per second', input: fpsIn, id: `${base}-fps`,
      hint: 'From 1 to 30. Fewer frames use less of the computer.',
    });

    // Test connection
    const probeOut = h('p', { class: 'cam-probe', role: 'status' });
    let probeCtl = 0;
    const probeBtn = btn({
      label: 'Test connection', kind: 'sm',
      fn: async () => {
        const source = sourceIn.value.trim();
        if (!source) {
          sourceF.setError('Enter a camera number, a stream address, or a video file path to test.');
          sourceIn.focus();
          return;
        }
        sourceF.setError('');
        const ticket = ++probeCtl;
        probeBtn.disabled = true;
        probeOut.dataset.state = 'busy';
        probeOut.replaceChildren(h('span', { class: 'dot xenon pulse' }), 'Testing the connection…');
        try {
          const r = await send('POST', '/api/cameras/probe', { source });
          if (ticket !== probeCtl || !probeOut.isConnected) return;
          if (r && r.ok) {
            probeOut.dataset.state = 'ok';
            probeOut.replaceChildren(h('span', { class: 'dot go' }), `Connected: ${r.width}×${r.height}`);
          } else {
            probeOut.dataset.state = 'error';
            probeOut.replaceChildren(h('span', { class: 'dot stop' }),
              safeText(r && r.error ? failed('The source', 'open', r.error) : 'The source did not open.'));
          }
          if (moving()) probeOut.animate([{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], { duration: 260, easing: EASE.out });
        } catch (err) {
          if (ticket !== probeCtl || !probeOut.isConnected) return;
          probeOut.dataset.state = 'error';
          probeOut.replaceChildren(h('span', { class: 'dot stop' }), safeText(failed('The connection test', 'run', err)));
        } finally {
          if (ticket === probeCtl) probeBtn.disabled = false;
        }
      },
    });
    sourceIn.addEventListener('input', () => {
      probeCtl += 1;
      probeBtn.disabled = false;
      probeOut.replaceChildren();
      delete probeOut.dataset.state;
    });

    const advancedOpen = (cfg.min_plate_px ?? 0) !== 0 || (cfg.max_fps ?? DEFAULT_FPS) !== DEFAULT_FPS;
    const advanced = h('details', { class: 'cam-advanced', open: advancedOpen || null },
      h('summary', null, icon('chevron-right'), 'Advanced settings'),
      h('div', { class: 'cam-advanced-body' }, minF.el, fpsF.el));

    const zone = editing ? zoneEditor(cam) : null;
    const formErr = h('p', { class: 'cam-form-error', role: 'alert', hidden: true });

    const body = [
      nameF.el,
      sourceF.el,
      h('div', { class: 'cam-source-tools' },
        h('label', { class: 'switch' }, loopIn, h('span', null, 'Loop a video file')),
        probeBtn),
      probeOut,
      zone ? zone.el : null,
      advanced,
      formErr,
    ];

    const save = async () => {
      formErr.hidden = true;
      const name = nameIn.value.trim();
      const source = sourceIn.value.trim();
      const fps = Number(fpsIn.value);
      const min = Number(minIn.value);
      const problems = [];
      nameF.setError(name ? '' : 'Enter a name for this camera.');
      if (!name) problems.push(nameIn);
      sourceF.setError(source ? '' : 'Enter a camera number, a stream address, or a video file path.');
      if (!source) problems.push(sourceIn);
      const minOk = minIn.value.trim() === '' || (Number.isFinite(min) && min >= 0);
      minF.setError(minOk ? '' : 'Enter 0 or a width in pixels.');
      if (!minOk) problems.push(minIn);
      const fpsOk = fpsIn.value.trim() === '' || (Number.isFinite(fps) && fps >= 1 && fps <= 30);
      fpsF.setError(fpsOk ? '' : 'Enter a number from 1 to 30.');
      if (!fpsOk) problems.push(fpsIn);
      if (problems.length) {
        if (!minOk || !fpsOk) advanced.open = true;
        problems[0].focus();
        return false;
      }
      const config = {};
      if (minIn.value.trim() !== '') config.min_plate_px = Math.round(min);
      if (fpsIn.value.trim() !== '') config.max_fps = fps;
      const z = zone ? zone.value() : (cfg.zone || null);
      if (validZone(z)) config.zone = z;
      const payload = { name, source, loop: loopIn.checked, config };
      try {
        if (editing) {
          await send('PATCH', `/api/cameras/${cam.id}`, payload);
          toast(`Saved ${name}`, { kind: 'ok' });
        } else {
          await send('POST', '/api/cameras', { ...payload, enabled: true });
          toast(`Added ${name}`, { kind: 'ok' });
        }
      } catch (err) {
        formErr.textContent = safeText(failed('The camera', 'save', err));
        formErr.hidden = false;
        return false;
      }
      if (alive) poll();
      return true;
    };

    openDialog({
      title: editing ? `Edit ${cam.name}` : 'Add camera',
      className: ['v-cameras-dialog', 'cam-form', editing && 'cam-form-wide'].filter(Boolean).join(' '),
      body,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        { label: editing ? 'Save' : 'Add camera', kind: 'primary', fn: save },
      ],
      onClose: () => { probeCtl += 1; if (zone) zone.destroy(); },
    });
  }

  // Detection zone: drag a rectangle over the current picture ---------------------------
  function zoneEditor(cam) {
    let zone = validZone(cam.config && cam.config.zone) ? cam.config.zone.map(Number) : null;
    const hintId = uid('zone-hint');
    const known = cam.width > 0 && cam.height > 0;
    const ratio = known ? `${cam.width} / ${cam.height}` : '16 / 9';
    const rn = known ? cam.width / cam.height : 16 / 9;
    const rect = h('span', { class: 'zone-rect', 'aria-hidden': 'true' }, h('i'), h('i'), h('i'), h('i'));
    const readout = h('p', { class: 'zone-readout', 'aria-live': 'polite' });
    let img = null;
    const pad = h('div', {
      class: 'zone-pad', tabindex: '0', role: 'group',
      'aria-label': 'Detection zone', 'aria-describedby': hintId, style: { '--ratio': ratio, '--rn': rn.toFixed(4) },
    });
    const noPicture = h('p', { class: 'zone-empty' },
      'No picture yet. You can still draw a zone; start the camera to see it over the picture.');
    if (cam.has_still) {
      img = h('img', {
        src: `/api/cameras/${cam.id}/frame.jpg?t=${Date.now()}`, alt: `Current picture from ${cam.name}`,
        draggable: 'false',
      });
      img.onerror = () => { if (img) { img.replaceWith(noPicture); img = null; } };
      pad.append(img);
    } else {
      pad.append(noPicture);
    }
    pad.append(rect);

    const clearBtn = btn({
      label: 'Clear zone', kind: 'sm', icon: 'x',
      fn: () => { zone = null; draw(); pad.focus(); },
    });

    function draw() {
      rect.hidden = !zone;
      if (zone) Object.assign(rect.style, zoneStyle(zone));
      pad.classList.toggle('has-zone', !!zone);
      clearBtn.disabled = !zone;
      readout.textContent = zoneSentence(zone);
    }

    const frac = e => {
      const r = pad.getBoundingClientRect();
      return { x: clamp((e.clientX - r.left) / r.width, 0, 1), y: clamp((e.clientY - r.top) / r.height, 0, 1) };
    };
    const fromPoints = (a, b) => [
      round3(Math.min(a.x, b.x)), round3(Math.min(a.y, b.y)), round3(Math.max(a.x, b.x)), round3(Math.max(a.y, b.y)),
    ];

    let drag = null;
    pad.addEventListener('pointerdown', e => {
      if (e.button !== 0 || drag) return;
      e.preventDefault();
      pad.focus({ preventScroll: true });
      pad.setPointerCapture(e.pointerId);
      drag = { start: frac(e), prev: zone, id: e.pointerId };
      pad.classList.add('is-drawing');
    });
    pad.addEventListener('pointermove', e => {
      if (!drag || e.pointerId !== drag.id) return;
      zone = fromPoints(drag.start, frac(e));
      draw();
    });
    const finish = cancel => e => {
      if (!drag || e.pointerId !== drag.id) return;
      const tooSmall = !zone || zone[2] - zone[0] < 0.02 || zone[3] - zone[1] < 0.02;
      if (cancel || tooSmall) zone = drag.prev; // a click or a tiny drag keeps the zone there was
      drag = null;
      pad.classList.remove('is-drawing');
      draw();
    };
    pad.addEventListener('pointerup', finish(false));
    pad.addEventListener('pointercancel', finish(true));

    // Keyboard: Enter draws a centred zone; arrows move it; Shift with arrows resizes it.
    pad.addEventListener('keydown', e => {
      const step = 0.02;
      if ((e.key === 'Enter' || e.key === ' ') && !zone) {
        e.preventDefault();
        zone = [0.25, 0.25, 0.75, 0.75];
        draw();
        return;
      }
      const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
      if (!d || !zone) return;
      e.preventDefault();
      let [x1, y1, x2, y2] = zone;
      if (e.shiftKey) {
        x2 = clamp(x2 + d[0], x1 + 0.04, 1);
        y2 = clamp(y2 + d[1], y1 + 0.04, 1);
      } else {
        const dx = clamp(d[0], -x1, 1 - x2);
        const dy = clamp(d[1], -y1, 1 - y2);
        x1 += dx; x2 += dx; y1 += dy; y2 += dy;
      }
      zone = [x1, y1, x2, y2].map(round3);
      draw();
    });

    draw();
    const labelId = uid('zone-label');
    const el = h('div', { class: 'field cam-zone-field', role: 'group', 'aria-labelledby': labelId },
      h('p', { class: 'label', id: labelId }, 'Detection zone'),
      h('p', { class: 'hint', id: hintId },
        'Drag on the picture to read plates only in one area, such as the driveway. '
        + 'With the keyboard: Enter draws a zone, arrow keys move it, Shift and arrow keys resize it.'),
      pad,
      h('div', { class: 'zone-foot' }, readout, clearBtn));

    return {
      el,
      value: () => (zone ? [...zone] : null),
      destroy: () => {
        if (img) { img.onerror = null; img.src = ''; img = null; }
      },
    };
  }

  // Wiring ----------------------------------------------------------------------------
  const tickTimer = setInterval(() => { for (const p of panels.values()) p.tick(); }, TICK_MS);

  const onVisibility = () => {
    for (const p of panels.values()) p.visibility(); // pause or resume the MJPEG streams
    if (!document.hidden) poll();
  };
  document.addEventListener('visibilitychange', onVisibility);
  offs.push(() => document.removeEventListener('visibilitychange', onVisibility));

  const onEvent = data => {
    const cid = data && data.event ? data.event.camera_id : null;
    const p = cid === null || cid === undefined ? null : panels.get(cid);
    if (p) p.reloadRecent();
  };
  offs.push(bus.on('event.new', onEvent));
  offs.push(bus.on('event.update', onEvent));
  offs.push(bus.on('data.cleared', () => { // deleting all history also forgets stopped cameras' stills
    poll();
    for (const p of panels.values()) p.reloadRecent();
  }));
  offs.push(bus.on('connection', ({ online } = {}) => {
    if (!online) return;
    poll();
    for (const p of panels.values()) p.reloadRecent();
  }));

  poll();

  return () => {
    alive = false;
    clearTimeout(pollTimer);
    clearInterval(tickTimer);
    if (pollCtl) pollCtl.abort();
    pollCtl = null;
    for (const off of offs) off();
    for (const d of [...dialogs]) d.close();
    for (const p of panels.values()) p.destroy();
    panels.clear();
  };
}
