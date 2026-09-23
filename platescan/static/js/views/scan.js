// Scan: drop photos (one or a batch) or a video and see every plate read, with the saved
// crop next to each read so it can be checked, plus vehicle, region, list status, lookalike
// candidates, and actions (copy, correct, watch, open history).
import { get, send, upload } from '../api.js';
import { bus, setTitle } from '../app.js';
import {
  btn, dialog, fmtDuration, fmtTime, h, icon, isTyping, modKey, pairs, pct, plateChip, swatch, toast, uid,
} from '../ui.js';

const MAX_SIDE = 2000; // photos are scaled down to this before upload
const JPEG_Q = 0.9;
const POLL_MS = 1000; // the open video job
const LIST_POLL_MS = 3000; // recent videos, while any of them is still being read
const RECENT_SHOWN = 5;
const CROP_W = 120;
const ACTIVE = new Set(['queued', 'running']);
const VIDEO_EXT = /\.(mp4|m4v|mov|avi|mkv|webm|mpe?g|wmv|3gp)$/i;
const IMAGE_EXT = /\.(jpe?g|png|webp|gif|bmp|tiff?|heic|heif|avif)$/i;
const REASONS = { watchlist: 'On your watchlist', 'watchlist-possible': 'Possible match', unlisted: 'Not on your list' };
const COUNT_WORDS = ['no', 'one', 'two', 'three'];

// The server stops vehicle lookups for the session after a refusal: say so once.
let lookupWarned = false;

