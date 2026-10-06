"""Where platescan may be used, and how well this site is set up for it.

JURISDICTIONS is a summary of private-use licence plate reader rules as of AS_OF. It is not
legal advice: laws here change quickly (several US states passed new ones in 2026), and a site
must confirm them with a lawyer where it operates. docs/compliance/legal-landscape.md has the
longer version with sources.

status() is the compliance checklist the Settings page shows: each item ok, warn or fail, with
what to do about it. It never changes a setting itself (choosing a jurisdiction does not
shorten retention: the checklist flags it instead).
"""
from __future__ import annotations

import logging
import subprocess
import time
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

AS_OF = "2026-10-03"
DISCLAIMER = (f"A summary of the rules as of {AS_OF}, not legal advice. Laws on licence plate readers change "
              "often: confirm them with a lawyer where you operate.")

_NCSL = "https://www.ncsl.org/technology-and-communication/automated-license-plate-readers-state-statutes"
_EFF = "https://eff.org/ALPRstatelaws"
_MULTISTATE = ("https://www.multistate.us/insider/2026/9/23/"
               "automatic-license-plate-readers-face-growing-state-restrictions-in-2026")
_OPC = "https://www.priv.gc.ca/en/privacy-topics/surveillance/video-surveillance-by-businesses/gl_vs_080306/"
_ICO = ("https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/cctv-and-video-surveillance/"
        "guidance-on-video-surveillance-including-cctv/additional-considerations-for-technologies-other-than-cctv/"
        "automatic-number-plate-recognition-anpr")


def _rule(label, status="ok", max_retention_days=None, notes="", sources=(), retention_rule="law",
          country="US"):
    return {"label": label, "status": status, "max_retention_days": max_retention_days, "notes": notes,
            "sources": list(sources), "retention_rule": retention_rule, "country": country}


