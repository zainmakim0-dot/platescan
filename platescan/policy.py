"""The public usage and privacy policy (/privacy) and the printable signs (/signage).

California Civ. Code 1798.90.51 asks every private plate reader operator to publish a usage and
privacy policy; Canadian and GDPR openness rules ask for much the same. The page is written from
Settings (operator, purposes, retention, sharing) and from what the app itself does (roles, the
audit log, verification, HTTPS, FileVault), so it says what this site actually does. Until the
operator's name is filled in it says the policy is not set up yet rather than publish a
half-empty one. The wording follows docs/compliance/privacy-policy-template.md and signage.md.

Both pages are server-rendered, need no script, follow the Mac's light or dark setting and print
cleanly.
"""
from __future__ import annotations

import html
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from . import compliance
from .api.deps import ADMIN
from .signin import LOGIN_CSS
from .vehicle import provider_name

router = APIRouter()

DOC_CSS = """
body{display:block;padding:40px 16px 56px}
main.doc{width:min(720px,100%);margin:0 auto;display:block;text-align:left;justify-items:normal}
main.doc .brand{display:flex;align-items:center;gap:10px;margin-bottom:20px}
main.doc .brand img{width:32px;height:32px}
main.doc h1{margin:0 0 6px}
main.doc h2{margin:28px 0 8px;font-size:19px;font-weight:600;letter-spacing:-.01em;color:var(--text)}
main.doc p,main.doc li{color:var(--text)}
main.doc p+p{margin-top:8px}
main.doc ul{margin:8px 0;padding-left:22px}
main.doc li+li{margin-top:4px}
main.doc .meta,main.doc .note{color:var(--text-2)}
main.doc .note{margin-top:32px;font-size:13px}
main.doc a{color:var(--accent)}
.sign{margin:24px 0;padding:28px;border:3px solid var(--text);border-radius:12px;break-inside:avoid;page-break-inside:avoid}
main.doc .sign h2{margin:0 0 12px;font-size:26px;font-weight:800;line-height:1.15;text-transform:uppercase}
main.doc .sign p{font-size:17px}
.sign hr{margin:20px 0;border:0;border-top:1px solid var(--control-line)}
@media print{:root{color-scheme:light;--bg:#fff;--surface:#fff;--text:#000;--text-2:#333;--accent:#000}
body{padding:0;background:#fff;color:#000}main.doc{width:100%;animation:none}.brand img{display:none}
.sign{page-break-after:always}a{text-decoration:none}}
"""


def _e(v) -> str:
    return html.escape(str(v), quote=True)


def doc_page(title: str, body: str) -> HTMLResponse:
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
<meta name="referrer" content="same-origin">
<title>{_e(title)}</title><link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<style>{LOGIN_CSS}{DOC_CSS}</style></head><body>
<main class="doc">
<p class="brand"><img src="/static/favicon.svg" alt="" width="32" height="32">platescan</p>
{body}
</main></body></html>"""
    return HTMLResponse(doc, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _join(items: list[str], word: str = "and") -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {word} " + items[-1]


def _kept(days: int, singular: bool = False) -> str:
    """How long, after "kept": the subject is plural ("Records are kept ...") unless `singular`
    ("Information is kept ...", "Data is kept ...")."""
    if days:
        return f"for {days} days"
    return "until it is deleted" if singular else "until they are deleted"


def _ul(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def privacy_html(svc, lan: bool, https: bool, filevault=compliance.filevault_on) -> tuple[str, str]:
    """(title, body) for /privacy. Every value from Settings is escaped."""
    s = svc.settings()
    name = (s.get("operator_name") or "").strip()
    if not name:
        return ("Privacy policy not set up yet", """<h1>Privacy policy not set up yet</h1>
