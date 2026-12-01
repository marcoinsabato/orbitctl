"""orbit service: the server's system services (systemd) and the sites' workers (supervisor).

Runs on the server, as root. Only the services in this list, not any unit: nginx and
PHP-FPM go through the configuration test first, ssh is not restarted from here.
"""
from __future__ import annotations

import datetime
import os
import subprocess

from .config import SrvError, list_domains, load_site

# name, description, reload allowed, restart allowed
_BASE = (
    ("nginx", "web server", True, True),
    ("supervisor", "site workers", False, True),
    ("cron", "cron", False, True),
    ("fail2ban", "blocks ssh brute force", True, True),
    ("ssh", "ssh access", True, False),  # restart: if it goes wrong you are locked out of the server
    ("unattended-upgrades", "automatic updates", False, True),
)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def _php_versions() -> list[str]:
    from .doctor import php_versions
    return php_versions()


def _exists(unit: str) -> bool:
    return _run(["systemctl", "show", "-p", "LoadState", "--value", unit]).stdout.strip() == "loaded"


def known() -> dict[str, dict]:
    """The services orbit shows and can restart, with the check to run first."""
    out = {}
    for name, what, reload, restart in _BASE:
        out[name] = {"description": what, "reload": reload, "restart": restart,
                     "test": ["nginx", "-t"] if name == "nginx" else None}
    for v in _php_versions():
        out[f"php{v}-fpm"] = {"description": f"PHP {v}", "reload": True, "restart": True, "test": [f"php-fpm{v}", "-t"]}
    if _exists("mysql"):
        out["mysql"] = {"description": "database MySQL", "reload": False, "restart": True, "test": None}
    from .postgres import unit as postgres_unit
    pg = postgres_unit()
    if pg and _exists(pg):  # the cluster's unit: postgresql.service is only a wrapper, always "active (exited)"
        out[pg] = {"description": "database PostgreSQL", "reload": True, "restart": True, "test": None}
    return out


def parse_show(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _since(value: str) -> str | None:
    # systemctl show --timestamp=unix: "@1730886000"; empty if the service never started
    if not value.startswith("@"):
        return None
    return datetime.datetime.fromtimestamp(int(value[1:]), datetime.timezone.utc).astimezone().isoformat()


def _memory(value: str) -> int | None:
    return int(value) if value.isdigit() else None


def _workers() -> list[dict]:
    from .ops import status

    users = {}
    for domain in list_domains():
        try:
            users[load_site(domain).user] = domain
        except SrvError:
            pass
    out = []
    for p in status()["programs"]:
        user = next((u for u in users if p["name"].startswith(f"{u}-")), None)
        out.append({"name": p["name"], "state": p["state"], "info": p.get("info", ""),
                    "site": users.get(user), "program": p["name"].removeprefix(f"{user}-") if user else p["name"]})
    return out


def services() -> dict:
    units = known()
    rows = []
    for name, unit in units.items():
        r = _run(["systemctl", "show", "--timestamp=unix", "-p",
                  "ActiveState,SubState,ActiveEnterTimestamp,MainPID,MemoryCurrent", name])
        info = parse_show(r.stdout)
        rows.append({"name": name, "description": unit["description"], "active": info.get("ActiveState", "unknown"),
                     "sub": info.get("SubState", ""), "since": _since(info.get("ActiveEnterTimestamp", "")),
                     "memory": _memory(info.get("MemoryCurrent", "")), "reload": unit["reload"],
                     "restart": unit["restart"]})
    return {"services": rows, "workers": _workers()}


def act(name: str, action: str) -> str:
    """reload or restart of a listed service, after the configuration test."""
    units = known()
    unit = units.get(name)
    if unit is None:
        raise SrvError(f"unknown service: {name}", f"services: {', '.join(units)}")
    if action == "reload" and not unit["reload"]:
        raise SrvError(f"{name} has no reload", f"orbit service restart {name}")
    if action == "restart" and not unit["restart"]:
        raise SrvError(f"orbit does not restart {name}: if it goes wrong you are locked out of the server",
                       f"orbit service reload {name}, or from your provider's console")
    if unit["test"]:
        r = _run(unit["test"])
        if r.returncode != 0:
            last = (r.stderr or r.stdout).strip().splitlines()[-3:]
            raise SrvError(f"{' '.join(unit['test'])} failed: {' / '.join(last)}", "fix the configuration, then try again")
    r = _run(["systemctl", action, name])
    if r.returncode != 0:
        raise SrvError(f"systemctl {action} {name} failed: {r.stderr.strip()}", f"orbit service logs {name}")
    return name


def logs(name: str, lines: int, follow: bool) -> None:
    units = known()
    if name not in units:
        raise SrvError(f"unknown service: {name}", f"services: {', '.join(units)}")
    os.execvp("journalctl", ["journalctl", "-u", name, "-n", str(lines), "--no-pager", "-o", "short-iso",
                             *(["-f"] if follow else [])])
