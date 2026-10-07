// The shell: routing, the live event stream and its bus, alerts, global plate search,
// the theme toggle and the phone "More" sheet. Views live in ./views/*.js and export
// mount(root, params) -> cleanup.
import { get } from './api.js';
import {
  OUTCOMES, ackAlert, alertLabel, closeDialogs, debounce, emptyState, errMessage, failed, fill, fmtTime, h, icon, isMac, isPossible, modKey,
  onKey, outcomeChoice, pairs, plateHref, readChip, sentence, timeAgo, toast, verifyNotice, whereOf,
} from './ui.js';
import { pulse, reducedMotion, routeTransition } from './motion.js';
import { accountPanel, avatar, canOperate, changePassword, isAdmin, loadMe, onMe, openAccount } from './session.js';

const $ = sel => document.querySelector(sel);
const viewEl = $('#view');
const titleEl = $('#title');
const bannerEl = $('#alert-banner');
const sheetEl = $('#more-sheet');
const moreBtn = $('#more-btn');
const topEl = $('.top');

// ---- event bus -----------------------------------------------------------------------

const listeners = new Map();

/** bus.on(type, fn) -> off. Types: the SSE messages (alert, event.new, event.update,
 *  alerts.ack, settings, list, data.cleared, camera.offline, camera.online) plus connection {online}. */
export const bus = {
  on(type, fn) {
    let set = listeners.get(type);
    if (!set) listeners.set(type, (set = new Set()));
    set.add(fn);
    return () => set.delete(fn);
  },
  emit(type, data) {
    for (const fn of [...(listeners.get(type) || [])]) {
      try { fn(data); } catch (err) { console.error(`bus "${type}" listener failed`, err); }
    }
  },
};

// ---- title ---------------------------------------------------------------------------

export function setTitle(text) {
  const t = String(text || '').trim() || 'platescan';
  titleEl.textContent = t;
  document.title = t === 'platescan' ? t : `${t} · platescan`;
}

// The header takes its material once content scrolls under it (app.css .top.is-scrolled):
// a sentinel at the top of the page leaves the viewport when the page scrolls.
const topSentinel = document.createElement('div');
topSentinel.setAttribute('aria-hidden', 'true');
topSentinel.style.cssText = 'position:absolute;top:0;left:0;width:1px;height:1px;pointer-events:none';
document.body.prepend(topSentinel);
if ('IntersectionObserver' in window) {
  new IntersectionObserver(([entry]) => topEl.classList.toggle('is-scrolled', !entry.isIntersecting)).observe(topSentinel);
}

// ---- router --------------------------------------------------------------------------

const ROUTES = [
  { re: /^\/$/, view: 'overview', title: 'Overview', nav: 'overview' },
  { re: /^\/scan$/, view: 'scan', title: 'Scan', nav: 'scan' },
  { re: /^\/live$/, view: 'live', title: 'Live', nav: 'live' },
  { re: /^\/cameras$/, view: 'cameras', title: 'Cameras', nav: 'cameras' },
  { re: /^\/plates$/, view: 'plates', title: 'Plates', nav: 'plates' },
  { re: /^\/plates\/([^/]+)$/, view: 'plate', title: 'Plate', nav: 'plates', keys: ['plate'] },
  { re: /^\/watchlist$/, view: 'watchlist', title: 'Watchlist', nav: 'watchlist' },
  { re: /^\/settings$/, view: 'settings', title: 'Settings', nav: 'settings' },
  { re: /^\/audit$/, view: 'audit', title: 'Audit log', nav: 'audit' },
];
const SHEET_ROUTES = new Set(['live', 'watchlist', 'settings', 'audit']);
// Paths that are files or API calls, never app pages.
const NOT_PAGES = /^\/(api|static|media)(\/|$)/;

function match(pathname) {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;
  for (const route of ROUTES) {
    const m = route.re.exec(path);
    if (!m) continue;
    const params = {};
    (route.keys || []).forEach((k, i) => {
      try { params[k] = decodeURIComponent(m[i + 1]); } catch { params[k] = m[i + 1]; }
    });
    return { route, params };
  }
  return null;
}

let unmount = null;
let renderToken = 0;
// The address (pathname + search) of the current history entry, as the router last saw it.
// popstate compares against it: a change of #fragment alone never remounts the view.
let rendered = null;

const currentPage = () => location.pathname + location.search;

