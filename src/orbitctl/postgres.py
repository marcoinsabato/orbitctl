"""orbit postgres: Ubuntu's PostgreSQL, only on localhost. Runs on the server, as root.

The postgresql package (PostgreSQL 16 on Ubuntu 24.04) with orbit's settings in the cluster's conf.d
(templates/postgres.conf). The OS user postgres logs in with peer authentication, without a password:
orbit runs psql as that user. docs/postgres.md."""
from __future__ import annotations

import glob
import os
import shutil
import subprocess

from .config import SrvError, read, template_path

CONF_NAME = "90-srv.conf"
UNIT = "postgresql"
_APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
_LOCAL = ("localhost", "127.0.0.1", "::1")


def cluster() -> str | None:
    """The major version of the main cluster (/etc/postgresql/<major>/main); None if there is none."""
    found = sorted((p.split("/")[3] for p in glob.glob("/etc/postgresql/*/main")), key=lambda v: int(v) if v.isdigit() else 0)
    return found[-1] if found else None


def unit() -> str | None:
    """The systemd unit of the main cluster: postgresql@16-main."""
    major = cluster()
    return f"postgresql@{major}-main" if major else None


def log(major: str) -> str:
    """pg_ctlcluster sends the server's log here, not to the journal."""
    return f"/var/log/postgresql/postgresql-{major}-main.log"


def installed() -> bool:
    return cluster() is not None and shutil.which("psql") is not None


def conf_path(major: str) -> str:
    return f"/etc/postgresql/{major}/main/conf.d/{CONF_NAME}"


def version() -> str | None:
    if shutil.which("psql") is None:
        return None
    r = subprocess.run(["psql", "--version"], capture_output=True, text=True)
    # psql (PostgreSQL) 16.4 (Ubuntu 16.4-0ubuntu0.24.04.2)
    return parse_version(r.stdout)


def parse_version(text: str) -> str | None:
    words = text.split()
    return words[2] if len(words) > 2 and words[1] == "(PostgreSQL)" else None


def local_only(listen: str) -> bool:
    """listen_addresses only on the loopback: 'localhost', '127.0.0.1', '127.0.0.1,::1'..."""
    addresses = [a.strip() for a in listen.split(",") if a.strip()]
    return bool(addresses) and all(a in _LOCAL for a in addresses)


def active() -> bool:
    name = unit()
    return name is not None and subprocess.run(["systemctl", "is-active", "--quiet", name]).returncode == 0


def query(sql: str) -> list[list[str]]:
    """As the postgres user (peer authentication). The queries are orbit's own, with no user input."""
    r = subprocess.run(["runuser", "-u", "postgres", "--", "psql", "-X", "-q", "-At", "-F", "\t", "-c", sql],
                       capture_output=True, text=True, cwd="/")
    if r.returncode != 0:
        raise SrvError(f"psql: {r.stderr.strip()}")
    return [line.split("\t") for line in r.stdout.splitlines()]


def install() -> bool:
    """The postgresql package with orbit's settings; restarts only if they changed.
    False if it was already there (and fixes the settings)."""
    present = installed()
    if not present:
        for cmd, what in ((["apt-get", "update"], "apt-get update"),
                          (["apt-get", "-y", "install", "postgresql"], "postgresql installation")):
            r = subprocess.run(cmd, capture_output=True, text=True, env=_APT_ENV)
            if r.returncode != 0:
                last = (r.stderr or r.stdout).strip().splitlines()[-3:]
                raise SrvError(f"{what} failed: {' / '.join(last) or f'code {r.returncode}'}")
    major = cluster()
    if major is None:
        raise SrvError("postgresql is installed but has no main cluster in /etc/postgresql",
                       "pg_lsclusters; pg_createcluster <version> main --start")
    path = conf_path(major)
    text = read(template_path("postgres.conf"))
    if not os.path.isfile(path) or read(path) != text:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o644)
        r = subprocess.run(["systemctl", "restart", UNIT], capture_output=True, text=True)
        if r.returncode != 0:
            raise SrvError(f"systemctl restart {UNIT} failed: {r.stderr.strip()}",
                           f"tail -n 50 {log(major)}; check templates/postgres.conf")
    subprocess.run(["systemctl", "enable", "--now", UNIT], capture_output=True, text=True)
    return not present


def databases() -> list[dict]:
    """The databases, without postgres and the templates."""
    rows = query("select datname, pg_database_size(datname), pg_get_userbyid(datdba) from pg_database "
                 "where not datistemplate and datname <> 'postgres' order by datname")
    return [{"name": r[0], "size": int(r[1]), "owner": r[2]} for r in rows]
