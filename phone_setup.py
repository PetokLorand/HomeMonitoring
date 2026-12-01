"""One-shot setup for an Android phone (Termux) or any Linux box (Pi, Khadas, ...).

    python3 phone_setup.py

Installs the package, asks for your HomeWhiz login, writes config.toml,
checks the AC is reachable, and starts the dashboard (on Linux it can
install a service that starts on boot). Safe to run again.
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.toml"
VENV = HERE / ".venv"
TERMUX = "com.termux" in sys.prefix
SERVICE = Path("/etc/systemd/system/acmonitor.service")


def ensure_venv() -> None:
    """Debian/Ubuntu refuse system-wide pip installs, so use our own venv there."""
    if TERMUX or sys.prefix != sys.base_prefix:
        return  # Termux allows pip, or we are already inside a venv
    py = VENV / "bin" / "python"
    if not py.exists():
        say("Creating a private Python environment in .venv …")
        if subprocess.run([sys.executable, "-m", "venv", str(VENV)]).returncode != 0:
            say("Could not create it. Install venv support first:  sudo apt install -y python3-venv")
            sys.exit(1)
    os.execv(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]])


def acmonitor_exe() -> str:
    local = Path(sys.executable).parent / "acmonitor"
    return str(local) if local.exists() else (shutil.which("acmonitor") or "acmonitor")


def say(msg: str = "") -> None:
    print(msg, flush=True)


def step(n: int, msg: str) -> None:
    say(f"\n=== {n}. {msg} ===")


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or default


def yes(prompt: str, default: bool = True) -> bool:
    answer = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not answer else answer.startswith("y")


def detect_timezone() -> str:
    try:  # Android
        tz = subprocess.run(["getprop", "persist.sys.timezone"], capture_output=True, text=True).stdout.strip()
        if tz:
            return tz
    except OSError:
        pass
    try:  # Linux
        link = os.readlink("/etc/localtime")
        if "zoneinfo/" in link:
            return link.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return ""


def toml_str(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def acmonitor(*args: str) -> int:
    return subprocess.run([acmonitor_exe(), "-c", str(CONFIG), *args]).returncode


def install_service() -> bool:
    """Install and start a systemd service so the monitor runs on boot."""
    import getpass as gp

    unit = f"""[Unit]
Description=AC monitor and time-of-use scheduler
Wants=network-online.target
After=network-online.target time-sync.target

[Service]
User={gp.getuser()}
WorkingDirectory={HERE}
ExecStart={acmonitor_exe()} -c {CONFIG} serve
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""
    tmp = HERE / "acmonitor.service"
    tmp.write_text(unit)
    sudo = [] if os.geteuid() == 0 else ["sudo"]
    say("Installing the service (you may be asked for your password for sudo) …")
    ok = (
        subprocess.run([*sudo, "cp", str(tmp), str(SERVICE)]).returncode == 0
        and subprocess.run([*sudo, "systemctl", "daemon-reload"]).returncode == 0
        and subprocess.run([*sudo, "systemctl", "enable", "--now", "acmonitor"]).returncode == 0
    )
    tmp.unlink(missing_ok=True)
    return ok


def lan_ip() -> str:
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent; this just picks the LAN interface
            return s.getsockname()[0]
    except OSError:
        return "<this-device-ip>"


def write_config(email: str, password: str, tz: str) -> None:
    CONFIG.write_text(
        "# Written by phone_setup.py. See config.example.toml for all options.\n"
        "[device]\n"
        'backend = "homewhiz"\n\n'
        "[homewhiz]\n"
        f"username = {toml_str(email)}\n"
        f"password = {toml_str(password)}\n\n"
        "[server]\n"
        'host = "0.0.0.0"\n'
        "port = 8080\n\n"
        "[monitor]\n"
        'db_path = "acmonitor.db"\n'
        f"timezone = {toml_str(tz)}\n"
        "rated_power_kw = 1.0\n"
    )
    CONFIG.chmod(0o600)


def main() -> None:
    os.chdir(HERE)
    ensure_venv()
    say("AC Monitor setup")

    step(1, "Installing (takes a minute the first time)")
    rc = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", ".", "tzdata"]).returncode
    if rc != 0:
        say("Install failed. Check the device is online and run this again.")
        sys.exit(1)
    say("Installed.")

    step(2, "Your HomeWhiz login")
    if CONFIG.exists() and yes("A config.toml already exists. Keep it?"):
        say("Keeping the existing config.")
    else:
        email = ""
        while "@" not in email:
            email = ask("HomeWhiz e-mail")
        password = ""
        while not password:
            password = getpass.getpass("HomeWhiz password (hidden while typing): ")
        tz = ask("Time zone", detect_timezone() or "Europe/Istanbul")
        write_config(email, password, tz)
        say("Saved config.toml (readable only by you).")

    step(3, "Looking for your AC in the HomeWhiz account")
    rc = acmonitor("homewhiz-appliances")
    if rc == 2:
        say("\nYour login works, but no AC is linked to this account. Account outline:\n")
        acmonitor("homewhiz-debug")
        say("\nSend the outline above to Claude (it holds no passwords or ids).")
        sys.exit(1)
    if rc != 0:
        say("\nCould not log in or list appliances. Check the e-mail/password and run this again.")
        say("(Send the error above to Claude if it is not a password problem.)")
        sys.exit(1)

    step(4, "Reading the AC's live state (up to 45 s)")
    acmonitor("status", "--wait", "45")
    say("\nCompare the values above with the AC's display (power, mode, set temperature).")

    step(5, "Dashboard")
    url = f"http://{lan_ip()}:8080"
    if not TERMUX and shutil.which("systemctl"):
        if yes("Run it as a service that starts automatically on boot?"):
            if install_service():
                say(f"\nRunning. Open {url} on your phone (same Wi-Fi).")
                say("Logs: journalctl -u acmonitor -f    Restart: sudo systemctl restart acmonitor")
                return
            say("Service install failed; you can still run it by hand.")
    say(f"Next time, start it with:  cd {HERE} && {acmonitor_exe()} serve")
    if not yes("Start the dashboard now?"):
        return
    if shutil.which("termux-wake-lock"):
        subprocess.run(["termux-wake-lock"])
        say("Wake lock on, so Android won't put the server to sleep.")
    say(f"Open http://localhost:8080 here, or {url} from another device. Ctrl+C stops it.\n")
    exe = acmonitor_exe()
    os.execv(exe, [exe, "-c", str(CONFIG), "serve"])


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        say("\nStopped.")
