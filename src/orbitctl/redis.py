"""orbit redis: un Redis per sito, per code, cache e sessioni. Gira sul server, come root.

Il pacchetto redis-server di Ubuntu dà il programma; il suo servizio (un Redis su 127.0.0.1:6379,
uguale per tutti) resta spento e mascherato: ogni utente del server ci entrerebbe. Ogni sito con
REDIS=on in site.env ha invece il suo Redis, avviato da supervisor come utente del sito, con il
socket in ~/.redis: lo scrive orbit apply (resources.py, templates/redis.conf). docs/redis.md."""
from __future__ import annotations

import os
import subprocess

from .config import SrvError, list_domains, load_site
from .resources import REDIS_SERVER

SYSTEM_UNIT = "redis-server.service"
# senza, il salvataggio in background di Redis (fork) può fallire: lo chiede Redis stesso all'avvio
SYSCTL = "/etc/sysctl.d/90-srv-redis.conf"
SYSCTL_TEXT = "# Scritto da orbit redis install (docs/redis.md)\nvm.overcommit_memory = 1\n"
_APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}


def installed() -> bool:
    return os.path.isfile(REDIS_SERVER)


def version() -> str | None:
    if not installed():
        return None
    r = subprocess.run([REDIS_SERVER, "--version"], capture_output=True, text=True)
    # Redis server v=7.0.15 sha=00000000:0 malloc=jemalloc-5.3.0 bits=64 build=...
    return next((w[2:] for w in r.stdout.split() if w.startswith("v=")), None)


def system_state() -> str:
    """Lo stato del Redis di sistema: masked, inactive, active..."""
    r = subprocess.run(["systemctl", "is-enabled", SYSTEM_UNIT], capture_output=True, text=True)
    if r.stdout.strip() == "masked":
        return "masked"
    r = subprocess.run(["systemctl", "is-active", SYSTEM_UNIT], capture_output=True, text=True)
    return r.stdout.strip() or "unknown"


def install() -> bool:
    """Pacchetto redis-server, servizio di sistema spento e mascherato. False se c'era già (e lo sistema)."""
    present = installed()
    if not present:
        for cmd, what in ((["apt-get", "update"], "apt-get update"),
                          (["apt-get", "-y", "install", "redis-server"], "installazione di redis-server")):
            r = subprocess.run(cmd, capture_output=True, text=True, env=_APT_ENV)
            if r.returncode != 0:
                last = (r.stderr or r.stdout).strip().splitlines()[-3:]
                raise SrvError(f"{what} fallito: {' / '.join(last) or f'codice {r.returncode}'}")
    if not os.path.isfile(SYSCTL) or open(SYSCTL).read() != SYSCTL_TEXT:
        with open(SYSCTL, "w") as f:
            f.write(SYSCTL_TEXT)
        r = subprocess.run(["sysctl", "-p", SYSCTL], capture_output=True, text=True)
        if r.returncode != 0:
            raise SrvError(f"sysctl -p {SYSCTL} fallito: {r.stderr.strip()}")
    if system_state() != "masked":
        subprocess.run(["systemctl", "disable", "--now", SYSTEM_UNIT], capture_output=True, text=True)
        r = subprocess.run(["systemctl", "mask", SYSTEM_UNIT], capture_output=True, text=True)
        if r.returncode != 0:
            raise SrvError(f"systemctl mask {SYSTEM_UNIT} fallito: {r.stderr.strip()}")
    return not present


def info(socket: str) -> dict | None:
    """INFO di un Redis dal suo socket (root entra anche con il socket a 700); None se non risponde."""
    try:
        r = subprocess.run(["redis-cli", "-s", socket, "info"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0 or "redis_version:" not in r.stdout:
        return None
    out = {}
    for line in r.stdout.splitlines():
        if ":" in line and not line.startswith("#"):
            k, v = line.split(":", 1)
            out[k] = v.strip()
    return out


def keys(data: dict) -> int:
    # db0:keys=12,expires=3,avg_ttl=0
    total = 0
    for k, v in data.items():
        if k.startswith("db") and k[2:].isdigit():
            total += int(dict(p.split("=", 1) for p in v.split(","))["keys"])
    return total


def site_list() -> list[dict]:
    out = []
    for domain in list_domains():
        site = load_site(domain)
        if not site.redis:
            continue
        data = info(site.redis_socket)
        out.append({
            "site": domain,
            "socket": site.redis_socket,
            "maxmemory": site.redis_memory,
            "running": data is not None,
            "used_memory": int(data["used_memory"]) if data else None,
            "keys": keys(data) if data else None,
        })
    return out