<p>The organisation running these plate reader cameras has not filled in its usage and privacy policy yet.
Ask the site's staff for a copy, or come back later.</p>
<p class="note">For the administrator: fill in the operator name, contact and reasons for access in Settings
and this page publishes itself.</p>""")
    contact = (s.get("operator_contact") or "").strip()
    site = (s.get("operator_website") or "").strip()
    purposes = s.get("purposes") or []
    days = int(s.get("retention_days") or 0)
    audit_days = int(s.get("audit_retention_days") or 0)
    rule = compliance.JURISDICTIONS.get(s.get("jurisdiction") or "")
    hook = s.get("webhook_url")
    provider = provider_name(getattr(svc, "vehicle_lookup", None))
    fv = filevault()
    who = f"{_e(name)}" + (f' (<a href="{_e(site)}">{_e(urlsplit(site).hostname or site)}</a>)' if site else "")
    reach = _e(contact) if contact else "the site's staff"

    collected = ["the licence plate characters, and the state or province, as read by software;",
                 "the date, time and camera;"]
    if s.get("save_images", True):
        collected.append("a photo of the vehicle and a close-up of the plate;")
    if s.get("vehicle_attrs", True):
        collected.append("an estimate of the vehicle's type and colour;")
    if provider:
        collected.append("the vehicle's make and model, looked up from the plate;")
    collected.append("how long the vehicle was in view and which way it was going.")

    sharing = ["We do not sell, rent or trade licence plate information."]
    if (s.get("sharing_statement") or "").strip():
        sharing.append(_e(s["sharing_statement"].strip()))
    else:
        sharing.append("We share it only when the law requires us to, for example under a warrant or court order.")
    if hook:
        what = "Every read" if s.get("webhook_events") == "all" else "Alerts (reads of plates on our watchlist)"
        sharing.append(f"{what} are also sent automatically to another computer system we chose, outside this "
                       "computer (a webhook).")
    if provider:
        sharing.append(f"To look up a vehicle's make and model, the plate characters are sent to {_e(provider)}, "
                       "an outside service.")
    sharing.append("Every export of information from the system is recorded in the access log.")

    security = ["Information is stored on a computer at our premises, not in the cloud, and is not sent to the "
                "software's maker.",
                "Every person who uses the system has their own account and password, with one of the roles "
                "above; repeated failed sign-ins lock the account for a while and are recorded.",
                # Accurate on purpose: SQLite's secure_delete zeroes deleted rows in the database file;
                # photos are unlinked. Overwriting a photo in place would not reach the old blocks
                # on APFS (copy-on-write), so the policy doesn't claim it.
                "When information is deleted, its database records are overwritten, not just hidden, and its "
                "photo files are deleted from the disk. Copies in any backups of the computer are not changed by "
                "this."]
    if lan and https:
        security.append("Other devices on our network can reach the system only over an encrypted (HTTPS) "
                        "connection.")
    elif not lan:
        security.append("The system can be used only on the computer that runs it.")
    if fv:
        security.append("The computer's disk is encrypted (FileVault).")

    retention = [f"Reads, photos and alerts are deleted automatically after {days} days."
                 if days else "Reads, photos and alerts are kept until we delete them; we have not set an automatic "
                 "deletion period."]
    retention.append("A particular read may be kept longer only while it is needed for an ongoing investigation, "
                     "claim or legal requirement (a legal hold); it is deleted when the hold ends.")
    if audit_days:
        retention.append(f"The access log is kept for {audit_days} days.")

    rule_note = (f'<p class="meta">Where the cameras are: {_e(rule["label"])}.</p>' if rule else "")
    body = f"""<h1>Licence plate recognition: usage and privacy policy</h1>