// A view that changes the query with history.replaceState (or pushState) directly, rather
// than with replaceQuery(), would leave `rendered` behind, and the next #fragment change
// would look like a new page. Keep it in step with every same-document URL change.
for (const method of ['pushState', 'replaceState']) {
  const native = history[method];
  history[method] = function (...args) {
    const result = native.apply(this, args);
    rendered = currentPage();
    return result;
  };
}

function toSearch(query) {
  let params;
  if (query instanceof URLSearchParams) params = query;
  else if (query === undefined || query === null || typeof query === 'string') params = new URLSearchParams(query || '');
  else {
    params = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      for (const x of [v].flat()) if (x !== undefined && x !== null && x !== '') params.append(k, String(x));
    }
  }
  const s = params.toString();
  return s ? `?${s}` : '';
}

/** Put `query` in the address bar for the current page without remounting the view or
 *  adding a history entry: for views that keep filters or a range in the URL. `query` is a
 *  URLSearchParams, a string ("range=7d" or "?range=7d") or an object (null, undefined and
 *  '' values are left out; an array repeats its key). The #fragment and history.state are
 *  kept. Returns false when the browser refused the change (Safari limits how often). */
/** Like replaceQuery(), but adds a history entry, so Back returns to the query before:
 *  for a step a person takes on purpose, like a page of results. Back remounts the view at
 *  that address. Returns false when the browser refused the change. */
export function pushQuery(query) {
  const search = toSearch(query);
  if (search !== location.search) {
    try {
      history.pushState(null, '', location.pathname + search);
    } catch {
      return false;
    }
  }
  rendered = currentPage();
  return true;
}

export function replaceQuery(query) {
  const search = toSearch(query);
  if (search !== location.search) {
    try {
      history.replaceState(history.state, '', location.pathname + search + location.hash);
    } catch {
      return false;
    }
  }
  rendered = currentPage();
  return true;
}

