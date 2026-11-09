"""Le operazioni di tutti i giorni sul server: status, sites, logs, env, deploy, restart, artisan.
Girano solo sul server, come root."""
from __future__ import annotations

import configparser
import datetime
import glob
import hashlib
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tarfile

from . import resources
from .config import Site, SrvError, list_domains, load_site, read


def _out(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout


# --- status ---------------------------------------------------------------

def _meminfo() -> dict[str, int]:
    info = {}
    for line in read("/proc/meminfo").splitlines():
        key, value = line.split(":", 1)
        info[key] = int(value.split()[0]) * 1024
    return info


def supervisor_programs() -> list[dict]:
    programs = []
    for line in _out(["supervisorctl", "status"]).splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2:
            programs.append({"name": parts[0], "state": parts[1], "info": parts[2] if len(parts) > 2 else ""})
    return programs


def status() -> dict:
    mem = _meminfo()
    disk = shutil.disk_usage("/")
    failed = [line.split()[0] for line in _out(["systemctl", "--failed", "--plain", "--no-legend", "--no-pager"]).splitlines() if line.strip()]
    return {
        "load": [float(x) for x in read("/proc/loadavg").split()[:3]],
        "cpus": os.cpu_count(),
        "memory": {"total": mem["MemTotal"], "available": mem["MemAvailable"]},
        "swap": {"total": mem["SwapTotal"], "used": mem["SwapTotal"] - mem["SwapFree"]},
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free},
        "failed_units": failed,
        "reboot_required": os.path.exists("/var/run/reboot-required"),
        "programs": supervisor_programs(),
        "system": _system(),
    }


def _system() -> dict:
    """Nome, sistema, kernel, da quanto è acceso, fuso orario."""
    release = {}
    if os.path.isfile("/etc/os-release"):
        for line in read("/etc/os-release").splitlines():
            key, _, value = line.partition("=")
            release[key] = value.strip('"')
    # /etc/localtime è quello che usa il sistema; /etc/timezone può essere rimasto quello dell'immagine
    link = os.path.realpath("/etc/localtime")
    zone = link.split("/zoneinfo/", 1)[1] if "/zoneinfo/" in link else ""
    return {"hostname": os.uname().nodename, "os": release.get("PRETTY_NAME", ""), "kernel": os.uname().release,
            "uptime": int(float(read("/proc/uptime").split()[0])), "timezone": zone}


# --- sites ----------------------------------------------------------------

