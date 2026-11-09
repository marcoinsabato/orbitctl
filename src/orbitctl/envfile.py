"""Il .env di un sito come file sul Mac. orbit env pull lo scarica in sites/<dominio>/.env, orbit env
push lo rimanda al server. Il file è fuori da git (.gitignore) e dal repository spedito al server.

Il server resta l'originale: orbit db create e db password scrivono lì le credenziali. Per questo
pull salva in sites/<dominio>/.env.pulled l'hash del .env scaricato, e push parte solo se sul
server c'è ancora quello."""
from __future__ import annotations

import json
import os
import subprocess
import sys

from . import remote
from .config import PROJECT, SrvError, load_server, load_site, read
from .ops import env_hash

SITES = os.path.join(PROJECT, "sites")


def paths(domain: str) -> tuple[str, str]:
    return f"{SITES}/{domain}/.env", f"{SITES}/{domain}/.env.pulled"


def _hash_file(path: str) -> str:
    with open(path, "rb") as f:
        return env_hash(f.read())


def _write_private(path: str, data: bytes) -> None:
    tmp = f"{path}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _ignored(path: str) -> bool:
    return subprocess.run(["git", "-C", PROJECT, "check-ignore", "-q", path]).returncode == 0


def modified(domain: str) -> bool:
    """Il .env sul Mac ha modifiche non ancora mandate al server."""
    local, base = paths(domain)
    if not os.path.isfile(local):
        return False
    return not os.path.isfile(base) or _hash_file(local) != read(base).strip()


def state(domain: str) -> str | None:
    """La copia sul Mac: None se non c'è, "modificato" se ha modifiche non mandate, altrimenti "uguale"."""
    if not os.path.isfile(paths(domain)[0]):
        return None
    return "modificato" if modified(domain) else "uguale"


def remove_local(domain: str) -> None:
    for path in paths(domain):
        if os.path.isfile(path):
            os.remove(path)


def pull(domain: str, force: bool) -> str:
    local, base = paths(domain)
    if modified(domain) and not force:
        raise SrvError(f"{local} ha modifiche non mandate al server",
                       f"orbit env push {domain}, oppure orbit env pull {domain} --force per buttarle")
    for path in (local, base):
        if not _ignored(path):
            raise SrvError(f"{os.path.relpath(path, PROJECT)} non è in .gitignore: non lo scrivo",
                           "rimetti in .gitignore le righe sites/*/.env e sites/*/.env.pulled")
    server = load_server()
    remote.ship(server)
    data = remote.capture(server, ["env", "read", domain], binary=True)
    _write_private(local, data)
    _write_private(base, (env_hash(data) + "\n").encode())
    return local


def _confirm(question: str) -> bool:
    return input(f"{question} [s/N] ").strip().lower() in ("s", "si", "sì", "y", "yes")


def push(domain: str, yes: bool, remove: bool) -> int:
    local, base = paths(domain)
    if not os.path.isfile(local):
        raise SrvError(f"manca {os.path.relpath(local, PROJECT)}", f"orbit env pull {domain}")
    if not os.path.isfile(base):
        raise SrvError(f"manca {os.path.relpath(base, PROJECT)}: non so da quale .env del server parte",
                       f"orbit env pull {domain} --force (le modifiche sul Mac vanno rifatte)")
    with open(local, "rb") as f:
        data = f.read()
    server = load_server()
    remote.ship(server)
    args = ["env", "write", domain, "--base", read(base).strip()]
    diff = json.loads(remote.capture(server, [*args, "--check"], stdin=data))
    lines = ([f"+ {k}" for k in diff["added"]] + [f"- {k}" for k in diff["removed"]]
             + [f"~ {k}" for k in diff["changed"]])
    if diff["other"]:
        lines.append("~ commenti o valori su più righe")
    if not lines:
        print(f"{domain}: il .env sul server è già uguale")
    else:
        print(f"{domain}: .env")
        print("\n".join(f"  {line}" for line in lines))
        if not yes:
            if not sys.stdin.isatty():
                raise SrvError("env push cambia il .env sul server", "aggiungi --yes per confermare")
            if not _confirm("Scrivo il .env sul server?"):
                print("niente di fatto")
                return 1
        remote.capture(server, args, stdin=data)
        _write_private(base, (env_hash(data) + "\n").encode())
        print(f"fatto.{load_site(domain).env_hint()}")
    if remove:
        remove_local(domain)
        print(f"tolto {os.path.relpath(local, PROJECT)} dal Mac")
    return 0
