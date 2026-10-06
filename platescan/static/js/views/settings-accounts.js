// Settings, for administrators: Users (who can sign in, and as what) and Sign-in (the
// reasons for access everyone is asked for). Built with the Settings page's own parts
// (`kit`: group, box, savedSlot, errorLine, setError, save, switchRow, syncers, dialogs,
// alive), so they look and save like every other group there.
import { get, send } from '../api.js';
import { MIN_PASSWORD, avatar, session } from '../session.js';
import { dialog, failed, fmtTime, h, icon, timeAgo, toast, uid } from '../ui.js';

export const ROLE_NAMES = { viewer: 'Viewer', operator: 'Operator', admin: 'Administrator' };
const ROLE_HINT = 'Viewers look at plates, cameras and alerts. Operators also scan, watch plates, correct reads and '
  + 'dismiss alerts. Administrators also change settings, cameras and accounts, export, and see the audit log.';

/** A password that is easy to read out: four groups of four letters and digits, no lookalikes. */
function suggestPassword() {
  const chars = 'abcdefghjkmnpqrstuvwxyz23456789';
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  const s = [...bytes].map(b => chars[b % chars.length]).join('');
  return s.match(/.{4}/g).join('-');
}

function roleSelect(value, attrs = {}) {
  const sel = h('select', attrs, Object.entries(ROLE_NAMES).map(([v, t]) => h('option', { value: v }, t)));
  sel.value = value;
  return sel;
}

/** A temporary-password field with a Suggest button (text, not hidden: it is read out or sent). */
function tempPasswordField(id, hintId) {
  const input = h('input', {
    id, type: 'text', autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', minlength: MIN_PASSWORD,
    maxlength: 1024, class: 'u-pw', 'aria-describedby': hintId,
  });
  const suggest = h('button', {
    type: 'button', class: 'btn sm plain', onClick: () => { input.value = suggestPassword(); input.focus(); input.select(); },
  }, 'Suggest one');
  return { input, el: h('div', { class: 'u-pw-line' }, input, suggest) };
}