function markNav(name) {
  for (const a of document.querySelectorAll('[data-route]')) {
    if (a.dataset.route === name) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  moreBtn.classList.toggle('is-current', SHEET_ROUTES.has(name));
}


function showLoadError(err) {
  console.error(err);
  viewEl.replaceChildren(emptyState({
    icon: 'x',
    title: 'This page did not load',
    body: `${sentence(errMessage(err))} Reload to try again.`,
    action: { label: 'Reload', kind: 'primary', fn: () => location.reload() },
  }));
}

/** Show the page for location. `scroll`: land at the top, which happens in the swap, as the new
 *  view replaces the old one (the old one keeps its scroll while it fades out). */
async function render({ focus = true, scroll = false } = {}) {
  const token = ++renderToken;
  let found = match(location.pathname);
  if (!found) {
    const missing = location.pathname;
    history.replaceState(null, '', '/');
    found = match('/');
    toast(`There is no page at ${missing}. Showing the overview.`);
  }
  const { route, params } = found;
  rendered = currentPage();

  // The old view's cleanup runs first, as the route changes: its timers, requests and
  // listeners stop now, so none of them writes onto the next page's URL or title while the
  // next view loads. Only its DOM stays, for the fade out (a cleanup cancels work; it does
  // not remove nodes).
  if (unmount) {
    const fn = unmount;
    unmount = null;
    try { fn(); } catch (err) { console.error('view cleanup failed', err); }
  }
  // Nothing modal outlives the page it was opened on.
  closeSheet();
  if (search) search.close({ restoreFocus: false });
  closeDialogs();
  viewEl.setAttribute('aria-busy', 'true');
  markNav(route.nav);
  setTitle(route.view === 'plate' ? params.plate : route.title);
  // The fading old view takes no clicks and holds no focus; the swap clears this.
  viewEl.inert = true;

  // The view module loads while the old view fades out (motion.js routeTransition); the swap
  // then only replaces the old DOM and mounts the new view.
  const loading = import(`./views/${route.view}.js`);
  loading.catch(() => { /* reported below */ });
  await routeTransition(viewEl, async () => {
    let mod = null;
    let loadError = null;
    try { mod = await loading; } catch (err) { loadError = err; }
    if (token !== renderToken) return; // a newer navigation won; it swaps the view

    viewEl.inert = false;
    if (scroll) window.scrollTo(0, 0); // with the new view, not under the fading old one
    viewEl.replaceChildren();
    if (loadError) {
      showLoadError(loadError);
    } else {
      try {
        const cleanup = mod.mount(viewEl, { ...params, query: new URLSearchParams(location.search) });
        const fn = typeof cleanup === 'function' ? cleanup : null;
        if (token !== renderToken) {
          // The view navigated away while mounting: that render found nothing to clean up.
          if (fn) try { fn(); } catch (err) { console.error('view cleanup failed', err); }
          return;
        }
        unmount = fn;
      } catch (err) {
        showLoadError(err);
      }
    }
    viewEl.removeAttribute('aria-busy');
    if (focus) viewEl.focus({ preventScroll: true });
  });
}

/** Go to an app path ("/plates?q=AXJL"). Pushes a history entry unless {replace: true}. */
export function navigate(path, { replace = false } = {}) {
  const url = new URL(path, location.href);
  if (url.origin !== location.origin || NOT_PAGES.test(url.pathname)) {
    location.assign(url.href);
    return;
  }
  closeSheet();
  const page = url.pathname + url.search;
  if (page === currentPage()) {
    // Same view: at most move to a fragment. The popstate this fires does not remount.
    if (url.hash && url.hash !== location.hash) location.hash = url.hash;
    return;
  }
  history[replace ? 'replaceState' : 'pushState'](null, '', page + url.hash);
  render({ scroll: true });
}

document.addEventListener('click', e => {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const a = e.target instanceof Element ? e.target.closest('a[href^="/"]') : null;
  if (!a || a.hasAttribute('download') || a.hasAttribute('target')) return;
  const href = a.getAttribute('href');
  if (href.startsWith('//') || NOT_PAGES.test(new URL(href, location.href).pathname)) return;
  e.preventDefault();
  navigate(href);
});

window.addEventListener('popstate', () => {
  if (currentPage() === rendered) return; // only the #fragment changed
  closeSheet();
  render({ scroll: true }); // Back/Forward land at the top, like a fresh visit
});

// The skip link moves focus to the content; it is not a navigation.
$('.skip').addEventListener('click', e => {
  e.preventDefault();
  viewEl.focus();
});

// ---- live stream (SSE) ---------------------------------------------------------------

const SSE_TYPES = ['alert', 'event.new', 'event.update', 'alerts.ack', 'settings', 'list', 'data.cleared',
  'camera.offline', 'camera.online'];
const CONN_LABELS = { connecting: 'Connecting…', live: 'Live', reconnecting: 'Reconnecting…' };
let source = null;
let retryTimer = null;
let retryDelay = 2000;
let probed = false; // one status probe per run of stream failures
let online = null;

function setConn(state) {
  for (const el of document.querySelectorAll('[data-conn]')) {
    el.dataset.state = state;
    el.querySelector('.conn-label').textContent = CONN_LABELS[state];
    if (el.classList.contains('conn-mini')) el.hidden = state !== 'reconnecting';
  }
}

function setOnline(value) {
  if (online === value) return;
  const reconnected = value && online === false;
  online = value;
  setConn(value ? 'live' : 'reconnecting');
  bus.emit('connection', { online: value });
  if (reconnected) { loadSettings(); refreshAlertCount(); loadCameraNames(); } // catch up on what changed while away
}

function connect() {
  clearTimeout(retryTimer);
  if (!('EventSource' in window)) { setConn('reconnecting'); return; }
  source = new EventSource('/api/stream');
  for (const type of SSE_TYPES) {
    source.addEventListener(type, e => {
      let data = {};
      try { data = e.data ? JSON.parse(e.data) : {}; } catch { /* keep {} for a malformed message */ }
      bus.emit(type, data);
    });
  }
  source.addEventListener('open', () => { retryDelay = 2000; probed = false; setOnline(true); });
  source.addEventListener('error', () => {
    setOnline(false);
    // The browser retries a dropped stream by itself; an HTTP error closes it for good,
    // so reconnect by hand with backoff.
    if (source && source.readyState === EventSource.CLOSED) {
      source.close();
      source = null;
      // An EventSource hides the status. If it was a 401 (signed out on the LAN), an
      // ordinary request sees it and api.js sends the browser to sign in.
      if (!probed) { probed = true; loadSettings(); }
      retryTimer = setTimeout(connect, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 30000);
    }
  });
}

// ---- settings the shell needs --------------------------------------------------------

let settings = { notify_sound: true, notify_browser: false };

// Browser notifications are a choice of each browser: the server setting (notify_browser)
// only allows them; this browser shows them when someone here turned them on and the
// browser granted permission. Any role may turn them on for their own browser.
const NOTIFY_HERE = 'platescan.notify.here';
export function notifyHere() {
  try { return localStorage.getItem(NOTIFY_HERE) === '1'; } catch { return false; }
}
export function setNotifyHere(on) {
  try {
    if (on) localStorage.setItem(NOTIFY_HERE, '1');
    else localStorage.removeItem(NOTIFY_HERE);
    return true;
  } catch { return false; } // storage blocked: the choice cannot be kept
}

async function loadSettings() {
  try {
    const r = await get('/api/settings');
    if (r && r.settings) settings = { ...settings, ...r.settings };
  } catch { /* the connection line already says the server is unreachable */ }
}

// ---- alerts --------------------------------------------------------------------------

let openAlerts = 0;
let alertQueue = []; // newest first; the banner shows alertQueue[0]
const cameraNames = new Map();
let audio = null;

function setAlertCount(n) {
  const before = openAlerts;
  openAlerts = Math.max(0, Math.floor(Number(n) || 0));
  for (const el of document.querySelectorAll('[data-alert-count]')) {
    el.hidden = openAlerts === 0;
    el.replaceChildren(h('span', { class: 'sr-only' }, ', '), openAlerts > 99 ? '99+' : String(openAlerts),
      h('span', { class: 'sr-only' }, openAlerts === 1 ? ' open alert' : ' open alerts'));
    if (openAlerts > before && el.getClientRects().length) pulse(el, { times: 1 }); // one more alert
  }
}

async function refreshAlertCount() {
  try {
    const list = await get('/api/alerts', { open: true });
    setAlertCount(Array.isArray(list) ? list.length : 0);
  } catch { /* keep the last count */ }
}

// Camera names are loaded up front (and again after a reconnect), so the banner, a live
// region, is written once with the name rather than rewritten, and re-read, when it arrives.
let namesLoading = null;
function loadCameraNames() {
  if (!namesLoading) {
    namesLoading = get('/api/cameras').then(cams => {
      for (const c of Array.isArray(cams) ? cams : []) cameraNames.set(c.id, c.name);
    }, () => { /* names fall back to "Camera <id>" */ }).finally(() => { namesLoading = null; });
  }
  return namesLoading;
}

/** Resolves once the name of `ev`'s camera is known, or after at most 1.5 s. */
function cameraNameFor(ev) {
  const id = ev && ev.camera_id;
  if (id === null || id === undefined || cameraNames.has(id)) return Promise.resolve();
  return Promise.race([loadCameraNames(), new Promise(resolve => { setTimeout(resolve, 1500); })]);
}

// The banner is fixed at the top of the content column, so it stays in view while the
// page scrolls; the header moves down by its height so it never hides the title or search.
function syncBannerSpace() {
  // Layout offsets, not getBoundingClientRect(): the banner's drop-in animation moves it with a
  // transform, and the header must make room for where it lands.
  const space = bannerEl.hidden ? 0 : Math.ceil(bannerEl.offsetTop + bannerEl.offsetHeight);
  document.documentElement.style.setProperty('--banner-space', `${space}px`);
}
if ('ResizeObserver' in window) new ResizeObserver(syncBannerSpace).observe(bannerEl);

let bannerDroppedAt = -Infinity; // when the banner last dropped in (performance.now())
const BANNER_DROP_MS = 300; // app.css .alert-banner.drop: --dur

function renderBanner({ pulse: arriving = false } = {}) {
  const a = alertQueue[0];
  // Re-rendering replaces the buttons; keep keyboard focus on the same action.
  const focused = bannerEl.contains(document.activeElement) ? document.activeElement.dataset.action : null;
  const wasHidden = bannerEl.hidden;
  // A banner still dropping in keeps its drop, whatever arrives meanwhile (a burst of alerts).
  const dropping = !wasHidden && performance.now() - bannerDroppedAt < BANNER_DROP_MS;
  if (!arriving) {
    if (!dropping) bannerEl.classList.remove('drop');
  }
  if (!a) {
    bannerEl.hidden = true;
    bannerEl.replaceChildren();
    syncBannerSpace();
    if (focused) viewEl.focus({ preventScroll: true });
    return;
  }
  const ev = a.event || {};
  // A test alert (from Settings) has no sighting behind it: no plate page, no place or time.
  const test = Boolean(a.test);
  const plate = test ? '' : ev.plate || '';
  const display = ev.display || ev.plate || 'Unknown plate';
  const label = alertLabel(a);
  const possible = isPossible(a.reason);
  const seen = ev.last_seen || ev.first_seen || Date.now() / 1000;
  const more = alertQueue.length - 1;

  bannerEl.classList.toggle('is-possible', possible); // orange: a lookalike read of a watched plate
  fill(bannerEl,
    h('span', { class: 'alert-icon' }, icon('bell')),
    h('div', { class: 'alert-body' },
      h('div', { class: 'alert-head' },
        readChip({ display, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected, size: 'sm' }),
        h('strong', { class: 'alert-label' }, label),
        possible && a.label ? h('span', { class: 'badge orange' }, 'Possible match') : null,
        test ? h('span', { class: 'badge neutral' }, 'Test') : null),
      test ? h('p', { class: 'alert-note' }, 'Real alerts also show where and when the plate was seen.')
        : pairs([whereOf(ev, cameraNames), ['Seen', fmtTime(seen)]])),
    !test && ev.crop_url ? h('img', {
      class: 'alert-crop', src: ev.crop_url, alt: `Photo of plate ${display}`, width: 96, height: 44, decoding: 'async',
    }) : null,
    // Every real alert is an unverified machine read until someone compares the photo.
    test ? null : verifyNotice(a.notice, { compact: true }),
    h('div', { class: 'alert-actions' },
      plate ? h('a', {
        class: 'btn sm primary', href: plateHref(plate), 'data-action': 'open', onClick: () => dropAlert(a),
      }, 'Open plate') : null,
      // An operator answers the alert for everyone, with what they found; a viewer only hides
      // the banner, and a test alert has nothing to answer.
      !test && canOperate() && typeof a.alert === 'number'
        ? outcomeChoice({ display, onPick: outcome => answerAlert(a, outcome) })
        : h('button', { type: 'button', class: 'btn sm', 'data-action': 'dismiss', onClick: () => dropAlert(a) },
          test ? 'Dismiss' : 'Hide'),
      more > 0 ? h('a', { class: 'alert-more', href: '/watchlist', 'data-action': 'more' },
        more === 1 ? '1 more alert' : `${more} more alerts`) : null),
  );
  bannerEl.hidden = false;
  syncBannerSpace();
  if (focused) (bannerEl.querySelector(`[data-action="${focused}"]`) || bannerEl.querySelector('button')).focus({ preventScroll: true });
  if (arriving) {
    // A new alert: the banner slides down from the top, or, already open, its card takes a
    // soft tint of its tone once.
    if (!dropping) bannerEl.classList.remove('drop');
    void bannerEl.offsetWidth; // restart the animation
    if (wasHidden) {
      bannerEl.classList.add('drop');
      bannerDroppedAt = performance.now();
    } else if (!dropping) {
      pulse(bannerEl, { tone: 'var(--alert-fill)', times: 1 });
    }
  }
}

function dropAlert(a) {
  alertQueue = alertQueue.filter(x => x !== a);
  renderBanner();
}

async function answerAlert(a, outcome) {
  try {
    await ackAlert(a.alert, outcome);
    dropAlert(a);
    toast(OUTCOMES[outcome].done, { kind: 'ok' });
  } catch (err) {
    toast(failed('Answering the alert', 'work', err), { kind: 'error' });
  }
}

// Browsers only allow sound after the user has interacted with the page, so the audio
// context is created (or resumed) inside the first activating click, tap or key press.
const UNLOCK_EVENTS = ['pointerdown', 'pointerup', 'keydown', 'touchend'];
function unlockAudio() {
  if (navigator.userActivation && !navigator.userActivation.isActive) return; // e.g. a lone modifier key
  try {
    if (!audio) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audio = new Ctx();
    }
    audio.resume().then(() => {
      if (audio && audio.state === 'running') {
        for (const type of UNLOCK_EVENTS) document.removeEventListener(type, unlockAudio, true);
      }
    }, () => {});
  } catch { audio = null; }
}
for (const type of UNLOCK_EVENTS) document.addEventListener(type, unlockAudio, true);

