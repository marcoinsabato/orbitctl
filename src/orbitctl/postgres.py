"""orbit postgres: PostgreSQL only on localhost. Runs on the server, as root.

Ubuntu's postgresql package (PostgreSQL 16 on Ubuntu 24.04), or with POSTGRES_VERSION in server.env that major
version from the PostgreSQL project's repository (apt.postgresql.org), in the automatic updates. orbit's settings
go in the cluster's conf.d (templates/postgres.conf). The OS user postgres logs in with peer authentication,
without a password: orbit runs psql as that user. docs/postgres.md.

The sites with DB=pgsql get a database and a role of their own, like MySQL (db.py calls these functions):
the database belongs to the site's role, and nobody else can connect to it. The password lives in a
root-owned pgpass file, /etc/srv/postgres/<user>.pgpass, and from there goes into the site's .env."""
from __future__ import annotations

import glob
import gzip
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

from .config import Site, SrvError, list_domains, load_server, load_site, read, template_path

CONF_NAME = "90-srv.conf"
UNIT = "postgresql"
_APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
_LOCAL = ("localhost", "127.0.0.1", "::1")

# apt.postgresql.org (PGDG): every supported major version, for POSTGRES_VERSION in server.env
PGDG_KEY_URL = "https://www.postgresql.org/media/keys/ACCC4CF8.asc"
PGDG_KEY = "/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc"
PGDG_SOURCES = "/etc/apt/sources.list.d/pgdg.sources"
PGDG_ORIGIN = "apt.postgresql.org"


def cluster() -> str | None:
    """The major version of the main cluster (/etc/postgresql/<major>/main/postgresql.conf); None if there is
    none. A folder without postgresql.conf is what a dropped cluster leaves behind: orbit's conf.d file."""
    found = sorted((p.split("/")[3] for p in glob.glob("/etc/postgresql/*/main/postgresql.conf")),
                   key=lambda v: int(v) if v.isdigit() else 0)
    return found[-1] if found else None


def _remove_leftovers() -> list[str]:
    """/etc/postgresql/<major> folders without a cluster: only orbit's settings file is left in them."""
    gone = []
    for path in sorted(glob.glob("/etc/postgresql/*")):
        if os.path.isdir(path) and not glob.glob(f"{path}/*/postgresql.conf"):
            shutil.rmtree(path)
            gone.append(path)
    return gone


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


def _psql_admin(database: str | None = None) -> list[str]:
    return ["runuser", "-u", "postgres", "--", "psql", "-X", "-q", "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1",
            "-d", database or "postgres"]


def query(sql: str, database: str | None = None) -> list[list[str]]:
    """As the postgres user (peer authentication). The SQL goes on stdin, so passwords never appear in the
    process list. The names in the queries are already validated (config.py)."""
    r = subprocess.run(_psql_admin(database), input=sql, capture_output=True, text=True, cwd="/")
    if r.returncode != 0:
        raise SrvError(f"psql: {r.stderr.strip()}")
    return [line.split("\t") for line in r.stdout.splitlines()]


def wanted_version(server: dict[str, str]) -> str:
    """POSTGRES_VERSION in server.env: a major version from apt.postgresql.org; empty for Ubuntu's package."""
    wanted = server.get("POSTGRES_VERSION", "")
    if wanted and not re.fullmatch(r"1[4-9]|[2-9]\d", wanted):
        raise SrvError(f"server.env: invalid POSTGRES_VERSION={wanted}", "a major version, for example POSTGRES_VERSION=17")
    return wanted


def pgdg_sources(codename: str) -> str:
    return ("# Written by orbit postgres install (docs/postgres.md)\n"
            "Types: deb\n"
            "URIs: https://apt.postgresql.org/pub/repos/apt\n"
            f"Suites: {codename}-pgdg\n"
            "Components: main\n"
            f"Signed-By: {PGDG_KEY}\n")


def with_origin(text: str | None) -> str:
    """The automatic updates' extra origins with apt.postgresql.org; the other lines stay."""
    line = f'    "origin={PGDG_ORIGIN}";\n'
    if not text or "Origins-Pattern" not in text:
        return "Unattended-Upgrade::Origins-Pattern {\n" + line + "};\n"
    if f"origin={PGDG_ORIGIN}" in text:
        return text
    lines = text.splitlines(True)
    at = next(i for i, x in enumerate(lines) if "Origins-Pattern" in x) + 1
    lines.insert(at, line)
    return "".join(lines)


