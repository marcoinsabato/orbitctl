"""A site's .env as a file on your computer. orbit env pull downloads it to sites/<domain>/.env, orbit env
push sends it back to the server. The file is outside git (.gitignore) and outside what is shipped to the server.

The server keeps the original: orbit db create and db password write the credentials there. That is why
pull saves the hash of the downloaded .env in sites/<domain>/.env.pulled, and push only goes ahead if the
server still has that one."""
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
    """The local .env has changes not yet sent to the server."""
    local, base = paths(domain)
    if not os.path.isfile(local):
        return False
    return not os.path.isfile(base) or _hash_file(local) != read(base).strip()


def state(domain: str) -> str | None:
    """The local copy: None if there is none, "modified" if it has unsent changes, otherwise "same"."""
    if not os.path.isfile(paths(domain)[0]):
        return None
    return "modified" if modified(domain) else "same"


def remove_local(domain: str) -> None:
    for path in paths(domain):
        if os.path.isfile(path):
            os.remove(path)


def pull(domain: str, force: bool) -> str:
    local, base = paths(domain)
    if modified(domain) and not force:
        raise SrvError(f"{local} has changes not sent to the server",
                       f"orbit env push {domain}, or orbit env pull {domain} --force to discard them")
    for path in (local, base):
        if not _ignored(path):
            raise SrvError(f"{os.path.relpath(path, PROJECT)} is not in .gitignore: not writing it",
                           "put the lines sites/*/.env and sites/*/.env.pulled back in .gitignore")
    server = load_server()
    remote.ship(server)
    data = remote.capture(server, ["env", "read", domain], binary=True)
    _write_private(local, data)
    _write_private(base, (env_hash(data) + "\n").encode())
    return local


def _confirm(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def push(domain: str, yes: bool, remove: bool) -> int:
    local, base = paths(domain)
    if not os.path.isfile(local):
        raise SrvError(f"{os.path.relpath(local, PROJECT)} is missing", f"orbit env pull {domain}")
    if not os.path.isfile(base):
        raise SrvError(f"{os.path.relpath(base, PROJECT)} is missing: cannot tell which server .env it starts from",
                       f"orbit env pull {domain} --force (local changes must be redone)")
    with open(local, "rb") as f:
        data = f.read()
    server = load_server()
    remote.ship(server)
    args = ["env", "write", domain, "--base", read(base).strip()]
    diff = json.loads(remote.capture(server, [*args, "--check"], stdin=data))
    lines = ([f"+ {k}" for k in diff["added"]] + [f"- {k}" for k in diff["removed"]]
             + [f"~ {k}" for k in diff["changed"]])
    if diff["other"]:
        lines.append("~ comments or multi-line values")
    if not lines:
        print(f"{domain}: the .env on the server is already the same")
    else:
        print(f"{domain}: .env")
        print("\n".join(f"  {line}" for line in lines))
        if not yes:
            if not sys.stdin.isatty():
                raise SrvError("env push changes the .env on the server", "add --yes to confirm")
            if not _confirm("Write the .env on the server?"):
                print("nothing done")
                return 1
        remote.capture(server, args, stdin=data)
        _write_private(base, (env_hash(data) + "\n").encode())
        print(f"done.{load_site(domain).env_hint()}")
    if remove:
        remove_local(domain)
        print(f"removed {os.path.relpath(local, PROJECT)} from this computer")
    return 0