export function usersGroup(kit) {
  const { group, box, errorLine, dialogs } = kit;
  const list = h('div', { class: 'u-list' }, h('div', { class: 's-row' }, h('p', { class: 'muted' }, 'Loading accounts…')));
  let users = [];

  // ---- add a user ----
  const ids = { name: uid('u-name'), pw: uid('u-pw'), pwHint: uid('u-pw-hint'), role: uid('u-role') };
  const nameIn = h('input', {
    id: ids.name, type: 'text', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', maxlength: 64,
    placeholder: 'jsmith',
  });
  const pw = tempPasswordField(ids.pw, ids.pwHint);
  const roleIn = roleSelect('viewer', { id: ids.role });
  const addError = errorLine();
  const addBtn = h('button', { type: 'submit', class: 'btn primary' }, icon('person'), 'Add user');
  const addForm = h('form', { class: 's-row is-stack u-add', novalidate: true },
    h('div', { class: 'u-add-grid' },
      h('div', { class: 'field' }, h('label', { for: ids.name }, 'Username'), nameIn),
      h('div', { class: 'field' }, h('label', { for: ids.role }, 'Role'), roleIn),
      h('div', { class: 'field u-add-pw' }, h('label', { for: ids.pw }, 'Temporary password'), pw.el,
        h('p', { class: 'hint', id: ids.pwHint },
          `At least ${MIN_PASSWORD} characters. Give it to them yourself; they choose their own the first time they sign in.`))),
    h('div', { class: 'u-add-foot' }, addBtn),
    addError);
  addForm.addEventListener('submit', async e => {
    e.preventDefault();
    const username = nameIn.value.trim();
    const password = pw.input.value;
    if (!username) { kit.setError(addError, [nameIn], 'Enter a username.'); nameIn.focus(); return; }
    if (password.length < MIN_PASSWORD) {
      kit.setError(addError, [pw.input], `Use a temporary password of at least ${MIN_PASSWORD} characters.`);
      pw.input.focus();
      return;
    }
    kit.setError(addError, [nameIn, pw.input], '');
    addBtn.disabled = true;
    try {
      const u = await send('POST', '/api/users', { username, password, role: roleIn.value });
      if (!kit.alive()) return;
      nameIn.value = '';
      pw.input.value = '';
      roleIn.value = 'viewer';
      toast(`Added ${u.username}`, { kind: 'ok' });
      await load();
    } catch (err) {
      if (kit.alive()) kit.setError(addError, [], failed('The account', 'save', err));
    } finally {
      addBtn.disabled = false;
    }
  });

  // ---- the list ----
  function lastSeen(u) {
    if (!u.last_login) return 'Never signed in';
    const ago = timeAgo(u.last_login);
    return `Last signed in ${ago === 'now' ? 'just now' : ago}`;
  }

  async function patch(u, body, { done, error }) {
    try {
      await send('PATCH', `/api/users/${u.id}`, body);
      if (!kit.alive()) return true;
      if (done) toast(done, { kind: 'ok' });
      await load();
      return true;
    } catch (err) {
      if (kit.alive()) kit.setError(error, [], failed(`The change to ${u.username}`, 'save', err));
      return false;
    }
  }

  function resetPassword(u) {
    const id = uid('u-reset');
    const hintId = uid('u-reset-hint');
    const field = tempPasswordField(id, hintId);
    const d = dialog({
      title: `Reset ${u.username}’s password`,
      body: [
        h('p', null, `${u.username} is signed out everywhere, and chooses their own password the next time they sign in.`),
        h('div', { class: 'field' }, h('label', { for: id }, 'Temporary password'), field.el,
          h('p', { class: 'hint', id: hintId }, `At least ${MIN_PASSWORD} characters. Give it to them yourself.`)),
      ],
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Reset password', kind: 'primary', failed: ['The password', 'reset'],
          fn: async () => {
            if (field.input.value.length < MIN_PASSWORD) {
              field.input.focus();
              throw new Error(`Use a temporary password of at least ${MIN_PASSWORD} characters.`);
            }
            await send('PATCH', `/api/users/${u.id}`, { password: field.input.value });
            toast(`Reset ${u.username}’s password`, { kind: 'ok' });
            if (kit.alive()) load();
          },
        },
      ],
      onClose: () => dialogs.delete(d),
    });
    dialogs.add(d);
  }

  function confirmRemove(u) {
    const d = dialog({
      title: `Remove ${u.username}?`,
      body: `${u.username} can no longer sign in. What they did stays in the audit log, under their name. `
        + 'To stop them for a while instead, disable the account.',
      actions: [
        { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Remove account', kind: 'danger', icon: 'trash', failed: ['Removing the account', 'work'],
          fn: async () => {
            await send('DELETE', `/api/users/${u.id}`);
            toast(`Removed ${u.username}`, { kind: 'ok' });
            if (kit.alive()) load();
          },
        },
      ],
      onClose: () => dialogs.delete(d),
    });
    dialogs.add(d);
  }

  function userRow(u) {
    const me = session.me && session.me.username === u.username;
    const error = errorLine();
    const nameId = uid('u-row');
    const badges = [
      me ? h('span', { class: 'badge blue no-dot' }, 'You') : null,
      u.active ? null : h('span', { class: 'badge neutral' }, 'Disabled'),
      u.must_change && u.active ? h('span', { class: 'badge orange' }, 'Password not chosen yet') : null,
    ];
    let controls = null; // your own account: no controls (another administrator changes it)
    if (!me) {
      const sel = roleSelect(u.role, { 'aria-label': `Role for ${u.username}`, class: 'u-role' });
      sel.addEventListener('change', async () => {
        sel.disabled = true;
        const ok = await patch(u, { role: sel.value }, { done: `${u.username} is now ${article(ROLE_NAMES[sel.value])}`, error });
        if (!ok && sel.isConnected) { sel.value = u.role; sel.disabled = false; }
      });
      const toggle = h('button', { type: 'button', class: 'btn sm plain' }, u.active ? 'Disable' : 'Enable');
      toggle.setAttribute('aria-label', `${u.active ? 'Disable' : 'Enable'} ${u.username}`);
      toggle.addEventListener('click', async () => {
        toggle.disabled = true;
        const ok = await patch(u, { active: !u.active }, {
          done: u.active ? `Disabled ${u.username}. They are signed out.` : `Enabled ${u.username}`, error,
        });
        if (!ok && toggle.isConnected) toggle.disabled = false;
      });
      controls = [
        sel,
        h('button', { type: 'button', class: 'btn sm plain', 'aria-label': `Reset ${u.username}’s password`, onClick: () => resetPassword(u) },
          'Reset password…'),
        toggle,
        h('button', { type: 'button', class: 'btn sm plain danger', 'aria-label': `Remove ${u.username}`, onClick: () => confirmRemove(u) },
          'Remove…'),
      ];
    }
    return h('div', { class: ['s-row', 'u-row', u.active ? null : 'is-disabled'], role: 'group', 'aria-labelledby': nameId },
      h('div', { class: 'u-who' }, avatar(u),
        h('div', { class: 'u-text' },
          h('div', { class: 'u-name-line' }, h('span', { class: 's-label', id: nameId }, u.username), badges),
          h('p', { class: 's-hint' }, me ? `${ROLE_NAMES[u.role] || u.role} · ` : null,
            h('span', { title: u.last_login ? fmtTime(u.last_login) : null }, lastSeen(u))))),
      controls ? h('div', { class: 's-ctl u-ctl' }, controls) : null,
      error);
  }

  function render() {
    const sorted = [...users].sort((a, b) => (b.active - a.active) || a.username.localeCompare(b.username));
    list.replaceChildren(...sorted.map(userRow));
  }

  async function load() {
    try {
      const r = await get('/api/users');
      if (!kit.alive()) return;
      users = Array.isArray(r) ? r : [];
      render();
    } catch (err) {
      if (!kit.alive()) return;
      list.replaceChildren(h('div', { class: 's-row' }, h('p', { class: 's-error' }, failed('The accounts', 'load', err)),
        h('div', { class: 's-ctl' }, h('button', { type: 'button', class: 'btn sm', onClick: load }, 'Try again'))));
    }
  }

  const el = group('users', 'person', 'Users', 'Who can sign in, and what each person can do.',
    box([list], { className: 'u-panel' }),
    h('p', { class: 's-foot' }, ROLE_HINT),
    box([addForm], { title: 'Add a user' }));
  return { el, load };
}

