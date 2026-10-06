"""`platescan service install|uninstall|status`: run the web app as a macOS LaunchAgent.

A LaunchAgent (not a LaunchDaemon) because the app runs as the signed-in user: it needs their
camera permission, their notifications, and their data folder. launchd starts it at login
(RunAtLoad) and restarts it if it exits (KeepAlive, at most every 10 s so a server that fails
at startup doesn't spin). It runs under `/usr/bin/caffeinate -is` so the Mac doesn't idle-sleep
while it's watching cameras.

Everything that touches the system goes through a `LaunchAgent` object whose home folder,
user id and command runner are given to it, so tests never call the real launchctl or write
into the real ~/Library.
"""
from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

LABEL = "com.platescan.web"
CAFFEINATE = "/usr/bin/caffeinate"
LAUNCHCTL = "launchctl"
THROTTLE_SECONDS = 10

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]


def run_command(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    """The real runner: run `cmd`, capture its output as text, never raise on a non-zero exit."""
    return subprocess.run(list(cmd), capture_output=True, text=True, check=False)


@dataclass
class LaunchAgent:
    home: Path = field(default_factory=Path.home)
    uid: int = field(default_factory=os.getuid)
    run: Runner = run_command
    python: str = sys.executable

    @property
    def plist_path(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    @property
    def log_dir(self) -> Path:
        return self.home / "Library" / "Logs" / "platescan"

    @property
    def domain(self) -> str:
        return f"gui/{self.uid}"

    @property
    def target(self) -> str:
        return f"{self.domain}/{LABEL}"

    def program_arguments(self, data: Path, server_args: Sequence[str] = ()) -> list[str]:
        """The command launchd runs. The data folder is absolute because launchd starts the
        process in `/`, where a relative path or a source-checkout default would mean nothing."""
        return [CAFFEINATE, "-is", self.python, "-m", "platescan.server",
                "--data", str(Path(data).expanduser().resolve()),
                "--log-file", str(self.log_dir / "platescan.log"), *server_args]

    def plist(self, data: Path, server_args: Sequence[str] = ()) -> dict:
        return {
            "Label": LABEL,
            "ProgramArguments": self.program_arguments(data, server_args),
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": THROTTLE_SECONDS,
            # Only what a crash before logging is set up writes; the app's own log is --log-file.
            "StandardOutPath": str(self.log_dir / "stdout.log"),
            "StandardErrorPath": str(self.log_dir / "stderr.log"),
        }

    def is_loaded(self) -> bool:
        return self.run([LAUNCHCTL, "print", self.target]).returncode == 0

    def install(self, data: Path, server_args: Sequence[str] = ()) -> None:
        """Write the plist and load it. An agent that is already installed is unloaded first,
        so the new plist (new flags, new data folder, new Python) is the one that runs."""
        if self.plist_path.exists() or self.is_loaded():
            self._unload()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.plist_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.plist_path, "wb") as f:
            plistlib.dump(self.plist(data, server_args), f)
        done = self.run([LAUNCHCTL, "bootstrap", self.domain, str(self.plist_path)])
        if done.returncode != 0:  # older macOS, or bootstrap refused: the legacy verb still works
            done = self.run([LAUNCHCTL, "load", "-w", str(self.plist_path)])
        if done.returncode != 0:
            raise RuntimeError(f"launchctl could not start the service: {_said(done)}")

    def uninstall(self) -> bool:
        """Unload and remove the agent. False if there was nothing to remove."""
        existed = self.plist_path.exists()
        loaded = self.is_loaded()
        if loaded or existed:
            self._unload()
        if existed:
            self.plist_path.unlink()
        return existed or loaded

    def status(self) -> dict:
        """Whether the plist exists, whether launchd has it loaded, and the pid if it's running."""
        out = self.run([LAUNCHCTL, "print", self.target])
        pid = None
        if out.returncode == 0:
            m = re.search(r"^\s*pid = (\d+)", out.stdout or "", re.MULTILINE)
            pid = int(m.group(1)) if m else None
        return {"installed": self.plist_path.exists(), "loaded": out.returncode == 0, "pid": pid,
                "plist": str(self.plist_path), "logs": str(self.log_dir)}

    def _unload(self) -> None:
        if self.run([LAUNCHCTL, "bootout", self.target]).returncode != 0 and self.plist_path.exists():
            self.run([LAUNCHCTL, "unload", "-w", str(self.plist_path)])


def _said(done: subprocess.CompletedProcess) -> str:
    text = ((done.stderr or "") + (done.stdout or "")).strip()
    return text or f"exit status {done.returncode}"


def server_args(host: str | None, port: int | None, https: bool, cert: str | None, key: str | None,
                insecure_http: bool) -> list[str]:
    """`service install`'s pass-through flags, checked the way platescan-web checks them.

    Checked here, not left to the server, because a server that refuses its flags under launchd
    just exits and is restarted every 10 s, with the reason only in a log file nobody is reading.
    Certificate paths are made absolute for the same reason as the data folder.
    """
    from .security import is_loopback
    from .server import CERT_KEY_TOGETHER, LAN_NEEDS_HTTPS

    if bool(cert) != bool(key):
        raise ValueError(CERT_KEY_TOGETHER)
    out: list[str] = []
    if host:
        out += ["--host", host]
    if port is not None:
        out += ["--port", str(port)]
    if cert:
        cert, key = (str(Path(p).expanduser().resolve()) for p in (cert, key))
        for flag, path in (("--cert", cert), ("--key", key)):
            if not Path(path).is_file():
                raise ValueError(f"{flag}: no such file: {path}")
        out += ["--cert", cert, "--key", key]
        https = True
    elif https:
        out.append("--https")
    lan = bool(host) and not (host.lower() == "localhost" or is_loopback(host))
    if lan and not https:
        if not insecure_http:
            raise ValueError(LAN_NEEDS_HTTPS.format(host=host))
    if insecure_http:
        out.append("--insecure-http")
    return out


def sign_in_url(host: str | None, port: int | None, https: bool) -> str:
    scheme = "https" if https else "http"
    here = "127.0.0.1" if not host or host in ("0.0.0.0", "::") else host
    if ":" in here:
        here = f"[{here}]"
    return f"{scheme}://{here}:{port or 8765}"
