"""User accounts: passwords, roles, sign-in sessions and sign-in throttling.

Everyone signs in, on this Mac too. Before the first account exists platescan is in setup mode
and only a browser on this Mac may create the administrator (see security.py).

Passwords are stored as scrypt hashes (`scrypt$n$r$p$salt$hash`, base64), compared in constant
time. A session is a random token in the `ps_session` cookie; only its SHA-256 is stored, so a
copy of the database does not sign anyone in. A session ends after SESSION_LIFE whatever
happens, after IDLE_TIMEOUT without a request, at sign-out, and when its user is disabled,
removed, or has their role or password changed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict, deque

ROLES = ("viewer", "operator", "admin")
RANK = {r: i for i, r in enumerate(ROLES)}
ROLE_NAMES = {"viewer": "Viewer", "operator": "Operator", "admin": "Administrator"}
COOKIE = "ps_session"
SESSION_LIFE = 7 * 86400
IDLE_TIMEOUT = 12 * 3600
TOUCH_EVERY = 60.0  # seconds: a session's last_seen is written at most this often, not per request
MIN_PASSWORD, MAX_PASSWORD = 12, 1024
MIN_VISIBLE = 8  # of those, characters other than spaces
MAX_USERNAME = 64
MAX_PURPOSE = 200
USERNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*")
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
SCRYPT_MAXMEM = 64 * 1024 * 1024
# Sign-in limits: per address (an IPv6 /64 counts as one) every try, right or wrong; per
# username wrong passwords, then the account waits. There is no limit on everyone together:
# one client could otherwise lock every person out.
ADDRESS_TRIES, ADDRESS_WINDOW = 10, 300
USER_FAILURES, USER_WINDOW, LOCKOUT = 10, 900, 900
MAX_TRACKED = 4096  # addresses (and usernames) remembered at once; the quietest is forgotten first
OTHER = "Other"
LAST_ADMIN = "platescan needs at least one active administrator. Make another administrator first."
clock = time.time  # tests replace this, never time.time itself


# -- passwords ---------------------------------------------------------------------------------
def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                            maxmem=SCRYPT_MAXMEM)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """True when `password` matches the stored hash. Never raises: a malformed or foreign hash
    (or absurd cost parameters someone wrote into the database) is simply no match."""
    try:
        scheme, n, r, p, salt, digest = (stored or "").split("$")
        n, r, p = int(n), int(r), int(p)
        if scheme != "scrypt" or not (2 <= n <= 2 ** 20 and 1 <= r <= 32 and 1 <= p <= 16):
            return False
        want = base64.b64decode(digest, validate=True)
        got = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt, validate=True), n=n, r=r, p=p,
                             maxmem=SCRYPT_MAXMEM, dklen=len(want) or 64)
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(got, want)


_dummy: list[str] = []


def _dummy_hash() -> str:
    """A real hash to check against when the username is unknown, so a wrong name takes as long
    as a wrong password and the timing doesn't tell which names exist. Made on first use, not at
    import (the CLI's --help must stay instant)."""
    if not _dummy:
        _dummy.append(hash_password(secrets.token_urlsafe(16)))
    return _dummy[0]


def check_password_rules(password) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise ValueError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise ValueError(f"Use a password of at most {MAX_PASSWORD} characters.")
    if sum(not ch.isspace() for ch in password) < MIN_VISIBLE:  # twelve spaces is not a password
        raise ValueError(f"Use a password with at least {MIN_VISIBLE} characters that are not spaces.")
    return password


def clean_username(username) -> str:
    name = username.strip() if isinstance(username, str) else ""
    if not name or len(name) > MAX_USERNAME or not USERNAME_RE.fullmatch(name):
        raise ValueError(f"A username is 1 to {MAX_USERNAME} letters, digits, dots, dashes, underscores or @, "
                         "starting with a letter or digit.")
    return name


def clean_role(role) -> str:
    if role not in ROLES:
        raise ValueError("Choose a role: viewer, operator or administrator.")
    return role


def clean_purpose(purpose, required: bool) -> str:
    text = " ".join(purpose.split()) if isinstance(purpose, str) else ""
    if len(text) > MAX_PURPOSE:
        raise ValueError(f"Keep the reason for access to {MAX_PURPOSE} characters.")
    if required and not text:
        raise ValueError("Say why you are opening platescan: choose a reason for access.")
    return text


def role_at_least(role: str | None, needed: str) -> bool:
    return role in RANK and RANK[role] >= RANK[needed]


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


# -- throttling ----------------------------------------------------------------------------------
def limit_key(ip: str) -> str:
    """Rate-limit bucket: the address, or its /64 for IPv6 (one device can hold a whole /64)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped is not None:
            return str(a.ipv4_mapped)
        return str(ipaddress.IPv6Network((a, 64), strict=False))
    return str(a)


class LoginThrottle:
    """Sign-in limits, in memory (a restart forgets them). Both tables are bounded: when one is
    full the entry quiet longest is forgotten, so many addresses cost memory, never everyone's
    access."""

    def __init__(self, max_tracked: int = MAX_TRACKED) -> None:
        self.max_tracked = max_tracked
        self._tries: OrderedDict[str, deque] = OrderedDict()  # address bucket -> recent try times
        self._fails: OrderedDict[str, deque] = OrderedDict()  # lower-case username -> recent failures
        self._locked: dict[str, float] = {}  # lower-case username -> locked until
        self._lock = threading.Lock()

    def _bucket(self, table: OrderedDict, key: str) -> deque:
        q = table.get(key)
        if q is None:
            while len(table) >= self.max_tracked:
                table.popitem(last=False)
            q = table[key] = deque()
        table.move_to_end(key)
        return q

    def allow_address(self, ip: str, now: float | None = None) -> bool:
        """Count one sign-in try from this address; False (answer 429) when it is over the limit."""
        now = clock() if now is None else now
        with self._lock:
            q = self._bucket(self._tries, limit_key(ip))
            while q and now - q[0] > ADDRESS_WINDOW:
                q.popleft()
            if len(q) >= ADDRESS_TRIES:
                return False
            q.append(now)
            return True

    def locked(self, username: str, now: float | None = None) -> bool:
        now = clock() if now is None else now
        with self._lock:
            until = self._locked.get(username.lower())
            if until is not None and now >= until:
                del self._locked[username.lower()]
                return False
            return until is not None

    def failed(self, username: str, now: float | None = None) -> None:
        """A wrong password for `username`: the USER_FAILURES-th within USER_WINDOW locks it."""
        now = clock() if now is None else now
        key = username.lower()
        with self._lock:
            q = self._bucket(self._fails, key)
            while q and now - q[0] > USER_WINDOW:
                q.popleft()
            q.append(now)
            if len(q) >= USER_FAILURES:
                if len(self._locked) >= self.max_tracked:  # bounded too: expired locks go first
                    for k in [k for k, until in self._locked.items() if until <= now] or \
                             [min(self._locked, key=self._locked.get)]:
                        del self._locked[k]
                self._locked[key] = now + LOCKOUT
                q.clear()

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._fails.pop(username.lower(), None)


# -- accounts --------------------------------------------------------------------------------------
class Accounts:
    """Users and sessions over the Store, with the rules: valid names and passwords, roles, and
    never leaving platescan without an active administrator."""

    def __init__(self, store) -> None:
        self.store = store
        self.throttle = LoginThrottle()
        self._set_up = False  # once a user exists one always does (the last admin can't go)

    # setup
    def needs_setup(self) -> bool:
        if not self._set_up:
            self._set_up = self.store.user_count() > 0
        return not self._set_up

    def create_first_admin(self, username: str, password: str) -> dict | None:
        """The first administrator, or None when an account already exists."""
        name = clean_username(username)
        uid = self.store.add_user(name, hash_password(check_password_rules(password)), "admin", only_if_none=True)
        if uid is None:
            return None
        self._set_up = True
        return self.store.get_user(uid)

    # users
    def add_user(self, username: str, password: str, role: str, must_change: bool = False) -> dict:
        name, role = clean_username(username), clean_role(role)
        pw = hash_password(check_password_rules(password))
        try:
            uid = self.store.add_user(name, pw, role, must_change=must_change)
        except sqlite3.IntegrityError:
            raise ValueError("That username is taken.") from None
        self._set_up = True
        return self.store.get_user(uid)

    def update_user(self, user_id: int, role: str | None = None, active: bool | None = None,
                    password: str | None = None, must_change: bool | None = None) -> dict | None:
        """Change a user; their sessions end when the role, active flag or password changes.
        ValueError (plain words) for a bad value or when it would leave no active administrator;
        None for an unknown user."""
        if role is not None:
            clean_role(role)
        pw = hash_password(check_password_rules(password)) if password is not None else None
        with self.store._lock:  # the last-admin check and the change are one step
            u = self.store.get_user(user_id)
            if u is None:
                return None
            stays_admin = (role or u["role"]) == "admin" and (u["active"] if active is None else active)
            if u["role"] == "admin" and u["active"] and not stays_admin and self.store.active_admins() <= 1:
                raise ValueError(LAST_ADMIN)
            fields: dict = {}
            if role is not None and role != u["role"]:
                fields["role"] = role
            if active is not None and active != u["active"]:
                fields["active"] = active
            if pw is not None:
                fields["pw_hash"] = pw
            revoke = bool(fields)
            if must_change is not None:
                fields["must_change"] = must_change
            self.store.update_user(user_id, **fields)
            if revoke:
                self.store.delete_user_sessions(user_id)
            return self.store.get_user(user_id)

    def delete_user(self, user_id: int) -> bool:
        with self.store._lock:
            u = self.store.get_user(user_id)
            if u is None:
                return False
            if u["role"] == "admin" and u["active"] and self.store.active_admins() <= 1:
                raise ValueError(LAST_ADMIN)
            return self.store.delete_user(user_id)

    def change_own_password(self, user: dict, current: str, new: str) -> None:
        """ValueError when the current password is wrong or the new one breaks the rules. Every
        other session of the user ends; the one making the change stays signed in."""
        if self.throttle.locked(user["username"]):
            raise PermissionError("Too many wrong passwords for this account. Try again in 15 minutes.")
        if not verify_password(current if isinstance(current, str) else "", self.store.user_pw_hash(user["id"])):
            self.throttle.failed(user["username"])
            raise ValueError("Your current password is not right.")
        check_password_rules(new)
        if new == current:  # a forced change must not keep the temporary password an admin knows
            raise ValueError("Choose a new password, not the one you have now.")
        pw = hash_password(new)
        self.store.update_user(user["id"], pw_hash=pw, must_change=False)
        self.store.delete_user_sessions(user["id"], keep=user.get("session"))

    # sign-in
    def authenticate(self, username: str, password: str) -> dict | None:
        """The active user with this name and password, else None. Throttling is the caller's."""
        found = self.store.user_login(username.strip()) if isinstance(username, str) else None
        ok = verify_password(password if isinstance(password, str) else "", found[1] if found else _dummy_hash())
        if not ok or found is None or not found[0]["active"]:
            return None
        return found[0]

    def start_session(self, user: dict, ip: str = "", user_agent: str = "", purpose: str = "",
                      now: float | None = None) -> str:
        """A new session's token (the cookie value)."""
        now = clock() if now is None else now
        token = secrets.token_urlsafe(32)
        self.store.add_session(token_hash(token), user["id"], now, now + SESSION_LIFE, ip[:64],
                               user_agent[:300], purpose)
        self.store.update_user(user["id"], last_login=now)
        return token

    def session_user(self, token: str | None, now: float | None = None) -> dict | None:
        """The signed-in user for a cookie value: {id, username, role, purpose, must_change,
        session}, where `session` is the token's hash. None (and the row deleted) when the session
        is unknown, past its life, idle too long, or its user is disabled."""
        if not token or len(token) > 200:
            return None
        now = clock() if now is None else now
        th = token_hash(token)
        s = self.store.get_session(th)
        if s is None:
            return None
        if now >= s["expires_at"] or now - s["last_seen"] > IDLE_TIMEOUT or not s["active"] or s["role"] not in RANK:
            self.store.delete_session(th)
            return None
        if now - s["last_seen"] >= TOUCH_EVERY:
            self.store.update_session(th, last_seen=now)
        return {"id": s["user_id"], "username": s["username"], "role": s["role"], "purpose": s["purpose"],
                "must_change": s["must_change"], "session": th}

    def end_session(self, token_hash_: str) -> None:
        self.store.delete_session(token_hash_)

    def set_purpose(self, token_hash_: str, purpose: str) -> None:
        self.store.update_session(token_hash_, purpose=purpose)

    def prune(self, now: float | None = None) -> int:
        return self.store.prune_sessions(clock() if now is None else now, IDLE_TIMEOUT)
