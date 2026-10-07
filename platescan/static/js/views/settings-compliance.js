// Settings -> Compliance, for administrators: who runs the cameras, where they are (and what
// the law there says), the public notice (the privacy page, the sharing statement, the signs),
// the override where private plate readers are banned, and the checklist that sums it up.
// Built with the Settings page's own parts (`kit`), so it looks and saves like every other
// group there. Everyone else gets a short read-only note with the public privacy page.
import { get } from '../api.js';
import { askReason, coalesce, copyText, h, icon, toast, uid } from '../ui.js';

const COUNTRIES = { US: 'United States', CA: 'Canada', UK: 'United Kingdom', EU: 'European Union', other: 'Elsewhere' };
// The law's status in words, with its badge colour.
export const STATUS = {
  ok: ['green', 'Allowed'],
  restricted: ['orange', 'Allowed for some uses'],
  blocked: ['red', 'Private use banned'],
};
const STATE_ICON = { ok: 'check', warn: 'warn', fail: 'x' };
const STATE_WORD = { ok: 'Done', warn: 'Needs a look', fail: 'Missing' };

const publicUrl = path => new URL(path, location.origin).href;

function statusBadge(status) {
  const [tone, text] = STATUS[status] || ['neutral', 'Unknown'];
  return h('span', { class: ['badge', tone] }, text);
}

/** The group for administrators: {el, load, retentionGuide}. `retentionGuide` is a node for
 *  the Storage group, beside "Keep history for": the chosen jurisdiction's longest period. */