# status: "blocked" (private use not allowed: cameras stay off unless an administrator attests
# to legal advice), "restricted" (allowed only for some purposes), "ok" (allowed with the usual
# notice, purpose, access and retention care). retention_rule: "law" when max_retention_days is
# a legal limit, "guidance" when it is a condition worth meeting (Utah's warrant rule).
JURISDICTIONS: dict[str, dict] = {
    "US-CA": _rule("California", notes=(
        "Private plate readers are allowed, but you must publish a usage and privacy policy, keep reasonable "
        "security and log every access to the data (Civ. Code 1798.90.5 to 1798.90.55). People can sue for at "
        "least $2,500 per violation, and lawsuits over unposted policies are rising."),
        sources=["https://codes.findlaw.com/ca/civil-code/civ-sect-1798-90-51/",
                 "https://codes.findlaw.com/ca/civil-code/civ-sect-1798-90-52/",
                 "https://blogs.mcguirewoods.com/2026/07/17/californias-automated-license-plate-recognition-law-"
                 "draws-increased-litigation-exposure/"]),
    "US-AR": _rule("Arkansas", "restricted", 60, (
        "Private use is allowed only for parking enforcement, controlling access to secured areas, and safety on "
        "private property. The data may not be sold or shared, and platescan treats 60 days as the longest it "
        "may be kept (confirm which limit applies with your lawyer)."),
        [_NCSL, "https://www.law.cornell.edu/regulations/arkansas/130-01-24-Ark-Code-R-002"]),
    "US-NH": _rule("New Hampshire", "blocked", notes=(
        "Plate readers are almost entirely banned (RSA 261:75-b); the few allowed uses must delete reads within "
        "3 minutes. Private businesses should not run platescan here."), sources=[_NCSL, _EFF]),
    "US-ME": _rule("Maine", "blocked", notes=(
        "The law (29-A § 2117-A) does not allow private use of plate readers."), sources=[_NCSL, _EFF]),
    "US-VT": _rule("Vermont", "blocked", notes=(
        "Only law enforcement and government may use plate readers (23 V.S.A. § 1607)."), sources=[_NCSL, _EFF]),
    "US-NE": _rule("Nebraska", "restricted", notes=(
        "Private use is limited to parking and controlling access. Police may get your data only with a "
        "warrant."), sources=[_NCSL, _EFF]),
    "US-MT": _rule("Montana", "restricted", notes=(
        "Private use is limited to parking and controlling access."), sources=[_NCSL, _EFF]),
    "US-UT": _rule("Utah", "ok", 30, (
        "Private use is allowed. Government may obtain your reads only with a warrant, and only if you keep "
        "them 30 days or less, so 30 days is the recommended limit."),
        ["https://le.utah.gov/~2023/bills/hbillint/HB0168.htm", _NCSL], retention_rule="guidance"),
    "US-CT": _rule("Connecticut", "ok", 21, (
        "A 2026 law (SB 397) limits keeping plate reads to 21 days and sets rules for vendors and sharing."),
        [_MULTISTATE]),
    "US-WA": _rule("Washington", "ok", 21, (
        "A 2026 law (SB 6002) limits keeping plate reads to 21 days."), [_MULTISTATE]),
    "US-IL": _rule("Illinois", "ok", notes=(
        "The rules mainly cover government use. Do not share reads for immigration enforcement or "
        "reproductive-health investigations."), sources=[_NCSL, _EFF]),
    "US-MN": _rule("Minnesota", "ok", notes=(
        "Today's law mainly covers government use. A pending bill (HF 4205 / SF 4739) would add signs and ban "
        "selling reads without consent, a court order or a warrant: check whether it has passed."),
        sources=["https://www.house.mn.gov/hrd/bs/94/HF4205.pdf", _MULTISTATE]),
    "US-other": _rule("Another US state", notes=(
        "Most states have no private-use limit, but several passed new laws in 2026. Check your state's law, "
        "post signs, publish your policy and keep reads only as long as you need them."),
        sources=[_NCSL, _EFF, _MULTISTATE]),
    "CA-ON": _rule("Ontario", notes=(
        "Plates are personal information under PIPEDA: name a specific purpose, post signs before entry, limit "
        "access and retention, and answer access requests."), sources=[_OPC], country="CA"),
    "CA-AB": _rule("Alberta", notes=(
        "Alberta's PIPA applies. In 2024 a parking operator was found in breach for keeping reads too long and "
        "refusing to share its privacy policy: publish yours and keep reads only as long as you need them."),
        sources=["https://oipc.ab.ca/wp-content/uploads/2024/06/Order-P2024-04.pdf", _OPC], country="CA"),
    "CA-BC": _rule("British Columbia", notes=(
        "BC's PIPA applies: a specific purpose, signs before entry, limited access and retention, and answers "
        "to access requests."), sources=[_OPC], country="CA"),
    "CA-QC": _rule("Quebec", notes=(
        "Law 25 applies: name a person in charge of personal information, do a privacy impact assessment before "
        "starting, keep an incident register, and post signs and your policy in French."),
        sources=[_OPC], country="CA"),
    "CA-other": _rule("Another Canadian province or territory", notes=(
        "PIPEDA applies: a specific purpose, signs before entry, limited access and retention, and answers to "
        "access requests."), sources=[_OPC], country="CA"),
    "EU": _rule("European Union", notes=(
        "Plates are personal data under the GDPR. Do a data protection impact assessment first, have a lawful "
        "basis, post signs with your contact details, and answer access and erasure requests within a month."),
        sources=[_ICO], country="EU"),
    "UK": _rule("United Kingdom", notes=(
        "The UK GDPR applies and the ICO expects a data protection impact assessment before you start, clear "
        "signs with your contact details, and answers to access requests within a month."),
        sources=[_ICO], country="UK"),
    "other": _rule("Somewhere else", notes=(
        "platescan has no summary for your location. Check the privacy and surveillance laws that apply before "
        "you start."), country="other"),
}

# FileVault: `fdesetup status` says "FileVault is On." or "FileVault is Off."; anything else
# (not a Mac, not allowed, timed out) is unknown. Cached: the checklist is polled.
FILEVAULT_TTL = 300.0
_fv_cache: tuple[float, bool | None] | None = None


def filevault_on() -> bool | None:
    global _fv_cache
    now = time.monotonic()
    if _fv_cache is not None and now - _fv_cache[0] < FILEVAULT_TTL:
        return _fv_cache[1]
    try:
        out = subprocess.run(["fdesetup", "status"], capture_output=True, text=True, timeout=5).stdout
        state = True if "FileVault is On" in out else False if "FileVault is Off" in out else None
    except (OSError, subprocess.SubprocessError):
        state = None
    _fv_cache = (now, state)
    return state


def rule(code: str | None) -> dict | None:
    """The rule for a jurisdiction code, with the code; None when none is chosen."""
    r = JURISDICTIONS.get(code or "")
    return {"code": code, **r} if r else None


def rules_list() -> list[dict]:
    """The picker's choices, in JURISDICTIONS order."""
    return [{"code": c, "label": r["label"], "status": r["status"], "max_retention_days": r["max_retention_days"],
             "country": r["country"]} for c, r in JURISDICTIONS.items()]


