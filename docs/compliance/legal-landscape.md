# Legal landscape for private ALPR

*Not legal advice. Summary of research dated **2026-10-03**. Laws on licence plate readers
are changing fast (several states passed new ones in 2026); confirm every point with counsel
in the site's jurisdiction before deployment. Items marked **⚠ verify** were not confirmed
against the statute text.*

The short version: in most of the US and all of Canada, a business may run plate readers on
its own property if it has a specific purpose, tells people (signs and a published policy),
limits access and retention, logs who looked at what, and answers access requests. A few US
states ban or narrowly restrict private use. Selling or freely sharing plate data, or acting
on a misread, is where the lawsuits are.

## United States

### California — Civ. Code §§ 1798.90.5–1798.90.55 (SB 34)

Applies to private "ALPR operators" and "ALPR end-users", not just police. Requires:

- **Reasonable security** procedures and practices for ALPR information (§ 1798.90.51(a)).
- **A usage and privacy policy**, available to the public in writing and posted
  conspicuously on the operator's website if it has one (§ 1798.90.51(b)(1)), covering
  (§ 1798.90.51(b)(2)(A)–(G)): authorised purposes; job titles of those authorised to use or
  access the system, and their training; how the system is monitored for security and
  compliance; the purposes, process and restrictions for sale, sharing or transfer; the
  title of the official custodian or owner responsible; measures to ensure accuracy and
  correct errors; and the retention period and how destruction is decided.
  [FindLaw text](https://codes.findlaw.com/ca/civil-code/civ-sect-1798-90-51/)
- **An access log** for every access: date and time, the plate or query, the username and
  organisation of the person, and the purpose (§ 1798.90.52).
  [FindLaw text](https://codes.findlaw.com/ca/civil-code/civ-sect-1798-90-52/)
- **Use only per the policy.**
- **Breach notification**: ALPR data is personal information under the breach statute,
  Civ. Code § 1798.82.
- **Private right of action** (§ 1798.90.54): actual damages, with **liquidated damages of at
  least $2,500**, punitive damages for wilful violation, and attorney's fees.

Litigation is rising. In *Bartholomew v. Parking Concepts* (2026) a garage was held to have
violated § 1798.90.51(b) by not publicly posting its policy.
[McGuireWoods, 2026-07-17](https://blogs.mcguirewoods.com/2026/07/17/californias-automated-license-plate-recognition-law-draws-increased-litigation-exposure/)

platescan maps: public `/privacy` page, per-user accounts with purpose at sign-in,
hash-chained audit log of every search and view, configurable retention, breach runbook.

### States that ban or restrict private ALPR

Overviews: [NCSL statute table](https://www.ncsl.org/technology-and-communication/automated-license-plate-readers-state-statutes),
[EFF state laws](https://eff.org/ALPRstatelaws).

| state | rule for private operators | platescan |
|---|---|---|
| New Hampshire (RSA 261:75-b) | Near-total ban; limited uses purge within 3 minutes | blocked |
| Maine (29-A § 2117-A) | Private use not authorised (government: 21-day retention) | blocked |
| Vermont (23 V.S.A. § 1607) | Law enforcement / government only | blocked |
| Arkansas (Ark. Code § 12-12-1801 et seq.) | Banned except parking enforcement, controlling access to secured areas, and safety on private property; captured data may not be kept more than 150 days (§ 12-12-1805), and Act 668 (2025) added a separate 60-day limit with an exception for active investigations; no sale, sharing or transfer. platescan treats 60 days as the cap. **⚠ verify** which limit applies to a given private use with counsel. [NCSL](https://www.ncsl.org/technology-and-communication/automated-license-plate-readers-state-statutes), [Ark. rules](https://www.law.cornell.edu/regulations/arkansas/130-01-24-Ark-Code-R-002) | restricted |
| Nebraska | Private use limited to parking and access control; government gets private data only with a warrant | restricted |
| Montana | Private use limited to parking and access control | restricted |
| Utah (Code § 41-6a-2001 et seq.) | Government may obtain private ALPR data only with a warrant and only if the private system keeps it 30 days or less | retention guidance ≤ 30 days |

[Utah HB 168 (2023)](https://le.utah.gov/~2023/bills/hbillint/HB0168.htm)

### 2026 laws

From [MultiState, 2026-09-23](https://www.multistate.us/insider/2026/9/23/automatic-license-plate-readers-face-growing-state-restrictions-in-2026):

- **Connecticut SB 397**: 21-day retention; rules for vendors and sharing.
- **Washington SB 6002**: 21-day retention.
- **New Mexico SB 40**: no sharing for immigration enforcement or reproductive-health
  investigations; written declaration required for out-of-state sharing.
- **Kentucky HB 58**: limits disclosure of ALPR data (for example to insurers and lenders).
- **Minnesota HF 4205 / SF 4739 — pending, ⚠ verify status**: would cover private users
  (signage; no sale without consent, court order or warrant).
  [HF 4205](https://www.house.mn.gov/hrd/bs/94/HF4205.pdf)

### Mostly government-focused states

Georgia, Colorado, Illinois, Minnesota (§ 13.824), Florida, Virginia, Tennessee and North
Carolina regulate mainly government use. They matter when a customer shares data with
police. Illinois bars sharing for immigration enforcement or reproductive-health
investigations.

### Federal and cross-state

- **Driver's Privacy Protection Act**, 18 U.S.C. §§ 2721–2724: getting a vehicle owner's
  identity from DMV records is allowed only for listed permissible purposes; civil and
  criminal penalties. platescan does not look up owners (only make and model, with the
  site's own key) and must not be extended to do so without a certified purpose and logging.
- **FTC Act § 5**: the FTC treats precise location and movement data as sensitive. Orders
  against Kochava, X-Mode, InMarket, Gravy Analytics and Mobilewalla (finalised Jan 2025)
  targeted selling and sharing movement histories without consent. Risks for a vendor:
  deceptive accuracy or security claims; for an operator: unfair sale or sharing of plate
  histories. [Hunton](https://www.hunton.com/privacy-and-cybersecurity-law-blog/ftc-finalizes-orders-against-data-brokers-over-sensitive-location-data)
- **CCPA/CPRA and other state comprehensive privacy laws**: plate + time + place is personal
  information. Businesses over the thresholds owe notice at collection and access, deletion
  and correction rights. The `/privacy` page and plate export/delete support this.
- **Biometric laws (BIPA and others)**: not triggered while platescan processes no faces.
  Keep it that way.

## Canada

Plates, with time and place, are personal information under every private-sector law.

- **PIPEDA** (federal; applies in Ontario and provinces without their own private-sector
  law, and to cross-border transfers). Ten fair-information principles: accountability,
  identified purposes, consent, limited collection, limited use and retention, accuracy,
  safeguards, openness, individual access, challenging compliance. Mandatory reporting of
  breaches of security safeguards that create a real risk of significant harm, and 24-month
  breach records.
- **Alberta PIPA** and **BC PIPA**: substantially similar provincial laws. Alberta requires
  breach notification to the Commissioner (real risk of significant harm).
- **Alberta OIPC Order P2024-04 (Endeavor Parking, 2024)**: a parking operator using ALPR
  breached PIPA ss. 5, 6, 13 and 35 by over-retaining, refusing to provide its privacy policy,
  and unclear notice about disclosure. Ordered: appoint a privacy officer, adopt policies,
  give notice, review retention, destroy or anonymise data.
  [Order P2024-04](https://oipc.ab.ca/wp-content/uploads/2024/06/Order-P2024-04.pdf)
- **Quebec — Act respecting the protection of personal information in the private sector
  (Law 25)**: a designated person in charge of personal information; a privacy impact
  assessment for any new system that processes personal information and before transfers
  outside Quebec; a register of confidentiality incidents and notification of serious ones;
  disclosure of decisions based exclusively on automated processing. French-language signs
  and documents (Charter of the French Language).
- **Video surveillance guidelines** (OPC, Alberta and BC commissioners): consider less
  invasive alternatives first; specific purpose; signs before entry; secure storage; limited
  access; destroy when no longer needed; respond to access requests.
  [OPC guidelines](https://www.priv.gc.ca/en/privacy-topics/surveillance/video-surveillance-by-businesses/gl_vs_080306/)

## EU and UK (GDPR / UK GDPR)

Plates are personal data. The UK ICO's ANPR guidance expects a DPIA before deployment, a
lawful basis (usually legitimate interests, with a balancing test), clear signs with the
controller's contact details, the fewest cameras needed, defined retention and disposal, and
data-subject rights (access within one month, erasure, objection). Breaches: notify the
supervisory authority within 72 hours (Art. 33) and individuals when high risk (Art. 34).
[ICO ANPR guidance](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/cctv-and-video-surveillance/guidance-on-video-surveillance-including-cctv/additional-considerations-for-technologies-other-than-cctv/automatic-number-plate-recognition-anpr)

Not a launch market; signage and DPIA templates are included so a pilot is possible.

## Misreads and liability

Misreads cause wrongful stops, tows and arrests, and lawsuits name vendors as well as users:

- Wrongful stops and arrests from misreads in Sherwood, Arkansas (2026), San Diego, and
  Cumberland, Rhode Island.
  [Institute for Justice](https://ij.org/dozens-of-innocent-motorists-have-been-pulled-over-),
  [10News San Diego](https://www.10news.com/news/local-news/two-men-sue-the-city-of-san-diego-over-alleged-wrongful-arrest-linked-to-flock-alpr-data),
  [ACLU of Rhode Island](https://www.riaclu.org/news/flock-safety-image-led-to-false-arrest-aclu-urges-cumberland-cancel-contract/)
- *Schulte v. Flock Safety*, N.D. Ga. No. 1:26-cv-03645 (Aug 2026): class action against an
  ALPR vendor over privacy, wrongful stops and weak access controls.
  [Live 5 News](https://www.live5news.com/2026/09/02/federal-class-action-lawsuit-filed-against-flock-safety/)
- Oak Park, Illinois found about 40% of ALPR-triggered stops were erroneous.

Accepted practice: a hit is a lead, not grounds to act. A person compares the plate
characters, the issuing state or province, and the vehicle against the image first.
platescan measures 89–94% on real photos; every alert says "Unverified machine read", the
webhook carries `"verified": false`, and acks record the outcome. The EULA disclaims
accuracy and requires human verification.

## What this means for the product

| requirement | where it comes from | platescan |
|---|---|---|
| Public usage & privacy policy | CA § 1798.90.51; PIPEDA openness; AB P2024-04 | `/privacy`, generated from Settings |
| Access log with user, query, purpose | CA § 1798.90.52 | Hash-chained audit log, purpose at sign-in |
| Per-user access control | CA § 1798.90.51(a); safeguards principle | Accounts with viewer/operator/admin roles |
| Retention limits, deletion | AR, CT, WA, UT; PIPEDA; GDPR | Retention setting, storage cap, secure delete, jurisdiction caps |
| Legal hold | Litigation and investigations | Per-event hold, never pruned |
| Access and deletion requests | CCPA; PIPEDA; PIPA; Law 25; GDPR | Plate export zip and plate delete (audited) |
| Signs before capture | OPC/ICO guidance; MN pending | `/signage` page and [signage.md](signage.md) |
| No use where banned | NH, ME, VT; AR, NE, MT purposes | Jurisdiction blocks and restrictions |
| Human verification | Misread liability | Alert notice, outcome on ack, EULA |
| No owner lookup, no sale | DPPA; FTC; AR; KY | Not built; prohibited by EULA |
| Encryption and secure transport | Safeguards; breach statutes | FileVault check, HTTPS-only LAN |
