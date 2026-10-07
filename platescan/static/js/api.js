// Thin fetch layer: JSON in and out, server error text surfaced as ApiError.message.
// Every call takes an optional {signal} (an AbortSignal); an abort rejects with the
// abort's own error (an AbortError), never with an ApiError.
import { toast } from './ui.js';

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

const UNREACHABLE = 'Could not reach platescan. Is the server running?';

// FastAPI sends a string, or for validation errors (422) a list of {loc, msg, type}.
function detailText(detail, fallback) {
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    const msgs = detail.map(d => (d && typeof d === 'object' ? d.msg : d)).filter(m => typeof m === 'string' && m);
    if (msgs.length) return msgs.join('; ');
  }
  if (detail === undefined || detail === null || detail === '') return fallback;
  return JSON.stringify(detail);
}

const isAbort = (err, signal) => (signal && signal.aborted) || (err && err.name === 'AbortError');

// ---- signed out ---------------------------------------------------------------------
// Every API call needs a session cookie; without it (or once it expires) the server answers
// 401. Send the browser to the sign-in page once, and come back here afterwards. If a 401
// arrives within a minute of being sent there, the cookie did not stick (cookies blocked,
// say): offer the sign-in page instead of bouncing to it again.

const SIGNIN_KEY = 'platescan.signin';
const SIGNIN_LOOP_MS = 60000;
let signingIn = false;

function signInAgain() {
  if (signingIn) return;
  signingIn = true;
  const here = location.pathname + location.search;
  const target = `/login?next=${encodeURIComponent(here)}`;
  let last = 0;
  try {
    last = Number(sessionStorage.getItem(SIGNIN_KEY)) || 0;
    sessionStorage.setItem(SIGNIN_KEY, String(Date.now()));
  } catch { /* storage blocked: no loop guard beyond this page */ }
  if (location.pathname === '/login' || Date.now() - last < SIGNIN_LOOP_MS) {
    toast('This browser did not keep your sign-in. Allow cookies for this address, then sign in again.', {
      kind: 'error', timeout: 0, action: { label: 'Sign in', fn: () => location.assign(target) },
    });
    return;
  }
  location.assign(target);
}
/** The app loaded signed in: a later 401 goes straight to the sign-in page again. */
export function markSignedIn() {
  try { sessionStorage.removeItem(SIGNIN_KEY); } catch { /* storage blocked */ }
}
// Coming back with Back restores this page from the cache with the flag still set.
window.addEventListener('pageshow', e => { if (e.persisted) signingIn = false; });

// An administrator set this account's password: until its owner chooses one, every call but
// /api/me and /api/me/password answers 403 with the header X-Platescan-Error: must-change.
// The shell asks for a new password.
const MUST_CHANGE = 'must-change';
let mustChangeHook = null;

/** onMustChange(fn): fn() runs when a request is refused until the password is changed. */
export function onMustChange(fn) { mustChangeHook = fn; }

function refused(status, marker) {
  if (status === 401) signInAgain();
  else if (status === 403 && marker === MUST_CHANGE && mustChangeHook) mustChangeHook();
}

// ---- requests ------------------------------------------------------------------------

async function request(path, init) {
  let r;
  try {
    r = await fetch(path, init);
  } catch (err) {
    if (isAbort(err, init.signal)) throw err;
    throw new ApiError(UNREACHABLE, 0); // fetch rejects with a TypeError when the server is down
  }
  return r;
}

async function handle(r, signal) {
  if (r.ok) {
    const type = r.headers.get('content-type') || '';
    return type.includes('application/json') ? r.json() : r.text();
  }
  let detail;
  try {
    detail = (await r.json()).detail;
  } catch (err) {
    if (isAbort(err, signal)) throw err; /* otherwise the body is not JSON */
  }
  const message = detailText(detail, r.statusText || `Request failed (${r.status})`);
  refused(r.status, r.headers.get('X-Platescan-Error'));
  throw new ApiError(message, r.status);
}

function qs(params) {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : '';
}

/** download(path, {signal}) -> {blob, name}: a file the server sends, fetched whole, so a
 *  refusal (signed out, not allowed, a bad filter) is an ApiError with the server's reason
 *  instead of a broken download. `name` is the server's filename, or ''. */
export async function download(path, { signal } = {}) {
  const r = await request(path, { signal });
  if (!r.ok) await handle(r, signal); // throws the server's reason
  const cd = r.headers.get('content-disposition') || '';
  const m = /filename\*=UTF-8''([^;]+)/i.exec(cd) || /filename="?([^";]+)"?/i.exec(cd);
  let name = '';
  try { name = m ? decodeURIComponent(m[1].trim()) : ''; } catch { name = m[1].trim(); }
  return { blob: await r.blob(), name };
}

/** get(path, params, {signal}) -> the parsed JSON (or text). */
export async function get(path, params, { signal } = {}) {
  return handle(await request(path + qs(params), { headers: { Accept: 'application/json' }, signal }), signal);
}

/** send(method, path, body, {signal}) -> the parsed JSON (or text). */
export async function send(method, path, body, { signal } = {}) {
  return handle(await request(path, {
    method, headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body), signal,
  }), signal);
}

const abortError = () => new DOMException('The upload was stopped.', 'AbortError');

/** upload(path, field, file, {onProgress, params, signal}): a multipart POST with upload
 *  progress (0..1). An abort stops the transfer and rejects with an AbortError. */
export function upload(path, field, file, { onProgress, params, signal } = {}) {
  return new Promise((resolve, reject) => {
    if (signal && signal.aborted) { reject(abortError()); return; }
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    const done = () => { if (signal) signal.removeEventListener('abort', onAbort); };
    xhr.open('POST', path + qs(params));
    xhr.responseType = 'json';
    if (onProgress) xhr.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      done();
      if (xhr.status >= 200 && xhr.status < 300) { resolve(xhr.response); return; }
      const message = detailText(xhr.response && xhr.response.detail, `Upload failed (${xhr.status})`);
      refused(xhr.status, xhr.getResponseHeader('X-Platescan-Error'));
      reject(new ApiError(message, xhr.status));
    };
    xhr.onerror = () => { done(); reject(new ApiError(UNREACHABLE, 0)); };
    xhr.onabort = () => { done(); reject(abortError()); };
    if (signal) signal.addEventListener('abort', onAbort, { once: true });
    const fd = new FormData();
    fd.append(field, file, file.name || 'upload');
    xhr.send(fd);
  });
}

export function url(path, params) { return path + qs(params); }

/** Sign out: end the session on the server, then go to the sign-in page. */
export async function signOut() {
  try { await fetch('/logout', { method: 'POST', redirect: 'manual' }); } catch { /* signed out below anyway */ }
  markSignedIn();
  location.assign('/login');
}
