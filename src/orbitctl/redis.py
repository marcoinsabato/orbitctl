"""orbit redis: one Redis per site, for queues, cache and sessions. Runs on the server, as root.

Ubuntu's redis-server package provides the program; its service (one Redis on 127.0.0.1:6379,
shared by everyone) stays stopped and masked: every user on the server could get in. Each site with
REDIS=on in site.env has its own Redis instead, started by supervisor as the site's user, with the
socket in ~/.redis: orbit apply writes it (resources.py, templates/redis.conf). docs/redis.md."""
from __future__ import annotations

import os
import subprocess

from .config import SrvError, list_domains, load_site
from .resources import REDIS_SERVER

SYSTEM_UNIT = "redis-server.service"
# without it, Redis's background save (fork) can fail: Redis itself asks for it at startup
SYSCTL = "/etc/sysctl.d/90-srv-redis.conf"
SYSCTL_TEXT = "# Written by orbit redis install (docs/redis.md)\nvm.overcommit_memory = 1\n"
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
    """The state of the system Redis: masked, inactive, active..."""
    r = subprocess.run(["systemctl", "is-enabled", SYSTEM_UNIT], capture_output=True, text=True)
    if r.stdout.strip() == "masked":
        return "masked"
    r = subprocess.run(["systemctl", "is-active", SYSTEM_UNIT], capture_output=True, text=True)
    return r.stdout.strip() or "unknown"


def install() -> bool:
    """The redis-server package, system service stopped and masked. False if it was already there (and fixes it)."""
    present = installed()
    if not present:
        for cmd, what in ((["apt-get", "update"], "apt-get update"),
                          (["apt-get", "-y", "install", "redis-server"], "redis-server installation")):
            r = subprocess.run(cmd, capture_output=True, text=True, env=_APT_ENV)
            if r.returncode != 0:
                last = (r.stderr or r.stdout).strip().splitlines()[-3:]
                raise SrvError(f"{what} failed: {' / '.join(last) or f'code {r.returncode}'}")
    if not os.path.isfile(SYSCTL) or open(SYSCTL).read() != SYSCTL_TEXT:
        with open(SYSCTL, "w") as f:
            f.write(SYSCTL_TEXT)
        r = subprocess.run(["sysctl", "-p", SYSCTL], capture_output=True, text=True)
        if r.returncode != 0:
            raise SrvError(f"sysctl -p {SYSCTL} failed: {r.stderr.strip()}")
    if system_state() != "masked":
        subprocess.run(["systemctl", "disable", "--now", SYSTEM_UNIT], capture_output=True, text=True)
        r = subprocess.run(["systemctl", "mask", SYSTEM_UNIT], capture_output=True, text=True)
        if r.returncode != 0:
            raise SrvError(f"systemctl mask {SYSTEM_UNIT} failed: {r.stderr.strip()}")
    return not present


def info(socket: str) -> dict | None:
    """INFO of a Redis from its socket (root gets in even with the socket at 700); None if it does not answer."""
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
