// Live: read plates from this computer's camera (or a phone's) while the page is open.
// Frames go one at a time to POST /api/live/<session>; the next frame leaves only after
// the previous answer is back, so the rate adapts to how fast this Mac reads.
import { upload } from '../api.js';
import { bus, setTitle } from '../app.js';
import {
  fmtDuration, fmtTime, glyphsOf, h, icon, likeDisplay, pairs, readChip, readDiffers, swatch, tickKind,
} from '../ui.js';

const MAX_WIDTH = 1280;     // frames are downscaled to at most this many pixels wide
const JPEG_QUALITY = 0.8;
const MIN_GAP_MS = 100;     // at most 10 frames a second, even when the reader is faster
const FPS_WINDOW_MS = 3000;
const STATUS_EVERY_MS = 500;
const LOG_LIMIT = 200;
const STICKY_MARGIN = 0.03; // the readout keeps its plate unless another is this much surer
const CAMERA_KEY = 'platescan.live.camera';

const COPY = {
  blocked: 'Camera access is blocked. Allow it in the browser’s site settings, then start again.',
  insecure: 'Browsers only allow the camera on https or on this Mac. Start platescan with --https to use a phone.',
  missing: 'No camera was found. Connect one, then start again.',
  busy: 'The camera is in use by another app. Close that app, then start again.',
  ended: 'The camera stopped sending video. Check that it is connected, then start again.',
};
const REASONS = { watchlist: 'On your watchlist', 'watchlist-possible': 'Possible match', unlisted: 'Not on your list' };

// ---- small local helpers ---------------------------------------------------------------