def override_applies(settings: dict) -> bool:
    """An administrator's attestation covers one jurisdiction: the one chosen when it was made.
    Moving the cameras' jurisdiction makes it stale; it counts again only when re-attested."""
    code = settings.get("jurisdiction") or ""
    return bool(settings.get("blocked_override") and code and settings.get("blocked_override_for") == code)


def stale_override(settings: dict) -> bool:
    return bool(settings.get("blocked_override")) and not override_applies(settings)


def is_blocked(settings: dict) -> bool:
    """True when the chosen jurisdiction bans private use and no administrator has attested to
    legal advice that this use is lawful there: camera watchers stay off."""
    r = JURISDICTIONS.get(settings.get("jurisdiction") or "")
    return bool(r and r["status"] == "blocked" and not override_applies(settings))


BLOCKED_MESSAGE = ("Cameras are off: private plate readers are not allowed in {label}. Photo scans still work. "
                   "An administrator who has legal advice that this use is lawful can turn on the override in "
                   "Settings.")


BLOCKED_VIDEO_MESSAGE = ("Video files can't be read: private plate readers are not allowed in {label}, and "
                         "recorded footage is camera footage. Photo scans still work. An administrator who has "
                         "legal advice that this use is lawful can turn on the override in Settings.")


def blocked_message(settings: dict, video: bool = False) -> str:
    r = JURISDICTIONS.get(settings.get("jurisdiction") or "") or {"label": "your jurisdiction"}
    return (BLOCKED_VIDEO_MESSAGE if video else BLOCKED_MESSAGE).format(label=r["label"])


def privacy_missing(settings: dict) -> list[str]:
    """What the public privacy page still needs, in words people use."""
    missing = []
    if not (settings.get("operator_name") or "").strip():
        missing.append("the operator's name")
    if not (settings.get("operator_contact") or "").strip():
        missing.append("a contact for access and deletion requests")
    if not settings.get("purposes"):
        missing.append("the reasons for access")
    return missing


def _item(key, label, state, detail, fix=""):
    return {"key": key, "label": label, "state": state, "detail": detail, "fix": fix}