/** A short two-tone chime (880 Hz then 660 Hz). Returns false when the browser has not
 *  allowed sound yet (no click or key press on the page so far). */
function chime() {
  if (!audio || audio.state !== 'running') return false;
  const t0 = audio.currentTime + 0.02;
  [[880, 0], [660, 0.12]].forEach(([freq, offset]) => {
    const osc = audio.createOscillator();
    const gain = audio.createGain();
    const start = t0 + offset;
    const end = start + 0.12;
    osc.type = 'sine';
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0, start);
    gain.gain.linearRampToValueAtTime(0.15, start + 0.01);
    gain.gain.setValueAtTime(0.15, end - 0.02);
    gain.gain.linearRampToValueAtTime(0, end);
    osc.connect(gain).connect(audio.destination);
    osc.start(start);
    osc.stop(end + 0.01);
  });
  return true;
}

function notifyBrowser(a) {
  if (!settings.notify_browser || !notifyHere() || !('Notification' in window) || Notification.permission !== 'granted') return;
  const ev = a.event || {};
  const display = ev.display || ev.plate || '';
  const title = (a.test ? 'Test alert: ' : isPossible(a.reason) ? 'Possible match: ' : 'Plate alert: ') + display;
  const body = a.test ? 'Real alerts also show where and when the plate was seen.'
    : `${alertLabel(a)}\n${whereOf(ev, cameraNames).join(': ')}`;
  try {
    const n = new Notification(title, { body, tag: `platescan-alert-${a.alert ?? 'test'}` });
    n.onclick = () => {
      window.focus();
      if (ev.plate && !a.test) navigate(plateHref(ev.plate));
      n.close();
    };
  } catch { /* this browser only shows notifications from a service worker */ }
}

