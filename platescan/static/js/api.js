// Thin fetch layer: JSON in and out, server error text surfaced as ApiError.message.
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

async function request(path, init) {
  try {
    return await fetch(path, init);
  } catch (err) {
    if (err && err.name === 'AbortError') throw err;
    throw new ApiError(UNREACHABLE, 0); // fetch rejects with a TypeError when the server is down
  }
}

async function handle(r) {
  if (r.ok) {
    const type = r.headers.get('content-type') || '';
    return type.includes('application/json') ? r.json() : r.text();
  }
  let detail;
  try { detail = (await r.json()).detail; } catch { /* not JSON */ }
  throw new ApiError(detailText(detail, r.statusText || `Request failed (${r.status})`), r.status);
}

function qs(params) {
  if (!params) return '';
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : '';
}

export async function get(path, params) {
  return handle(await request(path + qs(params), { headers: { Accept: 'application/json' } }));
}

export async function send(method, path, body) {
  return handle(await request(path, {
    method, headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  }));
}

export function upload(path, field, file, { onProgress, params } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path + qs(params));
    xhr.responseType = 'json';
    if (onProgress) xhr.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response);
      else reject(new ApiError(detailText(xhr.response && xhr.response.detail, `Upload failed (${xhr.status})`), xhr.status));
    };
    xhr.onerror = () => reject(new ApiError(UNREACHABLE, 0));
    const fd = new FormData();
    fd.append(field, file, file.name || 'upload');
    xhr.send(fd);
  });
}

export function url(path, params) { return path + qs(params); }