def _apt(cmd: list[str], what: str) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True, env=_APT_ENV)
    if r.returncode != 0:
        last = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise SrvError(f"{what} failed: {' / '.join(last) or f'code {r.returncode}'}")


def _pgdg() -> list[str]:
    """apt.postgresql.org with its key, among the automatic updates. The changes made; empty if all was there."""
    from .runtimes import UNATTENDED_SITES, _codename

    changes = []
    if not os.path.isfile(PGDG_KEY):
        os.makedirs(os.path.dirname(PGDG_KEY), exist_ok=True)
        try:
            with urllib.request.urlopen(PGDG_KEY_URL, timeout=60) as r:
                key = r.read()
        except (urllib.error.URLError, OSError) as e:
            raise SrvError(f"download of {PGDG_KEY_URL} failed: {e}", "check the server's connection, then try again")
        with open(PGDG_KEY, "wb") as f:
            f.write(key)
        os.chmod(PGDG_KEY, 0o644)
        changes.append(f"key {PGDG_KEY}")
    text = pgdg_sources(_codename())
    if not os.path.isfile(PGDG_SOURCES) or read(PGDG_SOURCES) != text:
        with open(PGDG_SOURCES, "w") as f:
            f.write(text)
        changes.append(f"repository {PGDG_SOURCES}")
    current = read(UNATTENDED_SITES) if os.path.isfile(UNATTENDED_SITES) else None
    origins = with_origin(current)
    if origins != current:
        with open(UNATTENDED_SITES, "w") as f:
            f.write(origins)
        changes.append(f"automatic updates from {PGDG_ORIGIN} ({UNATTENDED_SITES})")
    return changes


def _drop_empty_cluster(old: str, wanted: str) -> None:
    """The main cluster of another major version goes, so the new one takes port 5432; only if it holds no
    database. A cluster with data is upgraded by hand (pg_upgradecluster), never by orbit."""
    if not active():
        raise SrvError(f"PostgreSQL {old} is stopped: orbit cannot check that it is empty",
                       f"orbit service restart postgresql@{old}-main, then orbit postgres install again")
    held = [d["name"] for d in databases()]
    if held:
        raise SrvError(f"PostgreSQL {old} holds databases ({', '.join(held)}); server.env asks for {wanted}",
                       f"upgrade by hand with pg_upgradecluster, or POSTGRES_VERSION={old} in server.env")
    _apt(["pg_dropcluster", "--stop", old, "main"], f"removal of the empty PostgreSQL {old} cluster")
    _apt(["apt-get", "-y", "purge", f"postgresql-{old}"], f"removal of postgresql-{old}")
    _remove_leftovers()


def install() -> dict:
    """PostgreSQL with orbit's settings; restarts only if they changed. With POSTGRES_VERSION, that version from
    apt.postgresql.org, after removing the main cluster of another version if it is empty.
    What it did: installed (False if it was already there), replaced (the old major version), repository."""
    wanted = wanted_version(load_server())
    current = cluster()
    replaced = None
    if wanted and current and current != wanted:
        _drop_empty_cluster(current, wanted)
        replaced = current
    repository = _pgdg() if wanted else []
    if wanted:
        repository += [f"removed {path}: no cluster in it" for path in _remove_leftovers()]
    present = installed()
    if not present or repository:
        _apt(["apt-get", "update"], "apt-get update")
    if not present:
        package = f"postgresql-{wanted}" if wanted else "postgresql"
        _apt(["apt-get", "-y", "install", package], f"{package} installation")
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
    return {"installed": not present, "replaced": replaced, "repository": repository}


def databases() -> list[dict]:
    """The databases, without postgres and the templates."""
    rows = query("select datname, pg_database_size(datname), pg_get_userbyid(datdba) from pg_database "
                 "where not datistemplate and datname <> 'postgres' order by datname")
    return [{"name": r[0], "size": int(r[1]), "owner": r[2]} for r in rows]


# --- the sites' databases (DB=pgsql) -------------------------------------------------------

CREDENTIALS = "/etc/srv/postgres"
HOST = "127.0.0.1"
PORT = "5432"
_TABLES = "select count(*) from information_schema.tables where table_schema not in ('pg_catalog', 'information_schema')"


def ident(name: str) -> str:
    """A quoted identifier: site users can contain -."""
    return '"' + name.replace('"', '""') + '"'