def _cert(site: Site) -> dict:
    path = f"/etc/letsencrypt/live/{site.domain}/fullchain.pem"
    if not os.path.isfile(path):
        return {"type": "autofirmato"}
    end = _out(["openssl", "x509", "-enddate", "-noout", "-in", path]).strip().split("=", 1)[-1]
    expires = datetime.datetime.strptime(end, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
    days = (expires - datetime.datetime.now(datetime.timezone.utc)).days
    return {"type": "letsencrypt", "expires": expires.date().isoformat(), "days": days}


def _last_commit(site: Site) -> dict | None:
    out = _out(["sudo", "-u", site.user, "git", "-C", site.app, "log", "-1", "--format=%h%x09%ct%x09%s"]).strip()
    if not out:
        return None
    sha, timestamp, subject = out.split("\t", 2)
    # nel fuso del server, come le date di apply
    date = datetime.datetime.fromtimestamp(int(timestamp)).astimezone().isoformat(timespec="seconds")
    return {"commit": sha, "date": date, "subject": subject}


def site_programs(site: Site, programs: list[dict] | None = None) -> list[dict]:
    programs = supervisor_programs() if programs is None else programs
    return [p for p in programs if p["name"].split(":")[0].startswith(f"{site.user}-")]


def sites() -> list[dict]:
    programs = supervisor_programs()
    done = resources.applied()
    out = []
    for domain in list_domains():
        site = load_site(domain)
        try:
            pwd.getpwnam(site.user)
            created = True
        except KeyError:
            created = False
        out.append({
            "domain": domain,
            "user": site.user,
            "type": site.type,
            "php": site.php,
            "created": created,
            "cert": _cert(site) if created else None,
            "programs": [{"name": p["name"], "state": p["state"]} for p in site_programs(site, programs)],
            "code": _last_commit(site) if created else None,
            "applied": done.get(domain),
        })
    return out


# --- logs -----------------------------------------------------------------

def _supervisor_programs(site: Site) -> dict[str, str | None]:
    """I programmi del sito in supervisor (nome senza il prefisso dell'utente) e il loro log."""
    path = f"/etc/supervisor/conf.d/{site.user}.conf"
    if not os.path.isfile(path):
        return {}
    conf = configparser.ConfigParser(interpolation=None, strict=False)
    conf.read(path)
    programs = {}
    for section in conf.sections():
        if section.startswith("program:"):
            name = section[len("program:"):].removeprefix(f"{site.user}-")
            programs[name] = conf.get(section, "stdout_logfile", fallback=None)
    return programs


def _supervisor_logs(site: Site) -> dict[str, str]:
    return {name: log for name, log in _supervisor_programs(site).items() if log}


def available_logs(site: Site) -> dict[str, str]:
    logs = {"nginx": f"/var/log/nginx/{site.domain}-error.log"}
    laravel = sorted(glob.glob(f"{site.app}/storage/logs/*.log"), key=os.path.getmtime)
    if laravel:
        logs["laravel"] = laravel[-1]
    logs.update(_supervisor_logs(site))
    return logs


def logs(site: Site, kind: str, lines: int, follow: bool) -> None:
    available = available_logs(site)
    if kind not in available:
        raise SrvError(f"log sconosciuto: {kind}", f"log di {site.domain}: {', '.join(available)}")
    os.execvp("tail", ["tail", "-n", str(lines), *(["-F"] if follow else []), available[kind]])


# --- env ------------------------------------------------------------------

_KEY = re.compile(r"[A-Z_][A-Z0-9_]*")
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _env_path(site: Site) -> str:
    path = f"{site.app}/.env"
    if not os.path.isfile(path):
        raise SrvError(f"{site.domain}: manca il .env", f"copialo in {path}")
    return path


def env_keys(site: Site) -> list[str]:
    keys = []
    for line in read(_env_path(site)).splitlines():
        m = _ENV_LINE.match(line)
        if m:
            keys.append(m.group(1))
    return keys


def format_env_value(value: str) -> str:
    """Il valore come lo legge Laravel: senza virgolette se semplice, altrimenti tra apici singoli (letterale)."""
    if re.fullmatch(r"[A-Za-z0-9_./:@,+=-]*", value):
        return value
    if "'" in value or "\n" in value:
        raise SrvError("valore con apici singoli o a capo: non lo scrivo da qui", "modifica il .env a mano")
    return f"'{value}'"


def _write_env(site: Site, path: str, lines: list[str]) -> None:
    tmp = f"{path}.srv-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(lines))
    user = pwd.getpwnam(site.user)
    os.chown(tmp, user.pw_uid, user.pw_gid)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def env_set(site: Site, key: str, value: str) -> bool:
    """Imposta una variabile; True se esisteva già."""
    if not _KEY.fullmatch(key):
        raise SrvError(f"nome non valido: {key}", "maiuscole, cifre e _")
    path = _env_path(site)
    lines = read(path).splitlines(True)
    new = f"{key}={format_env_value(value)}\n"
    found = False
    for i, line in enumerate(lines):
        m = _ENV_LINE.match(line)
        if m and m.group(1) == key:
            lines[i] = new
            found = True
    if not found:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(new)
    _write_env(site, path, lines)
    return found


def env_unset(site: Site, key: str) -> bool:
    path = _env_path(site)
    lines = read(path).splitlines(True)
    kept = [line for line in lines if not ((m := _ENV_LINE.match(line)) and m.group(1) == key)]
    if len(kept) == len(lines):
        return False
    _write_env(site, path, kept)
    return True


# Il .env come file sul Mac (orbit env pull e push, orbitctl/envfile.py): qui la parte sul server.

def env_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def env_read(site: Site) -> None:
    if sys.stdout.isatty():
        raise SrvError("il .env non va sul terminale", f"dal Mac: orbit env pull {site.domain}")
    with open(_env_path(site), "rb") as f:
        sys.stdout.buffer.write(f.read())
    sys.stdout.buffer.flush()


def _env_lines(text: str) -> dict[str, str]:
    lines = {}
    for line in text.splitlines():
        m = _ENV_LINE.match(line)
        if m:
            lines[m.group(1)] = line
    return lines


def env_diff(old: str, new: str) -> dict:
    """Solo i nomi: aggiunte, tolte, cambiate. other: cambiano solo commenti o valori su più righe."""
    a, b = _env_lines(old), _env_lines(new)
    diff = {"added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()),
            "changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k])}
    diff["other"] = old != new and not any(diff.values())
    return diff


# phpdotenv è la libreria con cui Laravel legge il .env: un .env che non legge ferma il sito
_DOTENV_CHECK = ("require 'vendor/autoload.php'; if (!class_exists('Dotenv\\Dotenv')) exit(0);"
                 " try { Dotenv\\Dotenv::parse(stream_get_contents(STDIN)); }"
                 " catch (Throwable $e) { fwrite(STDERR, $e->getMessage()); exit(1); }")


def env_check(site: Site, data: bytes) -> str | None:
    """L'errore di phpdotenv, senza la parte di valore che il messaggio riporta tra [ ]."""
    if not os.path.isfile(f"{site.app}/vendor/autoload.php"):
        return None
    r = subprocess.run(["sudo", "-u", site.user, "-H", f"php{site.php}", "-r", _DOTENV_CHECK],
                       cwd=site.app, input=data, capture_output=True)
    if r.returncode == 0:
        return None
    return r.stderr.decode(errors="replace").split(" at [")[0].strip() or "errore di phpdotenv"


def env_write(site: Site, data: bytes, base: str, check: bool) -> dict:
    """Sostituisce il .env, solo se sul server è ancora quello del pull (base); check: non scrive."""
    path = _env_path(site)
    with open(path, "rb") as f:
        current = f.read()
    if env_hash(current) != base:
        raise SrvError(f"il .env di {site.domain} sul server è cambiato dopo il pull",
                       f"orbit env pull {site.domain} --force (le modifiche sul Mac vanno rifatte)")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SrvError("il .env nuovo non è UTF-8") from None
    if not _env_lines(text):
        raise SrvError("il .env nuovo non ha variabili", "è vuoto o non è un .env")
    error = env_check(site, data)
    if error:
        raise SrvError(f"il .env nuovo non è valido per Laravel: {error}", f"correggilo e rifai orbit env push {site.domain}")
    diff = env_diff(current.decode("utf-8", errors="replace"), text)
    if not check and data != current:
        _write_env(site, path, [text])
    return diff


# --- deploy, restart, artisan ---------------------------------------------

def deploy(site: Site) -> int:
    script = f"/opt/deploy/{site.user}.sh"
    if not os.path.isfile(script):
        raise SrvError(f"manca {script}", f"orbit apply {site.domain}")
    code = subprocess.call(["sudo", "-u", site.user, "-H", script])
    if code == 0 and site.type == "nextjs":
        # al primo deploy next start non era partito (mancava la build): supervisor lo accende ora.
        # Dopo, è deploy.sh a fermarlo e supervisor a riaccenderlo: start non fa niente se gira già
        subprocess.run(["supervisorctl", "start", f"{site.user}-next:*"], capture_output=True)
    return code


# --- cert -----------------------------------------------------------------

def dns_mismatches(names: list[str], server_ips: set[str], resolve) -> dict[str, list[str]]:
    """I nomi che non puntano solo a questo server, con gli indirizzi trovati.
    Anche un AAAA altrove conta: Let's Encrypt prova prima IPv6."""
    wrong = {}
    for name in names:
        try:
            found = sorted({info[4][0] for info in resolve(name, None)})
        except socket.gaierror:
            found = []
        if not found or not set(found) <= server_ips:
            wrong[name] = found
    return wrong


def cert(site: Site) -> int:
    names = [site.domain, *site.aliases.split()]
    wrong = dns_mismatches(names, set(_out(["hostname", "-I"]).split()), socket.getaddrinfo)
    if wrong:
        lines = "\n  ".join(f"{n}: {', '.join(ips) or 'non risolve'}" for n, ips in wrong.items())
        raise SrvError(f"il DNS non punta solo a questo server:\n  {lines}",
                       "aspetta la propagazione (dig +short <nome>) oppure togli l'alias da site.env")
    cmd = ["certbot", "certonly", "--webroot", "-w", "/var/www/letsencrypt",
           "--cert-name", site.domain, "--email", site.cert_email, "--agree-tos", "--non-interactive",
           "--deploy-hook", "systemctl reload nginx"]
    for name in names:
        cmd += ["-d", name]
    return subprocess.call(cmd)


# --- site create ----------------------------------------------------------

def _run(cmd: list[str], what: str) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"{what} fallito: {(r.stderr or r.stdout).strip()}")


def _repo_host(repo: str) -> str:
    m = re.match(r"^(?:ssh://)?[^@/]+@([^:/]+)[:/]", repo)
    if not m:
        raise SrvError(f"REPO={repo}: serve l'indirizzo ssh", "per esempio git@github.com:utente/repo.git")
    return m.group(1)


# come utente del sito: la chiave per leggere il repository e la chiave host del servizio git
_SITE_KEY = """set -e
mkdir -p ~/.ssh && chmod 700 ~/.ssh
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519 -C "$(whoami)@$(hostname)"
ssh-keyscan -t ed25519 "$1" >> ~/.ssh/known_hosts 2>/dev/null
sort -u -o ~/.ssh/known_hosts ~/.ssh/known_hosts
"""


def site_prepare(site: Site) -> dict:
    """Utente del sito e sua chiave ssh, se mancano. Restituisce la chiave pubblica e se il clone c'è già."""
    host = _repo_host(site.repo)
    try:
        pwd.getpwnam(site.user)
    except KeyError:
        _run(["useradd", "--create-home", "--shell", "/bin/bash", site.user], f"useradd {site.user}")
    _run(["sudo", "-u", site.user, "-H", "bash", "-c", _SITE_KEY, "_", host], "chiave ssh del sito")
    return {"pubkey": read(f"{site.home}/.ssh/id_ed25519.pub").strip(), "cloned": os.path.isdir(f"{site.app}/.git")}


def site_clone(site: Site, pubkey: str) -> bool:
    """Clona il repository nella cartella del sito; False se c'era già."""
    if os.path.isdir(f"{site.app}/.git"):
        return False
    r = subprocess.run(["sudo", "-u", site.user, "-H", "git", "clone", "-q", "-b", site.branch, site.repo, site.app],
                       capture_output=True, text=True)
    if r.returncode != 0:
        last = (r.stderr.strip().splitlines() or ["?"])[-1]
        raise SrvError(f"clone di {site.repo} fallito: {last}",
                       f"aggiungi la deploy key (sola lettura) al repository, poi rilancia orbit site create {site.domain}:\n  {pubkey}")
    return True


# --- site receive (i dati di orbit site migrate) ------------------------------

_DATA = re.compile(r"\.env|database/[\w.-]+\.sqlite|database/mysql\.sql\.gz|storage/app/.+")
MYSQL_DUMP = "database/mysql.sql.gz"
# file di dati: solo l'utente del sito, come .env e SQLite
_PRIVATE_EXT = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".duckdb", ".wal")


