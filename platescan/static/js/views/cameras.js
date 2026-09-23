// Cameras: every camera platescan watches, as a live panel. Each panel streams MJPEG while
// the camera runs, lists what is in view now (dwell ticks every second) and the last five
// visits, and has a menu for Edit, Stop/Start and Remove. The add/edit dialog tests the
// connection and, when editing, lets the user drag a detection zone over the current picture.
import { get, send } from '../api.js';
import { bus, setTitle } from '../app.js';
import {
  btn, debounce, dialog, emptyState, fmtDuration, fmtTime, h, icon, pairs, timeAgo, toast, uid,
} from '../ui.js';
import { alertBadge, glyphsOf, likeDisplay, readChip, readDiffers, tickKind } from './plates.js';

const POLL_MS = 2000;
const TICK_MS = 1000;
const RECENT_LIMIT = 5;
const DIRECTIONS = {
  approaching: 'Arriving',
  leaving: 'Leaving',
  'left-to-right': 'Passing left to right',
  'right-to-left': 'Passing right to left',
  parked: 'Parked',
};
const SOURCE_HINT = 'A USB camera number like 0, a stream address like rtsp://user:pass@192.168.1.20/stream, '
  + 'or a video file path';
const DEFAULT_FPS = 8;
const ONE = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const WHOLE = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

// Cameras this page has seen a picture from. A stopped camera keeps its last picture on the
// server (frame.jpg), but its state no longer says it has one, so the view remembers: asking
// for a picture that is not there is a 404, which the browser logs as an error. Module scope,
// so it lasts across visits to this page; camera ids are never reused.
const pictured = new Set();

// ---- small local helpers ---------------------------------------------------------------

