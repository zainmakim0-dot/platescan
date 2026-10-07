// Audit log (administrators): who signed in, and what they searched, opened, changed and
// exported, newest first. Filters (person, action, dates, text) live in the URL query, like
// Plates. "Check the log" asks the server to re-walk the hash chain; "Download CSV" asks for
// a reason first, as every export does.
import { get } from '../api.js';
import { replaceQuery, setTitle } from '../app.js';
import { reveal } from '../motion.js';
import { isAdmin } from '../session.js';
import {
  debounce, emptyState, exportWithReason, failed, fmtTime, h, icon, isoTime, needsRole, timeAgo, uid,
} from '../ui.js';
import { ROLE_NAMES } from './settings-accounts.js';

const PAGE = 50;
const nf = new Intl.NumberFormat();

/** "2026-10-05" (a date input's value) -> Unix seconds at local midnight, or null. */
function dayStart(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
  if (!m) return null;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])).getTime() / 1000;
}

/** "2026-10-05" -> Unix seconds at the next local midnight (the end of that day), or null.
 *  Not a fixed 86400 seconds later: a day when the clocks change is 23 or 25 hours long. */
function dayEnd(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
  if (!m) return null;
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + 1).getTime() / 1000;
}

function readState(q) {
  const page = Math.max(1, Math.floor(Number(q.get('page')) || 1));
  return {
    user: q.get('user') || '', action: q.get('action') || '', from: q.get('from') || '', to: q.get('to') || '',
    q: q.get('q') || '', page,
  };
}

