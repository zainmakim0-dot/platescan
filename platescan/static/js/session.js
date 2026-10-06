// Who is signed in (GET /api/me), what their role lets them do, and the account dialogs:
// change password (required first when an administrator set it), change the reason for
// access, sign out. The server enforces every role; the app uses these only so it never
// offers an action that would be refused.
import { get, markSignedIn, onMustChange, send, signOut } from './api.js';
import { dialog, h, icon, toast, uid } from './ui.js';

const RANK = { viewer: 0, operator: 1, admin: 2 };
export const MIN_PASSWORD = 12;

/** session.me: {username, role, role_name, purpose, purposes, other, require_purpose,
 *  must_change}, or null before it loads. */
export const session = { me: null };
const listeners = new Set();

/** onMe(fn) -> off: fn(me) runs whenever the signed-in user's details change. */
export function onMe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function setMe(me) {
  session.me = me && typeof me === 'object' ? me : null;
  for (const fn of [...listeners]) {
    try { fn(session.me); } catch (err) { console.error('session listener failed', err); }
  }
}

/** True when the signed-in role is `role` or above ('viewer' < 'operator' < 'admin'). */
export function can(role) {
  const me = session.me;
  return Boolean(me && me.role in RANK && RANK[me.role] >= RANK[role]);
}
export const canOperate = () => can('operator');
export const isAdmin = () => can('admin');

/** Who may do something, for a note where a control is missing: "an operator or an administrator". */
export function whoCan(role) {
  return role === 'admin' ? 'an administrator' : 'an operator or an administrator';
}

export async function loadMe() {
  const me = await get('/api/me');
  markSignedIn();
  setMe(me);
  return session.me;
}

export { signOut };

// ---- password ------------------------------------------------------------------------

function passwordField(label, autocomplete, hint) {
  const id = uid('pw');
  const hintId = hint ? uid('pw-hint') : null;
  const input = h('input', {
    id, type: 'password', autocomplete, required: true, maxlength: 1024, 'aria-describedby': hintId,
  });
  return {
    input,
    node: h('div', { class: 'field' }, h('label', { for: id }, label), input,
      hint ? h('p', { class: 'hint', id: hintId }, hint) : null),
  };
}

let passwordOpen = null;

/** The Change password dialog. `required`: an administrator set the password, so it cannot
 *  be dismissed (Sign out is the way out). Resolves true once changed, false if cancelled. */
export function changePassword({ required = false } = {}) {
  if (passwordOpen) return passwordOpen;
  const current = passwordField(required ? 'Password you were given' : 'Current password', 'current-password');
  const next = passwordField('New password', 'new-password', `At least ${MIN_PASSWORD} characters. A short sentence is easy to remember.`);
  const again = passwordField('New password again', 'new-password');
  const me = session.me || {};
  passwordOpen = new Promise(resolve => {
    let changed = false;
    dialog({
      title: required ? 'Choose your password' : 'Change password',
      required,
      className: 'account-dialog',
      onClose: () => { passwordOpen = null; resolve(changed); },
      body: [
        required ? h('p', null, 'An administrator set the password you signed in with. Choose your own before you go on: only you will know it.')
          : h('p', null, 'Other browsers signed in to your account are signed out.'),
        // For password managers: which account this password belongs to.
        h('input', { type: 'text', autocomplete: 'username', value: me.username || '', hidden: true, readonly: true, tabindex: -1, 'aria-hidden': 'true' }),
        current.node, next.node, again.node,
      ],
      actions: [
        required ? { label: 'Sign out', kind: 'ghost', fn: () => { signOut(); return false; } } : { label: 'Cancel', kind: 'ghost' },
        {
          label: 'Change password', kind: 'primary', failed: ['The password', 'change'],
          fn: async () => {
            if (!current.input.value) { current.input.focus(); throw new Error(required ? 'Enter the password you were given.' : 'Enter your current password.'); }
            if (next.input.value.length < MIN_PASSWORD) { next.input.focus(); throw new Error(`Use a new password of at least ${MIN_PASSWORD} characters.`); }
            if (next.input.value !== again.input.value) { again.input.focus(); throw new Error('The two new passwords are different.'); }
            await send('POST', '/api/me/password', { current: current.input.value, new: next.input.value });
            changed = true;
            if (session.me) setMe({ ...session.me, must_change: false });
            toast('Password changed', { kind: 'ok' });
          },
        },
      ],
    });
  });
  return passwordOpen;
}

