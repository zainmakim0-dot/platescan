"""`platescan service`: the plist and the exact launchctl commands, with a fake runner and a temp
home, so nothing here calls the real launchctl or writes to the real ~/Library."""
import plistlib
import subprocess
import sys

from platescan import cli
from platescan.launchagent import LaunchAgent


class FakeLaunchctl:
    """Records every command; `loaded` decides what `launchctl print` answers."""

    def __init__(self, loaded=False, pid=None, fail=()):
        self.calls, self.loaded, self.pid, self.fail = [], loaded, pid, set(fail)

    def __call__(self, cmd):
        cmd = list(cmd)
        self.calls.append(cmd)
        verb = cmd[1]
        if verb in self.fail:
            return subprocess.CompletedProcess(cmd, 5, "", f"{verb} failed")
        if verb == "print":
            if not self.loaded:
                return subprocess.CompletedProcess(cmd, 113, "", "Could not find service")
            body = "com.platescan.web = {\n\tstate = running\n" + (f"\tpid = {self.pid}\n" if self.pid else "") + "}\n"
            return subprocess.CompletedProcess(cmd, 0, body, "")
        if verb in ("bootstrap", "load"):
            self.loaded = True
        if verb in ("bootout", "unload"):
            self.loaded = False
        return subprocess.CompletedProcess(cmd, 0, "", "")


def agent(tmp_path, **kw):
    run = FakeLaunchctl(**kw)
    return LaunchAgent(home=tmp_path / "home", uid=501, run=run, python="/py/bin/python3"), run


def test_install_writes_plist_and_bootstraps(tmp_path, capsys):
    a, run = agent(tmp_path)
    data = tmp_path / "data"
    assert cli.main(["--data", str(data), "service", "install", "--port", "9000"], agent=a) == 0
    plist_path = tmp_path / "home/Library/LaunchAgents/com.platescan.web.plist"
    p = plistlib.loads(plist_path.read_bytes())
    logs = tmp_path / "home/Library/Logs/platescan"
    assert p["Label"] == "com.platescan.web"
    assert p["RunAtLoad"] is True and p["KeepAlive"] is True and p["ThrottleInterval"] == 10
    assert p["StandardOutPath"] == str(logs / "stdout.log") and p["StandardErrorPath"] == str(logs / "stderr.log")
    assert p["ProgramArguments"] == ["/usr/bin/caffeinate", "-is", "/py/bin/python3", "-m", "platescan.server",
                                     "--data", str(data.resolve()), "--log-file", str(logs / "platescan.log"),
                                     "--port", "9000"]
    assert logs.is_dir()
    assert run.calls == [["launchctl", "print", "gui/501/com.platescan.web"],
                         ["launchctl", "bootstrap", "gui/501", str(plist_path)]]
    out = capsys.readouterr().out
    assert "Sign in at http://127.0.0.1:9000" in out


def test_install_replaces_existing_and_falls_back_to_load(tmp_path):
    a, run = agent(tmp_path, fail={"bootstrap"})
    a.plist_path.parent.mkdir(parents=True)
    a.plist_path.write_bytes(plistlib.dumps({"Label": "old"}))
    run.loaded = True
    a.install(tmp_path / "data")
    path = str(a.plist_path)
    assert run.calls == [["launchctl", "bootout", "gui/501/com.platescan.web"],
                         ["launchctl", "bootstrap", "gui/501", path],
                         ["launchctl", "load", "-w", path]]
    assert plistlib.loads(a.plist_path.read_bytes())["Label"] == "com.platescan.web"


def test_install_passes_https_flags_and_checks_them(tmp_path, capsys):
    a, run = agent(tmp_path)
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("c")
    key.write_text("k")
    assert cli.main(["--data", str(tmp_path), "service", "install", "--host", "0.0.0.0",
                     "--cert", str(cert), "--key", str(key)], agent=a) == 0
    args = plistlib.loads(a.plist_path.read_bytes())["ProgramArguments"]
    assert args[-6:] == ["--host", "0.0.0.0", "--cert", str(cert), "--key", str(key)]
    assert "Sign in at https://127.0.0.1:8765" in capsys.readouterr().out

    a2, run2 = agent(tmp_path / "2")
    assert cli.main(["service", "install", "--host", "0.0.0.0"], agent=a2) == 1
    assert "needs HTTPS" in capsys.readouterr().err
    assert run2.calls == [] and not a2.plist_path.exists()

    assert cli.main(["service", "install", "--host", "0.0.0.0", "--insecure-http"], agent=a2) == 0
    assert plistlib.loads(a2.plist_path.read_bytes())["ProgramArguments"][-3:] == \
        ["--host", "0.0.0.0", "--insecure-http"]

    assert cli.main(["service", "install", "--cert", str(cert)], agent=a2) == 1
    assert "go together" in capsys.readouterr().err


def test_install_reports_launchctl_failure(tmp_path, capsys):
    a, _run = agent(tmp_path, fail={"bootstrap", "load"})
    assert cli.main(["service", "install"], agent=a) == 1
    assert "could not start" in capsys.readouterr().err


def test_uninstall(tmp_path, capsys):
    a, run = agent(tmp_path)
    a.install(tmp_path / "data")
    run.calls.clear()
    assert cli.main(["service", "uninstall"], agent=a) == 0
    assert not a.plist_path.exists()
    assert run.calls == [["launchctl", "print", "gui/501/com.platescan.web"],
                         ["launchctl", "bootout", "gui/501/com.platescan.web"]]
    assert "stopped and removed" in capsys.readouterr().out
    assert cli.main(["service", "uninstall"], agent=a) == 0
    assert "was not installed" in capsys.readouterr().out


def test_uninstall_falls_back_to_unload(tmp_path):
    a, run = agent(tmp_path, fail={"bootout"})
    a.install(tmp_path / "data")
    run.calls.clear()
    assert a.uninstall() is True
    assert run.calls[-1] == ["launchctl", "unload", "-w", str(a.plist_path)]
    assert not a.plist_path.exists()


def test_status(tmp_path, capsys):
    a, run = agent(tmp_path)
    assert cli.main(["service", "status"], agent=a) == 0
    assert "not installed" in capsys.readouterr().out
    a.install(tmp_path / "data")
    run.pid = 4321
    assert a.status()["pid"] == 4321 and a.status()["loaded"] and a.status()["installed"]
    assert cli.main(["service", "status"], agent=a) == 0
    assert "Running (pid 4321)" in capsys.readouterr().out
    run.pid = None
    cli.main(["service", "status"], agent=a)
    assert "not running right now" in capsys.readouterr().out
    run.loaded = False
    cli.main(["service", "status"], agent=a)
    assert "Not loaded" in capsys.readouterr().out
    assert all(c[1] == "print" for c in run.calls[-3:])


def test_server_module_runs_as_main():
    """launchd runs `python -m platescan.server`: the module must start the app when run that way."""
    out = subprocess.run([sys.executable, "-m", "platescan.server", "--help"], capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0 and "platescan-web" in out.stdout
