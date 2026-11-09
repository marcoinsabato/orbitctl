"""orbit security: firewall, fail2ban, ssh, chiavi, accessi e aggiornamenti del server.

Gira sul server, come root, in sola lettura; le uniche azioni sono unban (un IP bloccato da
fail2ban) e reboot. Delle chiavi ssh mostra solo tipo, impronta e commento.
"""
from __future__ import annotations

import datetime
import glob
import ipaddress
import os
import re
import subprocess

from .config import SrvError, read

ROOT_KEYS = "/root/.ssh/authorized_keys"
SSH_SETTINGS = ("port", "permitrootlogin", "passwordauthentication", "kbdinteractiveauthentication",
                "pubkeyauthentication", "maxauthtries")


def _run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} non installato")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "tempo scaduto")


# --- letture (funzioni pure, per i test) -----------------------------------------

def parse_ufw(text: str) -> dict:
    """ufw status verbose: attivo, politica predefinita, regole (porta, azione, da dove)."""
    active = bool(re.search(r"^Status: active", text, re.M))
    default = re.search(r"^Default: (.+)$", text, re.M)
    rules = []
    started = False
    for line in text.splitlines():
        if line.startswith("--"):
            started = True
            continue
        if started and line.strip():
            m = re.match(r"^(.+?)\s{2,}(ALLOW|DENY|REJECT|LIMIT)(?: (IN|OUT))?\s{2,}(.+)$", line.strip())
            if m:
                rules.append({"to": m.group(1).strip(), "action": m.group(2) + (f" {m.group(3)}" if m.group(3) else ""),
                              "from": m.group(4).strip()})
    return {"active": active, "default": default.group(1).strip() if default else "", "rules": rules}


def parse_fail2ban(text: str) -> dict:
    def num(label: str) -> int:
        m = re.search(rf"{label}:\s*(\d+)", text)
        return int(m.group(1)) if m else 0
    banned = re.search(r"Banned IP list:\s*(.*)$", text, re.M)
    return {"failed_now": num("Currently failed"), "failed_total": num("Total failed"),
            "banned_now": num("Currently banned"), "banned_total": num("Total banned"),
            "banned": banned.group(1).split() if banned else []}


def parse_sshd(text: str) -> dict:
    """sshd -T: le impostazioni effettive che contano per la sicurezza."""
    out = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key in SSH_SETTINGS:
            out[key] = value.strip()
    return out


def parse_keys(text: str) -> list[dict]:
    """ssh-keygen -lf: bit, impronta, commento, tipo. La chiave non serve mostrarla."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^(\d+) (\S+) (.*?) \((\w+)\)$", line.strip())
        if m:
            out.append({"bits": int(m.group(1)), "fingerprint": m.group(2), "comment": m.group(3), "type": m.group(4)})
    return out


_ACCEPTED = re.compile(r"^(\S+) \S+ sshd(?:-session)?\[\d+\]: Accepted (\w+) for (\S+) from (\S+) port")
_FAILED = re.compile(r"^(\S+) \S+ sshd(?:-session)?\[\d+\]: (?:Invalid user|Failed \w+ for|Connection closed by "
                     r"(?:invalid|authenticating) user|Disconnected from (?:invalid|authenticating) user)")


def parse_logins(text: str, now: datetime.datetime, last: int = 10) -> dict:
    """Dal journal di sshd: gli ultimi accessi riusciti e i tentativi falliti delle ultime 24 ore."""
    accepted, failed = [], 0
    since = now - datetime.timedelta(hours=24)
    for line in text.splitlines():
        m = _ACCEPTED.match(line)
        if m:
            accepted.append({"time": m.group(1), "method": m.group(2), "user": m.group(3), "ip": m.group(4)})
            continue
        m = _FAILED.match(line)
        if m:
            try:
                when = datetime.datetime.fromisoformat(m.group(1))
            except ValueError:
                continue
            if when >= since:
                failed += 1
    return {"accepted": accepted[-last:][::-1], "failed_24h": failed}


# --- sul server -------------------------------------------------------------------

def _updates() -> dict:
    out = {"pending": None, "security": None, "last_auto": None, "reboot_required": os.path.exists("/var/run/reboot-required"),
           "reboot_packages": []}
    r = _run(["/usr/lib/update-notifier/apt-check"])
    m = re.match(r"^(\d+);(\d+)", (r.stderr or r.stdout).strip())
    if m:
        out["pending"], out["security"] = int(m.group(1)), int(m.group(2))
    log = "/var/log/unattended-upgrades/unattended-upgrades.log"
    if os.path.isfile(log):
        out["last_auto"] = datetime.datetime.fromtimestamp(os.path.getmtime(log)).astimezone().isoformat()
    if os.path.isfile("/var/run/reboot-required.pkgs"):
        out["reboot_packages"] = sorted(set(read("/var/run/reboot-required.pkgs").split()))
    return out


def report() -> dict:
    keys = []
    if os.path.isfile(ROOT_KEYS):
        keys = parse_keys(_run(["ssh-keygen", "-lf", ROOT_KEYS]).stdout)
    deploy = {os.path.basename(p): len([x for x in read(p).splitlines() if x.strip() and not x.startswith("#")])
              for p in sorted(glob.glob("/etc/ssh/authorized_keys/*"))}
    journal = _run(["journalctl", "-t", "sshd", "-t", "sshd-session", "--since", "-7 days", "-o", "short-iso",
                    "--no-pager", "-q"]).stdout
    return {
        "firewall": parse_ufw(_run(["ufw", "status", "verbose"]).stdout),
        "fail2ban": parse_fail2ban(_run(["fail2ban-client", "status", "sshd"]).stdout),
        "ssh": parse_sshd(_run(["sshd", "-T"]).stdout),
        "root_keys": keys,
        "deploy_keys": deploy,
        "logins": parse_logins(journal, datetime.datetime.now().astimezone()),
        "updates": _updates(),
    }


def unban(ip: str) -> str:
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        raise SrvError(f"indirizzo non valido: {ip}")
    r = _run(["fail2ban-client", "set", "sshd", "unbanip", ip])
    if r.returncode != 0:
        raise SrvError(f"fail2ban-client: {(r.stderr or r.stdout).strip()}")
    return ip


def reboot() -> None:
    """Il riavvio fra 5 secondi, così il comando finisce e ssh si chiude pulito."""
    r = _run(["systemd-run", "--on-active=5", "--unit=orbit-reboot", "systemctl", "reboot"])
    if r.returncode != 0:
        raise SrvError(f"systemd-run: {(r.stderr or r.stdout).strip()}")