export function mount(root, params) {
  setTitle('Audit log');
  if (!isAdmin()) {
    root.replaceChildren(needsRole({
      title: 'The audit log is for administrators',
      body: 'It records who signed in, and what they searched, opened, changed and exported. Ask an administrator if you need something from it.',
    }));
    return undefined;
  }

  let alive = true;
  let seq = 0;
  let state = readState(params.query || new URLSearchParams());
  let actions = {};
  const life = new AbortController();
  const opts = { signal: life.signal };

  // ---- filters ----
  const ids = { user: uid('au-user'), action: uid('au-action'), from: uid('au-from'), to: uid('au-to'), q: uid('au-q') };
  const userSel = h('select', { id: ids.user }, h('option', { value: '' }, 'Everyone'));
  const actionSel = h('select', { id: ids.action }, h('option', { value: '' }, 'Every action'));
  const fromIn = h('input', { id: ids.from, type: 'date', value: state.from });
  const toIn = h('input', { id: ids.to, type: 'date', value: state.to });
  const qIn = h('input', {
    id: ids.q, type: 'search', value: state.q, autocomplete: 'off', spellcheck: 'false', placeholder: 'Plate, name or reason',
  });
  const clearBtn = h('button', { type: 'button', class: 'btn sm plain', onClick: clearFilters }, 'Clear filters');
  const field = (id, label, input, cls) => h('div', { class: ['field', cls] }, h('label', { for: id }, label), input);
  const filters = h('form', { class: 'au-filters', role: 'search', 'aria-label': 'Filter the audit log', onSubmit: e => e.preventDefault() },
    field(ids.q, 'Search', qIn, 'au-q'),
    field(ids.user, 'Person', userSel),
    field(ids.action, 'Action', actionSel),
    field(ids.from, 'From', fromIn),
    field(ids.to, 'To', toIn),
    h('div', { class: 'au-clear' }, clearBtn));

  // ---- integrity and download ----
  const verifyOut = h('p', { class: 'au-verify', role: 'status' });
  const verifyBtn = h('button', { type: 'button', class: 'btn sm' }, icon('shield'), 'Check the log');
  verifyBtn.addEventListener('click', async () => {
    verifyBtn.disabled = true;
    verifyOut.replaceChildren(h('span', { class: 'muted' }, 'Checking every entry…'));
    try {
      const r = await get('/api/audit/verify', null, opts);
      if (!alive) return;
      const checked = nf.format(Number(r && r.checked) || 0);
      verifyOut.replaceChildren(r && r.ok
        ? h('span', { class: 'badge green' }, `Intact: ${checked} entries checked, none changed`)
        : h('span', { class: 'badge red' },
          `Changed: entry #${r && r.broken_at != null ? r.broken_at : '?'} does not match the entries before it`));
    } catch (err) {
      if (alive) verifyOut.replaceChildren(h('span', { class: 's-error' }, failed('The check', 'run', err)));
    } finally {
      verifyBtn.disabled = false;
    }
  });
  const csvBtn = h('button', { type: 'button', class: 'btn sm' }, icon('download'), 'Download CSV');
  csvBtn.addEventListener('click', () => exportWithReason({
    href: `/api/audit.csv${toQuery(apiFilters(), true)}`, file: 'platescan-audit.csv', what: 'the audit log as CSV',
  }));

  // ---- results ----
  const count = h('h2', { class: 'au-count', id: uid('au-count') });
  const status = h('p', { class: 'sr-only', role: 'status' });
  const range = h('span', { class: 'au-range' });
  const prev = h('button', { type: 'button', class: 'btn sm', onClick: () => setPage(state.page - 1) }, icon('chevron-left'), 'Previous');
  const next = h('button', { type: 'button', class: 'btn sm', onClick: () => setPage(state.page + 1) }, 'Next', icon('chevron-right'));
  const pager = h('nav', { class: 'au-pager', 'aria-label': 'Pages' }, range, prev, next);
  const tbody = h('tbody');
  const table = h('div', { class: 'table-wrap au-table-wrap' },
    h('table', { class: 'table au-table', 'aria-labelledby': count.id },
      h('thead', null, h('tr', null,
        ['Time', 'Person', 'Action', 'Plate, search or item', 'Reason for access', 'Address'].map(t => h('th', { scope: 'col' }, t)))),
      tbody));
  const empty = h('div', { class: 'au-empty', hidden: true });

  root.append(h('div', { class: 'v-audit' },
    h('p', { class: 'au-lede' }, 'Every sign-in, search, plate opened, change and export, with the person, their reason and where from. '
      + 'Each entry is chained to the one before it, so a changed or removed entry shows up when the log is checked.'),
    h('div', { class: 'au-tools' }, verifyBtn, csvBtn, verifyOut),
    filters,
    h('header', { class: 'au-head' }, count, pager),
    status, table, empty));

  // ---- state <-> URL and API ----
  function apiFilters() {
    const f = { user: state.user, action: state.action, q: state.q.trim() };
    const since = dayStart(state.from);
    const until = dayEnd(state.to);
    if (since !== null) f.since = since;
    if (until !== null) f.until = until; // through the end of that day
    return f;
  }

  function toQuery(obj, leading) {
    const u = new URLSearchParams();
    for (const [k, v] of Object.entries(obj)) if (v !== undefined && v !== null && v !== '') u.set(k, String(v));
    const s = u.toString();
    return s ? `${leading ? '?' : ''}${s}` : '';
  }

  function writeUrl() {
    replaceQuery({ ...state, q: state.q.trim(), page: state.page > 1 ? state.page : null });
  }

  function update(change) {
    state = { ...state, ...change, page: 1 };
    writeUrl();
    load();
  }
  function setPage(p) {
    state = { ...state, page: Math.max(1, p) };
    writeUrl();
    load({ focus: true });
  }
  function clearFilters() {
    state = readState(new URLSearchParams());
    userSel.value = '';
    actionSel.value = '';
    fromIn.value = '';
    toIn.value = '';
    qIn.value = '';
    writeUrl();
    load();
    qIn.focus();
  }

  const typed = debounce(() => update({ q: qIn.value }), 250);
  qIn.addEventListener('input', typed);
  userSel.addEventListener('change', () => update({ user: userSel.value }));
  actionSel.addEventListener('change', () => update({ action: actionSel.value }));
  fromIn.addEventListener('change', () => update({ from: fromIn.value }));
  toIn.addEventListener('change', () => update({ to: toIn.value }));

  // ---- rows ----
  function whatCell(it) {
    const reason = it.detail && typeof it.detail === 'object' && typeof it.detail.reason === 'string' ? it.detail.reason : '';
    const main = it.target ? h('span', null, it.target)
      : it.query ? h('span', null, '“', it.query, '”')
        : h('span', { class: 'muted' }, '—');
    return h('td', { class: 'wrap au-what' }, main, reason ? h('span', { class: 'au-sub' }, 'Why: ', reason) : null);
  }

  function row(it) {
    return h('tr', { 'data-id': it.id },
      h('td', { class: 'au-time' },
        h('time', { datetime: isoTime(it.at), title: timeAgo(it.at) }, fmtTime(it.at)),
        h('span', { class: 'au-sub' }, `#${it.id}`)),
      h('td', { class: 'au-who' }, h('span', null, it.username || '—'),
        it.role ? h('span', { class: 'au-sub' }, ROLE_NAMES[it.role] || it.role) : null),
      h('td', { class: 'wrap' }, it.action_label || actions[it.action] || 'Other action'),
      whatCell(it),
      h('td', { class: 'wrap' }, it.purpose || h('span', { class: 'muted' }, 'None given')),
      h('td', { class: 'au-ip' }, it.ip || '—'));
  }

  function fillActions(map) {
    if (!map || typeof map !== 'object' || actionSel.options.length > 1) return;
    actions = map;
    const entries = Object.entries(map).sort((a, b) => String(a[1]).localeCompare(String(b[1])));
    actionSel.append(...entries.map(([k, label]) => h('option', { value: k }, label)));
    actionSel.value = state.action;
  }

  async function loadUsers() {
    try {
      const users = await get('/api/users', null, opts);
      if (!alive || !Array.isArray(users)) return;
      const names = users.map(u => u.username).sort((a, b) => a.localeCompare(b));
      // A filter for someone since removed still shows (their entries stay in the log).
      if (state.user && !names.includes(state.user)) names.push(state.user);
      userSel.append(...names.map(n => h('option', { value: n }, n)));
      userSel.value = state.user;
    } catch { /* the filter keeps Everyone */ }
  }

  async function load({ focus = false } = {}) {
    const mine = ++seq;
    const filtered = Boolean(state.user || state.action || state.from || state.to || state.q.trim());
    clearBtn.hidden = !filtered;
    let r;
    try {
      r = await get('/api/audit', { ...apiFilters(), limit: PAGE, offset: (state.page - 1) * PAGE }, opts);
    } catch (err) {
      if (!alive || mine !== seq) return;
      table.hidden = true;
      pager.hidden = true;
      count.textContent = 'Audit log';
      empty.hidden = false;
      empty.replaceChildren(emptyState({
        icon: 'x', title: 'The audit log did not load', level: 3, body: failed('The audit log', 'load', err),
        action: { label: 'Try again', kind: 'primary', fn: () => load() },
      }));
      return;
    }
    if (!alive || mine !== seq) return;
    fillActions(r.actions);
    const items = Array.isArray(r.items) ? r.items : [];
    const total = Number(r.total) || 0;
    const pages = Math.max(1, Math.ceil(total / PAGE));
    if (state.page > pages && total) { setPage(pages); return; }
    count.textContent = `${nf.format(total)} ${total === 1 ? 'entry' : 'entries'}`;
    status.textContent = count.textContent;
    const first = total ? (state.page - 1) * PAGE + 1 : 0;
    range.textContent = total ? `${nf.format(first)}–${nf.format(first + items.length - 1)} of ${nf.format(total)}` : '';
    prev.disabled = state.page <= 1;
    next.disabled = state.page >= pages;
    pager.hidden = total <= PAGE;
    table.hidden = !items.length;
    empty.hidden = Boolean(items.length);
    if (!items.length) {
      empty.replaceChildren(emptyState({
        icon: 'search', level: 3,
        title: filtered ? 'Nothing matches these filters' : 'Nothing recorded yet',
        body: filtered ? 'Try a wider date range, or clear the filters.' : 'Entries appear as people sign in and use platescan.',
        action: filtered ? { label: 'Clear filters', fn: clearFilters } : null,
      }));
    }
    tbody.replaceChildren(...items.map(row));
    reveal([...tbody.children].slice(0, 20), null, { stagger: 15 });
    if (focus) count.focus?.();
  }

  count.tabIndex = -1;
  loadUsers();
  load();

  return () => {
    alive = false;
    life.abort();
    typed.cancel();
  };
}