bus.on('alert', async data => {
  if (!data || typeof data !== 'object') return;
  if (!data.test) setAlertCount(openAlerts + 1);
  if (settings.notify_sound) chime();
  // Queued at once, so an answer to it from another tab (alerts.ack) that arrives while a
  // camera name loads still finds it.
  alertQueue = [data, ...alertQueue].slice(0, 20);
  renderBanner({ pulse: true });
  const ev = data.event;
  const unnamed = ev && ev.camera_id != null && !cameraNames.has(ev.camera_id);
  if (unnamed) await cameraNameFor(ev); // a camera added since the page loaded: name it too
  if (unnamed && alertQueue[0] === data) renderBanner(); // still the one shown
  notifyBrowser(data);
});
bus.on('alerts.ack', data => {
  const id = data && data.id;
  const ids = data && Array.isArray(data.ids) ? new Set(data.ids.map(Number)) : null;
  const before = alertQueue.length;
  alertQueue = ids ? alertQueue.filter(a => !ids.has(a.alert))
    : id === undefined || id === null ? alertQueue.filter(a => a.test) : alertQueue.filter(a => a.alert !== id);
  if (alertQueue.length !== before) renderBanner();
  refreshAlertCount();
});
bus.on('data.cleared', () => { alertQueue = []; renderBanner(); refreshAlertCount(); });
// A camera that stops working (after a couple of minutes) and comes back: a toast either
// way; the Cameras and Overview views update their own panels from the same messages.
bus.on('camera.offline', data => {
  const name = (data && data.camera && data.camera.name) || 'A camera';
  const since = data && data.since ? ` Not working since ${fmtTime(data.since)}.` : '';
  toast(`${name} is offline.${since}`, {
    kind: 'error', timeout: 0, action: { label: 'Open Cameras', fn: () => navigate('/cameras') },
  });
});
bus.on('camera.online', data => {
  const name = (data && data.camera && data.camera.name) || 'A camera';
  toast(`${name} is working again.`, { kind: 'ok' });
});
bus.on('settings', loadSettings);