def _extra(site: Site, name: str) -> bool:
    """Un file di MIGRATE_PATHS (site.env)."""
    return any(name == p or name.startswith(p + "/") for p in site.migrate_paths)


def _private(name: str) -> bool:
    base = os.path.basename(name)
    return name == ".env" or name.startswith("database/") or base.startswith(".env") or base.endswith(_PRIVATE_EXT)


def receive_check(site: Site, overwrite: bool) -> None:
    from . import db

    if not os.path.isdir(f"{site.app}/.git"):
        raise SrvError(f"{site.domain} non è ancora creato sul server", f"orbit site create {site.domain}")
    if site.db == "mysql" and not any(row["name"] == site.db_name for row in db.databases()):
        raise SrvError(f"il database {site.db_name} non c'è sul server", f"orbit db create {site.domain}")
    if overwrite:
        return
    # di MIGRATE_PATHS conta solo un file indicato per nome: le cartelle arrivano dal clone (.gitkeep)
    present = [p for p in [f"{site.app}/.env"] + sorted(glob.glob(f"{site.app}/database/*.sqlite"))
               + [f"{site.app}/{p}" for p in site.migrate_paths]
               if os.path.isfile(p) and os.path.getsize(p) > 0]
    if site.db == "mysql" and db.tables(site):
        present.append(f"database MySQL {site.db_name} ({db.tables(site)} tabelle)")
    if present:
        raise SrvError("sul server ci sono già dati del sito:\n  " + "\n  ".join(present),
                       "--overwrite per sostituirli con quelli del vecchio server")


