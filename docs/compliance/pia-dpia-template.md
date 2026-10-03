# Privacy impact assessment (PIA / DPIA) template

*Not legal advice. Prefilled with how platescan works; the operator completes the
`[BRACKETS]`, adjusts the risk ratings for its site, and signs it. Required before
deployment in Quebec (Law 25, s. 3.3) and under UK/EU GDPR (Art. 35, per ICO ANPR guidance);
good practice everywhere.*

## 1. Project

| | |
|---|---|
| Operator (controller) | [OPERATOR LEGAL NAME] |
| Site(s) | [ADDRESS], [NUMBER] cameras at [LOCATIONS] |
| Jurisdiction | [STATE / PROVINCE / COUNTRY] |
| Assessment by / date | [NAME, TITLE] / [DATE] |
| Privacy officer | [NAME, CONTACT] |
| Software | platescan [VERSION], licensed from [VENDOR] |
| Review date | [DATE + 12 months, or on any change below] |

## 2. Purpose and necessity

- **Purposes** (same list as Settings → Purposes and the published policy):
  [Parking enforcement / Access control / Security incident investigation].
- **Problem being solved:** [e.g. unauthorised parking costs $X/month; manual patrols miss
  most violations].
- **Less invasive alternatives considered** (OPC guidance asks this first): [permits and
  patrols, pay-and-display, gate cards, ordinary CCTV without plate reading] — and why they
  are insufficient: [REASON].
- **Lawful basis** (GDPR) / reasonable-person test (PIPEDA s. 5(3)): [legitimate interests —
  attach balancing test / reasonable purpose].
- **Jurisdiction check:** platescan's jurisdiction status for this site is [allowed /
  restricted / blocked]. Legal advice on file: [REF].

## 3. Data inventory

| data | source | stored where | kept for |
|---|---|---|---|
| Plate characters, region, per-character confidence | Camera frames, OCR on this Mac | SQLite `platescan.db` on this Mac | Retention setting: [N] days |
| Vehicle frame (≤ 1280 px) and plate crop | Camera | JPEGs in the data folder `media/` | Same as reads (or not saved if photos are off) |
| Time, camera, dwell, direction, vehicle type and colour | Derived | SQLite | Same |
| Alerts, watchlist, plate list | Derived / staff | SQLite | Alerts with their read; lists until changed |
| User accounts (username, password hash, role) | Admin | SQLite | Until removed |
| Audit log (user, IP, action, plate/query, purpose) | App | SQLite, hash-chained | [730] days (365–3650) |
| Events under legal hold | Admin decision | SQLite + JPEGs | Until hold released |
| Backups | Operator | [LOCATION] | [Same as live data] |

Not collected: faces, biometrics, owner identity, audio.

## 4. Data flows

```
IP / USB cameras ──(LAN, RTSP/HTTP)──▶ Mac at site ──▶ SQLite DB + JPEGs (FileVault-encrypted disk)
                                          │
                                          ├──▶ Staff browsers (this Mac, or LAN over HTTPS, signed in)
                                          ├──▶ [optional] Webhook ──▶ [RECIPIENT, LOCATION]    (leaves the Mac)
                                          └──▶ [optional] Make/model lookup: plate text ──▶ Auto.dev / CarsXE (US)
                                                                                (leaves the Mac; site's own API key)
Vendor ✕ no access, no telemetry, no cloud copy
Model files: downloaded once from GitHub, hash-checked (no customer data sent)
```

- **Webhook** [used / not used]: sends [alerts only / every read] with plate text and
  details (not images) to [RECIPIENT]. Agreement: [REF]. Storage and retention there: [ ].
- **Vehicle lookup** [used / not used]: plate characters and state sent to [PROVIDER] for
  photos scanned on the Scan page; the answer is not stored. Account: [SITE'S OWN].
- **Disclosures to police or others:** [policy, e.g. only on warrant or court order;
  recorded as an audited export with reason].
- **Transfers outside the province / country:** [list, e.g. US lookup provider]. Quebec:
  attach the transfer assessment.

## 5. Risks and mitigations

Rate likelihood and severity Low / Medium / High for the site.

| # | risk | platescan mitigation | operator action | residual |
|---|---|---|---|---|
| 1 | Misread leads to wrongful tow, ticket, refusal or police call | Every alert labelled "Unverified machine read"; webhook `verified: false`; ack requires outcome (confirmed/misread/dismissed); image kept with each read; low-confidence characters marked | Train staff to compare photo, every character and region, and vehicle before acting; review misread rate monthly | [ ] |
| 2 | Staff misuse (snooping, stalking, personal lookups) | Personal accounts with roles; purpose required at sign-in; every search, view and export in a hash-chained audit log | Monthly audit review; disciplinary policy; least privilege | [ ] |
| 3 | Over-retention | Retention setting with jurisdiction caps; storage cap; `secure_delete`; legal hold is explicit and audited | Set shortest workable period; review holds quarterly; apply same period to backups | [ ] |
| 4 | Function creep (new uses beyond stated purposes) | Purposes list in Settings feeds sign-in and the public policy | Change purposes only after updating policy, signs and this PIA | [ ] |
| 5 | Theft or loss of the Mac or backups | FileVault check in compliance status; data stays local | FileVault on; locked room; encrypted backups | [ ] |
| 6 | Network interception / unauthorised remote access | HTTPS required for LAN mode; login throttling; host and CSRF protections; session expiry | Real certificate where possible; segment camera network; no port forwarding | [ ] |
| 7 | Tampering with logs to hide misuse | Hash chain with `verify` endpoint | Verify monthly and after any incident; export to secure storage | [ ] |
| 8 | Data leaves via webhook or lookup to a party with weaker controls | Webhook flagged as a warning in compliance status; webhook sends no images; lookup needs site's own key | Contract with recipient; document in policy; disable if not needed | [ ] |
| 9 | Inability to answer access/deletion requests | Per-plate export zip and delete (audited, reason required, held records reported) | Named privacy contact; 30-day procedure | [ ] |
| 10 | Use in a jurisdiction where it is unlawful | Blocked jurisdictions stop cameras unless an admin attests to legal advice | Legal review before go-live | [ ] |
| 11 | Silent outage gives false sense of coverage | Camera offline / back online alerts; heartbeat webhook | Assign who responds | [ ] |
| 12 | Individuals unaware of collection | `/privacy` page and `/signage` text generated from Settings | Post signs before entry; publish policy on website | [ ] |

## 6. Individuals' rights

- Access / copy: admin runs plate export (zip of sightings, alerts, images) with a reason;
  verify the requester's relationship to the vehicle first; redact other vehicles if needed.
- Correction: correct the read in the app (logged).
- Deletion: plate delete removes unheld sightings and images; held records are reported and
  kept until the hold ends.
- Response deadline: [30 days / one month (GDPR)].

## 7. Conclusion and sign-off

- Residual risk acceptable? [Yes / No — actions required: ]
- Consultation with regulator needed (GDPR Art. 36 if high residual risk)? [ ]
- Approved by: [NAME, TITLE, DATE]
- Privacy officer: [NAME, DATE]