export function complianceGroup(kit) {
  const { group, box, errorLine, savedSlot, setError, save, switchRow, syncers } = kit;
  let overview = null; // GET /api/compliance
  let settings = null; // the settings the server last confirmed

  // ---- text rows -------------------------------------------------------------------
  function textRow({ key, label, hint, max, placeholder, multiline = false, check, type = 'text' }) {
    const id = uid('c-text');
    const input = multiline
      ? h('textarea', { id, name: key, maxlength: max, placeholder, rows: 4, class: 'c-text' })
      : h('input', { id, name: key, type, maxlength: max, placeholder, autocomplete: 'off', class: 's-url' });
    const saved = savedSlot();
    const error = errorLine();
    const hintEl = hint ? h('p', { class: 's-hint', id: uid('s-hint') }, hint) : null;
    input.setAttribute('aria-describedby', [hintEl && hintEl.id, error.id].filter(Boolean).join(' '));
    let committed = '';
    async function commit() {
      const v = input.value.trim();
      if (v === committed && input.getAttribute('aria-invalid') !== 'true') return;
      const problem = check ? check(v) : null;
      if (problem) { saved.clear(); setError(error, [input], problem); return; }
      const confirmed = await save({ [key]: v }, { saved, error, controls: [input] });
      if (confirmed) committed = v;
    }
    input.addEventListener('change', commit);
    if (!multiline) input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); commit(); } });
    syncers.push(s => {
      if (document.activeElement === input || input.getAttribute('aria-invalid') === 'true' || s[key] === undefined) return;
      input.value = committed = s[key] || '';
    });
    return h('div', { class: 's-row is-stack' },
      h('div', { class: 's-text' }, h('div', { class: 's-label-line' }, h('label', { class: 's-label', for: id }, label), saved), hintEl),
      input, error);
  }

  const websiteProblem = v => {
    if (!v) return null;
    let u = null;
    try { u = new URL(v); } catch { /* not an address */ }
    return u && (u.protocol === 'http:' || u.protocol === 'https:') && u.host ? null
      : 'The website must start with http:// or https://, like https://example.com.';
  };

  const who = box([
    textRow({ key: 'operator_name', label: 'Operator name', max: 100, placeholder: 'Like: Maple Court Condominiums',
      hint: 'Who runs these cameras. It is on the privacy page and the signs.' }),
    textRow({ key: 'operator_contact', label: 'Contact for requests', max: 200, placeholder: 'Like: privacy@maplecourt.example or 555-0142',
      hint: 'Where people ask what is kept about their plate, or ask for it to be deleted.' }),
    textRow({ key: 'operator_website', label: 'Public policy website', max: 200, type: 'url', placeholder: 'https://example.com/plate-readers',
      hint: 'Post your plate reader policy on your own public website and put its address here. The printed sign links to this address, so a sign needs it first.',
      check: websiteProblem }),
  ], { title: 'Who runs these cameras' });

  // ---- jurisdiction ------------------------------------------------------------------
  const jurId = uid('c-jur');
  const jurSel = h('select', { id: jurId, name: 'jurisdiction', class: 'c-jur' });
  const jurSaved = savedSlot();
  const jurError = errorLine();
  const jurBadge = h('span', { class: 'c-jur-badge' });
  const jurAbout = h('div', { class: 'c-jur-about' });
  const disclaimer = h('p', { class: 's-foot c-disclaimer' });
  jurSel.setAttribute('aria-describedby', jurError.id);
  let rulesShown = '';

  function fillRules(rules) {
    const sig = JSON.stringify(rules);
    if (sig === rulesShown) return;
    rulesShown = sig;
    const byCountry = new Map();
    for (const r of rules) {
      if (!byCountry.has(r.country)) byCountry.set(r.country, []);
      byCountry.get(r.country).push(r);
    }
    jurSel.replaceChildren(h('option', { value: '' }, 'Not chosen'),
      ...[...byCountry].map(([c, list]) => h('optgroup', { label: COUNTRIES[c] || c },
        list.map(r => h('option', { value: r.code }, r.status === 'ok' ? r.label : `${r.label} (${STATUS[r.status][1].toLowerCase()})`)))));
    if (settings) jurSel.value = settings.jurisdiction || '';
  }

  jurSel.addEventListener('change', async () => {
    const want = jurSel.value;
    const confirmed = await save({ jurisdiction: want }, { saved: jurSaved, error: jurError, controls: [jurSel] });
    if (!kit.alive()) return;
    jurSel.value = (confirmed || settings || {}).jurisdiction || '';
    load();
  });

  // The override: only where private use is banned. Turning it either way says why.
  const overrideId = uid('c-override');
  const override = h('input', { type: 'checkbox', role: 'switch', id: overrideId, name: 'blocked_override' });
  const overrideSaved = savedSlot();
  const overrideError = errorLine();
  const overrideHint = h('p', { class: 's-hint', id: uid('s-hint') },
    'Only with written legal advice that your use is lawful here. Cameras can then be turned on; the audit log keeps your reason.');
  override.setAttribute('aria-describedby', `${overrideHint.id} ${overrideError.id}`);
  override.addEventListener('change', () => {
    const want = override.checked;
    override.checked = !want; // stays as it was until the reason is given and saved
    askReason({
      title: want ? 'Turn cameras on despite the ban?' : 'Turn the override off?',
      intro: want
        ? 'You are confirming you have legal advice that this use is lawful where the cameras are. Cameras can be turned on again.'
        : 'Every camera stops, and cameras cannot be turned on while the ban applies.',
      question: want ? 'What legal advice do you have?' : 'Why turn it off?',
      placeholder: want ? 'Like: Opinion from Smith & Co, 2026-09-12' : 'Like: Advice withdrawn',
      action: { label: want ? 'Turn on override' : 'Turn off override', kind: want ? 'primary danger' : 'primary' },
      fn: async reason => {
        const confirmed = await save({ blocked_override: want, blocked_override_reason: reason },
          { saved: overrideSaved, error: overrideError, controls: [override] });
        if (!confirmed) throw new Error((overrideError.textContent || 'The override did not save.'));
        override.checked = Boolean(confirmed.blocked_override);
        load();
      },
    });
  });
  const blockedNote = h('div', { class: 'c-blocked', role: 'status' });
  const overrideRow = h('div', { class: 's-row is-switch c-override-row' },
    h('div', { class: 's-text' }, h('div', { class: 's-label-line' },
      h('label', { class: 's-label', for: overrideId }, 'I have legal advice that this use is lawful'), overrideSaved), overrideHint),
    h('div', { class: 's-ctl' }, h('span', { class: 'switch' }, override)),
    overrideError);

  const where = box([
    h('div', { class: 's-row' },
      h('div', { class: 's-text' }, h('div', { class: 's-label-line' }, h('label', { class: 's-label', for: jurId }, 'Where the cameras are'), jurSaved),
        h('p', { class: 's-hint' }, 'platescan checks your setup against the rules there.')),
      h('div', { class: 's-ctl c-jur-ctl' }, jurBadge, jurSel),
      jurError),
    jurAbout,
    blockedNote,
    overrideRow,
  ], { title: 'Jurisdiction' });

  function renderJurisdiction() {
    const j = overview && overview.jurisdiction;
    jurBadge.replaceChildren(j ? statusBadge(j.status) : '');
    if (!j) {
      jurAbout.replaceChildren(h('p', { class: 's-hint c-pad' }, 'Choose where the cameras are to see the rules that apply there.'));
    } else {
      jurAbout.replaceChildren(
        h('div', { class: 'c-pad c-notes' },
          h('p', null, j.notes),
          j.max_retention_days ? h('p', { class: 's-hint' },
            `${j.retention_rule === 'law' ? 'Longest period allowed' : 'Longest period advised'}: ${j.max_retention_days} days.`) : null,
          j.sources && j.sources.length ? h('div', { class: 'c-sources' },
            h('span', { class: 's-hint' }, 'Sources'),
            h('ul', null, j.sources.map(src => {
              let host = src;
              try { host = new URL(src).host.replace(/^www\./, ''); } catch { /* shown as is */ }
              return h('li', null, h('a', { href: src, target: '_blank', rel: 'noopener noreferrer' }, host));
            }))) : null));
    }
    const banned = Boolean(j && j.status === 'blocked');
    const on = Boolean(settings && settings.blocked_override);
    blockedNote.hidden = !banned;
    if (banned) {
      blockedNote.replaceChildren(icon(on ? 'warn' : 'x'), h('p', null, on
        ? `${j.label} bans private plate readers. Cameras are allowed only because an administrator confirmed legal advice that this use is lawful.`
        : `${j.label} bans private plate readers, so every camera stays off. Choose another jurisdiction if this one is wrong, or turn on the override below with your legal advice.`));
      blockedNote.classList.toggle('is-override', on);
    }
    overrideRow.hidden = !banned && !on;
    disclaimer.textContent = overview ? `${overview.disclaimer}` : '';
  }

  // ---- public notice -----------------------------------------------------------------
  const signs = switchRow({
    key: 'signage_confirmed', label: 'Signs are posted',
    hint: 'Turn on once a sign is up at every entrance the cameras watch.',
  });
  const privacyUrl = publicUrl('/privacy');
  const notice = box([
    textRow({ key: 'sharing_statement', label: 'Who the data is shared with', max: 1000, multiline: true,
      placeholder: 'Like: Reads are shared only with police, on a written request.',
      hint: 'Part of the policy. Say if plates are sent anywhere, like the webhook or a vehicle lookup service.' }),
    h('div', { class: 's-row' },
      h('div', { class: 's-text' }, h('span', { class: 's-label' }, 'Privacy policy'),
        h('p', { class: 's-hint' }, 'platescan writes the policy from these settings. This page opens without signing in, but only on this Mac or your local network, so it is not public on its own: copy it to your public website.'),
        h('p', { class: 'c-url' }, h('a', { href: '/privacy', target: '_blank', rel: 'noopener' }, privacyUrl))),
      h('div', { class: 's-ctl' },
        h('button', {
          type: 'button', class: 'btn sm', onClick: async () => {
            try { await copyText(privacyUrl); toast('Copied the privacy page address', { kind: 'ok' }); } catch { toast('Copying did not work. Select the address and copy it.', { kind: 'error' }); }
          },
        }, icon('copy'), 'Copy address'))),
    h('div', { class: 's-row' },
      h('div', { class: 's-text' }, h('span', { class: 's-label' }, 'Signs'),
        h('p', { class: 's-hint' }, 'A sign for each entrance, ready to print, with your name and your public policy website. It needs the website above first.')),
      h('div', { class: 's-ctl' },
        h('a', { class: 'btn sm', href: '/signage', target: '_blank', rel: 'noopener' }, icon('print'), 'Print signs'))),
    signs.el,
  ], { title: 'Public notice' });

  // ---- the checklist -----------------------------------------------------------------
  const checklist = h('ul', { class: 'c-checklist', 'aria-label': 'Compliance checklist' },
    h('li', { class: 's-row' }, h('p', { class: 'muted' }, 'Checking…')));
  const checkSummary = h('span', { class: 'c-check-summary' });
  const checks = box([checklist], { title: 'Checklist', aside: checkSummary });

  function renderChecklist() {
    const items = (overview && overview.checklist) || [];
    const bad = items.filter(c => c.state !== 'ok').length;
    checkSummary.replaceChildren(items.length
      ? h('span', { class: ['badge', bad ? 'orange' : 'green'] }, bad ? `${bad} to do` : 'All done') : '');
    checklist.replaceChildren(...items.map(c => h('li', { class: ['s-row', 'c-check', `is-${c.state}`] },
      h('span', { class: 'c-check-icon', role: 'img', 'aria-label': STATE_WORD[c.state] || c.state }, icon(STATE_ICON[c.state] || 'warn')),
      h('div', { class: 's-text' },
        h('span', { class: 's-label' }, c.label),
        h('p', { class: 's-hint' }, c.detail),
        c.fix ? h('p', { class: 'c-fix' }, c.fix) : null))));
  }

  // ---- retention guidance (shown in Storage) -----------------------------------------
  const retentionGuide = h('p', { class: 'c-retention', hidden: true });
  function renderRetention() {
    const j = overview && overview.jurisdiction;
    const max = j && j.max_retention_days;
    if (!max || !settings) { retentionGuide.hidden = true; return; }
    const days = Number(settings.retention_days) || 0;
    const over = days === 0 || days > max;
    retentionGuide.hidden = false;
    retentionGuide.classList.toggle('is-over', over);
    retentionGuide.replaceChildren(icon(over ? 'warn' : 'check'), h('span', null, over
      ? `${j.label}: keep reads at most ${max} days. ${days === 0 ? 'Keeping everything' : `${days} days`} is longer than that.`
      : `${j.label}: at most ${max} days. ${days} days is within it.`));
  }

  function renderAll() {
    if (overview) fillRules(overview.rules || []);
    renderJurisdiction();
    renderChecklist();
    renderRetention();
  }

  async function loadNow() {
    try {
      const r = await get('/api/compliance');
      if (!kit.alive()) return;
      overview = r;
      renderAll();
    } catch (err) {
      if (!kit.alive()) return;
      if (!overview) checklist.replaceChildren(h('li', { class: 's-row' }, h('p', { class: 's-error' }, `The checklist did not load: ${err && err.message ? err.message : 'try again later'}`)));
    }
  }
  const load = coalesce(loadNow, 600);

  syncers.push(s => {
    const changed = !settings || ['operator_name', 'operator_contact', 'operator_website', 'jurisdiction', 'sharing_statement',
      'signage_confirmed', 'blocked_override', 'retention_days', 'webhook_url', 'webhook_events'].some(k => settings[k] !== s[k]);
    settings = s;
    if (document.activeElement !== jurSel && jurSel.options.length > 1) jurSel.value = s.jurisdiction || '';
    if (document.activeElement !== override) override.checked = Boolean(s.blocked_override);
    renderJurisdiction();
    renderRetention();
    if (changed) load();
  });

  const el = group('compliance', 'law', 'Compliance', 'The notices, rules and records the law asks of plate readers.',
    who, where, disclaimer, notice, checks);
  return { el, load: loadNow, retentionGuide, cancel: () => load.cancel() };
}

/** For viewers and operators: where the public privacy page is. */
export function complianceNote({ group, box }) {
  const url = publicUrl('/privacy');
  const el = group('compliance', 'law', 'Privacy', 'How the plates read here are handled, as the policy platescan writes.',
    box([h('div', { class: 's-row' },
      h('div', { class: 's-text' }, h('span', { class: 's-label' }, 'Privacy policy'),
        h('p', { class: 'c-url' }, h('a', { href: '/privacy', target: '_blank', rel: 'noopener' }, url))))]));
  return { el };
}
