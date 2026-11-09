"""Backup dei siti con restic su uno storage S3 (DigitalOcean Spaces). Gira sul server, come root.

Per ogni sito uno snapshot con il tag site:<dominio>: .env, database (dump MySQL o copia
coerente di SQLite) e storage/app. Il codice no: è su GitHub. Credenziali e password del
repository restic stanno in /etc/srv/backup.env (root, 600) e non passano dal terminale."""
from __future__ import annotations

import datetime
import glob
import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import tempfile

from .config import Site, SrvError, load_site, read

CONFIG = "/etc/srv/backup.env"
STATE = "/var/lib/srv/backup.json"
STAGING = "/var/lib/srv/backup-staging"
CRON = "/etc/cron.d/srv-backup"
LOG = "/var/log/srv-backup.log"
KEEP = ["--keep-daily", "7", "--keep-weekly", "4", "--keep-monthly", "6"]
_KEYS = ("RESTIC_REPOSITORY", "RESTIC_PASSWORD", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")


def configured() -> bool:
    return os.path.isfile(CONFIG)


def _env() -> dict:
    if not configured():
        raise SrvError("i backup non sono configurati", "dal Mac: orbit backup init <repository>")
    env = dict(os.environ)
    for line in read(CONFIG).splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key] = value
    return env


