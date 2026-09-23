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

// ---- signed out on the LAN -----------------------------------------------------------
// Another device on the LAN needs the access-code cookie; without it (or once it expires)
// every API call answers 401. Send the browser to the sign-in page once, and come back here
// afterwards. If a 401 arrives within a minute of being sent there, the cookie did not stick
// (cookies blocked, say): offer the sign-in page instead of bouncing to it again.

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
    toast('This browser did not keep the access code. Allow cookies for this address, then enter the code again.', {
      kind: 'error', timeout: 0, action: { label: 'Enter code', fn: () => location.assign(target) },
    });
    return;
  }
  location.assign(target);
}
// Coming back with Back restores this page from the cache with the flag still set.
window.addEventListener('pageshow', e => { if (e.persisted) signingIn = false; });

// ---- requests ------------------------------------------------------------------------

async function request(path, init) {
  let r;
  try {
    r = await fetch(path, init);
  } catch (err) {
    if (isAbort(err, init.signal)) throw err;
    throw new ApiError(UNREACHABLE, 0); // fetch rejects with a TypeError when the server is down
  }
  if (r.status === 401) signInAgain();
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
  throw new ApiError(detailText(detail, r.statusText || `Request failed (${r.status})`), r.status);
}

function qs(params) {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : '';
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
      if (xhr.status === 401) signInAgain();
      reject(new ApiError(detailText(xhr.response && xhr.response.detail, `Upload failed (${xhr.status})`), xhr.status));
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