const cap = s => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '');
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const cleanKey = s => String(s || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
const errText = err => (err && err.message ? err.message : String(err));
const isAbort = err => Boolean(err) && err.name === 'AbortError';

function fmtTs(seconds) {
  const t = Math.max(0, Math.floor(Number(seconds) || 0));
  const pad = n => String(n).padStart(2, '0');
  const hr = Math.floor(t / 3600);
  const min = Math.floor((t % 3600) / 60);
  return hr ? `${hr}:${pad(min)}:${pad(t % 60)}` : `${pad(min)}:${pad(t % 60)}`;
}

function fmtMs(ms) {
  const v = Number(ms);
  if (!Number.isFinite(v)) return '';
  return v < 1000 ? `${Math.round(v)} ms` : `${(v / 1000).toFixed(1)} s`;
}

function isVideo(f) { return (f.type || '').startsWith('video/') || VIDEO_EXT.test(f.name || ''); }
function isImage(f) { return (f.type || '').startsWith('image/') || IMAGE_EXT.test(f.name || ''); }

/** Scale a photo to at most MAX_SIDE px and re-encode it as JPEG, so the pixels shown here
 *  are exactly the pixels the server read (EXIF rotation applied, boxes line up). */
async function preparePhoto(file) {
  let bmp;
  try {
    bmp = await createImageBitmap(file);
  } catch {
    return { blob: file, previewable: false }; // not decodable here: the server says why
  }
  try {
    const scale = Math.min(1, MAX_SIDE / Math.max(bmp.width, bmp.height));
    const w = Math.max(1, Math.round(bmp.width * scale));
    const ht = Math.max(1, Math.round(bmp.height * scale));
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = ht;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; // transparent PNG areas become white, not black
    ctx.fillRect(0, 0, w, ht);
    ctx.drawImage(bmp, 0, 0, w, ht);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', JPEG_Q));
    if (!blob) return { blob: file, previewable: false };
    const base = (file.name || 'photo').replace(/\.[^.]+$/, '') || 'photo';
    return { blob: new File([blob], `${base}.jpg`, { type: 'image/jpeg' }), previewable: true };
  } finally {
    bmp.close();
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch { /* permission denied or no async clipboard: fall back to a selection copy */ }
  const ta = h('textarea', { readonly: true, 'aria-hidden': 'true', class: 'scan-copy-buffer' });
  ta.value = text;
  document.body.append(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  if (!ok) throw new Error('The browser did not allow copying. Select the plate text and copy it by hand.');
}

function differs(distance) {
  const d = Number(distance) || 1;
  const word = COUNT_WORDS[d] || String(d);
  return d === 1 ? `${word} character differs` : `${word} characters differ`;
}

// ---- reads: one plate in a photo, as the rows show it --------------------------------

/** A scan result plate -> the row model. */
function readFromScan(p, n) {
  const r = p.record;
  return {
    n,
    eventId: p.event_id ?? null,
    plate: p.plate,
    display: p.display || p.plate || p.text,
    text: p.text,
    chars: p.chars || [],
    confidence: p.confidence,
    box: p.box,
    region: p.region,
    regionName: p.region_name,
    country: p.country,
    countryConf: p.country_conf,
    vehicle: p.vehicle ? { kind: p.vehicle.kind, color: p.vehicle.color, rgb: p.vehicle.rgb } : null,
    lookup: p.lookup || null,
    list: r ? { kind: r.match, plate: r.plate, code: r.special_code, id: r.record_id, distance: r.distance } : null,
    alerts: (p.alerts || []).map(a => ({ id: a.id, reason: a.reason, label: a.label })),
    candidates: (p.candidates || []).slice(0, 3),
    corrected: false,
    original: null,
    cropUrl: p.crop_url || null, // the saved images (null when the photo was not saved)
    frameUrl: p.frame_url || null,
  };
}

/** Fold a stored event (after a correction, or an update from elsewhere) into a row model. */
function applyEvent(read, ev) {
  const changed = cleanKey(ev.plate) !== cleanKey(read.plate);
  read.plate = ev.plate;
  read.display = ev.display || ev.plate;
  read.region = ev.region;
  read.regionName = ev.region_name || null;
  read.list = ev.match_kind
    ? { kind: ev.match_kind, plate: ev.display, code: ev.special_code, id: ev.record_id, distance: 1 }
    : null;
  read.corrected = Boolean(ev.corrected);
  read.original = ev.original || null;
  if (read.corrected) {
    read.chars = []; // a person typed it: every character is sure
    read.candidates = [];
  }
  if (ev.crop_url) read.cropUrl = ev.crop_url;
  if (ev.frame_url) read.frameUrl = ev.frame_url;
  return changed;
}

function vehicleText(kind, color) {
  if (!kind && !color) return null;
  if (!color) return cap(kind);
  return `${cap(color)} ${kind || 'vehicle'}`;
}

function vehicleNode({ kind, color, rgb, lookup }) {
  const text = vehicleText(kind, color);
  const model = lookup && (lookup.make || lookup.model)
    ? [lookup.year, lookup.make, lookup.model].filter(Boolean).join(' ') : null;
  if (!text && !model) return h('span', { class: 'muted' }, 'Vehicle not identified');
  return h('span', { class: 'veh' },
    model ? h('span', { class: 'veh-model' }, model) : null,
    text ? h('span', { class: 'veh-line' },
      color ? swatch(rgb, color) : null, // the measured paint when known, else the named tone
      h('span', null, text),
      color ? h('span', { class: 'est', title: 'The colour is estimated from the paint beside the plate.' }, '(estimated)') : null)
      : null);
}

function listNodes(list, readText) {
  if (!list || !list.kind) return [h('span', { class: 'badge fog' }, 'Not on your list')];
  if (list.kind === 'exact') {
    return [
      h('span', { class: 'badge go' }, icon('check'), 'On your list'),
      pairs([list.code && ['Special code', list.code], list.id && ['Record', list.id]]),
    ];
  }
  return [
    h('span', { class: 'badge amber' }, `Matched to ${list.plate}`),
    h('p', { class: 'small muted' }, `Read as ${readText}; ${differs(list.distance)}.`),
  ];
}

function alertNodes(alerts) {
  const out = [];
  for (const a of alerts) {
    const label = a.label || REASONS[a.reason] || 'Plate alert';
    out.push(h('span', { class: 'badge stop' }, icon('bell'), label));
    if (a.reason === 'watchlist-possible' && a.label) out.push(h('span', { class: 'badge amber' }, 'Possible match'));
  }
  return out;
}

// ---- the view ------------------------------------------------------------------------

export function mount(root) {
  setTitle('Scan');

  let disposed = false;
  const offs = []; // cleanup functions
  const timers = new Set();
  const objectUrls = new Set();
  const dialogs = new Set();
  // Every request carries this signal: leaving the page stops uploads and polls in flight.
  const life = new AbortController();
  const signal = life.signal;

  const later = (fn, ms) => {
    const t = setTimeout(() => { timers.delete(t); if (!disposed) fn(); }, ms);
    timers.add(t);
    return t;
  };
  const cancel = t => { if (t) { clearTimeout(t); timers.delete(t); } };
  const listen = (target, type, fn, opts) => {
    target.addEventListener(type, fn, opts);
    offs.push(() => target.removeEventListener(type, fn, opts));
  };
  const openDialog = opts => {
    const d = dialog({ ...opts, onClose: () => dialogs.delete(d) });
    dialogs.add(d);
    return d;
  };

  // State. `sel` is what the stage shows: {kind: 'photo', item} or {kind: 'video', v}.
  const photos = [];
  const vids = new Map(); // key -> video model
  let sel = null;
  let autoSelect = true;
  let queueRunning = false;
  let videoQueue = Promise.resolve();
  let prepChain = Promise.resolve();
  let showAllVideos = false;
  let hover = null; // highlighted read number (hover or focus)
  let pinned = null; // read number picked by clicking its box
  let pollTimer = null;
  let pollToken = 0;
  let listTimer = null;
  let dragDepth = 0;

  // ---- intake ------------------------------------------------------------------------
  const photoInput = h('input', {
    type: 'file', accept: 'image/*', multiple: true, hidden: true, tabindex: '-1', 'aria-hidden': 'true',
    onChange: () => { takeFiles([...photoInput.files], 'photo'); photoInput.value = ''; },
  });
  const videoInput = h('input', {
    type: 'file', accept: 'video/*', hidden: true, tabindex: '-1', 'aria-hidden': 'true',
    onChange: () => { takeFiles([...videoInput.files], 'video'); videoInput.value = ''; },
  });
  const dropTitle = h('h2', { class: 'drop-title' }, 'Drop photos or a video');
  const dropBody = h('p', { class: 'drop-body' },
    'Plates are read on this Mac. Photos are saved to your history with the plate crop; nothing leaves the computer.');
  const dropHint = h('p', { class: 'drop-hint' }, 'You can also paste a photo with ', h('kbd', null, `${modKey}V`), '.');
  const drop = h('section', { class: 'empty scan-drop', 'aria-labelledby': 'scan-drop-title' },
    h('span', { class: 'empty-icon', 'aria-hidden': 'true' }, icon('upload')),
    h('div', { class: 'drop-text' }, dropTitle, dropBody, dropHint),
    h('div', { class: 'actions' },
      btn({ label: 'Choose photos', kind: 'primary', icon: 'upload', fn: () => photoInput.click(), attrs: { 'data-action': 'choose-photos' } }),
      btn({ label: 'Choose a video', icon: 'video', fn: () => videoInput.click(), attrs: { 'data-action': 'choose-video' } })),
    photoInput, videoInput);
  dropTitle.id = 'scan-drop-title';

  // ---- batch strip -------------------------------------------------------------------
  const batchSummary = h('p', { class: 'batch-sum', 'aria-live': 'polite' });
  const strip = h('ol', { class: 'strip' });
  const batch = h('section', { class: 'scan-batch', 'aria-label': 'Photos in this session', hidden: true },
    h('div', { class: 'batch-head' }, h('h2', null, 'Photos'), batchSummary), strip);

  // ---- stage and recent videos -------------------------------------------------------
  const stage = h('section', { class: 'scan-stage', 'aria-label': 'Selected photo or video', hidden: true });
  const recentList = h('ul', { class: 'recent-list' });
  const recentNote = h('p', { class: 'small muted recent-note', hidden: true });
  const recentMore = h('button', {
    type: 'button', class: 'btn sm ghost', hidden: true,
    onClick: () => { showAllVideos = !showAllVideos; renderRecent(); },
  });
  const recent = h('section', { class: 'scan-recent', 'aria-labelledby': 'scan-recent-title', hidden: true },
    h('div', { class: 'recent-head' }, h('h2', { id: 'scan-recent-title' }, 'Recent videos'), recentMore),
    recentNote, recentList);

  const view = h('div', { class: 'v-scan' }, drop, batch, stage, recent);
  root.append(view);

  function setWorking() {
    const working = photos.length > 0 || sel !== null;
    view.classList.toggle('is-working', working);
    drop.classList.toggle('is-compact', working);
    dropBody.hidden = working;
    dropTitle.textContent = dragDepth > 0 ? 'Drop to read the plates' : 'Drop photos or a video';
  }

  // Everything that arrives: the two buttons, a drop anywhere on the page, a paste.
  function takeFiles(files, hint) {
    const imgs = [];
    const clips = [];
    for (const f of files) {
      // A chooser already filtered by type; a drop can bring anything.
      if (hint === 'photo' || (!hint && !isVideo(f) && isImage(f))) imgs.push(f);
      else if (hint === 'video' || isVideo(f)) clips.push(f);
      else toast(`${f.name || 'That file'} is not a photo or a video.`, { kind: 'error' });
    }
    if (imgs.length) addPhotos(imgs);
    for (const f of clips) videoQueue = videoQueue.then(() => (disposed ? null : uploadVideo(f)));
  }

  // ---- photos ------------------------------------------------------------------------
  function addPhotos(files) {
    autoSelect = true;
    const added = files.map(file => {
      const item = {
        key: uid('photo'), file, name: file.name && file.name !== 'image.png' ? file.name : 'Pasted photo',
        status: 'queued', blob: null, url: null, prepared: null, result: null, reads: [], error: null, el: null, thumb: null,
      };
      item.el = stripItem(item);
      updateItem(item);
      photos.push(item);
      strip.append(item.el);
      prepare(item); // scale every photo now: thumbnails show at once, reads wait their turn
      return item;
    });
    batch.hidden = false;
    select({ kind: 'photo', item: added[0] });
    strip.scrollLeft = strip.scrollWidth;
    updateSummary();
    setWorking();
    pump();
  }

  // One photo at a time, so a batch of large photos never holds several full decodes.
  function prepare(item) {
    if (!item.prepared) {
      item.prepared = prepChain = prepChain.then(async () => {
        if (disposed) return;
        let prep;
        try {
          prep = await preparePhoto(item.file);
        } catch {
          prep = { blob: item.file, previewable: false };
        }
        if (disposed) return;
        item.blob = prep.blob;
        if (prep.previewable) {
          item.url = URL.createObjectURL(prep.blob);
          objectUrls.add(item.url);
        }
        updateItem(item);
        if (isSelected(item) && !item.result) renderStage();
      });
    }
    return item.prepared;
  }

  async function pump() {
    if (queueRunning) return;
    queueRunning = true;
    try {
      let item;
      while (!disposed && (item = photos.find(p => p.status === 'queued'))) await scanPhoto(item);
    } finally {
      queueRunning = false;
    }
  }

  async function scanPhoto(item) {
    item.status = 'reading';
    item.error = null;
    updateItem(item);
    try {
      await prepare(item);
      if (disposed) return;
      const res = await upload('/api/scan', 'image', item.blob, { params: { save: 'true' }, signal });
      if (disposed) return;
      const plates = [...(res.plates || [])].sort((a, b) => (a.box?.[0] ?? 0) - (b.box?.[0] ?? 0));
      item.reads = plates.map((p, i) => readFromScan(p, i + 1));
      item.result = { ms: res.ms, width: res.width, height: res.height };
      item.status = 'done';
      if (res.lookup_error && !lookupWarned) {
        lookupWarned = true;
        toast(`Vehicle lookup is off: ${res.lookup_error}`, { kind: 'info' });
      }
    } catch (err) {
      if (disposed || isAbort(err)) return;
      item.status = 'failed';
      item.error = errText(err);
      // Worth another try only when the server was unreachable or failed itself; a photo it
      // refused (cannot decode, too large) would be refused again.
      item.retry = !err || !err.status || err.status >= 500;
      toast(`${item.name}: ${item.error}`, { kind: 'error' });
    }
    updateItem(item);
    updateSummary();
    if (autoSelect) select({ kind: 'photo', item }, { auto: true });
    else if (isSelected(item)) renderStage();
  }

  function stripItem(item) {
    const b = h('button', {
      type: 'button', class: 'strip-item', 'aria-pressed': false,
      onClick: () => { autoSelect = false; select({ kind: 'photo', item }); },
    });
    return h('li', null, b);
  }

  function itemStatus(item) {
    if (item.status === 'queued') return { text: 'Waiting', tone: 'fog' };
    if (item.status === 'reading') return { text: 'Reading…', tone: 'busy' };
    if (item.status === 'failed') return { text: item.error || 'Not read', tone: 'stop' };
    const n = item.reads.length;
    return { text: n ? plural(n, 'plate', 'plates') : 'No plate', tone: n ? 'ink' : 'fog' };
  }

  function updateItem(item) {
    const b = item.el.firstElementChild;
    const st = itemStatus(item);
    const alerts = item.reads.reduce((s, r) => s + r.alerts.length, 0);
    // The thumbnail node is kept once made, so status updates do not flash it.
    const picture = pictureOf(item);
    if (picture) {
      if (!item.thumb || item.thumb.tagName !== 'IMG') item.thumb = h('img', { class: 'strip-thumb', src: picture, alt: '', decoding: 'async' });
    } else {
      const failed = item.status === 'failed';
      item.thumb = h('span', { class: ['strip-thumb none', failed ? 'failed' : null], 'aria-hidden': 'true' }, icon(failed ? 'x' : 'scan'));
    }
    b.replaceChildren(...[
      item.thumb,
      h('span', { class: 'strip-name' }, item.name),
      h('span', { class: `strip-status ${st.tone}`, title: st.text },
        st.tone === 'busy' ? h('span', { class: 'spinner', 'aria-hidden': 'true' }) : null,
        h('span', { class: 'strip-status-text' }, st.text)),
      alerts ? h('span', { class: 'strip-alert' }, icon('bell'), plural(alerts, 'alert', 'alerts')) : null,
    ].filter(Boolean));
    b.setAttribute('aria-label', `${item.name}: ${st.text}${alerts ? `, ${plural(alerts, 'alert', 'alerts')}` : ''}`);
  }

  function updateSummary() {
    const total = photos.length;
    const pending = photos.filter(p => p.status === 'queued' || p.status === 'reading').length;
    if (pending) {
      batchSummary.textContent = `Reading ${total - pending + 1} of ${total}`;
      return;
    }
    const plates = photos.reduce((s, p) => s + p.reads.length, 0);
    const failed = photos.filter(p => p.status === 'failed').length;
    batchSummary.textContent = [plural(total, 'photo', 'photos'), plural(plates, 'plate', 'plates'),
      failed ? `${failed} not read` : null].filter(Boolean).join(', ');
  }

  // ---- selection -----------------------------------------------------------------------
  function isSelected(item) { return sel && sel.kind === 'photo' && sel.item === item; }

  function select(next, { auto = false } = {}) {
    if (auto && sel && sel.kind === 'video') return; // never pull the stage away from a video
    sel = next;
    hover = null;
    pinned = null;
    for (const p of photos) p.el.firstElementChild.setAttribute('aria-pressed', String(isSelected(p)));
    renderRecent();
    renderStage();
    if (next.kind === 'video') pollVideo(next.v);
    else stopPoll();
    scheduleListPoll(); // a video still being read keeps its row in Recent videos current
    setWorking();
  }

  // ---- stage: a photo ----------------------------------------------------------------
  let overlay = null; // {item, img, canvas, rowFor: Map(n -> li)}
  let resizeObs = null;

  function renderStage() {
    if (resizeObs) { resizeObs.disconnect(); resizeObs = null; }
    overlay = null;
    const keepFocus = stage.contains(document.activeElement) ? focusKey(document.activeElement) : null;
    stage.replaceChildren();
    stage.hidden = !sel;
    if (!sel) return;
    if (sel.kind === 'photo') stage.append(photoStage(sel.item));
    else stage.append(videoStage(sel.v));
    if (keepFocus) restoreFocus(keepFocus);
  }

  function focusKey(el) {
    const row = el.closest('[data-n]');
    const action = el.closest('[data-action]');
    return row && action ? { n: row.dataset.n, action: action.dataset.action } : null;
  }
  function restoreFocus({ n, action }) {
    const el = stage.querySelector(`[data-n="${n}"] [data-action="${action}"]`);
    if (el) el.focus({ preventScroll: true });
  }

  /** What the stage shows: the photo as scaled here, else the frame the server saved (a
   *  format this browser cannot decode, such as HEIC, still gets its picture and boxes). */
  function pictureOf(item) {
    if (item.url) return item.url;
    const saved = item.reads.find(r => r.frameUrl);
    return saved ? saved.frameUrl : null;
  }

  function photoStage(item) {
    const res = item.result;
    const picture = pictureOf(item);
    const head = h('header', { class: 'stage-head' },
      h('h2', { class: 'stage-title' }, item.name),
      res ? pairs([
        ['Plates', String(item.reads.length)],
        ['Read in', fmtMs(res.ms)],
        ['Size', `${res.width} × ${res.height} px`],
      ]) : null);

    let figure = null;
    if (picture) {
      const img = h('img', {
        class: 'shot-img', src: picture, decoding: 'async',
        alt: item.reads.length ? `${item.name}, with ${plural(item.reads.length, 'numbered plate box', 'numbered plate boxes')}` : item.name,
      });
      const canvas = h('canvas', { class: 'shot-boxes', 'aria-hidden': 'true' });
      const frame = h('div', { class: 'shot-frame' }, img, canvas);
      figure = h('figure', { class: 'shot' }, frame);
      overlay = { item, img, canvas, frame, rowFor: new Map() };
      const ov = overlay;
      img.addEventListener('load', () => drawBoxes(ov));
      resizeObs = new ResizeObserver(() => drawBoxes(ov));
      resizeObs.observe(img);
      frame.addEventListener('pointermove', e => {
        const n = boxAt(ov, e);
        frame.classList.toggle('on-box', n !== null);
        setHover(n, 'box');
      });
      frame.addEventListener('pointerleave', () => { frame.classList.remove('on-box'); setHover(null, 'box'); });
      frame.addEventListener('click', e => {
        const n = boxAt(ov, e);
        pinned = n;
        refreshHighlight();
        if (n !== null) goToRow(n);
      });
    }

    const col = h('div', { class: 'reads-col' }, readsBody(item));
    return h('div', { class: 'stage-photo' }, head,
      h('div', { class: ['stage-grid', figure ? null : 'no-figure'] }, figure, col));
  }

  function readsBody(item) {
    if (item.status === 'queued' || item.status === 'reading') {
      return h('div', { class: 'reads-state', role: 'status' },
        h('span', { class: 'spinner', 'aria-hidden': 'true' }),
        h('p', null, item.status === 'queued' ? 'Waiting for the photos before it.' : 'Reading plates…'));
    }
    if (item.status === 'failed') {
      return h('div', { class: 'reads-state failed', role: 'alert' },
        h('h3', null, 'This photo was not read'),
        h('p', null, item.error),
        item.retry ? h('div', { class: 'actions' }, btn({
          label: 'Scan again', icon: 'scan', fn: () => { item.status = 'queued'; updateItem(item); renderStage(); updateSummary(); pump(); },
        })) : null);
    }
    if (!item.reads.length) {
      return h('div', { class: 'reads-state' },
        h('h3', null, 'No plate found in this photo.'),
        h('p', null, 'Plates smaller than about 40 pixels wide are hard to read: try a closer shot.'));
    }
    const list = h('ol', { class: 'rows reads', 'aria-label': 'Plates in this photo, left to right' },
      item.reads.map(r => readRow(item, r)));
    return list;
  }

  function readRow(item, read) {
    const li = h('li', {
      class: ['read', hover === read.n || pinned === read.n ? 'is-hi' : null], 'data-n': read.n, tabindex: '-1',
      onPointerenter: () => setHover(read.n, 'row'),
      onPointerleave: () => setHover(null, 'row'),
      onFocusin: () => setHover(read.n, 'row'),
      onFocusout: e => { if (!li.contains(e.relatedTarget)) setHover(null, 'row'); },
    });
    const keyLen = cleanKey(read.display).length;
    const chars = Array.isArray(read.chars) && read.chars.length === keyLen ? read.chars : [];
    const facts = [
      ['Vehicle', vehicleNode({ ...(read.vehicle || {}), lookup: read.lookup })],
      read.regionName ? ['Region', `${read.regionName} format`]
        : read.country ? ['Region', h('span', null, read.country,
          read.countryConf ? h('span', { class: 'muted' }, ` ${pct(read.countryConf)} sure`) : null)] : null,
      ['List', h('span', { class: 'list-status' }, listNodes(read.list, read.text))],
      read.alerts.length ? ['Alerts', h('span', { class: 'alert-badges' }, alertNodes(read.alerts))] : null,
    ].filter(Boolean);

    const cands = read.candidates.length ? h('details', { class: 'cands' },
      h('summary', null, icon('chevron-right'), 'Could also be'),
      h('ul', null, read.candidates.map(c => h('li', null,
        plateChip({ display: c.display || c.plate, size: 'sm' }),
        h('span', { class: 'num' }, pct(c.score)),
        c.listed ? h('span', { class: 'badge go' }, 'on your list') : null)))) : null;

    const canEdit = read.eventId != null;
    li.append(
      h('span', { class: 'read-num', 'aria-hidden': 'true' }, String(read.n)),
      cropNode(item, read),
      h('div', { class: 'read-plate' },
        plateChip({ display: read.display, chars, size: 'md', href: `/plates/${encodeURIComponent(read.plate)}` }),
        read.corrected ? h('p', { class: 'small muted' },
          `Corrected by you. Read as ${read.original || read.text}.`) : null),
      h('div', { class: 'read-main' },
        h('dl', { class: 'facts' }, facts.map(([k, v]) => h('div', null, h('dt', null, k), h('dd', null, v)))),
        cands,
        h('div', { class: 'actions read-actions' },
          btn({ label: 'Copy', kind: 'sm', icon: 'copy', fn: () => doCopy(read), attrs: { 'data-action': 'copy' } }),
          btn({
            label: 'Correct', kind: 'sm', icon: 'edit', fn: () => openCorrect(item, read),
            attrs: { 'data-action': 'correct', disabled: !canEdit, title: canEdit ? null : 'This read was not saved, so it cannot be corrected.' },
          }),
          btn({ label: 'Watch', kind: 'sm', icon: 'watch', fn: () => openWatch(read), attrs: { 'data-action': 'watch' } }),
          btn({ label: 'Open history', kind: 'sm ghost', href: `/plates/${encodeURIComponent(read.plate)}`, attrs: { 'data-action': 'history' } }))),
      h('p', { class: 'read-conf' }, h('span', { class: 'num' }, pct(read.confidence)), h('span', null, ' sure')));
    if (overlay && overlay.item === item) overlay.rowFor.set(read.n, li);
    return li;
  }

  function cropNode(item, read) {
    const [x1, y1, x2, y2] = read.box || [0, 0, 4, 1];
    const bw = Math.max(1, x2 - x1);
    const bh = Math.max(1, y2 - y1);
    // The saved crop has 15% padding on each side (pipeline.crop_plate).
    const height = Math.max(24, Math.round(CROP_W * (bh * 1.3 + 4) / (bw * 1.3 + 4)));
    const fallback = () => localCrop(item, read, height);
    if (!read.cropUrl) return fallback();
    const img = h('img', {
      class: 'read-crop', src: read.cropUrl, width: CROP_W, height, decoding: 'async',
      alt: `Saved crop of plate ${read.n}`,
    });
    img.addEventListener('error', () => img.replaceWith(fallback()), { once: true });
    return img;
  }

  // Without a saved crop (images off, or deleted since), cut it from the photo on screen.
  function localCrop(item, read, height) {
    const canvas = h('canvas', { class: 'read-crop', width: CROP_W * 2, height: height * 2, role: 'img', 'aria-label': `Crop of plate ${read.n}` });
    const picture = pictureOf(item);
    if (!picture || !read.box || !item.result) return h('span', { class: 'read-crop none' }, 'No crop');
    const src = new Image();
    src.onload = () => {
      // The box is in the pixels that were read; a saved frame may be smaller than that.
      const k = src.naturalWidth / item.result.width || 1;
      const [x1, y1, x2, y2] = read.box.map(v => v * k);
      const px = (x2 - x1) * 0.15 + 2 * k;
      const py = (y2 - y1) * 0.15 + 2 * k;
      const sx = Math.max(0, x1 - px);
      const sy = Math.max(0, y1 - py);
      const sw = Math.min(src.naturalWidth, x2 + px) - sx;
      const sh = Math.min(src.naturalHeight, y2 + py) - sy;
      canvas.getContext('2d').drawImage(src, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
    };
    src.src = picture;
    return canvas;
  }

  // ---- the box overlay ---------------------------------------------------------------
  function boxAt(ov, e) {
    const res = ov.item.result;
    if (!res || !ov.item.reads.length) return null;
    const r = ov.img.getBoundingClientRect();
    const x = (e.clientX - r.left) * (res.width / r.width);
    const y = (e.clientY - r.top) * (res.height / r.height);
    const slack = 8 * (res.width / r.width); // 8 screen px around each box
    let best = null;
    for (const read of ov.item.reads) {
      const [x1, y1, x2, y2] = read.box;
      if (x >= x1 - slack && x <= x2 + slack && y >= y1 - slack && y <= y2 + slack) {
        const area = (x2 - x1) * (y2 - y1);
        if (!best || area < best.area) best = { n: read.n, area };
      }
    }
    return best ? best.n : null;
  }

  function drawBoxes(ov) {
    if (!ov || ov !== overlay) return;
    const { img, canvas, item } = ov;
    const res = item.result;
    const w = img.clientWidth;
    const ht = img.clientHeight;
    if (!w || !ht) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(ht * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, ht);
    if (!res || !item.reads.length) return;
    const css = getComputedStyle(view);
    const amber = css.getPropertyValue('--amber-fill').trim() || '#f2b33d';
    const ink = css.getPropertyValue('--amber-ink').trim() || '#1a1405';
    const font = css.getPropertyValue('--font-display').trim() || 'sans-serif';
    const sx = w / res.width;
    const sy = ht / res.height;
    const hi = hover ?? pinned;
    ctx.font = `600 15px ${font}`;
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'center';
    const order = [...item.reads].sort((a, b) => (a.n === hi) - (b.n === hi)); // highlighted on top
    for (const read of order) {
      const [x1, y1, x2, y2] = read.box;
      const x = x1 * sx;
      const y = y1 * sy;
      const bw = (x2 - x1) * sx;
      const bh = (y2 - y1) * sy;
      const on = hi === read.n;
      ctx.globalAlpha = hi !== null && !on ? 0.45 : 1;
      if (on) {
        ctx.fillStyle = amber;
        ctx.globalAlpha = 0.22;
        ctx.fillRect(x, y, bw, bh);
        ctx.globalAlpha = 1;
      }
      ctx.lineWidth = 3;
      ctx.strokeStyle = amber;
      ctx.strokeRect(x - 1.5, y - 1.5, bw + 3, bh + 3);
      // the number tag sits on the box's top-left corner, inside the photo
      const label = String(read.n);
      const tw = Math.max(20, ctx.measureText(label).width + 10);
      const th = 20;
      const tx = Math.min(Math.max(0, x - 3), w - tw);
      const ty = y - 3 - th >= 0 ? y - 3 - th : Math.min(ht - th, y + bh + 3);
      ctx.fillStyle = amber;
      ctx.beginPath();
      if (ctx.roundRect) ctx.roundRect(tx, ty, tw, th, 4); else ctx.rect(tx, ty, tw, th);
      ctx.fill();
      ctx.fillStyle = ink;
      ctx.fillText(label, tx + tw / 2, ty + th / 2 + 1);
    }
    ctx.globalAlpha = 1;
  }

  function setHover(n, from) {
    if (from === 'box' && n === null && hover !== null && overlay && overlay.rowFor.get(hover)?.matches(':hover, :focus-within')) return;
    if (hover === n) return;
    hover = n;
    refreshHighlight();
  }

  function refreshHighlight() {
    if (!overlay) return;
    const hi = hover ?? pinned;
    for (const [n, li] of overlay.rowFor) li.classList.toggle('is-hi', n === hi);
    drawBoxes(overlay);
  }

  function goToRow(n) {
    const li = overlay && overlay.rowFor.get(n);
    if (!li) return;
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    li.scrollIntoView({ block: 'nearest', behavior: reduce ? 'auto' : 'smooth' });
    li.focus({ preventScroll: true });
  }

  // ---- row actions -------------------------------------------------------------------
  async function doCopy(read) {
    try {
      await copyText(read.display);
      toast(`Copied ${read.display}`, { kind: 'ok' });
    } catch (err) {
      toast(errText(err), { kind: 'error' });
    }
  }

  function rerenderRead(item, read) {
    if (!isSelected(item) || !overlay) { updateItem(item); return; }
    const old = overlay.rowFor.get(read.n);
    const keep = old && old.contains(document.activeElement) ? focusKey(document.activeElement) : null;
    const next = readRow(item, read);
    if (old) old.replaceWith(next);
    if (keep) restoreFocus(keep);
    updateItem(item);
  }

  /** Alerts the server raised for a read (a correction to a watched plate) join its row once. */
  function addAlerts(read, list) {
    let added = false;
    for (const a of list || []) {
      if (a.id != null && read.alerts.some(x => x.id === a.id)) continue;
      read.alerts.push({ id: a.id, reason: a.reason, label: a.label });
      added = true;
    }
    return added;
  }

  function openCorrect(item, read) {
    const id = uid('scan-plate');
    const hintId = uid('scan-plate-hint');
    const input = h('input', {
      id, class: 'plate-input', value: read.display, autocomplete: 'off', autocapitalize: 'characters',
      spellcheck: 'false', maxlength: '16', 'aria-describedby': hintId,
    });
    const error = h('p', { class: 'error', role: 'alert', hidden: true });
    const body = h('div', { class: 'field' },
      h('label', { for: id }, 'Plate'),
      input,
      h('p', { class: 'hint', id: hintId }, `Read as ${read.text}. Letters and digits; the dash is optional.`),
      error);
    input.addEventListener('input', () => { error.hidden = true; input.removeAttribute('aria-invalid'); });
    openDialog({
      title: 'Correct this plate',
      className: 'scan-dialog',
      body,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Save', kind: 'primary', icon: 'check',
          fn: async () => {
            const typed = input.value.trim();
            const bad = !cleanKey(typed) ? 'Enter the plate as it is on the car.'
              : cleanKey(typed).length > 10 ? 'A plate is 1 to 10 letters or digits.' : null;
            if (bad) {
              error.textContent = bad;
              error.hidden = false;
              input.setAttribute('aria-invalid', 'true');
              input.focus();
              return false;
            }
            let ev;
            try {
              ev = await send('PATCH', `/api/events/${read.eventId}`, { plate: typed });
            } catch (err) {
              error.textContent = errText(err);
              error.hidden = false;
              return false;
            }
            if (disposed) return undefined;
            applyEvent(read, ev);
            addAlerts(read, ev.alerts); // the alert banner says it too; the row keeps the badge
            rerenderRead(item, read);
            toast(`Saved ${read.display}`, { kind: 'ok' });
            return undefined;
          },
        },
      ],
    });
    input.select();
  }

  function openWatch(read) {
    const labelId = uid('scan-watch-label');
    const label = h('input', { id: labelId, placeholder: 'What is this plate?', maxlength: '80', autocomplete: 'off' });
    const fuzzy = h('input', { type: 'checkbox', checked: true, role: 'switch' });
    const body = [
      h('div', { class: 'field' }, h('label', { for: labelId }, 'Label'), label,
        h('p', { class: 'hint' }, 'The label is what the alert says, for example “Stolen” or “Neighbour’s van”.')),
      h('div', { class: 'field' },
        h('label', { class: 'switch' }, fuzzy, h('span', null, 'Also alert on lookalike reads')),
        h('p', { class: 'hint' }, `A lookalike is a read that differs by one character, such as 8 for B, when ${read.display} is read in rain or at night.`)),
    ];
    openDialog({
      title: `Watch ${read.display}`,
      className: 'scan-dialog',
      body,
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Watch this plate', kind: 'primary', icon: 'watch',
          fn: async () => {
            await send('POST', '/api/watchlist', { pattern: read.plate, label: label.value.trim(), fuzzy: fuzzy.checked });
            toast(`Watching ${read.display}`, { kind: 'ok' });
          },
        },
      ],
    });
  }

  // Alerts raised after the scan (a correction that hits a watch rule) join their row.
  offs.push(bus.on('alert', data => {
    const ev = data && data.event;
    if (!ev || data.test || ev.id == null) return;
    for (const item of photos) {
      for (const read of item.reads) {
        if (read.eventId !== ev.id) continue;
        if (addAlerts(read, [{ id: data.alert, reason: data.reason, label: data.label }])) rerenderRead(item, read);
        return;
      }
    }
  }));
  // A correction made elsewhere (the plate page, another tab) updates the row here.
  offs.push(bus.on('event.update', data => {
    const ev = data && data.event;
    if (!ev || ev.id == null) return;
    for (const item of photos) {
      for (const read of item.reads) {
        if (read.eventId !== ev.id) continue;
        if (cleanKey(ev.plate) === cleanKey(read.plate) && Boolean(ev.corrected) === read.corrected) return;
        applyEvent(read, ev);
        rerenderRead(item, read);
        return;
      }
    }
  }));

  // ---- videos --------------------------------------------------------------------------
  function vidForJob(job) {
    for (const v of vids.values()) if (v.id === job.id) { v.job = { ...v.job, ...job }; return v; }
    const v = { key: `job-${job.id}`, id: job.id, name: job.name, phase: 'job', job, events: null, rows: new Map() };
    vids.set(v.key, v);
    return v;
  }

  async function uploadVideo(file) {
    autoSelect = false;
    const v = { key: uid('upload'), id: null, name: file.name || 'video', phase: 'uploading', progress: 0, job: null, events: null, rows: new Map() };
    vids.set(v.key, v);
    select({ kind: 'video', v });
    try {
      const job = await upload('/api/videos', 'video', file, {
        signal,
        onProgress: f => {
          if (disposed) return;
          v.progress = f;
          updateUploadProgress(v);
        },
      });
      if (disposed) return;
      v.id = job.id;
      v.job = job;
      v.phase = 'job';
      renderRecent();
      if (sel && sel.v === v) { renderStage(); pollVideo(v); }
      scheduleListPoll();
    } catch (err) {
      if (disposed || isAbort(err)) return;
      v.phase = 'error';
      v.error = errText(err);
      toast(`${v.name}: ${v.error}`, { kind: 'error' });
      renderRecent();
      if (sel && sel.v === v) renderStage();
    }
  }

  function stopPoll() {
    cancel(pollTimer);
    pollTimer = null;
    pollToken += 1;
  }

  function pollVideo(v) {
    stopPoll();
    if (v.id == null) return;
    const token = pollToken;
    const tick = async () => {
      pollTimer = null;
      let data;
      try {
        data = await get(`/api/videos/${v.id}`, null, { signal });
      } catch (err) {
        if (disposed || token !== pollToken || isAbort(err)) return;
        v.pollError = errText(err);
        if (sel && sel.v === v) renderVideoBody(v);
        if (err.status !== 404) pollTimer = later(tick, POLL_MS * 3);
        return;
      }
      if (disposed || token !== pollToken) return;
      const { events = [], ...job } = data;
      const statusChanged = !v.job || v.job.status !== job.status;
      v.pollError = null;
      v.job = { ...v.job, ...job };
      v.events = events;
      vidForJob(job);
      if (sel && sel.v === v) renderVideoBody(v);
      if (statusChanged) renderRecent();
      else updateRecentItem(v);
      if (ACTIVE.has(job.status)) pollTimer = later(tick, POLL_MS);
    };
    tick();
  }

  async function cancelVideo(v, button) {
    button.disabled = true;
    try {
      const r = await send('DELETE', `/api/videos/${v.id}`);
      toast(r && r.ok ? `Stopped reading ${v.name}` : `${v.name} had already finished`, { kind: 'info' });
    } catch (err) {
      toast(errText(err), { kind: 'error' });
      button.disabled = false;
    }
    if (!disposed && sel && sel.v === v) pollVideo(v);
  }

  function statusOf(v) {
    if (v.phase === 'uploading') return { label: `Uploading ${pct(v.progress)}`, tone: 'amber' };
    if (v.phase === 'error') return { label: 'Upload failed', tone: 'stop' };
    const s = v.job && v.job.status;
    if (s === 'queued') return { label: 'Waiting', tone: 'fog' };
    if (s === 'running') return { label: `Reading ${pct(v.job.progress)}`, tone: 'amber' };
    if (s === 'done') return { label: 'Done', tone: 'go' };
    if (s === 'failed') return { label: 'Failed', tone: 'stop' };
    if (s === 'cancelled') return { label: 'Stopped', tone: 'fog' };
    return { label: s ? cap(s) : 'Waiting', tone: 'fog' };
  }

  function videoStage(v) {
    const body = h('div', { class: 'video-body' });
    v.bodyEl = body;
    v.rows = new Map();
    v.timeline = null;
    v.topEl = null;
    v.topState = null;
    const el = h('div', { class: 'stage-video' },
      h('header', { class: 'stage-head' },
        h('h2', { class: 'stage-title' }, icon('video'), h('span', null, v.name)),
        h('div', { class: 'video-meta' })),
      body);
    v.metaEl = el.querySelector('.video-meta');
    renderVideoBody(v);
    return el;
  }

  function progressBar(fraction, label) {
    const f = Math.max(0, Math.min(1, Number(fraction) || 0));
    return h('div', { class: 'progress-wrap' },
      h('p', { class: 'progress-label' }, label),
      h('div', {
        class: 'progress', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100',
        'aria-valuenow': String(Math.round(f * 100)), 'aria-label': label,
      }, h('span', { class: 'progress-fill', style: { '--p': String(f) } })));
  }

  function updateUploadProgress(v) {
    updateRecentItem(v);
    if (sel && sel.v === v) renderVideoBody(v);
  }

  function videoState(v) {
    if (v.phase !== 'job') return v.phase; // uploading | error
    return (v.job && v.job.status) || 'queued';
  }

  // The job's own count lags the saved events a little while it runs.
  function platesSoFar(v) {
    return Math.max((v.job && v.job.plates) || 0, v.events ? v.events.length : 0);
  }

  function progressText(v) {
    const job = v.job || {};
    if (v.phase === 'uploading') return { f: v.progress, label: `Uploading ${v.name} (${pct(v.progress)})` };
    if (job.status === 'queued') return { f: 0, label: `Waiting to read ${v.name}. Another video is being read first.` };
    const n = platesSoFar(v);
    return { f: job.progress, label: `Reading ${v.name}: ${pct(job.progress)}, ${plural(n, 'plate', 'plates')} so far` };
  }

  // The top of a video (progress, stop button, or the outcome) is rebuilt only when the
  // job's state changes; polls update the bar and its label in place, so the Stop button
  // under the pointer or the keyboard focus is never swapped out mid-press.
  function renderVideoBody(v) {
    if (!v.bodyEl) return;
    const job = v.job;
    const meta = [];
    if (job) {
      meta.push(['Plates', String(platesSoFar(v))]);
      if (job.duration) meta.push(['Length', fmtDuration(job.duration)]);
      if (job.finished_at && job.status === 'done') meta.push(['Finished', fmtTime(job.finished_at)]);
      else if (job.created_at) meta.push(['Added', fmtTime(job.created_at)]);
    }
    v.metaEl.replaceChildren(...(meta.length ? [pairs(meta)] : []));

    const state = videoState(v);
    if (state !== v.topState || !v.topEl) {
      v.topState = state;
      const top = [];
      if (state === 'uploading' || state === 'queued' || state === 'running') {
        const { f, label } = progressText(v);
        const bar = progressBar(f, label);
        if (state === 'uploading') top.push(bar);
        else {
          top.push(h('div', { class: 'video-progress' }, bar, h('button', {
            type: 'button', class: 'btn sm danger', 'data-action': 'stop-video',
            onClick: e => cancelVideo(v, e.currentTarget),
          }, icon('stop'), 'Stop reading')));
        }
      } else if (state === 'error') {
        top.push(h('div', { class: 'reads-state failed', role: 'alert' },
          h('h3', null, 'This video was not uploaded'), h('p', null, v.error)));
      } else if (state === 'failed') {
        top.push(h('div', { class: 'reads-state failed', role: 'alert' },
          h('h3', null, 'This video could not be read'), h('p', null, job.error || 'The reader stopped without a reason.')));
      } else if (state === 'cancelled') {
        top.push(h('p', { class: 'video-note' }));
      }
      const hadFocus = v.topEl && v.topEl.contains(document.activeElement);
      const box = h('div', { class: 'video-top' }, top);
      if (v.topEl) v.topEl.replaceWith(box); else v.bodyEl.prepend(box);
      v.topEl = box;
      if (hadFocus) {
        // The Stop button is gone once the job stops: keep focus in the video, on its title.
        const title = v.bodyEl.parentElement.querySelector('.stage-title');
        title.tabIndex = -1;
        title.focus({ preventScroll: true });
      }
    } else if (state === 'uploading' || state === 'queued' || state === 'running') {
      const { f, label } = progressText(v);
      const bar = v.topEl.querySelector('.progress');
      const frac = Math.max(0, Math.min(1, Number(f) || 0));
      bar.setAttribute('aria-valuenow', String(Math.round(frac * 100)));
      bar.setAttribute('aria-label', label);
      bar.firstElementChild.style.setProperty('--p', String(frac));
      v.topEl.querySelector('.progress-label').textContent = label;
    }
    if (state === 'cancelled') {
      const n = v.events ? v.events.length : 0;
      v.topEl.querySelector('.video-note').textContent = n
        ? `Reading was stopped. The ${plural(n, 'plate', 'plates')} read before that ${n === 1 ? 'is' : 'are'} below.`
        : 'Reading was stopped before any plate was read.';
    }

    let err = v.bodyEl.querySelector('.poll-error');
    if (v.pollError) {
      if (!err) { err = h('p', { class: 'small error-text poll-error', role: 'alert' }); v.topEl.after(err); }
      err.textContent = `Could not refresh this video: ${v.pollError}`;
    } else if (err) err.remove();

    renderTimeline(v);
  }

  function renderTimeline(v) {
    const events = v.events || [];
    const done = v.job && !ACTIVE.has(v.job.status);
    if (!events.length) {
      v.timeline?.remove();
      v.timeline = null;
      v.rows.clear();
      const existing = v.bodyEl.querySelector('.reads-state.empty-video');
      if (done && v.job.status === 'done' && !existing) {
        v.bodyEl.append(h('div', { class: 'reads-state empty-video' },
          h('h3', null, 'No plate found in this video.'),
          h('p', null, 'Plates smaller than about 40 pixels wide are hard to read: try a clip filmed closer to the cars.')));
      }
      return;
    }
    v.bodyEl.querySelector('.reads-state.empty-video')?.remove();
    if (!v.timeline) {
      v.timeline = h('ol', { class: 'rows timeline', 'aria-label': `Plates in ${v.name}, in order` });
      v.bodyEl.append(v.timeline);
    }
    const animate = v.rows.size > 0 || (v.job && ACTIVE.has(v.job.status));
    const seen = new Set();
    let prev = null;
    for (const ev of events) {
      seen.add(ev.id);
      let li = v.rows.get(ev.id);
      const sig = `${ev.plate}|${ev.match_kind}|${ev.crop_url}|${ev.vehicle_color}|${ev.vehicle_type}|${ev.vehicle_rgb}`;
      if (!li || li.dataset.sig !== sig) {
        const next = timelineRow(ev, sig, animate && !li);
        if (li) li.replaceWith(next);
        li = next;
        v.rows.set(ev.id, li);
      }
      const want = prev ? prev.nextSibling : v.timeline.firstChild;
      if (want !== li) v.timeline.insertBefore(li, want);
      prev = li;
    }
    for (const [id, li] of v.rows) if (!seen.has(id)) { li.remove(); v.rows.delete(id); }
  }

  function timelineRow(ev, sig, arrive) {
    const display = ev.display || ev.plate;
    const keyLen = cleanKey(display).length;
    const chars = Array.isArray(ev.chars) && ev.chars.length === keyLen && !ev.corrected ? ev.chars : [];
    const list = ev.match_kind ? { kind: ev.match_kind, plate: ev.display, code: ev.special_code, id: ev.record_id, distance: 1 } : null;
    const crop = ev.crop_url
      ? h('img', { class: 'read-crop', src: ev.crop_url, width: CROP_W, height: 48, alt: `Saved crop of ${display}`, loading: 'lazy', decoding: 'async' })
      : h('span', { class: 'read-crop none' }, 'No crop');
    return h('li', { class: ['tl', arrive ? 'arrive' : null], 'data-sig': sig },
      h('time', { class: 'tl-ts num', title: 'Time in the video' }, fmtTs(ev.video_ts)),
      crop,
      h('div', { class: 'tl-plate' },
        plateChip({ display, chars, size: 'md', href: `/plates/${encodeURIComponent(ev.plate)}` })),
      h('div', { class: 'tl-facts' },
        vehicleNode({ kind: ev.vehicle_type, color: ev.vehicle_color, rgb: ev.vehicle_rgb }),
        h('span', { class: 'list-status' }, list && list.kind !== 'exact'
          ? h('span', { class: 'badge amber', title: `Read as ${ev.read}` }, `Matched to ${list.plate}`)
          : listNodes(list, ev.read)[0])),
      h('p', { class: 'read-conf' }, h('span', { class: 'num' }, pct(ev.confidence)), h('span', null, ' sure')));
  }

  // ---- recent videos -----------------------------------------------------------------
  function orderedVideos() {
    const all = [...vids.values()];
    return all.sort((a, b) => {
      if ((a.id == null) !== (b.id == null)) return a.id == null ? -1 : 1;
      return (b.id ?? 0) - (a.id ?? 0);
    });
  }

  function recentItem(v) {
    const st = statusOf(v);
    const job = v.job || {};
    const current = Boolean(sel && sel.v === v);
    const facts = [
      v.id != null ? ['Plates', String(job.plates ?? 0)] : null,
      job.duration ? ['Length', fmtDuration(job.duration)] : null,
      job.created_at ? ['Added', fmtTime(job.created_at)] : null,
    ].filter(Boolean);
    const b = h('button', {
      type: 'button', class: 'recent-item', 'aria-current': current ? 'true' : null,
      onClick: () => { autoSelect = false; select({ kind: 'video', v }); },
    },
    h('span', { class: 'recent-icon', 'aria-hidden': 'true' }, icon('video')),
    h('span', { class: 'recent-name' }, v.name),
    h('span', { class: `badge ${st.tone}` }, st.label),
    facts.length ? pairs(facts) : null);
    return h('li', { 'data-key': v.key }, b);
  }

  function updateRecentItem(v) {
    const li = recentList.querySelector(`[data-key="${v.key}"]`);
    if (!li) return;
    const had = li.contains(document.activeElement);
    const next = recentItem(v);
    li.replaceWith(next);
    if (had) next.firstElementChild.focus({ preventScroll: true });
  }

  function renderRecent() {
    const all = orderedVideos();
    recent.hidden = all.length === 0 && recentNote.hidden;
    const shown = showAllVideos ? all : all.slice(0, RECENT_SHOWN);
    const focusedKey = recentList.contains(document.activeElement) ? document.activeElement.closest('li')?.dataset.key : null;
    // Keep the open video visible even when it is older than the first few.
    if (sel && sel.kind === 'video' && !shown.includes(sel.v) && vids.has(sel.v.key)) shown.push(sel.v);
    recentList.replaceChildren(...shown.map(recentItem));
    if (focusedKey) recentList.querySelector(`[data-key="${focusedKey}"] button`)?.focus({ preventScroll: true });
    recentMore.hidden = all.length <= RECENT_SHOWN;
    recentMore.textContent = showAllVideos ? 'Show fewer' : `Show all ${all.length}`;
  }

  async function loadRecent() {
    try {
      const jobs = await get('/api/videos', null, { signal });
      if (disposed) return;
      recentNote.hidden = true;
      for (const job of Array.isArray(jobs) ? jobs : []) {
        const v = vidForJob(job);
        if (v.name !== job.name) v.name = job.name;
      }
    } catch (err) {
      if (disposed || isAbort(err)) return;
      recentNote.textContent = `Recent videos did not load: ${errText(err)}`;
      recentNote.hidden = false;
    }
    renderRecent();
    scheduleListPoll();
  }

  function scheduleListPoll() {
    cancel(listTimer);
    listTimer = null;
    const busy = [...vids.values()].some(v => v.job && ACTIVE.has(v.job.status) && !(sel && sel.v === v));
    if (busy) listTimer = later(loadRecent, LIST_POLL_MS);
  }

  // ---- drag, drop and paste anywhere on the page --------------------------------------
  const hasFiles = e => Boolean(e.dataTransfer) && [...(e.dataTransfer.types || [])].includes('Files');
  const modalOpen = () => Boolean(document.querySelector('dialog[open]'));
  const setDragging = on => {
    drop.classList.toggle('is-dragging', on);
    setWorking();
  };
  listen(document, 'dragenter', e => {
    if (!hasFiles(e) || modalOpen()) return;
    e.preventDefault();
    dragDepth += 1;
    setDragging(true);
  });
  listen(document, 'dragover', e => {
    if (!hasFiles(e) || modalOpen()) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
  });
  listen(document, 'dragleave', e => {
    if (!hasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) setDragging(false);
  });
  listen(document, 'drop', e => {
    if (!hasFiles(e)) return;
    e.preventDefault(); // never let the browser navigate to the dropped file
    dragDepth = 0;
    setDragging(false);
    if (modalOpen()) return;
    takeFiles([...e.dataTransfer.files]);
  });
  listen(document, 'paste', e => {
    if (isTyping(e.target) || modalOpen() || !e.clipboardData) return;
    const files = [...e.clipboardData.files].filter(isImage);
    if (!files.length) return;
    e.preventDefault();
    addPhotos(files);
  });
  // Any interaction with the stage means the person is reading it: stop switching photos.
  listen(stage, 'pointerdown', () => { autoSelect = false; });
  listen(stage, 'keydown', () => { autoSelect = false; });

  // Redraw boxes once the display font is ready (the number tags use it).
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (!disposed && overlay) drawBoxes(overlay); });

  setWorking();
  loadRecent();

  return () => {
    disposed = true;
    life.abort(); // uploads in flight stop; a photo mid-upload is not saved
    stopPoll();
    for (const t of timers) clearTimeout(t);
    timers.clear();
    if (resizeObs) resizeObs.disconnect();
    for (const off of offs) off();
    for (const d of [...dialogs]) d.close();
    for (const u of objectUrls) URL.revokeObjectURL(u);
    objectUrls.clear();
  };
}
