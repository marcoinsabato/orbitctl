"""orbit service: i servizi di sistema del server (systemd) e i worker dei siti (supervisor).

Gira sul server, come root. Solo i servizi di questo elenco, non un'unità qualunque: nginx e
PHP-FPM passano prima dal controllo della configurazione, ssh non si riavvia da qui.
"""
from __future__ import annotations

import datetime
import os
import subprocess

from .config import SrvError, list_domains, load_site

# nome, descrizione, reload possibile, restart possibile
_BASE = (
    ("nginx", "web server", True, True),
    ("supervisor", "worker dei siti", False, True),
    ("cron", "cron", False, True),
    ("fail2ban", "blocco dei tentativi su ssh", True, True),
    ("ssh", "accesso ssh", True, False),  # restart: se va male si resta fuori dal server
    ("unattended-upgrades", "aggiornamenti automatici", False, True),
)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def _php_versions() -> list[str]:
    from .doctor import php_versions
    return php_versions()


def _exists(unit: str) -> bool:
    return _run(["systemctl", "show", "-p", "LoadState", "--value", unit]).stdout.strip() == "loaded"


def known() -> dict[str, dict]:
    """I servizi che orbit mostra e sa riavviare, con il controllo da fare prima."""
    out = {}
    for name, what, reload, restart in _BASE:
        out[name] = {"description": what, "reload": reload, "restart": restart,
                     "test": ["nginx", "-t"] if name == "nginx" else None}
    for v in _php_versions():
        out[f"php{v}-fpm"] = {"description": f"PHP {v}", "reload": True, "restart": True, "test": [f"php-fpm{v}", "-t"]}
    if _exists("mysql"):
        out["mysql"] = {"description": "database MySQL", "reload": False, "restart": True, "test": None}
    return out


def parse_show(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _since(value: str) -> str | None:
    # systemctl show --timestamp=unix: "@1730886000"; vuoto se il servizio non è mai partito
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
    """reload o restart di un servizio dell'elenco, dopo il controllo della configurazione."""
    units = known()
    unit = units.get(name)
    if unit is None:
        raise SrvError(f"servizio sconosciuto: {name}", f"servizi: {', '.join(units)}")
    if action == "reload" and not unit["reload"]:
        raise SrvError(f"{name} non ha reload", f"orbit service restart {name}")
    if action == "restart" and not unit["restart"]:
        raise SrvError(f"{name} non si riavvia da orbit: se va male si resta fuori dal server",
                       f"orbit service reload {name}, oppure dalla console di Hetzner")
    if unit["test"]:
        r = _run(unit["test"])
        if r.returncode != 0:
            last = (r.stderr or r.stdout).strip().splitlines()[-3:]
            raise SrvError(f"{' '.join(unit['test'])} fallito: {' / '.join(last)}", "correggi la configurazione, poi riprova")
    r = _run(["systemctl", action, name])
    if r.returncode != 0:
        raise SrvError(f"systemctl {action} {name} fallito: {r.stderr.strip()}", f"orbit service logs {name}")
    return name


def logs(name: str, lines: int, follow: bool) -> None:
    units = known()
    if name not in units:
        raise SrvError(f"servizio sconosciuto: {name}", f"servizi: {', '.join(units)}")
    os.execvp("journalctl", ["journalctl", "-u", name, "-n", str(lines), "--no-pager", "-o", "short-iso",
                             *(["-f"] if follow else [])])