// ---- global search -------------------------------------------------------------------

const SEARCH_HINT = 'Type part of a plate. Use * for any run of characters and ? for one.';
let search = null;

function openSearch() {
  if (search) { search.input.focus(); return; }
  const opener = document.activeElement;
  let options = [];
  let active = -1;
  let seq = 0;
  let shownFor = '';

  const input = h('input', {
    type: 'search', class: 'search-input', placeholder: 'Plate or pattern, like AXJL*', autocomplete: 'off',
    spellcheck: 'false', autocapitalize: 'characters', enterkeyhint: 'go', role: 'combobox',
    'aria-label': 'Search plates', 'aria-expanded': 'false', 'aria-controls': 'search-results', 'aria-autocomplete': 'list',
  });
  const status = h('p', { class: 'search-status', role: 'status' }, SEARCH_HINT);
  const list = h('ul', { class: 'search-results', id: 'search-results', role: 'listbox', 'aria-label': 'Plates' });
  const el = h('dialog', { class: 'dialog search', 'aria-label': 'Search plates' },
    h('div', { class: 'dialog-inner' },
      h('div', { class: 'search-field' }, icon('search'), input,
        h('button', { type: 'button', class: 'icon-btn sm', 'aria-label': 'Close search', onClick: () => close() }, icon('x'))),
      status, list));

  // Also the dialog's "close" listener, which passes the event: focus goes back by default.
  function close({ restoreFocus = true } = {}) {
    if (!search) return;
    search = null;
    run.cancel();
    if (el.open) el.close();
    el.remove();
    if (restoreFocus && opener && opener.isConnected && typeof opener.focus === 'function') opener.focus({ preventScroll: true });
  }

  function go(href) { close(); navigate(href); }

  function setActive(i) {
    active = i;
    list.querySelectorAll('[role="option"]').forEach((li, j) => li.setAttribute('aria-selected', String(j === i)));
    const current = list.children[i];
    if (current) {
      input.setAttribute('aria-activedescendant', current.id);
      current.scrollIntoView({ block: 'nearest' });
    } else {
      input.removeAttribute('aria-activedescendant');
    }
  }

  function show(q, items, error) {
    shownFor = q;
    const latest = new Map();
    for (const ev of items) {
      if (!ev || !ev.plate) continue;
      const prev = latest.get(ev.plate);
      const seen = ev.last_seen || ev.first_seen || 0;
      if (!prev || seen > prev.seen) latest.set(ev.plate, { ev, seen });
    }
    options = [...latest.values()].map(({ ev, seen }) => ({
      href: plateHref(ev.plate),
      kids: [readChip({
        display: ev.display || ev.plate, read: ev.read, chars: ev.chars, match: ev.match_kind, corrected: ev.corrected, size: 'sm',
      }),
        h('span', { class: 'search-meta' }, 'Last seen ', h('time', { title: fmtTime(seen) }, timeAgo(seen)))],
    }));
    options.push({
      href: `/plates?q=${encodeURIComponent(q)}`,
      kids: [icon('search'), h('span', { class: 'search-all' }, `Search all plates for “${q}”`)],
    });
    list.replaceChildren(...options.map((o, i) => h('li', {
      id: `search-option-${i}`, role: 'option', 'aria-selected': 'false',
      onClick: () => go(o.href), onPointerMove: () => { if (active !== i) setActive(i); },
    }, o.kids)));
    input.setAttribute('aria-expanded', 'true');
    status.textContent = error ? failed('Search', 'work', error)
      : latest.size ? '' : `No plate matches “${q}”.`;
    setActive(0);
  }

  const run = debounce(async () => {
    const q = input.value.trim();
    const mine = ++seq;
    if (!q) {
      shownFor = '';
      options = [];
      list.replaceChildren();
      input.setAttribute('aria-expanded', 'false');
      status.textContent = SEARCH_HINT;
      setActive(-1);
      return;
    }
    let items = [];
    let error = null;
    try {
      const r = await get('/api/events', { q, limit: 8 });
      items = r && Array.isArray(r.items) ? r.items : [];
    } catch (err) {
      error = errMessage(err) || 'The server did not answer.';
    }
    if (mine === seq && search) show(q, items, error);
  }, 150);

  input.addEventListener('input', run);
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); close(); return; }
    if (e.key === 'ArrowDown' && options.length) { e.preventDefault(); setActive(Math.min(active + 1, options.length - 1)); }
    else if (e.key === 'ArrowUp' && options.length) { e.preventDefault(); setActive(Math.max(active - 1, 0)); }
    else if (e.key === 'Enter' && !e.isComposing) {
      e.preventDefault();
      const q = input.value.trim();
      if (q && q === shownFor && options[active]) go(options[active].href);
      else if (q) go(`/plates?q=${encodeURIComponent(q)}`);
    }
  });
  el.addEventListener('close', close);
  let downOnBackdrop = false;
  el.addEventListener('pointerdown', e => { downOnBackdrop = e.target === el; });
  el.addEventListener('click', e => { if (e.target === el && downOnBackdrop) close(); });

  search = { input, close };
  document.body.append(el);
  el.showModal();
  input.focus();
}

