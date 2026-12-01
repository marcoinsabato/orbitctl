"""The sites' databases: a database and a user for each site with DB=mysql or DB=pgsql. Runs on the server, as root.

This module is MySQL; for DB=pgsql each function hands over to postgres.py, with the same behaviour
(_pg below), so callers use only db.*.

orbit logs into MySQL as root with auth_socket (no password). Each site's credentials live in a
root-owned file, /etc/srv/mysql/<user>.cnf, and from there go into the site's .env: the password
never passes through the terminal."""
from __future__ import annotations

import datetime
import gzip
import os
import secrets
import shutil
import subprocess
import sys
import tempfile

from . import ops
from .config import Site, SrvError, list_domains, load_site, read

CREDENTIALS = "/etc/srv/mysql"
SYSTEM = ("mysql", "sys", "information_schema", "performance_schema")
HOST = "127.0.0.1"
_DUMP = ["mysqldump", "--single-transaction", "--quick", "--routines", "--triggers", "--events",
         "--no-tablespaces", "--set-gtid-purged=OFF", "--default-character-set=utf8mb4"]


def installed() -> bool:
    return shutil.which("mysql") is not None and \
        subprocess.run(["systemctl", "is-active", "--quiet", "mysql"]).returncode == 0


def _pg(site: Site):
    """postgres.py for a site with DB=pgsql, otherwise None (MySQL, here)."""
    if site.db == "pgsql":
        from . import postgres
        return postgres
    return None


def _require(site: Site | None = None) -> None:
    if not installed():
        raise SrvError("MySQL is not installed or is stopped", "on the server: MYSQL=1 ./bootstrap.sh")
    if site is not None and site.db != "mysql":
        raise SrvError(f"{site.domain} does not use MySQL", f"add DB=mysql to sites/{site.domain}/site.env")


def query(sql: str, database: str | None = None) -> list[list[str]]:
    """As root. The names in the queries are already validated (config.py): only [a-z0-9_-]."""
    r = subprocess.run(["mysql", "--batch", "--skip-column-names", "-e", sql] + ([database] if database else []),
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"mysql: {r.stderr.strip()}")
    return [line.split("\t") for line in r.stdout.splitlines()]


def _cnf(site: Site) -> str:
    return f"{CREDENTIALS}/{site.user}.cnf"


def _password(site: Site) -> str | None:
    if not os.path.isfile(_cnf(site)):
        return None
    for line in read(_cnf(site)).splitlines():
        if line.startswith("password="):
            return line[len("password="):]
    return None


def _write_cnf(site: Site, password: str) -> None:
    os.makedirs(CREDENTIALS, mode=0o700, exist_ok=True)
    tmp = f"{_cnf(site)}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"[client]\nuser={site.user}\npassword={password}\nhost={HOST}\ndatabase={site.db_name}\n")
    os.replace(tmp, _cnf(site))


def env_values(site: Site, password: str) -> dict[str, str]:
    return {"DB_CONNECTION": "mysql", "DB_HOST": HOST, "DB_PORT": "3306", "DB_DATABASE": site.db_name,
            "DB_USERNAME": site.user, "DB_PASSWORD": password}


def sync_env(site: Site) -> bool:
    """The credentials from the root-owned file into the site's .env; False if there is no .env yet."""
    if _pg(site):
        return _pg(site).sync_env(site)
    password = _password(site)
    if password is None or not os.path.isfile(f"{site.app}/.env"):
        return False
    for key, value in env_values(site, password).items():
        ops.env_set(site, key, value)
    return True


def _exists(site: Site) -> tuple[bool, bool]:
    db = query(f"select count(*) from information_schema.schemata where schema_name = '{site.db_name}'")[0][0] == "1"
    user = query(f"select count(*) from mysql.user where user = '{site.user}' and host = '{HOST}'")[0][0] == "1"
    return db, user


def tables(site: Site) -> int:
    if _pg(site):
        return _pg(site).tables(site)
    return int(query(f"select count(*) from information_schema.tables where table_schema = '{site.db_name}'")[0][0])


def create(site: Site) -> dict:
    """The site's database and user, if missing; then the credentials in the .env. Safe to run again."""
    if _pg(site):
        return _pg(site).create(site)
    _require(site)
    has_db, has_user = _exists(site)
    password = _password(site)
    done = {"database": not has_db, "user": False, "env": False}
    if not has_db:
        query(f"create database `{site.db_name}` character set utf8mb4 collate utf8mb4_0900_ai_ci")
    if not has_user or password is None:
        # without the root-owned file the password is lost: make a new one
        password = secrets.token_urlsafe(24)
        verb = "alter" if has_user else "create"
        query(f"{verb} user '{site.user}'@'{HOST}' identified by '{password}'")
        _write_cnf(site, password)
        done["user"] = True
    query(f"grant all privileges on `{site.db_name}`.* to '{site.user}'@'{HOST}'")
    done["env"] = sync_env(site)
    return done


def password(site: Site) -> bool:
    if _pg(site):
        return _pg(site).password(site)
    _require(site)
    if not any(_exists(site)):
        raise SrvError(f"{site.domain}: database and user do not exist", f"orbit db create {site.domain}")
    new = secrets.token_urlsafe(24)
    query(f"alter user '{site.user}'@'{HOST}' identified by '{new}'")
    _write_cnf(site, new)
    return sync_env(site)