<p class="meta">{who} · This policy describes the system as it is set up on {_e(_today())}.</p>
{rule_note}
<h2>Who is responsible</h2>
<p>{_e(name)} operates the automated licence plate recognition (ALPR) system at this site and is responsible
for the information it collects. The person in charge of the system and of this policy is {_e(name)}'s
platescan administrator, reachable at {reach}.</p>
<h2>What the system collects</h2>
<p>When a vehicle passes one of our cameras, the system records:</p>{_ul(collected)}
<p>It does not recognise faces and does not look up who owns a vehicle.</p>
<h2>Why we collect it</h2>
<p>We use licence plate information only for these purposes:</p>{_ul([_e(p) for p in purposes])}
<p>We do not use it for anything else. {"Everyone who signs in must say which of these purposes they are "
"signing in for, and it is recorded." if s.get("require_purpose", True) else ""}</p>
<h2>Who may use the system</h2>
<p>Only our staff and contractors who need it for the purposes above, each with their own account:</p>
{_ul(["<strong>Viewers</strong> may see live cameras, reads and alerts.",
      "<strong>Operators</strong> may also scan photos, correct reads and answer alerts.",
      "<strong>Administrators</strong> may also change settings, manage accounts, export or delete "
      "information and review the access log."])}
<h2>Training</h2>
<p>Before using the system, every person must accept its terms of use, including that a machine read can be
wrong and that they must compare every read with the photo before anyone acts on it. They are trained on this
policy and the purposes above.</p>
<h2>How use is monitored</h2>
<p>Every sign-in, search, view, correction, export and deletion is recorded in a tamper-evident access log
with the date and time, the person, the plate or search, and the stated purpose. Administrators review it and
can check that it has not been altered.</p>
<h2>Accuracy and correcting errors</h2>
<p>Plate reading software makes mistakes. Every read and alert is treated as unverified until a person has
compared it with the photo: each character, the state or province, and the vehicle. Alerts say so, and the
person answering an alert records whether the read was confirmed or a misread. Errors are corrected when found,
and corrections are logged. You may ask us to correct information about your vehicle (see below).</p>
<h2>Sharing</h2>{_ul(sharing)}
<h2>How we protect it</h2>{_ul(security)}
<h2>How long we keep it</h2>{_ul(retention)}
<h2>Your rights: access, correction and deletion</h2>
<p>You may ask whether we hold information about your vehicle, for a copy of it, and for it to be corrected or
deleted. Contact {reach} with the plate number, its state or province, and the approximate dates and times. We
may ask for proof that the vehicle is yours, so we never give one person's information to another. Information
under a legal hold is kept until the hold ends; we will tell you if that applies.</p>
<p class="note">This page is generated by the platescan software from the operator's settings. It is the
operator's policy, not the software maker's, and is not legal advice.</p>"""
    return f"Privacy policy · {name}", body


@router.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    svc = request.app.state.services
    state = request.app.state
    title, body = privacy_html(svc, bool(getattr(state, "lan", False)), bool(getattr(state, "https", False)),
                               getattr(svc, "filevault", compliance.filevault_on))
    return doc_page(title, body)


# -- signs ----------------------------------------------------------------------------------
FR_PURPOSES = {"parking enforcement": "application des règles de stationnement", "access control": "contrôle d'accès",
               "security incident investigation": "enquêtes sur les incidents de sécurité",
               "security": "sécurité"}


def _fr_purposes(purposes: list[str]) -> str:
    """The purposes in French: the defaults translated, anything else kept as written (have a
    translator check the sign, as the page says)."""
    return _join([FR_PURPOSES.get(p.lower(), p) for p in purposes], "et")


def signs_html(s: dict, policy_url: str) -> str:
    name = _e(s.get("operator_name") or "[OPERATOR NAME]")
    contact = _e(s.get("operator_contact") or "[CONTACT]")
    purposes = [p.lower() if p[:1].isupper() and p[1:2].islower() else p for p in (s.get("purposes") or [])]
    why_en = _e(_join(purposes)) or "[PURPOSES]"
    why_fr = _e(_fr_purposes(s.get("purposes") or [])) or "[FINALITÉS]"
    days = int(s.get("retention_days") or 0)
    url = _e(policy_url)
    us = f"""<section class="sign" lang="en"><h2>License plate recognition in use</h2>