const article = word => (/^[AEIOU]/i.test(word) ? `an ${word}` : `a ${word}`);

export function accessGroup(kit) {
  const { group, box, errorLine, savedSlot, setError, save, switchRow, syncers } = kit;
  const require = switchRow({
    key: 'require_purpose', label: 'Require a reason to sign in',
    hint: 'Everything a person searches and opens is recorded with the reason they give. Off, they may leave it empty.',
  });

  let purposes = [];
  const saved = savedSlot();
  const error = errorLine();
  const listEl = h('ul', { class: 'p-list', 'aria-label': 'Reasons for access' });
  const addId = uid('p-add');
  const addIn = h('input', { id: addId, type: 'text', maxlength: 100, autocomplete: 'off', placeholder: 'Add a reason, like Towing request' });
  const addBtn = h('button', { type: 'submit', class: 'btn sm' }, 'Add');
  const addForm = h('form', { class: 's-row p-add', novalidate: true },
    h('label', { class: 'sr-only', for: addId }, 'New reason for access'), addIn, h('div', { class: 's-ctl' }, addBtn));

  async function commit(next, focusAfter) {
    const confirmed = await save({ purposes: next }, { saved, error, controls: [addIn] });
    if (!kit.alive()) return false;
    if (confirmed) {
      purposes = Array.isArray(confirmed.purposes) ? confirmed.purposes : next;
      render();
      if (focusAfter) focusAfter();
      // The signed-in account's own list (the Reason for access dialog) follows.
      if (session.me) session.me.purposes = purposes;
      return true;
    }
    return false;
  }

  function render() {
    listEl.replaceChildren(...purposes.map((p, i) => h('li', { class: 's-row p-row' },
      h('span', { class: 'p-text' }, p),
      h('div', { class: 's-ctl' },
        h('button', {
          type: 'button', class: 'icon-btn sm', 'aria-label': `Remove the reason “${p}”`, title: 'Remove',
          disabled: purposes.length <= 1,
          onClick: () => commit(purposes.filter((_, j) => j !== i), () => (listEl.querySelector('button:not(:disabled)') || addIn).focus()),
        }, icon('x'))))));
  }

  addForm.addEventListener('submit', async e => {
    e.preventDefault();
    const text = addIn.value.replace(/\s+/g, ' ').trim();
    if (!text) { setError(error, [addIn], 'Type the reason to add.'); addIn.focus(); return; }
    if (purposes.some(p => p.toLowerCase() === text.toLowerCase())) {
      setError(error, [addIn], `“${text}” is already on the list.`);
      return;
    }
    addBtn.disabled = true;
    try {
      if (await commit([...purposes, text])) addIn.value = '';
    } finally {
      addBtn.disabled = false;
    }
  });
  addIn.addEventListener('input', () => setError(error, [addIn], ''));

  syncers.push(s => {
    if (!Array.isArray(s.purposes)) return;
    if (JSON.stringify(s.purposes) === JSON.stringify(purposes)) return;
    purposes = s.purposes;
    render();
  });

  const titleId = uid('p-title');
  const el = group('access', 'shield', 'Sign-in', 'What everyone is asked when they sign in.',
    box([require.el]),
    box([listEl, addForm], { title: 'Reasons for access', titleId, aside: saved }),
    error,
    h('p', { class: 's-foot' }, '“Other”, in the person’s own words, is always offered as well.'));
  return { el };
}


export function auditGroup({ group, box }) {
  const el = group('audit', 'shield', 'Audit log', 'Who looked at what, and why.',
    box([h('div', { class: 's-row' },
      h('div', { class: 's-text' },
        h('span', { class: 's-label' }, 'Every sign-in, search, plate opened, change and export'),
        h('p', { class: 's-hint' }, 'With the person, their reason for access and where they were. How long it is kept is under Storage.')),
      h('div', { class: 's-ctl' }, h('a', { class: 'btn', href: '/audit' }, 'Open audit log')))]));
  return { el };
}