function sessionId() {
  if (window.crypto && typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  return `live-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function readStored() {
  try { return localStorage.getItem(CAMERA_KEY) || ''; } catch { return ''; }
}

function writeStored(id) {
  try {
    if (id) localStorage.setItem(CAMERA_KEY, id);
    else localStorage.removeItem(CAMERA_KEY);
  } catch { /* storage blocked: the choice lasts until reload */ }
}

function stopStream(stream) {
  if (!stream) return;
  for (const t of stream.getTracks()) t.stop();
}

function cameraError(err) {
  const name = err && err.name;
  if (name === 'NotAllowedError' || name === 'SecurityError' || name === 'PermissionDeniedError') return COPY.blocked;
  if (name === 'NotFoundError' || name === 'OverconstrainedError' || name === 'DevicesNotFoundError') return COPY.missing;
  if (name === 'NotReadableError' || name === 'TrackStartError' || name === 'AbortError') return COPY.busy;
  return `The camera did not start: ${(err && err.message) || name || 'unknown error'}.`;
}

/** '#ef5b5f' mixed with black: 0.5 gives half the brightness. Anything but #rgb/#rrggbb is
 *  returned as it is. */
function darken(hex, amount) {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(String(hex).trim());
  if (!m) return hex;
  const full = m[1].length === 3 ? [...m[1]].map(x => x + x).join('') : m[1];
  const rgb = [0, 2, 4].map(i => Math.round(parseInt(full.slice(i, i + 2), 16) * (1 - amount)));
  return `rgb(${rgb.join(' ')})`;
}

function badge(tone, text, iconName) {
  return h('span', { class: `badge ${tone}` }, iconName ? icon(iconName) : null, text);
}

/** "On your list", "Matched to AXJL-595" or "Not on your list", from a match kind. */
function listBadge(kind, display) {
  if (kind === 'exact') return badge('go', 'On your list');
  if (kind === 'corrected' || kind === 'near') return badge('amber', `Matched to ${display}`);
  return badge('fog', 'Not on your list');
}

function listText(kind, display) {
  if (kind === 'exact') return 'on your list';
  if (kind === 'corrected' || kind === 'near') return `matched to ${display}`;
  return 'not on your list';
}

function alertBadges(alerts) {
  return (alerts || []).map(a => badge(a.tone || 'stop', a.text, 'bell'));
}

function alertText(payload) {
  const label = payload && payload.label ? String(payload.label) : '';
  const reason = payload && payload.reason;
  if (reason === 'watchlist-possible') return label ? `Possible match: ${label}` : 'Possible match';
  return label || REASONS[reason] || 'Alert';
}

function plateHref(plate) {
  return plate ? `/plates/${encodeURIComponent(plate)}` : undefined;
}

function vehicleNode(ev) {
  const color = ev.vehicle_color ? String(ev.vehicle_color) : '';
  const kind = ev.vehicle_type ? String(ev.vehicle_type) : '';
  if (!color && !kind) return h('span', { class: 'muted' }, 'Not identified');
  const words = [color, kind || 'vehicle'].filter(Boolean).join(' ');
  const text = words.charAt(0).toUpperCase() + words.slice(1);
  return h('span', { class: 'live-vehicle' },
    color ? swatch(ev.vehicle_rgb, color) : null, text,
    color ? h('span', { class: 'muted' }, ' (colour estimated)') : null);
}

// ---- the view --------------------------------------------------------------------------

export function mount(root, params) {
  setTitle('Live');

  const session = sessionId();
  const media = navigator.mediaDevices;
  const secure = window.isSecureContext !== false && !!(media && media.getUserMedia);

  let disposed = false;
  let state = 'idle';          // idle | starting | running | error
  let runToken = 0;            // bumps on every start/stop: a stale loop or getUserMedia bails
  let stream = null;
  let controller = null;       // the in-flight frame POST
  let chosenId = readStored();
  let lastSent = null;         // {w, h} of the frame the current boxes belong to
  let inView = [];
  let readoutTrack = null;
  let readoutSig = '';
  let dwellEl = null;
  let serverError = '';
  let paused = false;
  let waiting = true;          // started, no answer yet (the first frame loads the reader)
  let permStatus = null;
  let errorText = '';
  const sleepers = new Set();
  const done = [];             // completion times for the frames-a-second figure
  let msAvg = null;
  let lastStatusAt = 0;
  let logged = 0;              // every plate this session, including rows trimmed past LOG_LIMIT

  const events = new Map();    // event id -> event dict, for everything in the log
  const seenAt = new Map();    // event id -> when this session saw it (seconds)
  const rows = new Map();      // event id -> <li>
  const alerts = new Map();    // event id -> [{text}]

  // ---- DOM ----
  const grabCanvas = document.createElement('canvas');
  const statusDot = h('span', { class: 'dot fog' });
  const statusText = h('span', null, 'Camera off');
  const status = h('p', { class: 'live-status' }, statusDot, statusText);

  const selectId = `live-camera-${session.slice(0, 8)}`;
  const select = h('select', { id: selectId, onChange: onPick }, h('option', { value: '' }, 'Default camera'));
  const toggle = h('button', { type: 'button', class: 'btn primary live-toggle', onClick: onToggle });

  const video = h('video', {
    class: 'live-video', muted: true, playsInline: true, autoplay: true,
    'aria-label': 'Camera picture', hidden: true,
  });
  const overlay = h('canvas', { class: 'live-overlay', 'aria-hidden': 'true' });
  const message = h('div', { class: 'live-message' });
  const stage = h('div', { class: 'live-stage', 'data-state': 'idle' }, video, overlay, message);

  const readoutCount = h('p', { class: 'readout-count' });
  const readoutBody = h('div', { class: 'readout-body' });
  const readout = h('section', { class: 'panel live-readout', 'aria-labelledby': 'live-readout-title' },
    h('div', { class: 'readout-head' }, h('h2', { id: 'live-readout-title' }, 'In view'), readoutCount),
    readoutBody);

  const logCount = h('p', { class: 'log-count' });
  const logList = h('ol', { class: 'log-list', 'aria-labelledby': 'live-log-title' });
  const logEmpty = h('p', { class: 'log-empty' },
    'Nothing yet. Each plate the camera confirms appears here with its crop, and is saved to your history.');
  const log = h('section', { class: 'panel live-log', 'aria-labelledby': 'live-log-title' },
    h('div', { class: 'log-head' }, h('h2', { id: 'live-log-title' }, 'Seen this session'), logCount),
    logEmpty, logList);

  const announcer = h('p', { class: 'sr-only', 'aria-live': 'polite' });

  root.append(h('div', { class: 'v-live' },
    h('div', { class: 'live-bar' },
      h('div', { class: 'field live-cam' }, h('label', { for: selectId }, 'Camera'), select),
      toggle, status),
    h('div', { class: 'live-grid' },
      h('div', { class: 'live-main' }, stage, readout),
      log),
    announcer));

  // ---- state and messages ----

  function setToggle() {
    const on = state === 'running' || state === 'starting';
    toggle.className = on ? 'btn live-toggle' : 'btn primary live-toggle';
    toggle.replaceChildren(icon(on ? 'stop' : 'play'), on ? 'Stop camera' : 'Start camera');
    toggle.disabled = !secure; // never disabled mid-start: focus would drop to the page
  }

  function showMessage(kind, title, body) {
    message.replaceChildren(
      h('span', { class: 'live-message-icon', 'aria-hidden': 'true' }, icon(kind === 'error' ? 'x' : 'live')),
      h('h2', null, title),
      body ? h('p', kind === 'error' ? { role: 'alert' } : null, body) : null);
    message.dataset.kind = kind;
  }

  function setState(next, detail) {
    state = next;
    errorText = next === 'error' ? detail : '';
    stage.dataset.state = next;
    video.hidden = next !== 'running';
    readout.hidden = next !== 'running' && next !== 'starting';
    if (next === 'idle') {
      showMessage('idle', 'The camera is off',
        'Start the camera to read plates while this page is open. Frames are read on this Mac; each confirmed plate is saved to your history.');
    } else if (next === 'starting') {
      showMessage('idle', 'Starting the camera', 'Allow camera access if the browser asks.');
    } else if (next === 'error') {
      const title = detail === COPY.insecure ? 'The camera needs a secure page'
        : detail === COPY.blocked ? 'No camera access' : 'The camera did not start';
      // the flag reads as a command-line token, not as a dash
      const body = detail === COPY.insecure
        ? ['Browsers only allow the camera on https or on this Mac. Start platescan with ', h('code', null, '--https'), ' to use a phone.']
        : detail;
      showMessage('error', title, body);
    }
    setToggle();
    updateStatus(true);
  }

  function updateStatus(force = false) {
    const now = performance.now();
    if (!force && now - lastStatusAt < STATUS_EVERY_MS) return;
    lastStatusAt = now;
    let tone = 'fog';
    let text = 'Camera off';
    if (state === 'starting') text = 'Starting the camera…';
    else if (state === 'error') { tone = 'stop'; text = 'Camera off'; }
    else if (state === 'running') {
      if (paused) { tone = 'amber'; text = 'Paused while this tab is in the background'; }
      else if (serverError) { tone = 'stop'; text = `${serverError} Trying again…`; }
      else if (waiting) text = 'Loading the plate reader…';
      else {
        tone = 'go';
        const fps = fpsNow();
        const ms = Math.round(msAvg || 0);
        // fps needs two answers inside the window: right after a start or an outage, only ms
        text = fps > 0 ? `Reading ${fps.toFixed(1)} frames a second, ${ms} ms each` : `Reading frames, ${ms} ms each`;
      }
    }
    statusDot.className = `dot ${tone}`;
    statusText.textContent = text;
  }

  function fpsNow() {
    const now = performance.now();
    while (done.length && now - done[0] > FPS_WINDOW_MS) done.shift();
    if (done.length < 2) return 0;
    const span = (done[done.length - 1] - done[0]) / 1000;
    return span > 0 ? (done.length - 1) / span : 0;
  }

  // ---- timers that cleanup can cancel ----

  function sleep(ms) {
    return new Promise(resolve => {
      const entry = { resolve };
      entry.timer = setTimeout(() => { sleepers.delete(entry); resolve(); }, ms);
      sleepers.add(entry);
    });
  }

  function whenVisible() {
    return new Promise(resolve => {
      const entry = { resolve, timer: null };
      sleepers.add(entry);
    });
  }

  function wakeAll() {
    for (const s of sleepers) { clearTimeout(s.timer); s.resolve(); }
    sleepers.clear();
  }

  // ---- camera ----

  function constraints() {
    const video = { width: { ideal: 1280 }, height: { ideal: 720 } };
    if (chosenId) video.deviceId = { exact: chosenId };
    else video.facingMode = { ideal: 'environment' }; // a phone's back camera faces the cars
    return { audio: false, video };
  }

  // Ends the send loop and the camera, keeping the log. start() and stop() both use it.
  function halt() {
    runToken += 1;
    if (controller) controller.abort();
    controller = null;
    wakeAll();
    stopStream(stream);
    stream = null;
    video.srcObject = null;
  }

  async function start() {
    if (!secure) { setState('error', COPY.insecure); return; }
    halt();
    const token = runToken;
    setState('starting');
    let s;
    try {
      s = await media.getUserMedia(constraints());
    } catch (err) {
      if (token !== runToken || disposed) return;
      if (err && err.name === 'OverconstrainedError' && chosenId) {
        chosenId = ''; // the remembered camera is gone: fall back to the default one
        writeStored('');
        start();
        return;
      }
      // Some browsers report a blocked camera as a generic failure; the permission says which.
      setState('error', permStatus && permStatus.state === 'denied' ? COPY.blocked : cameraError(err));
      refreshDevices();
      return;
    }
    if (token !== runToken || disposed) { stopStream(s); return; }
    stream = s;
    const track = s.getVideoTracks()[0];
    if (track) track.addEventListener('ended', () => { if (stream === s) stop(COPY.ended); });
    video.srcObject = s;
    try { await video.play(); } catch { /* autoplay of a muted stream is allowed; a stop may interrupt it */ }
    if (token !== runToken || disposed) return;
    serverError = '';
    waiting = true;
    done.length = 0;
    msAvg = null;
    setState('running');
    refreshDevices();
    run(token);
  }

  function stop(why) {
    halt();
    inView = [];
    lastSent = null;
    drawOverlay();
    renderReadout();
    setState(why ? 'error' : 'idle', why);
  }

  function onToggle() {
    if (state === 'running' || state === 'starting') stop(); // stopping mid-start cancels it
    else start();
  }

  function onPick() {
    chosenId = select.value;
    writeStored(chosenId);
    if (state === 'running') start(); // switch cameras; the session and its log carry on
  }

  async function refreshDevices() {
    if (!media || typeof media.enumerateDevices !== 'function') return;
    let list = [];
    try { list = (await media.enumerateDevices()).filter(d => d.kind === 'videoinput'); } catch { list = []; }
    if (disposed) return;
    const track = stream && stream.getVideoTracks()[0];
    const settings = track && typeof track.getSettings === 'function' ? track.getSettings() : {};
    const active = settings.deviceId || chosenId;
    const known = list.filter(d => d.deviceId);
    if (!known.length) {
      // Before permission the browser hides camera names and ids.
      select.replaceChildren(h('option', { value: '' }, list.length ? 'Default camera' : 'No camera found'));
      select.value = '';
      select.disabled = true;
      return;
    }
    select.replaceChildren(...known.map((d, i) =>
      h('option', { value: d.deviceId }, d.label || `Camera ${i + 1}`)));
    select.disabled = false;
    if (active && known.some(d => d.deviceId === active)) select.value = active;
  }

  // ---- the send loop ----

  async function grab() {
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) return null;
    const scale = Math.min(1, MAX_WIDTH / vw);
    const w = Math.max(1, Math.round(vw * scale));
    const hgt = Math.max(1, Math.round(vh * scale));
    if (grabCanvas.width !== w) grabCanvas.width = w;
    if (grabCanvas.height !== hgt) grabCanvas.height = hgt;
    const ctx = grabCanvas.getContext('2d');
    ctx.drawImage(video, 0, 0, w, hgt);
    const blob = await new Promise(resolve => grabCanvas.toBlob(resolve, 'image/jpeg', JPEG_QUALITY));
    return blob ? { blob, w, h: hgt } : null;
  }

  async function postFrame(blob, signal) {
    const frame = new File([blob], 'frame.jpg', { type: 'image/jpeg' });
    try {
      return await upload(`/api/live/${encodeURIComponent(session)}`, 'image', frame, { signal });
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      const text = (err && err.message) || 'The reader did not answer';
      throw new Error(/[.!?]$/.test(text) ? text : `${text}.`);
    }
  }

  async function run(token) {
    let backoff = 0;
    while (token === runToken && !disposed) {
      if (document.hidden) {
        paused = true;
        updateStatus(true);
        await whenVisible();
        paused = false;
        updateStatus(true);
        continue;
      }
      if (video.readyState < 2) { await sleep(60); continue; }
      const began = performance.now();
      const frame = await grab();
      if (token !== runToken || disposed) return;
      if (!frame) { await sleep(100); continue; }
      if (document.hidden) continue; // hidden while encoding: this frame never leaves
      let data;
      const mine = new AbortController();
      controller = mine;
      try {
        data = await postFrame(frame.blob, mine.signal);
      } catch (err) {
        if (controller === mine) controller = null;
        if (token !== runToken || disposed) return; // stopped or unmounted: the abort is expected
        serverError = err && err.message ? err.message : 'The reader did not answer.';
        waiting = false;
        updateStatus(true);
        backoff = Math.min(backoff ? backoff * 2 : 1000, 10000);
        await sleep(backoff);
        continue;
      }
      if (controller === mine) controller = null;
      if (token !== runToken || disposed) return;
      backoff = 0;
      serverError = '';
      const firstAnswer = waiting;
      waiting = false;
      handle(data, frame);
      done.push(performance.now());
      const ms = Number(data && data.ms);
      if (Number.isFinite(ms)) msAvg = msAvg === null ? ms : msAvg * 0.8 + ms * 0.2;
      updateStatus(firstAnswer);
      const wait = MIN_GAP_MS - (performance.now() - began);
      if (wait > 0) await sleep(wait);
    }
  }

  function onVisibility() {
    if (!document.hidden) {
      // wake the paused loop (a pending sleep() just runs early, which is harmless)
      wakeAll();
    }
  }

  // ---- one answer ----

  function handle(data, frame) {
    lastSent = { w: frame.w, h: frame.h };
    inView = Array.isArray(data && data.in_view) ? data.in_view : [];
    const fresh = [];
    const handled = new Set(); // an event can be in both lists of one answer (new, then merged into)
    for (const ev of (data && Array.isArray(data.new_events) ? data.new_events : [])) {
      if (!ev || ev.id == null || handled.has(ev.id)) continue;
      handled.add(ev.id);
      if (addToLog(ev, ev.first_seen)) fresh.push(ev);
    }
    // A plate seen again within the revisit gap extends its earlier event instead of creating
    // one: it comes back in updated_events, and goes to the top of the log as seen now.
    for (const ev of (data && Array.isArray(data.updated_events) ? data.updated_events : [])) {
      if (!ev || ev.id == null) continue;
      if (handled.has(ev.id)) { // logged just now: keep its latest details only
        if (events.has(ev.id)) { events.set(ev.id, ev); rerenderRow(ev.id); }
        continue;
      }
      handled.add(ev.id);
      if (revisit(ev)) fresh.push(ev);
    }
    announce(fresh);
    renderReadout(); // first: the overlay marks the readout's plate with a heavier box
    drawOverlay();
  }

  function announce(list) {
    if (!list.length) return;
    announcer.textContent = list.length === 1
      ? `Read ${list[0].display || list[0].plate}, ${listText(list[0].match_kind, list[0].display)}.`
      : `Read ${list.length} plates: ${list.map(e => e.display || e.plate).join(', ')}.`;
  }

  // ---- overlay ----

  function tokens() {
    const cs = getComputedStyle(root);
    const read = (name, fallback) => (cs.getPropertyValue(name) || '').trim() || fallback;
    return {
      sure: read('--amber-fill', '#f2b33d'),
      sureInk: read('--amber-ink', '#1a1405'),
      pending: read('--fog', '#8e99a8'),
      pendingInk: read('--road', '#1a2029'),
      // the chip's red "unsure" tick, darkened to stay readable on the amber and grey labels
      unsure: darken(read('--stop', '#ef5b5f'), 0.5),
      halo: read('--emboss', 'rgba(0, 0, 0, .45)'), // keeps a box visible on a bright scene
    };
  }

  /** Lane-marking ticks under a label's characters, as the plate chip draws them: sure
   *  characters join into one solid line, "look again" ones are dashed, unsure ones red. */
  function drawTicks(ctx, t, text, x, y, ink, unsureInk) {
    const glyphs = glyphsOf(text, t.read, t.chars, t.match);
    let k = 0;
    let at = x;
    for (const ch of text) {
      const w = ctx.measureText(ch).width;
      if (ch !== '-' && ch !== ' ') {
        const kind = glyphs[k] ? tickKind(glyphs[k]) : 'sure';
        k += 1;
        ctx.fillStyle = kind === 'unsure' ? unsureInk : ink;
        if (kind === 'sure') ctx.fillRect(at - 0.5, y, w + 1, 2);
        else {
          const seg = Math.max(1.5, w * 0.34);
          ctx.fillRect(at + w * 0.08, y, seg, 2);
          ctx.fillRect(at + w * 0.92 - seg, y, seg, 2);
        }
      }
      at += w;
    }
  }

  function drawOverlay() {
    const cw = overlay.clientWidth;
    const ch = overlay.clientHeight;
    const dpr = Math.min(3, window.devicePixelRatio || 1);
    const pw = Math.round(cw * dpr);
    const ph = Math.round(ch * dpr);
    if (overlay.width !== pw) overlay.width = pw;
    if (overlay.height !== ph) overlay.height = ph;
    const ctx = overlay.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, overlay.width, overlay.height);
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!lastSent || !vw || !vh || !cw || !ch || state !== 'running') return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // The video is letterboxed inside its box (object-fit: contain); boxes are in the
    // pixels of the frame that was sent.
    const fit = Math.min(cw / vw, ch / vh);
    const ox = (cw - vw * fit) / 2;
    const oy = (ch - vh * fit) / 2;
    const sx = (vw * fit) / lastSent.w;
    const sy = (vh * fit) / lastSent.h;
    const c = tokens();
    const fontPx = cw < 520 ? 11 : 14; // a phone-sized stage gets smaller labels
    const textH = fontPx + 6;
    const lh = textH + 4; // and a row for the confidence ticks
    ctx.font = `600 ${fontPx}px "Barlow Condensed", "Arial Narrow", sans-serif`;
    ctx.textBaseline = 'middle';

    const items = [];
    for (const t of inView) {
      if (!Array.isArray(t.box) || t.box.length < 4) continue;
      const sure = !!t.confirmed;
      items.push({
        t, sure,
        x: ox + t.box[0] * sx, y: oy + t.box[1] * sy,
        w: (t.box[2] - t.box[0]) * sx, h: (t.box[3] - t.box[1]) * sy,
        line: sure && readoutTrack === t.track ? 4 : sure ? 3 : 2,
      });
    }

    // Boxes: pending first, so confirmed ones sit on top. Solid means sure, dashed means
    // still reading, like the plate chip's lane markings.
    for (const b of [...items].sort((a, z) => Number(a.sure) - Number(z.sure))) {
      ctx.setLineDash(b.sure ? [] : [6, 4]);
      ctx.lineWidth = b.line + 2;
      ctx.strokeStyle = c.halo;
      ctx.strokeRect(b.x, b.y, b.w, b.h);
      ctx.lineWidth = b.line;
      ctx.strokeStyle = b.sure ? c.sure : c.pending;
      ctx.strokeRect(b.x, b.y, b.w, b.h);
    }
    ctx.setLineDash([]);

    // Labels: the readout's plate first, then confirmed by confidence, then pending. A label
    // goes above its box, else below; if both spots overlap a label already drawn, it is
    // left out (the box stays, and the log and readout carry the text).
    const rank = b => (b.line === 4 ? 2 : b.sure ? 1 : 0);
    const placed = [];
    const hits = r => placed.some(q => r.x < q.x + q.w && q.x < r.x + r.w && r.y < q.y + q.h && q.y < r.y + r.h);
    for (const b of [...items].sort((a, z) => rank(z) - rank(a) || (z.t.confidence || 0) - (a.t.confidence || 0))) {
      const text = String(b.t.display || b.t.plate || '').trim();
      if (!text) continue;
      const lw = ctx.measureText(text).width + 10;
      const lx = Math.max(0, Math.min(b.x - b.line / 2, cw - lw));
      const spots = [b.y - lh - b.line / 2 - 2, b.y + b.h + b.line / 2 + 2]
        .filter(y => y >= 0 && y + lh <= ch)
        .map(y => ({ x: lx, y, w: lw, h: lh }));
      const spot = spots.find(r => !hits(r));
      if (!spot) continue;
      placed.push(spot);
      ctx.fillStyle = b.sure ? c.sure : c.pending;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(spot.x, spot.y, spot.w, spot.h, 4); else ctx.rect(spot.x, spot.y, spot.w, spot.h);
      ctx.fill();
      ctx.fillStyle = b.sure ? c.sureInk : c.pendingInk;
      ctx.fillText(text, spot.x + 5, spot.y + textH / 2 + 1);
      drawTicks(ctx, b.t, text, spot.x + 5, spot.y + textH - 1, b.sure ? c.sureInk : c.pendingInk, c.unsure);
    }
  }

  // ---- readout ----

  function pickReadout() {
    const sure = inView.filter(t => t.confirmed);
    if (!sure.length) return null;
    let best = sure[0];
    for (const t of sure) if ((t.confidence || 0) > (best.confidence || 0)) best = t;
    const current = sure.find(t => t.track === readoutTrack);
    // Hold the current plate unless another is clearly surer, so the readout does not flicker.
    if (current && (best.confidence || 0) - (current.confidence || 0) < STICKY_MARGIN) return current;
    return best;
  }

  function renderReadout() {
    const top = state === 'running' ? pickReadout() : null;
    readoutTrack = top ? top.track : null;
    const sure = inView.filter(t => t.confirmed).length;
    const reading = inView.length - sure;

    let count = '';
    if (state === 'running' && inView.length) {
      const parts = [];
      if (sure) parts.push(`${sure} ${sure === 1 ? 'plate' : 'plates'}`);
      if (reading) parts.push(sure ? `${reading} still reading` : `Reading ${reading} ${reading === 1 ? 'plate' : 'plates'}`);
      count = parts.join(', ');
    }
    readoutCount.textContent = count;

    if (!top) {
      const text = state !== 'running' ? 'Plates appear here while the camera runs.'
        : reading ? 'A plate shows here once it is confirmed.' : 'No plate in view.';
      const sig = `none|${text}`;
      if (sig !== readoutSig) {
        readoutSig = sig;
        dwellEl = null;
        readoutBody.replaceChildren(h('p', { class: 'readout-empty' }, text));
      }
      return;
    }

    const ev = top.event_id != null ? events.get(top.event_id) : null;
    const al = top.event_id != null ? alerts.get(top.event_id) || [] : [];
    const dwell = fmtDuration(top.dwell) || '0 s';
    const display = top.display || top.plate;
    // Rebuilt when a tick changes kind, not on every small change in the vote.
    const ticks = glyphsOf(display, top.read, top.chars, top.match).map(tickKind).join('');
    const sig = [top.track, top.display, top.plate, top.read, ticks, top.match, top.special_code,
      ev ? `${ev.id}:${ev.display}:${ev.vehicle_type}:${ev.vehicle_color}` : '-', al.map(a => a.text).join('/')].join('|');
    if (sig === readoutSig && dwellEl) {
      if (dwellEl.textContent !== dwell) dwellEl.textContent = dwell;
      return;
    }
    readoutSig = sig;
    dwellEl = h('span', { class: 'tabular' }, dwell);
    const facts = [];
    if (readDiffers(display, top.read)) facts.push(['Read as', h('span', { class: 'readout-read' }, likeDisplay(top.read, display))]);
    if (top.special_code) facts.push(['Special code', top.special_code]);
    if (ev) facts.push(['Vehicle', vehicleNode(ev)]);
    facts.push(['In view for', dwellEl]);
    readoutBody.replaceChildren(
      readChip({ display, read: top.read, chars: top.chars, match: top.match, size: 'lg', href: plateHref(top.plate) }),
      h('div', { class: 'readout-facts' },
        h('div', { class: 'readout-badges' }, listBadge(top.match, display), alertBadges(al)),
        pairs(facts)));
  }

  // ---- log ----

  function rowKids(ev) {
    const display = ev.display || ev.plate;
    const ts = seenAt.get(ev.id) ?? ev.first_seen;
    const when = Number(ts);
    const iso = Number.isFinite(when) ? new Date(when < 1e12 ? when * 1000 : when).toISOString() : null;
    return [
      ev.crop_url
        ? h('img', { class: 'log-crop', src: ev.crop_url, alt: '', width: 88, height: 44, loading: 'lazy', decoding: 'async' })
        : h('span', { class: 'log-crop none' }, 'No image'),
      h('div', { class: 'log-chip' },
        readChip({
          display, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected, size: 'sm',
          href: plateHref(ev.plate),
        })),
      h('time', { class: 'log-time', datetime: iso }, fmtTime(ts)),
      h('div', { class: 'log-badges' }, listBadge(ev.match_kind, display), alertBadges(alerts.get(ev.id))),
    ];
  }

  // `when` is the moment this session saw the plate: a new event's first sighting, or
  // for a revisit (an earlier event extended) its latest one.
  function addToLog(ev, when) {
    if (events.has(ev.id)) return false;
    events.set(ev.id, ev);
    seenAt.set(ev.id, when ?? ev.first_seen);
    const li = h('li', { class: 'log-item arrive', 'data-event': ev.id }, rowKids(ev));
    rows.set(ev.id, li);
    logged += 1;
    logList.prepend(li);
    while (logList.children.length > LOG_LIMIT) {
      const last = logList.lastElementChild;
      const id = Number(last.dataset.event);
      rows.delete(id);
      events.delete(id);
      seenAt.delete(id);
      last.remove();
    }
    updateLogCount();
    return true;
  }

  /** A revisit: a plate already in the log (it left and came back) moves to the top with
   *  its new time; one this session had not logged yet (it was seen shortly before the page
   *  opened) is added. True when the log changed. */
  function revisit(ev) {
    if (!events.has(ev.id)) return addToLog(ev, ev.last_seen);
    const when = ev.last_seen ?? seenAt.get(ev.id);
    events.set(ev.id, ev);
    seenAt.set(ev.id, when);
    const li = rows.get(ev.id);
    if (!li) return false;
    li.replaceChildren(...rowKids(ev));
    if (logList.firstElementChild !== li) {
      li.classList.remove('arrive');
      void li.offsetWidth; // restart the arrival slide for its new place
      li.classList.add('arrive');
      logList.prepend(li);
    }
    return true;
  }

  function rerenderRow(id) {
    const li = rows.get(id);
    const ev = events.get(id);
    if (li && ev) li.replaceChildren(...rowKids(ev));
  }

  function updateLogCount() {
    const n = logged;
    logCount.textContent = n ? `${n} ${n === 1 ? 'plate' : 'plates'}` : '';
    logEmpty.hidden = n > 0;
    logList.hidden = n === 0;
  }

  function clearLog() {
    events.clear();
    seenAt.clear();
    logged = 0;
    rows.clear();
    alerts.clear();
    logList.replaceChildren();
    updateLogCount();
    readoutSig = '';
    renderReadout();
  }

  // ---- bus ----

  const offAlert = bus.on('alert', payload => {
    const ev = payload && payload.event;
    if (!ev || ev.id == null || payload.test) return;
    if (!events.has(ev.id) && ev.source !== 'live') return; // another camera's plate
    const list = alerts.get(ev.id) || [];
    const text = alertText(payload);
    if (list.some(a => a.text === text)) return;
    list.push({ text, tone: payload.reason === 'watchlist-possible' ? 'amber' : 'stop' }); // a lookalike: amber
    alerts.set(ev.id, list);
    if (alerts.size > LOG_LIMIT * 2) alerts.delete(alerts.keys().next().value);
    rerenderRow(ev.id);
    renderReadout();
  });

  const offUpdate = bus.on('event.update', payload => {
    const ev = payload && payload.event;
    if (!ev || !events.has(ev.id)) return;
    const old = events.get(ev.id);
    events.set(ev.id, ev);
    if (old.display !== ev.display || old.match_kind !== ev.match_kind || old.crop_url !== ev.crop_url
      || old.corrected !== ev.corrected) rerenderRow(ev.id);
    renderReadout();
  });

  const offCleared = bus.on('data.cleared', clearLog);

  // ---- wiring ----

  const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(() => drawOverlay()) : null;
  if (ro) ro.observe(stage);
  const onMeta = () => {
    if (video.videoWidth && video.videoHeight) stage.style.setProperty('--ar', `${video.videoWidth} / ${video.videoHeight}`);
    drawOverlay();
  };
  video.addEventListener('loadedmetadata', onMeta);
  video.addEventListener('resize', onMeta);
  document.addEventListener('visibilitychange', onVisibility);
  const onDeviceChange = () => refreshDevices();
  if (media && typeof media.addEventListener === 'function') media.addEventListener('devicechange', onDeviceChange);

  if (!secure) setState('error', COPY.insecure);
  else {
    setState('idle');
    refreshDevices();
    // Tell a blocked camera up front, and clear that message once it is allowed again.
    if (navigator.permissions && typeof navigator.permissions.query === 'function') {
      navigator.permissions.query({ name: 'camera' }).then(p => {
        if (disposed) return;
        permStatus = p;
        const apply = () => {
          if (disposed) return;
          if (p.state === 'denied' && state === 'idle') setState('error', COPY.blocked);
          else if (p.state !== 'denied' && state === 'error' && errorText === COPY.blocked) {
            setState('idle');
            refreshDevices();
          }
        };
        p.onchange = apply;
        apply();
      }).catch(() => { /* this browser cannot query camera permission; starting will tell */ });
    }
  }
  updateLogCount();
  renderReadout();

  return () => {
    disposed = true;
    halt();
    video.pause();
    video.removeEventListener('loadedmetadata', onMeta);
    video.removeEventListener('resize', onMeta);
    document.removeEventListener('visibilitychange', onVisibility);
    if (media && typeof media.removeEventListener === 'function') media.removeEventListener('devicechange', onDeviceChange);
    if (ro) ro.disconnect();
    if (permStatus) permStatus.onchange = null;
    offAlert();
    offUpdate();
    offCleared();
    // release the canvases' backing stores
    grabCanvas.width = 0;
    grabCanvas.height = 0;
    overlay.width = 0;
    overlay.height = 0;
  };
}