def _require(site: Site) -> None:
    if not installed() or not active():
        raise SrvError("PostgreSQL is not installed or is stopped", "orbit postgres install")
    if site.db != "pgsql":
        raise SrvError(f"{site.domain} does not use PostgreSQL", f"add DB=pgsql to sites/{site.domain}/site.env")


def _pgpass(site: Site) -> str:
    return f"{CREDENTIALS}/{site.user}.pgpass"


def pgpass_line(site: Site, password: str) -> str:
    # secrets.token_urlsafe has neither : nor \, which pgpass would need escaped
    return f"{HOST}:{PORT}:{site.db_name}:{site.user}:{password}\n"


def _password(site: Site) -> str | None:
    if not os.path.isfile(_pgpass(site)):
        return None
    line = read(_pgpass(site)).strip()
    return line.split(":", 4)[4] if line.count(":") >= 4 else None


def _write_pgpass(site: Site, password: str) -> None:
    os.makedirs(CREDENTIALS, mode=0o700, exist_ok=True)
    tmp = f"{_pgpass(site)}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(pgpass_line(site, password))
    os.replace(tmp, _pgpass(site))


def _as_site(site: Site) -> tuple[list[str], dict]:
    """psql as the site's role, over TCP with the password from root's pgpass file."""
    return (["psql", "-X", "-h", HOST, "-p", PORT, "-U", site.user, "-d", site.db_name],
            {**os.environ, "PGPASSFILE": _pgpass(site)})


def env_values(site: Site, password: str) -> dict[str, str]:
    return {"DB_CONNECTION": "pgsql", "DB_HOST": HOST, "DB_PORT": PORT, "DB_DATABASE": site.db_name,
            "DB_USERNAME": site.user, "DB_PASSWORD": password}


def sync_env(site: Site) -> bool:
    """The credentials from the root-owned file into the site's .env; False if there is no .env yet."""
    from . import ops

    password = _password(site)
    if password is None or not os.path.isfile(f"{site.app}/.env"):
        return False
    for key, value in env_values(site, password).items():
        ops.env_set(site, key, value)
    return True


def exists(site: Site) -> tuple[bool, bool]:
    db = query(f"select count(*) from pg_database where datname = '{site.db_name}'")[0][0] == "1"
    user = query(f"select count(*) from pg_roles where rolname = '{site.user}'")[0][0] == "1"
    return db, user


def tables(site: Site) -> int:
    return int(query(_TABLES, site.db_name)[0][0])


def create_database_sql(site: Site) -> str:
    """template0: UTF8 whatever the template1 of the cluster. With DB_LOCALE, an ICU collation, which PostgreSQL
    fixes when the database is created: it cannot change afterwards."""
    sql = f"create database {ident(site.db_name)} owner {ident(site.user)} encoding 'UTF8' template template0"
    if site.db_locale:
        sql += f" locale_provider icu icu_locale '{site.db_locale}'"
    return sql


def _create_database(site: Site) -> None:
    # only the site's role can connect
    query(create_database_sql(site))
    query(f"revoke all on database {ident(site.db_name)} from public")


def create(site: Site) -> dict:
    """The site's role and database, if missing; then the credentials in the .env. Safe to run again."""
    _require(site)
    has_db, has_user = exists(site)
    password = _password(site)
    done = {"database": not has_db, "user": False, "env": False}
    if not has_user or password is None:
        # without the root-owned file the password is lost: make a new one
        password = secrets.token_urlsafe(24)
        verb = "alter" if has_user else "create"
        query(f"{verb} role {ident(site.user)} with login password '{password}'")
        _write_pgpass(site, password)
        done["user"] = True
    if not has_db:
        _create_database(site)
    else:
        query(f"alter database {ident(site.db_name)} owner to {ident(site.user)}")
    done["env"] = sync_env(site)
    return done


def password(site: Site) -> bool:
    _require(site)
    if not any(exists(site)):
        raise SrvError(f"{site.domain}: database and role do not exist", f"orbit db create {site.domain}")
    new = secrets.token_urlsafe(24)
    query(f"alter role {ident(site.user)} with login password '{new}'")
    _write_pgpass(site, new)
    return sync_env(site)