def _restic(args: list[str], env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    env = env or _env()
    if not shutil.which("restic"):
        raise SrvError("restic non è installato", "rilancia bootstrap.sh, oppure orbit backup init")
    r = subprocess.run(["restic", *args], capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise SrvError(f"restic {args[0]}: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
    return r


def _tag(site: Site) -> str:
    return f"site:{site.domain}"


# --- init -------------------------------------------------------------------

def init(repository: str, secrets: dict) -> str:
    """Scrive la configurazione, crea il repository se non c'è, mette il cron notturno."""
    if not repository.startswith("s3:"):
        raise SrvError(f"repository non valido: {repository}",
                       "per esempio s3:https://fra1.digitaloceanspaces.com/<bucket>/srv")
    for key in ("key_id", "secret", "password"):
        if not secrets.get(key):
            raise SrvError(f"manca {key}")
    if not shutil.which("restic"):
        r = subprocess.run(["apt-get", "-y", "install", "restic"], capture_output=True, text=True,
                           env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
        if r.returncode != 0:
            raise SrvError(f"apt-get install restic fallito: {r.stderr.strip()}")
    os.makedirs(os.path.dirname(CONFIG), mode=0o700, exist_ok=True)
    values = dict(zip(_KEYS, (repository, secrets["password"], secrets["key_id"], secrets["secret"])))
    tmp = f"{CONFIG}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Scritto da srv backup init. Senza RESTIC_PASSWORD i backup non si leggono più.\n")
        f.write("".join(f"{k}={v}\n" for k, v in values.items()))
    os.replace(tmp, CONFIG)

    env = _env()
    exists = _restic(["cat", "config"], env, check=False).returncode == 0
    if not exists:
        _restic(["init"], env)
    with open(CRON, "w") as f:
        f.write("# Backup notturno dei siti (srv backup run --all), scritto da srv backup init\n"
                f"30 3 * * * root /usr/local/bin/srv backup run --all >> {LOG} 2>&1\n")
    return "esistente" if exists else "creato"


# --- run --------------------------------------------------------------------

def _stage(site: Site, staging: str) -> list[str]:
    """I dati del sito in una cartella temporanea, coerenti; restituisce cosa c'è."""
    from . import db

    got = []
    if os.path.isfile(f"{site.app}/.env"):
        shutil.copy2(f"{site.app}/.env", f"{staging}/.env")
        got.append(".env")
    for path in sorted(glob.glob(f"{site.app}/database/*.sqlite")):
        dest = f"{staging}/{os.path.basename(path)}"
        src, dst = sqlite3.connect(f"file:{path}?mode=ro", uri=True), sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        got.append(os.path.basename(path))
    if site.db == "mysql":
        with open(f"{staging}/mysql.sql.gz", "wb") as f:
            db.dump(site, f)
        got.append("mysql.sql.gz")
    return got


def run_site(site: Site) -> dict:
    env = _env()
    os.makedirs(STAGING, mode=0o700, exist_ok=True)
    staging = f"{STAGING}/{site.domain}"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, mode=0o700)
    try:
        got = _stage(site, staging)
        paths = [staging]
        if os.path.isdir(f"{site.app}/storage/app"):
            paths.append(f"{site.app}/storage/app")
            got.append("storage/app")
        r = _restic(["backup", "--json", "--host", "srv", "--tag", _tag(site), *paths], env)
        summary = next((json.loads(line) for line in reversed(r.stdout.splitlines())
                        if '"message_type":"summary"' in line), {})
        _restic(["forget", "--host", "srv", "--tag", _tag(site), *KEEP], env)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "ok": True,
            "snapshot": summary.get("snapshot_id", "")[:8], "files": got,
            "added": summary.get("data_added", 0), "size": summary.get("total_bytes_processed", 0)}


def state() -> dict:
    return json.loads(read(STATE)) if os.path.isfile(STATE) else {}


def _save(site: Site, result: dict) -> None:
    data = state()
    data[site.domain] = result
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(data, f, indent=2)


def run(domains: list[str]) -> list[tuple[str, dict | str]]:
    """Un sito dopo l'altro: un errore su un sito non ferma gli altri."""
    out = []
    for domain in domains:
        site = load_site(domain)
        try:
            pwd.getpwnam(site.user)
        except KeyError:
            continue  # non ancora creato sul server
        try:
            result = run_site(site)
        except (SrvError, OSError, sqlite3.Error) as e:
            message = e.message if isinstance(e, SrvError) else str(e)
            _save(site, {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "ok": False,
                         "error": message})
            out.append((domain, message))
            continue
        _save(site, result)
        out.append((domain, result))
    # una volta per lancio: toglie dal repository i dati che nessuno snapshot usa più
    _restic(["prune"], check=False)
    return out


# --- list, restore, check ---------------------------------------------------

def snapshots(site: Site) -> list[dict]:
    r = _restic(["snapshots", "--json", "--host", "srv", "--tag", _tag(site)])
    return [{"id": s["short_id"], "time": s["time"][:19], "paths": s["paths"]} for s in json.loads(r.stdout or "[]")]


def restore(site: Site, snapshot: str) -> dict:
    """Rimette .env, database e storage/app del sito da uno snapshot. Prima un backup di adesso."""
    from . import db

    if snapshot != "latest" and not any(s["id"] == snapshot for s in snapshots(site)):
        raise SrvError(f"lo snapshot {snapshot} non è di {site.domain}", f"orbit backup list {site.domain}")
    before = run_site(site)
    _save(site, before)
    user = pwd.getpwnam(site.user)
    os.makedirs(STAGING, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STAGING) as tmp:
        args = ["restore", snapshot, "--target", tmp, "--host", "srv", "--tag", _tag(site)]
        _restic(args)
        staged = f"{tmp}{STAGING}/{site.domain}"
        done = []
        for name in sorted(os.listdir(staged)) if os.path.isdir(staged) else []:
            src = f"{staged}/{name}"
            if name == "mysql.sql.gz":
                with open(src, "rb") as f:
                    db.load(site, f)
                done.append(f"MySQL {site.db_name}")
                continue
            dest = f"{site.app}/.env" if name == ".env" else f"{site.app}/database/{name}"
            shutil.copy2(src, dest)
            os.chown(dest, user.pw_uid, user.pw_gid)
            os.chmod(dest, 0o600)
            done.append(name)
        storage = f"{tmp}{site.app}/storage/app"
        if os.path.isdir(storage):
            target = f"{site.app}/storage/app"
            shutil.copytree(storage, target, dirs_exist_ok=True)
            for root, dirs, files in os.walk(target):
                for name in dirs + files:
                    os.chown(os.path.join(root, name), user.pw_uid, user.pw_gid)
            done.append("storage/app")
    return {"restored": done, "before": before["snapshot"]}


def check() -> str:
    r = _restic(["check"], check=False)
    if r.returncode != 0:
        raise SrvError(f"restic check: {(r.stderr or r.stdout).strip()[-500:]}")
    return r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "ok"


def status() -> dict:
    """Configurazione (senza chiavi né password), orario, conservazione, ultimo backup di ogni sito."""
    from . import crons

    repository = None
    if configured():
        for line in read(CONFIG).splitlines():
            if line.startswith("RESTIC_REPOSITORY="):
                repository = line.split("=", 1)[1].strip()
    schedule = None
    if os.path.isfile(CRON):
        _, rows = crons.parse_file(read(CRON))
        schedule = crons.human(rows[0]["schedule"]) if rows else None
    keep = dict(zip(KEEP[::2], KEEP[1::2]))
    return {"configured": configured(), "repository": repository, "schedule": schedule,
            "keep": {"daily": int(keep["--keep-daily"]), "weekly": int(keep["--keep-weekly"]),
                     "monthly": int(keep["--keep-monthly"])},
            "sites": state()}


def last(site: Site) -> dict | None:
    return state().get(site.domain)