def databases() -> list[dict]:
    """MySQL's and PostgreSQL's, with size, tables and site; engine says which."""
    from . import postgres

    return _mysql_databases() + postgres.site_databases()


def _mysql_databases() -> list[dict]:
    if not installed():
        return []
    owners = {}
    for domain in list_domains():
        s = load_site(domain)
        if s.db == "mysql":
            owners[s.db_name] = s
    rows = query("select s.schema_name, coalesce(sum(t.data_length + t.index_length), 0), count(t.table_name) "
                 "from information_schema.schemata s left join information_schema.tables t "
                 "on t.table_schema = s.schema_name group by s.schema_name order by s.schema_name")
    out = []
    for name, size, count in rows:
        if name in SYSTEM:
            continue
        s = owners.get(name)
        out.append({"name": name, "size": int(float(size)), "tables": int(count), "engine": "mysql",
                    "site": s.domain if s else None, "user": s.user if s else None})
    return out


def dump(site: Site, out) -> None:
    """mysqldump of the database, compressed, to out (a file open in binary mode)."""
    if _pg(site):
        return _pg(site).dump(site, out)
    _require(site)
    proc = subprocess.Popen(_DUMP + [site.db_name], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with gzip.GzipFile(fileobj=out, mode="wb") as gz:
        shutil.copyfileobj(proc.stdout, gz, 1 << 20)
    err = proc.stderr.read().decode()
    if proc.wait() != 0:
        raise SrvError(f"mysqldump {site.db_name} failed: {err.strip()}")


def backup(site: Site) -> dict:
    os.makedirs(ops.BACKUPS, mode=0o700, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")  # an import and a drop can fall in the same minute
    path = f"{ops.BACKUPS}/{site.domain}-db-{stamp}.sql.gz"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        dump(site, f)
    return {"path": path, "size": os.path.getsize(path)}


def load(site: Site, data) -> dict | None:
    """Empties the database and loads a dump (.sql or .sql.gz) read from data.
    If the database has tables, first a backup dump in /root/backups, which it returns."""
    if _pg(site):
        return _pg(site).load(site, data)
    _require(site)
    if not _exists(site)[0]:
        raise SrvError(f"database {site.db_name} does not exist", f"orbit db create {site.domain}")
    saved = backup(site) if tables(site) else None
    head = data.peek(2)[:2] if hasattr(data, "peek") else b""
    stream = gzip.GzipFile(fileobj=data) if head == b"\x1f\x8b" else data
    # the grants on the database survive drop and create
    query(f"drop database `{site.db_name}`")
    query(f"create database `{site.db_name}` character set utf8mb4 collate utf8mb4_0900_ai_ci")
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(["mysql", "--default-character-set=utf8mb4", site.db_name],
                                stdin=subprocess.PIPE, stderr=err)
        try:
            shutil.copyfileobj(stream, proc.stdin, 1 << 20)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        if proc.wait() != 0:
            err.seek(0)
            hint = f"the previous backup is {saved['path']}" if saved else "the database was empty"
            raise SrvError(f"import into {site.db_name} failed: {err.read().decode().strip()[-500:]}",
                           f"the database is half loaded: run the import again ({hint})")
    return saved


def drop(site: Site) -> dict | None:
    """A backup dump, then the database, user and credentials are removed. None if there was nothing."""
    if _pg(site):
        return _pg(site).drop(site)
    _require(site)
    has_db, has_user = _exists(site)
    saved = backup(site) if has_db else None
    if has_db:
        query(f"drop database `{site.db_name}`")
    if has_user:
        query(f"drop user '{site.user}'@'{HOST}'")
    if os.path.exists(_cnf(site)):
        os.remove(_cnf(site))
    return saved if (has_db or has_user) else None


def shell(site: Site) -> None:
    if _pg(site):
        return _pg(site).shell(site)
    _require(site)
    if _password(site) is None:
        raise SrvError(f"{site.domain}: credentials are missing", f"orbit db create {site.domain}")
    os.execvp("mysql", ["mysql", f"--defaults-extra-file={_cnf(site)}"])


def check_env(site: Site) -> str | None:
    """Tries to log in with the credentials written in the .env; None if they work, otherwise the reason."""
    if _pg(site):
        return _pg(site).check_env(site)
    env = {}
    for line in read(f"{site.app}/.env").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip("\"'")
    if env.get("DB_CONNECTION") != "mysql":
        return f"DB_CONNECTION={env.get('DB_CONNECTION', '')} in the .env"
    os.makedirs(CREDENTIALS, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=CREDENTIALS, suffix=".cnf") as f:
        os.chmod(f.name, 0o600)
        f.write(f"[client]\nuser={env.get('DB_USERNAME', '')}\npassword={env.get('DB_PASSWORD', '')}\n"
                f"host={env.get('DB_HOST', '')}\nport={env.get('DB_PORT', '3306')}\n")
        f.flush()
        r = subprocess.run(["mysql", f"--defaults-extra-file={f.name}", "-e", "select 1", env.get("DB_DATABASE", "")],
                           capture_output=True, text=True)
    return None if r.returncode == 0 else r.stderr.strip().splitlines()[-1]


def dump_to_stdout(site: Site) -> None:
    if sys.stdout.isatty():
        raise SrvError("the dump does not go to the terminal", f"orbit db dump {site.domain} -o <file>.sql.gz")
    dump(site, sys.stdout.buffer)
    sys.stdout.buffer.flush()