def site_databases() -> list[dict]:
    """For orbit db list: the databases with size, tables and site, like db.databases()."""
    if not installed() or not active():
        return []
    owners = {}
    for domain in list_domains():
        s = load_site(domain)
        if s.db == "pgsql":
            owners[s.db_name] = s
    out = []
    for row in databases():
        s = owners.get(row["name"])
        try:
            count = int(query(_TABLES, row["name"])[0][0])
        except SrvError:
            count = 0
        out.append({"name": row["name"], "size": row["size"], "tables": count, "engine": "pgsql",
                    "site": s.domain if s else None, "user": s.user if s else row["owner"]})
    return out


def dump(site: Site, out) -> None:
    """pg_dump of the database, compressed, to out (a file open in binary mode). Without owners and grants,
    so it loads into any role's database."""
    _require(site)
    proc = subprocess.Popen(["runuser", "-u", "postgres", "--", "pg_dump", "--no-owner", "--no-privileges",
                             site.db_name], stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/")
    with gzip.GzipFile(fileobj=out, mode="wb") as gz:
        shutil.copyfileobj(proc.stdout, gz, 1 << 20)
    err = proc.stderr.read().decode()
    if proc.wait() != 0:
        raise SrvError(f"pg_dump {site.db_name} failed: {err.strip()}")


def load(site: Site, data) -> dict | None:
    """Empties the database and loads a dump (.sql or .sql.gz) read from data, as the site's role, so what it
    creates belongs to the site. If the database has tables, first a backup dump in /root/backups."""
    from . import db

    _require(site)
    if not exists(site)[0]:
        raise SrvError(f"database {site.db_name} does not exist", f"orbit db create {site.domain}")
    if _password(site) is None:
        raise SrvError(f"{site.domain}: credentials are missing", f"orbit db create {site.domain}")
    saved = db.backup(site) if tables(site) else None
    head = data.peek(2)[:2] if hasattr(data, "peek") else b""
    stream = gzip.GzipFile(fileobj=data) if head == b"\x1f\x8b" else data
    # with (force): the site's PHP may hold connections open
    query(f"drop database {ident(site.db_name)} with (force)")
    _create_database(site)
    cmd, env = _as_site(site)
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd + ["-q", "-v", "ON_ERROR_STOP=1"], stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=err, env=env)
        try:
            shutil.copyfileobj(stream, proc.stdin, 1 << 20)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        if proc.wait() != 0:
            err.seek(0)
            hint = f"the previous backup is {saved['path']}" if saved else "the database was empty"
            raise SrvError(f"import into {site.db_name} failed: {err.read().decode().strip()[-500:]}",
                           f"the database is half loaded: run the import again ({hint}). "
                           "A dump from elsewhere: pg_dump --no-owner --no-privileges")
    return saved


def drop(site: Site) -> dict | None:
    """A backup dump, then the database, role and credentials are removed. None if there was nothing."""
    from . import db

    _require(site)
    has_db, has_user = exists(site)
    saved = db.backup(site) if has_db else None
    if has_db:
        query(f"drop database {ident(site.db_name)} with (force)")
    if has_user:
        query(f"drop role {ident(site.user)}")
    if os.path.exists(_pgpass(site)):
        os.remove(_pgpass(site))
    return saved if (has_db or has_user) else None


def shell(site: Site) -> None:
    _require(site)
    if _password(site) is None:
        raise SrvError(f"{site.domain}: credentials are missing", f"orbit db create {site.domain}")
    cmd, env = _as_site(site)
    sys.stdout.flush()
    os.execvpe("psql", cmd, env)


def check_env(site: Site) -> str | None:
    """Tries to log in with the credentials written in the .env; None if they work, otherwise the reason."""
    env = {}
    for line in read(f"{site.app}/.env").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip("\"'")
    if env.get("DB_CONNECTION") != "pgsql":
        return f"DB_CONNECTION={env.get('DB_CONNECTION', '')} in the .env"
    # the password in the environment of psql, readable only by root, not on its command line
    r = subprocess.run(["psql", "-X", "-w", "-At", "-h", env.get("DB_HOST", ""), "-p", env.get("DB_PORT") or PORT,
                        "-U", env.get("DB_USERNAME", ""), "-d", env.get("DB_DATABASE", ""), "-c", "select 1"],
                       capture_output=True, text=True, env={**os.environ, "PGPASSWORD": env.get("DB_PASSWORD", "")})
    return None if r.returncode == 0 else (r.stderr.strip().splitlines() or ["psql failed"])[-1]