def _makedirs(path: str, top: str, uid: int, gid: int) -> None:
    if os.path.isdir(path) or path == top:
        return
    _makedirs(os.path.dirname(path), top, uid, gid)
    os.mkdir(path, 0o755)
    os.chown(path, uid, gid)


def receive(site: Site, overwrite: bool, old_home: str | None) -> dict:
    """Estrae il tar di old_export.py (da stdin) nella cartella del sito, come utente del sito.
    Il dump MySQL non va su disco: entra direttamente nel database del sito."""
    from . import db

    receive_check(site, overwrite)
    user = pwd.getpwnam(site.user)
    done = {"env": False, "sqlite": [], "mysql": None, "storage_files": 0, "storage_bytes": 0, "stale_keys": [],
            "db_env": False, "extra_files": 0, "extra_bytes": 0}
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tar:
        for member in tar:
            name = member.name
            if (not member.isfile() or ".." in name.split("/")
                    or not (_DATA.fullmatch(name) or _extra(site, name))):
                raise SrvError(f"file inatteso nei dati del vecchio server: {name}")
            if name == MYSQL_DUMP:
                if site.db != "mysql":
                    raise SrvError(f"dal vecchio server arriva un dump MySQL, ma {site.domain} non ha DB=mysql")
                with tar.extractfile(member) as src:
                    backup = db.load(site, src)
                done["mysql"] = {"size": member.size, "tables": db.tables(site), "backup": backup}
                continue
            dest = os.path.join(site.app, name)
            _makedirs(os.path.dirname(dest), site.app, user.pw_uid, user.pw_gid)
            tmp = os.path.join(os.path.dirname(dest), f".{os.path.basename(dest)}.srv-tmp")
            with tar.extractfile(member) as src, open(tmp, "wb") as f:
                shutil.copyfileobj(src, f)
            os.chown(tmp, user.pw_uid, user.pw_gid)
            os.chmod(tmp, 0o600 if _private(name) else 0o644)
            os.replace(tmp, dest)
            if name == ".env":
                done["env"] = True
            elif name.startswith("database/"):
                done["sqlite"].append({"file": name, "size": member.size})
            elif not _DATA.fullmatch(name):
                done["extra_files"] += 1
                done["extra_bytes"] += member.size
            else:
                done["storage_files"] += 1
                done["storage_bytes"] += member.size
    if site.db == "mysql":
        # il .env del vecchio server ha le credenziali del vecchio database
        done["db_env"] = db.sync_env(site)
    if done["env"] and old_home:
        # solo i nomi: i valori restano nel file
        for line in read(f"{site.app}/.env").splitlines():
            m = _ENV_LINE.match(line)
            if m and old_home in line:
                done["stale_keys"].append(m.group(1))
    return done