def status(svc, lan: bool = False, https: bool = False, filevault=filevault_on) -> list[dict]:
    """The compliance checklist: [{key, label, state: ok|warn|fail, detail, fix}]."""
    from .redact import webhook_shown
    from .vehicle import provider_name

    s = svc.settings()
    code = s.get("jurisdiction") or ""
    r = JURISDICTIONS.get(code)
    items = []

    admins = svc.store.active_admins()
    items.append(_item("admin", "An administrator account", "ok" if admins else "fail",
                       f"{admins} active administrator{'s' if admins != 1 else ''}." if admins
                       else "No active administrator.", "" if admins else "Run platescan setup to create one."))

    name, contact = (s.get("operator_name") or "").strip(), (s.get("operator_contact") or "").strip()
    items.append(_item("operator", "Operator name and contact", "ok" if name and contact else "fail",
                       f"{name}, {contact}." if name and contact else "Who runs these cameras, and how to reach them, "
                       "is not filled in.", "" if name and contact else "Fill in the operator name and contact in "
                       "Settings."))

    if r:
        items.append(_item("jurisdiction", "Jurisdiction", "ok", f"{r['label']}.", ""))
    else:
        items.append(_item("jurisdiction", "Jurisdiction", "fail", "No jurisdiction chosen, so platescan cannot "
                           "check the rules that apply.", "Choose where the cameras are in Settings."))

    if stale_override(s):
        made_for = (JURISDICTIONS.get(s.get("blocked_override_for") or "") or {}).get("label") or "another place"
        items.append(_item("override", "Camera ban override", "fail", f"The override was attested for {made_for}, "
                           "not where the cameras are now, so it does not apply.",
                           "Turn the override off, or attest again for this jurisdiction with legal advice."))
    if r and r["status"] == "blocked":
        if override_applies(s):
            items.append(_item("allowed", "Private use allowed here", "warn", f"Private plate readers are not "
                               f"allowed in {r['label']}; an administrator attested to legal advice that this use "
                               "is lawful.", "Keep that advice on file."))
        else:
            items.append(_item("allowed", "Private use allowed here", "fail", blocked_message(s),
                               "Turn cameras back on only with legal advice."))
    elif r and r["status"] == "restricted":
        items.append(_item("allowed", "Private use allowed here", "warn", r["notes"],
                           "Make sure every reason for access is one the law allows."))
    elif r:
        items.append(_item("allowed", "Private use allowed here", "ok", r["notes"], ""))

    # /privacy is served by this Mac, reachable only here or on its network: a preview and the text
    # to copy, not public hosting. The policy counts as posted only on the operator's website.
    missing = privacy_missing(s)
    site = (s.get("operator_website") or "").strip()
    state = "fail" if code == "US-CA" else "warn"
    if missing:
        items.append(_item("privacy", "Policy posted publicly", state,
                           "The policy is missing " + ", ".join(missing) + ".",
                           "Fill these in Settings, then post the policy on your public website."))
    elif not site:
        items.append(_item("privacy", "Policy posted publicly", state,
                           "No public policy website is set. /privacy is only a preview and the text to copy: it "
                           "opens on this Mac or its network, not for the public.",
                           "Post the policy text from /privacy on your organisation's website and enter that "
                           "address in Settings."))
    else:
        items.append(_item("privacy", "Policy posted publicly", "ok",
                           f"Posted at {site}. Keep it matching /privacy (the preview here) when settings change.", ""))

    days = int(s.get("retention_days") or 0)
    cap = r["max_retention_days"] if r else None
    kept = f"{days} days" if days else "until deleted (no retention period)"
    if cap and (days == 0 or days > cap):
        state = "fail" if r["retention_rule"] == "law" else "warn"
        items.append(_item("retention", "Retention period", state, f"Reads are kept {kept}; {r['label']} "
                           f"{'allows' if state == 'fail' else 'recommends'} at most {cap} days.",
                           f"Set Keep history to {cap} days or fewer."))
    elif days == 0:
        items.append(_item("retention", "Retention period", "warn", "Reads are kept until deleted.",
                           "Set how many days to keep history."))
    else:
        items.append(_item("retention", "Retention period", "ok", f"Reads are kept {kept}"
                           + (f" (the limit here is {cap})." if cap else "."), ""))

    signs = bool(s.get("signage_confirmed"))
    items.append(_item("signage", "Signs posted", "ok" if signs else "warn",
                       "An administrator confirmed signs are posted." if signs else "Signs at the entrances are "
                       "not confirmed.", "" if signs else "Print the sign from /signage, post it, then confirm in "
                       "Settings."))

    if not lan:
        items.append(_item("https", "Encrypted connections", "ok", "Only this Mac can connect.", ""))
    elif https:
        items.append(_item("https", "Encrypted connections", "ok", "Other devices connect over HTTPS.", ""))
    else:
        items.append(_item("https", "Encrypted connections", "fail", "Other devices connect without HTTPS, so "
                           "passwords and plates cross the network unencrypted.", "Restart platescan with HTTPS on."))

    fv = filevault()
    items.append(_item("filevault", "Disk encryption (FileVault)",
                       "ok" if fv else "fail" if fv is False else "warn",
                       "FileVault is on." if fv else "FileVault is off: anyone with the Mac's disk can read the "
                       "history." if fv is False else "Could not tell whether FileVault is on.",
                       "" if fv else "Turn on FileVault in System Settings > Privacy & Security."))

    hook = s.get("webhook_url")
    if hook:
        host = urlsplit(hook).hostname or webhook_shown(hook)
        items.append(_item("webhook", "Data leaving this Mac (webhook)", "warn",
                           f"Alerts{' and reads' if s.get('webhook_events') == 'all' else ''} are sent to {host}.",
                           "Make sure your policy's sharing statement covers this."))
    else:
        items.append(_item("webhook", "Data leaving this Mac (webhook)", "ok", "No webhook: reads stay on "
                           "this Mac.", ""))

    provider = provider_name(getattr(svc, "vehicle_lookup", None))
    if provider:
        items.append(_item("vehicle_lookup", "Vehicle lookups", "warn", f"Plates are sent to {provider} to "
                           "look up make and model.", "Make sure your policy's sharing statement covers this."))
    else:
        items.append(_item("vehicle_lookup", "Vehicle lookups", "ok", "No plate is sent to a lookup service.", ""))
    return items


def overview(svc, lan: bool = False, https: bool = False, filevault=filevault_on) -> dict:
    """GET /api/compliance."""
    s = svc.settings()
    return {"as_of": AS_OF, "disclaimer": DISCLAIMER, "jurisdiction": rule(s.get("jurisdiction")),
            "blocked": is_blocked(s), "checklist": status(svc, lan, https, filevault), "rules": rules_list()}
