# Breach response runbook

*Not legal advice. Notification duties depend on where the affected people live; call
counsel early. Fill in the contacts before go-live.*

A breach is any unauthorised access to, disclosure, loss or destruction of platescan data:
a stolen or lost Mac or backup drive, a staff member searching plates for personal reasons,
an account used by someone else, exposure of the app to the internet, a webhook sending data
to the wrong place.

## Contacts

| role | name | phone / email |
|---|---|---|
| Incident lead (privacy officer) | [ ] | [ ] |
| Site admin (platescan) | [ ] | [ ] |
| IT / network | [ ] | [ ] |
| Counsel | [ ] | [ ] |
| Insurer (cyber policy, claim number) | [ ] | [ ] |
| Vendor support (no access to data; product questions only) | [ ] | [ ] |

## 1. Contain (first hour)

- **Stolen or lost Mac:** confirm FileVault was on (the site's deployment checklist
  record; Settings → Compliance checks it). Use Find My to lock or erase. Change every password and
  any webhook or lookup API keys stored on it.
- **Account misuse:** disable the account (`platescan users disable NAME` or Settings →
  Users); this ends its sessions at once. Reset other admins' passwords if an admin was
  compromised.
- **Exposed to the internet:** stop the service (`platescan service uninstall` or
  `launchctl bootout gui/$(id -u)/com.platescan.web`), remove the port forward, tunnel or
  `--allow-host`, then restart in localhost-only mode.
- **Wrong webhook destination:** clear the webhook URL in Settings; ask the recipient in
  writing to delete what it received.
- **Preserve evidence:** do not delete data or reinstall. Put relevant events on **legal
  hold** so retention does not prune them. Copy the data folder while the service is stopped
  (see [operations.md](operations.md)) to encrypted storage.

## 2. Assess (first 24–48 hours)

- **What data:** which plates, images, time range, cameras; whether images were included.
  Count affected individuals (distinct plates) with a `platescan search` or the Plates page.
- **Whose data:** which states, provinces or countries the affected vehicles are likely
  from (plate region is a reasonable proxy).
- **How it happened and is it stopped.**
- **Harm:** could it reveal someone's movements, home, workplace, or visits to sensitive
  places? Was it encrypted? Was the data actually viewed or taken?

## 3. Review the audit log

1. Verify the chain is intact: `GET /api/audit/verify` (admin). A failure gives the first
   bad row; anything after it may have been altered. Record the result.
2. Export the log for the period: `GET /api/audit.csv` with date filters (this export is
   itself logged). Store it with the evidence.
3. Look for: sign-ins from unknown IPs or at odd hours; failed sign-in bursts; searches and
   plate views with vague or "Other" purposes; bulk exports; data-subject exports or deletes
   nobody requested; legal holds released; settings changes to webhook, retention or users;
   CLI searches (`cli:<user>`).
4. Write down the timeline: first suspicious action, actions taken, data touched.

## 4. Notify

Decide with counsel. Keep a record even when you decide not to notify.

| law | who | trigger | deadline |
|---|---|---|---|
| California Civ. Code § 1798.82 (ALPR data is covered personal information) | Affected California residents; the Attorney General if more than 500 residents | Unencrypted data (or encrypted data with the key) acquired by an unauthorised person | Most expedient time possible, without unreasonable delay |
| Other US states | Residents and often the AG, per each state's breach law | Varies; many cover only name + other identifiers, but check | Varies (often 30–60 days) |
| PIPEDA (breach of security safeguards) | Office of the Privacy Commissioner of Canada and affected individuals; organisations that can reduce harm | Real risk of significant harm | As soon as feasible; keep records of **every** breach for 24 months |
| Alberta PIPA s. 34.1 | Alberta OIPC (and individuals as directed) | Real risk of significant harm | Without unreasonable delay |
| Quebec Law 25 (confidentiality incident) | Commission d'accès à l'information and affected persons | Risk of serious injury | Promptly; record **every** incident in the incident register |
| BC PIPA | No general mandatory notification at time of writing — confirm | — | Notify voluntarily where harm is likely |
| GDPR / UK GDPR | Supervisory authority (Art. 33); individuals if high risk (Art. 34) | Risk to rights and freedoms | **72 hours** from awareness to the authority |

Notices should say: what happened and when, what data, what you have done, what individuals
can do, and a contact. Do not speculate or blame the software's accuracy.

## 5. Document and improve

- Incident record: timeline, data, individuals, decisions and reasons, notifications sent
  (copies), audit-chain result, evidence location. Keep at least 24 months.
- Root cause and fixes: for example, remove an unneeded admin, shorten retention, turn off
  the webhook, require a real certificate, retrain staff.
- Update the PIA ([pia-dpia-template.md](pia-dpia-template.md)) and, if practices change,
  the published policy and signs.
- Release legal holds placed for the incident when counsel agrees.