// Shortcuts do not stack the search on top of another open dialog.
const otherDialogOpen = () => [...document.querySelectorAll('dialog[open]')].some(d => !d.classList.contains('search'));
$('#search-btn').addEventListener('click', openSearch);
onKey('mod+k', () => { if (search) search.close(); else if (!otherDialogOpen()) openSearch(); });
onKey('/', () => { if (!otherDialogOpen()) openSearch(); });

// ---- theme ---------------------------------------------------------------------------

const THEMES = ['system', 'light', 'dark'];
const THEME_NAMES = { system: 'follows the system', light: 'light', dark: 'dark' };
const THEME_ICONS = { system: 'contrast', light: 'sun', dark: 'moon' };
const themeBtn = $('#theme-btn');

function storedTheme() {
  try {
    const t = localStorage.getItem('platescan.theme');
    return THEMES.includes(t) ? t : 'system';
  } catch { return 'system'; }
}

function applyTheme(theme) {
  if (theme === 'system') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  const next = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length];
  const label = `Theme: ${THEME_NAMES[theme]}. Switch to ${next === 'system' ? 'the system theme' : next}`;
  themeBtn.replaceChildren(icon(THEME_ICONS[theme]));
  themeBtn.setAttribute('aria-label', label);
  themeBtn.title = label;
  themeBtn.dataset.theme = theme;
}