// A request refused because the password must be changed first (the session changed under
// the page, say): ask now, then reload so every view loads again.
onMustChange(() => {
  if (passwordOpen) return;
  changePassword({ required: true }).then(ok => { if (ok) location.reload(); });
});

// ---- reason for access ---------------------------------------------------------------

/** The Change reason dialog: a reason from the administrator's list, or Other with any words. */
export function changePurpose() {
  const me = session.me;
  if (!me) return;
  const other = me.other || 'Other';
  const purposes = Array.isArray(me.purposes) ? me.purposes : [];
  const known = purposes.includes(me.purpose);
  const selId = uid('purpose');
  const textId = uid('purpose-other');
  const select = h('select', { id: selId },
    me.require_purpose ? null : h('option', { value: '' }, 'No reason'),
    purposes.map(p => h('option', { value: p }, p)),
    h('option', { value: other }, other));
  select.value = known ? me.purpose : me.purpose ? other : (me.require_purpose ? (purposes[0] || other) : '');
  const text = h('input', {
    id: textId, type: 'text', maxlength: 200, autocomplete: 'off', placeholder: 'Say why',
    value: known ? '' : me.purpose || '',
  });
  const otherField = h('div', { class: 'field' }, h('label', { for: textId }, 'Why are you using platescan?'), text);
  const sync = () => { otherField.hidden = select.value !== other; };
  select.addEventListener('change', () => { sync(); if (!otherField.hidden) text.focus(); });
  sync();
  dialog({
    title: 'Reason for access',
    className: 'account-dialog',
    body: [
      h('p', null, 'What you do from now on is logged with this reason.'),
      h('div', { class: 'field' }, h('label', { for: selId }, 'Reason'), select),
      otherField,
    ],
    actions: [
      { label: 'Cancel', kind: 'ghost' },
      {
        label: 'Save', kind: 'primary', failed: ['The reason', 'save'],
        fn: async () => {
          const purpose = select.value === other ? text.value.trim() : select.value;
          if (select.value === other && !purpose && me.require_purpose) { text.focus(); throw new Error('Say why you are using platescan.'); }
          setMe(await send('POST', '/api/me/purpose', { purpose }));
          toast('Reason for access saved', { kind: 'ok' });
        },
      },
    ],
  });
}

// ---- the account panel (sidebar dialog, phone More sheet) ----------------------------

/** A round badge with the first letter of the username. */
export function avatar(me, size = '') {
  const name = String((me && me.username) || '?').trim();
  return h('span', { class: ['avatar', size], 'aria-hidden': 'true' }, name.charAt(0).toUpperCase() || '?');
}

/** Who is signed in, the reason for access with Change, Change password and Sign out.
 *  `before(fn)` runs first on every action, so the panel's dialog or sheet can close. */
export function accountPanel({ before = fn => fn() } = {}) {
  const me = session.me;
  if (!me) return null;
  const reasonId = uid('reason');
  const action = (name, label, fn, cls) => h('li', null,
    h('button', { type: 'button', class: ['account-row', cls], onClick: () => before(fn) }, icon(name), h('span', null, label)));
  return h('div', { class: 'account-panel' },
    h('div', { class: 'account-id' }, avatar(me, 'lg'),
      h('div', { class: 'account-name' }, h('strong', null, me.username), h('span', null, me.role_name || me.role))),
    h('ul', { class: 'account-list' },
      h('li', { class: 'account-reason' },
        h('div', null,
          h('span', { class: 'account-label', id: reasonId }, 'Reason for access'),
          h('span', { class: 'account-value' }, me.purpose || 'None given')),
        h('button', { type: 'button', class: 'btn sm plain', 'aria-describedby': reasonId, onClick: () => before(changePurpose) }, 'Change')),
      action('key', 'Change password', () => changePassword()),
      action('sign-out', 'Sign out', signOut, 'danger')));
}

/** The Account dialog, from the sidebar's account button. */
export function openAccount() {
  if (!session.me) return;
  let d = null;
  d = dialog({
    title: 'Account',
    className: 'account-dialog',
    body: accountPanel({ before: fn => { d.close(); fn(); } }),
  });
}