const isAbort = err => err && err.name === 'AbortError';
/** The tick under each character of an in-view plate, so its chip is rebuilt when one changes. */
const ticksOf = t => glyphsOf(t.display || t.plate, t.read, t.chars).map(tickKind).join('');
const plateHref = plate => `/plates/${encodeURIComponent(plate)}`;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const round3 = v => Math.round(v * 1000) / 1000;
const pctText = v => `${Math.round(v * 100)}%`;
const isoTime = s => {
  const d = new Date(Number(s) * 1000);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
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

/** The list status. A lookalike match names the plate on your list it was matched to, and
 *  its title says what the camera read. */
function listBadge(match, display, read) {
  if (match === 'exact') return h('span', { class: 'badge go' }, 'On your list');
  if (match === 'corrected' || match === 'near') {
    return readDiffers(display, read)
      ? h('span', { class: 'badge amber', title: `Read as ${likeDisplay(read, display)}` }, `Matched to ${display}`)
      : h('span', { class: 'badge amber', title: 'Read with a character different from a plate on your list' },
        'Near match');
  }
  return h('span', { class: 'badge fog' }, 'Not on your list');
}

/** What the camera is doing, as a status badge plus an optional line of detail. */
function statusOf(cam) {
  const error = cam.error ? safeText(cam.error) : null;
  if (cam.running && cam.connected) return { tone: 'go', label: 'Watching', detail: error };
  if (cam.running) return { tone: 'amber', label: 'Connecting', detail: error };
  let detail = null;
  if (cam.enabled) detail = error || (cam.frames > 0 ? 'The video reached its end. Start it again, or turn on Loop.' : null);
  return { tone: 'fog', label: 'Stopped', detail };
}

/** 'stream' while a running camera has pictures; 'still' for a camera that stopped after
 *  showing one (a video without Loop, or one turned off), or while a restarted camera has no
 *  new frame yet; otherwise 'none'. frame.jpg only exists in those cases, so the view never
 *  asks for a picture the server does not have. */
function mediaModeOf(cam) {
  if (cam.frames > 0) pictured.add(cam.id);
  if (cam.running && cam.frames > 0) return 'stream';
  if (cam.frames > 0 || pictured.has(cam.id)) return 'still';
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

// ---- the view --------------------------------------------------------------------------

export function mount(root) {
  setTitle('Cameras');

  let alive = true;
  let pollTimer = null;
  let pollCtl = null;
  let loaded = false;
  let skewMs = 0; // server clock minus this browser's clock, from the Date header
  const panels = new Map(); // camera id -> panel
  const dialogs = new Set(); // open dialogs, closed on unmount
  const offs = [];

  const serverNow = () => (Date.now() + skewMs) / 1000;

  // Page parts ------------------------------------------------------------------------
  const summary = h('div', { class: 'cam-summary' });
  const addBtn = btn({ label: 'Add camera', kind: 'primary', icon: 'camera', fn: () => cameraDialog() });
  const bar = h('div', { class: 'cam-bar', hidden: true }, summary, addBtn);
  const notice = h('p', { class: 'cam-notice', role: 'status', hidden: true });
  const loading = h('p', { class: 'cam-loading' }, 'Loading cameras…');
  const grid = h('div', { class: 'cam-grid' });
  const empty = emptyState({
    icon: 'camera',
    title: 'No cameras yet',
    body: [
      h('p', null, 'Add a USB webcam, an IP camera’s RTSP address, or a video file to watch it continuously.'),
      h('p', { class: 'cam-demo' }, 'Try the demo: add ', h('code', null, 'samples/lot.mp4'), ' with Loop on.'),
    ],
    action: { label: 'Add camera', kind: 'primary', icon: 'camera', fn: () => cameraDialog() },
  });
  empty.hidden = true;
  const view = h('div', { class: 'v-cameras' }, bar, notice, loading, empty, grid);
  root.append(view);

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
      noteSkew(list);
      notice.hidden = true;
      render(list);
    } catch (err) {
      if (isAbort(err) || !alive || ctl !== pollCtl) return;
      notice.textContent = loaded
        ? `Camera status is not updating: ${err.message}`
        : `Cameras did not load: ${err.message}`;
      notice.hidden = false;
      loading.hidden = true;
    } finally {
      if (alive && ctl === pollCtl) {
        pollCtl = null;
        pollTimer = setTimeout(poll, POLL_MS);
      }
    }
  }

  /** The server's clock against this browser's, for the dwell counters: a plate in view was
   *  last seen at first_seen + dwell, a moment ago by the server's clock. Only a clear
   *  difference counts (a phone on the network set to another time); none is assumed otherwise. */
  function noteSkew(list) {
    let latest = -Infinity;
    for (const cam of list) {
      if (!cam.running) continue;
      for (const t of cam.in_view || []) latest = Math.max(latest, Number(t.first_seen) + Number(t.dwell));
    }
    if (!Number.isFinite(latest)) return;
    const skew = latest * 1000 - Date.now();
    skewMs = Math.abs(skew) > 2000 ? skew : 0;
  }

  function render(list) {
    loaded = true;
    loading.hidden = true;
    if (!list.length) {
      for (const p of panels.values()) p.destroy();
      panels.clear();
      grid.replaceChildren();
      bar.hidden = true;
      empty.hidden = false;
      return;
    }
    empty.hidden = true;
    bar.hidden = false;
    const watching = list.filter(c => c.running && c.connected).length;
    const inView = list.reduce((n, c) => n + (c.running ? (c.in_view || []).length : 0), 0);
    summary.replaceChildren(pairs([
      ['Cameras', String(list.length)],
      ['Watching', String(watching)],
      ['Plates in view', String(inView)],
    ]));

    const seen = new Set();
    list.forEach(cam => {
      seen.add(cam.id);
      let p = panels.get(cam.id);
      if (!p) {
        p = makePanel(cam);
        panels.set(cam.id, p);
      }
      p.update(cam);
    });
    for (const [id, p] of panels) {
      if (!seen.has(id)) { p.destroy(); panels.delete(id); }
    }
    // Keep DOM order equal to the server's order without moving nodes that are in place
    // (moving a node would drop keyboard focus inside it).
    const order = list.map(c => panels.get(c.id).el);
    const current = [...grid.children];
    if (order.length !== current.length || order.some((el, i) => el !== current[i])) grid.replaceChildren(...order);
  }

  // Panels ----------------------------------------------------------------------------
  function makePanel(initial) {
    const id = initial.id;
    let cam = initial;
    let mode = null; // current media mode
    let modeKey = null; // the mode, and whether a still is a stopped camera's last picture
    let mediaImg = null;
    let streamFailedAt = 0;
    let recentCtl = null;
    let recentLoaded = false;
    const trackRows = new Map(); // track id -> {li, sig, dwell, item}
    const recentRows = new Map(); // event id -> {li, sig}

    const nameId = uid('cam-name');
    const nameEl = h('h2', { class: 'cam-name', id: nameId });
    const sourceEl = h('p', { class: 'cam-source' });
    const statusEl = h('p', { class: 'cam-status' });
    const menu = makeMenu(() => cam);
    const detailEl = h('p', { class: 'cam-detail', hidden: true });
    const media = h('div', { class: 'cam-media' });
    const statsEl = h('div', { class: 'cam-stats' });
    const inViewTitle = h('h3', null);
    const inViewList = h('ul', { class: 'cam-list', 'aria-label': 'Plates in view now' });
    const inViewEmpty = h('p', { class: 'cam-none' });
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

    // Media: the MJPEG stream, a still, or a placeholder --------------------------------
    function stopImg(img) {
      if (!img) return;
      img.onerror = null;
      img.onload = null;
      img.src = ''; // ends the multipart connection; removing the element alone may not
      img.removeAttribute('src');
      img.remove();
    }

    function placeholder(text) {
      return h('div', { class: 'cam-frame cam-placeholder' },
        h('span', { class: 'cam-placeholder-icon', 'aria-hidden': 'true' }, icon('camera')),
        h('p', null, text));
    }

    function renderMedia(force = false) {
      let want = mediaModeOf(cam);
      if (want === 'stream' && document.hidden) want = 'paused';
      if (want === 'stream' && streamFailedAt && Date.now() - streamFailedAt < 10000) want = 'failed';
      const ratio = cam.width > 0 && cam.height > 0 ? `${cam.width} / ${cam.height}` : '16 / 9';
      media.style.setProperty('--ratio', ratio);
      const key = `${want}|${want === 'still' && !cam.running}`;
      if (key === modeKey && !force) {
        if (mediaImg) mediaImg.alt = mode === 'still' ? `Last picture from ${cam.name}` : `Live view of ${cam.name}`;
        renderZone();
        return;
      }
      mode = want;
      modeKey = key;
      stopImg(mediaImg);
      mediaImg = null;

      if (want === 'stream' || want === 'still') {
        const src = want === 'stream'
          ? `/api/cameras/${id}/stream.mjpg`
          : `/api/cameras/${id}/frame.jpg?f=${cam.frames}-${cam.running ? 1 : 0}`;
        const img = h('img', { alt: `Live view of ${cam.name}`, src, decoding: 'async' });
        if (want === 'still') img.alt = `Last picture from ${cam.name}`;
        img.onerror = () => {
          if (img !== mediaImg) return;
          if (want === 'still' && !(cam.frames > 0)) pictured.delete(id); // not kept: the server restarted since
          else streamFailedAt = Date.now();
          renderMedia(true);
        };
        mediaImg = img;
        const kept = want === 'still' && !cam.running;
        const frame = h('button', {
          type: 'button', class: 'cam-frame', title: 'Open full size',
          onClick: () => openFull(),
        }, img, kept ? h('span', { class: 'cam-still-note' }, 'Last picture') : null,
        h('span', { class: 'sr-only' }, ', open full size'));
        media.replaceChildren(frame);
      } else if (want === 'paused') {
        media.replaceChildren(placeholder('Paused while this tab is in the background.'));
      } else if (want === 'failed') {
        media.replaceChildren(placeholder('The picture is not available right now. Trying again shortly.'));
      } else {
        let text = 'No picture yet.';
        if (cam.running) text = 'Connecting to the camera…';
        else if (!cam.enabled) text = 'Stopped. Start the camera to see the picture.';
        media.replaceChildren(placeholder(text));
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
        return;
      }
      if (!zoneEl) zoneEl = h('span', { class: 'cam-zone', 'aria-hidden': 'true' });
      Object.assign(zoneEl.style, zoneStyle(z));
      if (zoneEl.parentNode !== frame) frame.append(zoneEl);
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
        body: h('div', { class: 'cam-full-media', style: { '--ratio': media.style.getPropertyValue('--ratio') } }, img),
        onClose: () => stopImg(img),
      });
    }

    // In view now ------------------------------------------------------------------------
    function dwellOf(item) {
      const live = serverNow() - Number(item.first_seen);
      const base = Number(item.dwell) || 0;
      return Number.isFinite(live) ? Math.max(base, live) : base;
    }

    function trackRow(item) {
      const dwell = h('span', { class: 'cam-big num' });
      const sub = [];
      if (!item.confirmed) sub.push('Still reading');
      else if (DIRECTIONS[item.direction]) sub.push(DIRECTIONS[item.direction]);
      if (item.confirmed && item.special_code) sub.push(`Special code ${item.special_code}`);
      const chip = readChip({
        display: item.display || item.plate || '?', read: item.read, chars: item.chars, size: 'sm',
        href: item.confirmed && item.plate ? plateHref(item.plate) : undefined,
        title: item.confirmed ? `Open ${item.display}` : 'Not confirmed yet: still reading this plate',
      });
      if (!item.confirmed) {
        // Not confirmed yet: the lane-marking ticks all turn dashed ("look again").
        chip.classList.add('pending');
        for (const t of chip.querySelectorAll('.tick.sure')) t.classList.replace('sure', 'maybe');
      }
      const li = h('li', { class: ['cam-item', !item.confirmed && 'is-pending'] },
        chip,
        h('div', { class: 'cam-when' },
          h('span', null, h('span', { class: 'sr-only' }, 'In view for '), dwell),
          sub.length ? h('span', { class: 'cam-sub' }, sub.join('. ')) : null),
        item.confirmed ? listBadge(item.match, item.display || item.plate, item.read) : null);
      return { li, dwell };
    }

    function renderInView() {
      const items = cam.running ? (cam.in_view || []) : [];
      inViewTitle.textContent = `In view now (${items.length})`;
      const keep = new Set();
      const ordered = items.map(item => {
        keep.add(item.track);
        const sig = [item.display, item.confirmed, item.match, item.direction, item.special_code, item.read,
          ticksOf(item)].join('|');
        let row = trackRows.get(item.track);
        if (!row || row.sig !== sig) {
          const built = trackRow(item);
          if (row) row.li.replaceWith(built.li);
          row = { ...built, sig };
          trackRows.set(item.track, row);
        }
        row.item = item;
        row.dwell.textContent = fmtDuration(dwellOf(item));
        return row.li;
      });
      for (const [t, row] of trackRows) {
        if (!keep.has(t)) { row.li.remove(); trackRows.delete(t); }
      }
      const current = [...inViewList.children];
      if (ordered.length !== current.length || ordered.some((li, i) => li !== current[i])) {
        inViewList.replaceChildren(...ordered);
      }
      inViewList.hidden = !items.length;
      inViewEmpty.hidden = !!items.length;
      inViewEmpty.textContent = cam.running ? 'Nothing in view right now.' : 'Start the camera to see plates in view.';
    }

    function tick() {
      for (const row of trackRows.values()) {
        const text = fmtDuration(dwellOf(row.item));
        if (row.dwell.textContent !== text) row.dwell.textContent = text;
      }
    }

    // Recent visits ----------------------------------------------------------------------
    function visitRow(ev) {
      const sub = [];
      if (ev.dwell > 0) sub.push(`Stayed ${fmtDuration(ev.dwell)}`);
      if (DIRECTIONS[ev.direction]) sub.push(DIRECTIONS[ev.direction]);
      if (ev.special_code) sub.push(`Special code ${ev.special_code}`);
      return h('li', { class: 'cam-item cam-visit' },
        ev.crop_url
          ? h('img', { class: 'cam-crop', src: ev.crop_url, alt: '', loading: 'lazy', width: 72, height: 36 })
          : h('span', { class: 'cam-crop', 'aria-hidden': 'true' }),
        readChip({
          display: ev.display, read: ev.read, chars: ev.chars, corrected: ev.corrected, size: 'sm', href: plateHref(ev.plate),
        }),
        h('div', { class: 'cam-when' },
          h('time', { class: 'cam-big num', datetime: isoTime(ev.first_seen), title: timeAgo(ev.first_seen) },
            fmtTime(ev.first_seen)),
          sub.length ? h('span', { class: 'cam-sub' }, sub.join('. ')) : null),
        h('span', { class: 'cam-badges' },
          listBadge(ev.match_kind, ev.display, ev.corrected ? null : ev.read), alertBadge(ev)));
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
        const ordered = items.map(ev => {
          keep.add(ev.id);
          const sig = [ev.display, ev.last_seen, ev.direction, ev.match_kind, ev.special_code, ev.crop_url, ev.corrected,
            ev.alert_count].join('|');
          let row = recentRows.get(ev.id);
          if (!row || row.sig !== sig) {
            const li = visitRow(ev);
            if (!row && recentLoaded) li.classList.add('arrive'); // the one motion moment: a new visit slides in
            row = { li, sig };
            recentRows.set(ev.id, row);
          }
          return row.li;
        });
        for (const [eid, row] of recentRows) if (!keep.has(eid)) { row.li.remove(); recentRows.delete(eid); }
        recentList.replaceChildren(...ordered);
        recentList.hidden = !items.length;
        recentEmpty.hidden = !!items.length;
        recentLoaded = true;
      } catch (err) {
        if (isAbort(err) || !alive || ctl !== recentCtl) return;
        recentEmpty.textContent = `Recent visits did not load: ${err.message}`;
        recentEmpty.hidden = false;
      } finally {
        if (ctl === recentCtl) recentCtl = null;
      }
    }
    const reloadRecent = debounce(loadRecent, 300);

    // Header, stats ----------------------------------------------------------------------
    function update(next) {
      cam = next;
      nameEl.textContent = cam.name;
      sourceEl.textContent = sourceLabel(cam.source);
      sourceEl.title = safeText(cam.source);

      const st = statusOf(cam);
      statusEl.replaceChildren(h('span', { class: `badge ${st.tone}` }, h('span', { class: `dot ${st.tone}` }), st.label));
      detailEl.textContent = st.detail || '';
      detailEl.hidden = !st.detail;

      if (cam.running && cam.frames > 0) {
        const idle = cam.frames > 0 ? cam.skipped / cam.frames : 0;
        const items = [
          ['Speed', `${ONE.format(cam.fps || 0)} fps`],
          ['Per frame', `${WHOLE.format(cam.frame_ms || 0)} ms`],
          ['Idle', `${pctText(clamp(idle, 0, 1))} of the time`],
        ];
        if (cam.width > 0 && cam.height > 0) items.push(['Picture', `${cam.width}×${cam.height}`]);
        if (validZone(cam.config && cam.config.zone)) items.push(['Zone', 'Part of the picture']);
        statsEl.replaceChildren(pairs(items));
      } else {
        statsEl.replaceChildren(h('p', { class: 'cam-none' },
          cam.running ? 'No frames yet.' : 'Not reading frames while stopped.'));
      }
      renderMedia();
      renderInView();
      menu.refresh();
    }

    function destroy() {
      if (recentCtl) recentCtl.abort();
      reloadRecent.cancel();
      menu.destroy();
      stopImg(mediaImg);
      mediaImg = null;
      el.remove();
    }

    loadRecent();
    return {
      el, update, tick, destroy, reloadRecent,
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
      trigger.setAttribute('aria-label', `Options for ${cam.name}`);
      list.setAttribute('aria-label', `Options for ${cam.name}`);
    }

    function build() {
      const cam = getCam();
      const running = cam.enabled && cam.running;
      const entries = [
        { label: 'Edit', icon: 'edit', fn: () => cameraDialog(getCam()) },
        running
          ? { label: 'Stop', icon: 'stop', fn: () => setEnabled(getCam(), false) }
          : { label: 'Start', icon: 'play', fn: () => setEnabled(getCam(), true) },
        { label: 'Remove', icon: 'trash', fn: () => confirmRemove(getCam()), danger: true },
      ];
      list.replaceChildren(...entries.map(item => h('button', {
        type: 'button', role: 'menuitem', tabindex: '-1', class: ['cam-menu-item', item.danger && 'danger'],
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
      toast(`${enabled ? 'Start' : 'Stop'} did not work: ${err.message}`, { kind: 'error' });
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
          label: 'Remove camera', kind: 'danger', icon: 'trash',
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

  function cameraDialog(cam) {
    const editing = !!cam;
    const cfg = (cam && cam.config) || {};
    const base = uid('cam-form');

    const nameIn = h('input', {
      type: 'text', maxlength: 60, autocomplete: 'off', placeholder: 'Driveway', value: editing ? cam.name : '',
    });
    const sourceIn = h('input', {
      type: 'text', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', value: editing ? cam.source : '',
    });
    const loopIn = h('input', { type: 'checkbox', role: 'switch', checked: editing ? !!cam.loop : false });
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
        probeOut.replaceChildren('Testing the connection…');
        try {
          const r = await send('POST', '/api/cameras/probe', { source });
          if (ticket !== probeCtl || !probeOut.isConnected) return;
          if (r && r.ok) {
            probeOut.dataset.state = 'ok';
            probeOut.replaceChildren(h('span', { class: 'dot go' }), `Connected: ${r.width}×${r.height}`);
          } else {
            probeOut.dataset.state = 'error';
            probeOut.replaceChildren(h('span', { class: 'dot stop' }), safeText((r && r.error) || 'The source did not open.'));
          }
        } catch (err) {
          if (ticket !== probeCtl || !probeOut.isConnected) return;
          probeOut.dataset.state = 'error';
          probeOut.replaceChildren(h('span', { class: 'dot stop' }), safeText(err.message));
        } finally {
          if (ticket === probeCtl) probeBtn.disabled = false;
        }
      },
    });
    sourceIn.addEventListener('input', () => { probeCtl += 1; probeBtn.disabled = false; probeOut.replaceChildren(); });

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
        formErr.textContent = safeText(err.message);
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
    const rect = h('span', { class: 'zone-rect', 'aria-hidden': 'true' });
    const readout = h('p', { class: 'zone-readout', 'aria-live': 'polite' });
    let img = null;
    const pad = h('div', {
      class: 'zone-pad', tabindex: '0', role: 'group',
      'aria-label': 'Detection zone', 'aria-describedby': hintId, style: { '--ratio': ratio, '--rn': rn.toFixed(4) },
    });
    const noPicture = h('p', { class: 'zone-empty' },
      'No picture yet. You can still draw a zone; start the camera to see it over the picture.');
    if (cam.frames > 0 || pictured.has(cam.id)) {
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
  offs.push(bus.on('data.cleared', () => { for (const p of panels.values()) p.reloadRecent(); }));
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