themeBtn.addEventListener('click', () => {
  const current = THEMES.includes(themeBtn.dataset.theme) ? themeBtn.dataset.theme : 'system';
  const theme = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
  try { localStorage.setItem('platescan.theme', theme); } catch { /* storage blocked: applies for this visit */ }
  // The colours cross-fade (0.4 s) on the body and the big surfaces only (app.css
  // .theme-fade); everything else changes at once. Nothing fades under reduced motion.
  const root = document.documentElement;
  clearTimeout(themeFadeTimer);
  if (!reducedMotion()) {
    root.classList.add('theme-fade');
    themeFadeTimer = setTimeout(() => root.classList.remove('theme-fade'), 450);
  }
  applyTheme(theme);
});
let themeFadeTimer = null;

// ---- phone "More" sheet --------------------------------------------------------------

function closeSheet() { if (sheetEl.open) sheetEl.close(); }

moreBtn.addEventListener('click', () => {
  sheetEl.showModal();
  moreBtn.setAttribute('aria-expanded', 'true');
});
sheetEl.addEventListener('close', () => moreBtn.setAttribute('aria-expanded', 'false'));
sheetEl.addEventListener('click', e => {
  if (e.target === sheetEl || (e.target instanceof Element && e.target.closest('[data-close]'))) closeSheet();
});
matchMedia('(min-width: 900px)').addEventListener('change', e => { if (e.matches) closeSheet(); });

// ---- account (sidebar footer, phone More sheet) ---------------------------------------

const accountBtn = $('#account-btn');
const sheetAccount = $('#sheet-account');
accountBtn.addEventListener('click', openAccount);

function renderAccount(me) {
  accountBtn.hidden = !me;
  sheetAccount.hidden = !me;
  if (!me) return;
  const role = me.role_name || me.role;
  accountBtn.setAttribute('aria-label', `Account: ${me.username}, ${role}`);
  accountBtn.replaceChildren(avatar(me),
    h('span', { class: 'account-name' }, h('strong', null, me.username), h('span', null, role)),
    icon('chevron-right'));
  sheetAccount.replaceChildren(accountPanel({ before: fn => { closeSheet(); fn(); } }));
  // Pages the role cannot use at all leave the navigation (the page itself says why, if opened).
  const hide = { scan: !canOperate(), live: !canOperate(), audit: !isAdmin() };
  for (const a of document.querySelectorAll('[data-route]')) {
    if (a.dataset.route in hide) (a.closest('li') || a).hidden = hide[a.dataset.route];
  }
}
onMe(renderAccount);

// ---- start ---------------------------------------------------------------------------

for (const el of document.querySelectorAll('[data-icon]')) el.append(icon(el.dataset.icon));
$('#search-kbd').textContent = `${modKey}${modKey.length > 1 ? ' ' : ''}K`;
$('#search-btn').setAttribute('aria-keyshortcuts', `${isMac ? 'Meta' : 'Control'}+K /`);
if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
applyTheme(storedTheme());
setConn('connecting');

// Who is signed in comes first: every view shows only what the role can do. A password an
// administrator set must be replaced before anything else loads.
async function start() {
  let me = null;
  try {
    me = await loadMe();
  } catch (err) {
    if (err && err.status === 401) return; // api.js is taking the browser to the sign-in page
    showLoadError(err);
    return;
  }
  if (me && me.must_change) {
    viewEl.replaceChildren();
    while (!(await changePassword({ required: true }))) { /* only Sign out leaves it */ }
  }
  render({ focus: false });
  connect();
  loadSettings();
  refreshAlertCount();
  loadCameraNames();
}
start();