# --- site remove ----------------------------------------------------------

BACKUPS = "/root/backups"


def _user_exists(user: str) -> bool:
    try:
        pwd.getpwnam(user)
        return True
    except KeyError:
        return False


def remove_preview(site: Site, purge: bool) -> list[str]:
    """Cosa toglierebbe site remove, senza toccare niente."""
    out = [r.path for r, _ in resources.removal(site)]
    if os.path.isdir(f"/etc/letsencrypt/live/{site.domain}"):
        out.append(f"certificato Let's Encrypt {site.domain}")
    if purge and _user_exists(site.user):
        out.append(f"utente {site.user} e {site.home}, dopo un backup in {BACKUPS}/")
    if purge and site.db == "mysql":
        out.append(f"database MySQL {site.db_name} e il suo utente, dopo un dump in {BACKUPS}/")
    return out


def site_remove(site: Site, purge: bool) -> dict:
    changes, reloaded = resources.remove(site)
    done = {"removed": [r.path for r, _ in changes], "reloaded": reloaded, "cert": False, "backup": None}
    if os.path.isdir(f"/etc/letsencrypt/live/{site.domain}"):
        _run(["certbot", "delete", "--cert-name", site.domain, "--non-interactive"], "certbot delete")
        done["cert"] = True
    if purge and site.db == "mysql":
        from . import db

        done["db_backup"] = db.drop(site)
    if purge and _user_exists(site.user):
        os.makedirs(BACKUPS, mode=0o700, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
        backup = f"{BACKUPS}/{site.domain}-{stamp}.tar.gz"
        # solo root: dentro ci sono .env e database
        old_umask = os.umask(0o077)
        try:
            _run(["tar", "-czf", backup, "-C", "/home", site.user], f"backup di {site.home}")
        finally:
            os.umask(old_umask)
        done["backup"] = {"path": backup, "size": os.path.getsize(backup)}
        subprocess.run(["pkill", "-KILL", "-u", site.user], capture_output=True)
        _run(["userdel", "--remove", site.user], f"userdel {site.user}")
    return done


def restart(site: Site, what: str | None) -> list[str]:
    if what == "php":
        if not site.uses_php:
            raise SrvError(f"{site.domain} è un sito {site.type}: non ha PHP-FPM")
        subprocess.run(["systemctl", "reload", f"php{site.php}-fpm"], check=True)
        return [f"php{site.php}-fpm"]
    every = sorted(_supervisor_programs(site))
    # senza nome i worker, che devono ripartire con il codice nuovo; Redis solo se chiesto (orbit restart <sito> redis)
    names = [n for n in every if n != "redis"]
    if what not in (None, "all"):
        names = [n for n in every if n == what]
        if not names:
            raise SrvError(f"processo sconosciuto: {what}",
                           f"processi di {site.domain}: {', '.join((['php'] if site.uses_php else []) + every)}")
    if not names:
        raise SrvError(f"{site.domain} non ha processi sotto supervisor",
                       "per PHP: orbit restart <sito> php" if site.uses_php else None)
    done = []
    for name in names:
        subprocess.run(["supervisorctl", "restart", f"{site.user}-{name}:*"], check=True, capture_output=True, text=True)
        done.append(f"{site.user}-{name}")
    return done


def artisan(site: Site, args: list[str]) -> int:
    return subprocess.call(["sudo", "-u", site.user, "-H", f"php{site.php}", "artisan", *args], cwd=site.app)