<p>Cameras on this property automatically read and record license plates and vehicle images for {why_en}.</p>
<p>Operated by {name}. Records are kept {_kept(days)} and are not sold.</p>
<p>Usage and privacy policy: {url} · Questions: {contact}</p></section>"""
    fr = f"""<div lang="fr"><h2>Reconnaissance automatique des plaques d'immatriculation</h2>
<p>Des caméras sur cette propriété lisent et enregistrent automatiquement les plaques d'immatriculation et des
images des véhicules aux fins suivantes : {why_fr}.</p>
<p>Responsable : {name}. Les renseignements sont conservés {f"{days} jours" if days else "jusqu'à leur suppression"}
et ne sont pas vendus. Vous pouvez demander l'accès à vos renseignements.</p>
<p>Politique de confidentialité : {url} · Renseignements : {contact}</p></div>"""
    en_ca = f"""<div lang="en"><h2>Automated licence plate recognition in use</h2>
<p>Cameras on this property automatically read and record licence plates and vehicle images for {why_en}.</p>
<p>Operated by {name}. Information is kept {_kept(days, singular=True)} and is not sold. You may request access to your
information.</p>
<p>Privacy policy: {url} · Questions: {contact}</p></div>"""
    gdpr = f"""<section class="sign" lang="en"><h2>Automatic number plate recognition (ANPR) in operation</h2>
<p>Images and number plates are recorded for {why_en}.</p>
<p>Controller: {name}. Contact: {contact}.</p>
<p>Lawful basis: legitimate interests. Data is kept {_kept(days, singular=True)} and is not sold. You have the right to access
your data, and to object or ask for erasure.</p>
<p>Full privacy notice: {url}</p></section>"""
    code = s.get("jurisdiction") or ""
    country = (compliance.JURISDICTIONS.get(code) or {}).get("country")
    if code == "CA-QC":
        canada = f'<section class="sign">{fr}<hr>{en_ca}</section>'
    else:
        canada = f'<section class="sign">{en_ca}<hr>{fr}</section>'
    if country == "US":
        return us
    if country == "CA":
        return canada
    if country in ("EU", "UK"):
        return gdpr
    return (f"<p>Choose where the cameras are in Settings to see only the sign for your location.</p>"
            f"<h2>United States</h2>{us}<h2>Canada (English and French)</h2>{canada}<h2>UK and EU</h2>{gdpr}")


@router.get("/signage", response_class=HTMLResponse, dependencies=[ADMIN])
def signage(request: Request):
    s = request.app.state.services.settings()
    site = (s.get("operator_website") or "").strip()
    if not site:
        # A sign is read by drivers on the street: the address it prints must open on their
        # phones. This app's own /privacy answers only on this Mac (or its network), so it can't be it.
        return doc_page("Signs · platescan", """<h1>Signs to print</h1>
<p>A sign has to point drivers to your usage and privacy policy at an address they can open from anywhere, so
the policy must be posted on your organisation's public website first.</p>
<p>platescan's own policy page (/privacy) only opens on this Mac or the network it runs on, so it can't go on a
sign. Use it as a preview and as the text to copy: post that text on your website, then enter the page's address
as the public policy website in Settings &gt; Compliance. The signs appear here once it is set.</p>""")
    policy_url = site.rstrip("/")
    code = s.get("jurisdiction") or ""
    quebec = ("<p class=\"meta\">Quebec: French must be at least as prominent as any other language.</p>"
              if code == "CA-QC" else "")
    body = f"""<h1>Signs to print</h1>
<p class="meta">Post one at every vehicle entrance, where drivers see it before the first camera and can still
choose not to enter: at least 45 × 60 cm (18 × 24 in), large high-contrast letters, lit at night. Photograph
each sign in place, then confirm signs are posted in Settings. Have a translator check the French text.</p>
{quebec}
{signs_html(s, policy_url)}
<p class="note">Not legal advice: check local sign, language and accessibility rules.</p>"""
    return doc_page("Signs · platescan", body)
