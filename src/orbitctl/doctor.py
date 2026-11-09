"""orbit doctor: i controlli del server e dei siti, in sola lettura. Gira sul server, come root.
Ogni controllo è ok, avviso o errore; un errore vuol dire che qualcosa non funziona adesso."""
from __future__ import annotations

import datetime
import glob
import grp
import os
import pwd
import re
import shutil
import subprocess

from . import ops, resources
from .config import SrvError, list_domains, load_site, read

OK, WARN, FAIL = "ok", "avviso", "errore"
# file di sistema in /etc/cron.d, non di un sito
SYSTEM_CRON = {"e2scrub_all", "php", "certbot", "sendmail", "sysstat", "popularity-contest", ".placeholder"}


def _check(scope: str, name: str, status: str, detail: str = "", hint: str = "") -> dict:
    return {"scope": scope, "name": name, "status": status, "detail": detail, "hint": hint}


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} non installato")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "tempo scaduto")


def _active(unit: str) -> bool:
    return _run(["systemctl", "is-active", "--quiet", unit]).returncode == 0


def php_versions() -> list[str]:
    return sorted(p.split("/")[3] for p in glob.glob("/etc/php/*/fpm"))


def _first_line(r: subprocess.CompletedProcess) -> str:
    return ((r.stderr or r.stdout).strip().splitlines() or ["?"])[-1]


# --- server -----------------------------------------------------------------

def server_checks() -> list[dict]:
    S = "server"
    out = []
    php = php_versions()

    units = ["nginx", "supervisor", "cron", "ssh", "fail2ban", "unattended-upgrades"] + [f"php{v}-fpm" for v in php]
    down = [u for u in units if not _active(u)]
    out.append(_check(S, "servizi", FAIL if down else OK,
                      f"fermi: {', '.join(down)}" if down else ", ".join(units),
                      "systemctl status <servizio>, poi systemctl start <servizio>" if down else ""))

    r = _run(["nginx", "-t"])
    out.append(_check(S, "nginx -t", OK if r.returncode == 0 else FAIL, "" if r.returncode == 0 else _first_line(r)))
    for v in php:
        r = _run([f"php-fpm{v}", "-t"])
        out.append(_check(S, f"php-fpm{v} -t", OK if r.returncode == 0 else FAIL,
                          "" if r.returncode == 0 else _first_line(r)))

    r = _run(["fail2ban-client", "status", "sshd"])
    if r.returncode == 0:
        banned = re.search(r"Currently banned:\s*(\d+)", r.stdout)
        out.append(_check(S, "fail2ban sshd", OK, f"jail attivo, {banned.group(1) if banned else '?'} ip bloccati"))
    else:
        out.append(_check(S, "fail2ban sshd", FAIL, _first_line(r), "rilancia bootstrap.sh"))

    r = _run(["ufw", "status"])
    missing = [rule for rule in ("OpenSSH", "Nginx Full") if rule not in r.stdout]
    if "Status: active" not in r.stdout:
        out.append(_check(S, "firewall", FAIL, "ufw non attivo", "rilancia bootstrap.sh"))
    else:
        out.append(_check(S, "firewall", FAIL if missing else OK,
                          f"mancano le regole {', '.join(missing)}" if missing else "ufw attivo: 22, 80, 443",
                          "rilancia bootstrap.sh" if missing else ""))

    sshd = dict(line.split(None, 1) for line in _run(["sshd", "-T"]).stdout.splitlines() if " " in line)
    bad = []
    if sshd.get("passwordauthentication") != "no":
        bad.append("login con password attivo")
    if sshd.get("permitrootlogin") not in ("without-password", "prohibit-password", "no"):
        bad.append(f"root con password ({sshd.get('permitrootlogin', '?')})")
    out.append(_check(S, "ssh", FAIL if bad else OK, ", ".join(bad) or "solo chiavi, root solo con chiave",
                      "rilancia bootstrap.sh" if bad else ""))

    hidden = [u for u in [f"php{v}-fpm" for v in php] + ["supervisor", "cron"]
              if _run(["systemctl", "show", "-p", "ProtectProc", "--value", u]).stdout.strip() != "invisible"]
    out.append(_check(S, "isolamento /proc", WARN if hidden else OK,
                      f"senza ProtectProc=invisible: {', '.join(hidden)}" if hidden else "ProtectProc=invisible",
                      "orbit php install <versione> per ognuna (rimette il drop-in)" if hidden else ""))

    from . import opcache, runtimes

    for v in php:
        if not runtimes.users("php", v):
            continue
        st = opcache.status(v)
        issues = opcache.problems(st) if st else []
        out.append(_check(S, f"opcache {v}", WARN if issues or not st else OK,
                          "; ".join(issues) + f" ({opcache.describe(st)})" if issues
                          else opcache.describe(st) if st else f"stato non disponibile dal pool www di PHP {v}",
                          f"orbit php install {v} rimette le impostazioni di orbit (docs/runtimes.md)" if issues
                          else "" if st else f"systemctl status php{v}-fpm"))

    node, python = runtimes.node_installed(), runtimes.python_installed()
    installed = ([f"PHP {v}" for v in php] + [f"Node {m}" for m in node] + [f"Python {m}" for m in python])
    unused = ([f"PHP {v}" for v in php if not runtimes.users("php", v)]
              + [f"Node {m}" for m in node if not runtimes.users("node", m)]
              + (["il Node di sistema (NodeSource)"] if runtimes.node_list()["system"] and not runtimes.system_node_users() else [])
              + [f"Python {m}" for m in python if not runtimes.users("python", m) and not runtimes.venvs(m)])
    out.append(_check(S, "versioni", WARN if unused else OK,
                      f"nessun sito usa {', '.join(unused)}" if unused else ", ".join(installed),
                      "orbit php|node|python remove <versione> (system per NodeSource): senza --yes mostra cosa toglie"
                      if unused else ""))
    failed = [f"{kind}: {v['error']}" for kind, v in sorted(runtimes.state().items()) if v.get("error")]
    if failed or node or python:
        out.append(_check(S, "aggiornamenti node/python", WARN if failed else OK,
                          "; ".join(failed) if failed else "ogni lunedì alle 4",
                          f"orbit node update, orbit python update; {runtimes.LOG}" if failed else ""))

    periodic = _run(["apt-config", "dump", "APT::Periodic::Unattended-Upgrade"]).stdout
    extra = os.path.isfile("/etc/apt/apt.conf.d/51unattended-upgrades-sites")
    ok = '"1"' in periodic and extra
    out.append(_check(S, "aggiornamenti", OK if ok else WARN,
                      "automatici, anche PHP" if ok else "unattended-upgrades non configurato del tutto",
                      "" if ok else "rilancia bootstrap.sh"))

    if os.path.exists("/var/run/reboot-required"):
        out.append(_check(S, "riavvio", WARN, "richiesto da un aggiornamento", "reboot quando c'è poco traffico"))

    disk = shutil.disk_usage("/")
    used = disk.used * 100 // disk.total
    out.append(_check(S, "disco", OK if used < 85 else WARN if used < 95 else FAIL, f"{used}% pieno",
                      "" if used < 85 else "orbit status; log e backup in /root/backups"))
    mem = ops._meminfo()
    free = mem["MemAvailable"] * 100 // mem["MemTotal"]
    out.append(_check(S, "memoria", OK if free >= 10 else WARN, f"{free}% libera",
                      "" if free >= 10 else "orbit status: guarda i processi"))
    out.append(_check(S, "swap", OK if mem["SwapTotal"] else WARN, "attiva" if mem["SwapTotal"] else "nessuna",
                      "" if mem["SwapTotal"] else "rilancia bootstrap.sh"))

    tz = _run(["timedatectl", "show", "-p", "Timezone", "--value"]).stdout.strip()
    out.append(_check(S, "fuso orario", OK if tz == "Europe/Rome" else WARN, tz,
                      "" if tz == "Europe/Rome" else "timedatectl set-timezone Europe/Rome"))

    if glob.glob("/etc/letsencrypt/live/*/fullchain.pem"):
        active = _active("certbot.timer")
        failed = _run(["systemctl", "is-failed", "--quiet", "certbot.service"]).returncode == 0
        if not active:
            out.append(_check(S, "rinnovi certificati", FAIL, "certbot.timer fermo",
                              "systemctl enable --now certbot.timer"))
        else:
            out.append(_check(S, "rinnovi certificati", WARN if failed else OK,
                              "l'ultimo rinnovo è fallito" if failed else "certbot.timer attivo",
                              "journalctl -u certbot -n 50; certbot renew --dry-run" if failed else ""))

    from . import db

    needed = any(load_site(d).db == "mysql" for d in list_domains())
    if db.installed():
        try:
            bind = db.query("select @@bind_address")[0][0]
            # con mysqlx = 0 il plugin c'è ma è DISABLED, e @@mysqlx non esiste
            x = db.query("select plugin_status from information_schema.plugins where plugin_name = 'mysqlx'")
            x_on = bool(x) and x[0][0] == "ACTIVE"
            local = bind == "127.0.0.1" and not x_on
            out.append(_check(S, "mysql", OK if local else FAIL,
                              "attivo, solo su 127.0.0.1" if local else f"bind_address {bind}, mysqlx {'attivo' if x_on else 'spento'}",
                              "" if local else "manca templates/mysql.cnf: MYSQL=1 ./bootstrap.sh"))
        except SrvError as e:
            out.append(_check(S, "mysql", FAIL, e.message, "systemctl status mysql"))
    elif needed or shutil.which("mysqld"):
        out.append(_check(S, "mysql", FAIL, "non installato o fermo", "MYSQL=1 ./bootstrap.sh; systemctl status mysql"))

    from . import redis

    if redis.installed():
        state = redis.system_state()
        ok = state == "masked"
        out.append(_check(S, "redis", OK if ok else WARN,
                          f"{redis.version()}, un Redis per sito; quello di sistema {state}",
                          "" if ok else "orbit redis install lo spegne: su 127.0.0.1:6379 ci entra ogni utente"))
    elif any(load_site(d).redis for d in list_domains()):
        out.append(_check(S, "redis", FAIL, "non installato, e un sito ha REDIS=on", "orbit redis install"))

    from . import backup

    if not backup.configured():
        out.append(_check(S, "backup", WARN, "non configurati", "dal Mac: orbit backup init <repository> (docs/backup.md)"))
    else:
        cron = os.path.isfile(backup.CRON)
        out.append(_check(S, "backup", OK if cron else WARN, "restic, ogni notte alle 3:30" if cron else "manca il cron",
                          "" if cron else "orbit backup init <repository>"))

    from . import monitor

    status, detail, hint = monitor.health()
    out.append(_check(S, "monitoraggio", status, detail, hint))

    from . import audit

    cron = os.path.isfile(audit.CRON)
    out.append(_check(S, "controlli di sicurezza", OK if cron else WARN,
                      "orbit audit ogni notte alle 4:00" if cron else "manca il cron",
                      "" if cron else "orbit audit cron"))

    missing = [p for p in ("/etc/srv-server", "/usr/local/bin/orbit", "/usr/local/bin/srv") if not os.path.exists(p)]
    marker = not missing
    out.append(_check(S, "orbit", OK if marker else WARN, "installato" if marker else f"manca {', '.join(missing)}",
                      "" if marker else "rilancia bootstrap.sh"))
    return out


def orphans() -> list[str]:
    """Configurazioni di siti che non sono più in sites/ (per esempio dopo una rimozione a metà)."""
    domains = set(list_domains())
    users = {load_site(d).user for d in domains}
    try:
        site_users = set(grp.getgrnam("sites").gr_mem)
    except KeyError:
        site_users = set()
    found = []
    for path in glob.glob("/etc/nginx/sites-enabled/*.conf"):
        name = os.path.basename(path)[:-5]
        if name != "000-catch-all" and name not in domains:
            found.append(path)
    for path in glob.glob("/etc/php/*/fpm/pool.d/*.conf"):
        if os.path.basename(path)[:-5] not in users | {"www"}:
            found.append(path)
    for path in glob.glob("/etc/supervisor/conf.d/*.conf") + glob.glob("/opt/deploy/*.sh"):
        if os.path.basename(path).rsplit(".", 1)[0] not in users:
            found.append(path)
    for path in glob.glob("/etc/logrotate.d/srv-*"):
        if os.path.basename(path)[len("srv-"):] not in users:
            found.append(path)
    for path in glob.glob("/etc/cron.d/*"):
        name = os.path.basename(path)
        if name not in SYSTEM_CRON and name not in users and name in site_users | {p.pw_name for p in pwd.getpwall()}:
            found.append(path)
    found += [f"utente {u}" for u in sorted(site_users - users)]
    return sorted(found)


# --- siti -------------------------------------------------------------------

def _app_log(site) -> str:
    """Il log da guardare se il sito non risponde (orbit logs <sito> <tipo>)."""
    return {"laravel": "laravel", "nextjs": "next"}.get(site.type, "nginx")


def site_checks(domain: str, programs: list[dict]) -> list[dict]:
    out = []
    try:
        site = load_site(domain)
    except SrvError as e:
        return [_check(domain, "site.env", FAIL, e.message, e.hint or "")]
    try:
        pwd.getpwnam(site.user)
    except KeyError:
        return [_check(domain, "creato", WARN, f"l'utente {site.user} non esiste", f"orbit site create {domain}")]

    try:
        changes = resources.plan(site)
        out.append(_check(domain, "configurazione", WARN if changes else OK,
                          f"{len(changes)} differenze da quella in commit" if changes else "uguale a quella in commit",
                          f"orbit plan {domain}, poi orbit apply {domain}" if changes else ""))
    except SrvError as e:
        out.append(_check(domain, "configurazione", FAIL, e.message, e.hint or ""))

    cert = ops._cert(site)
    if cert["type"] != "letsencrypt":
        out.append(_check(domain, "certificato", WARN, "autofirmato", f"dopo il cambio DNS: orbit cert {domain}"))
    else:
        days = cert["days"]
        out.append(_check(domain, "certificato", OK if days >= 20 else WARN if days >= 7 else FAIL,
                          f"scade il {cert['expires']} ({days} giorni)",
                          "" if days >= 20 else "il rinnovo automatico non va: certbot renew --dry-run"))

    if not site.workers and (site.file("supervisor.conf") or site.file("cron")):
        out.append(_check(domain, "processi", WARN, "spenti con WORKERS=off, anche il cron",
                          f"quando il sito è solo qui: togli WORKERS=off da site.env, poi orbit apply {domain}"))
    # deploy.sh di Next.js ferma next start con fuser (psmisc, bootstrap.sh)
    if site.type == "nextjs" and not shutil.which("fuser"):
        out.append(_check(domain, "deploy", FAIL, "manca fuser: il deploy non riavvia Next.js",
                          "apt-get install psmisc, o rilancia bootstrap.sh"))
    mine = ops.site_programs(site, programs)
    stopped = [p["name"] for p in mine if p["state"] != "RUNNING"]
    if mine:
        out.append(_check(domain, "processi", FAIL if stopped else OK,
                          f"fermi: {', '.join(stopped)}" if stopped else f"{len(mine)} attivi" if len(mine) > 1 else "1 attivo",
                          f"orbit logs {domain} <processo>, poi orbit restart {domain}" if stopped else ""))

    # il deploy da GitHub entra solo con le chiavi limitate del file di root (bootstrap.sh, 90-sites.conf)
    r = _run(["sshd", "-T", "-C", f"user={site.user},host=localhost,addr=127.0.0.1"])
    keys = next((line.split(None, 1)[1] for line in r.stdout.splitlines() if line.startswith("authorizedkeysfile ")), "?")
    ok = keys.startswith("/etc/ssh/authorized_keys/")
    out.append(_check(domain, "chiavi ssh", OK if ok else FAIL, keys,
                      "" if ok else "manca 90-sites.conf o l'utente non è nel gruppo sites: bootstrap.sh, orbit apply"))

    r = _run(["curl", "-sk", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10",
              "--resolve", f"{domain}:443:127.0.0.1", f"https://{domain}/"])
    code = r.stdout.strip()
    ok = code.isdigit() and code != "000" and int(code) < 500
    out.append(_check(domain, "risposta https", OK if ok else FAIL, f"HTTP {code or '?'}",
                      "" if ok else f"orbit logs {domain} {_app_log(site)}; orbit logs {domain} nginx"))
    from . import backup

    if backup.configured():
        last = backup.last(site)
        if last is None:
            out.append(_check(domain, "backup", WARN, "mai fatto", f"orbit backup run {domain}"))
        elif not last["ok"]:
            out.append(_check(domain, "backup", FAIL, f"l'ultimo è fallito: {last['error']}", f"orbit backup run {domain}"))
        else:
            when = datetime.datetime.fromisoformat(last["at"])
            hours = (datetime.datetime.now(when.tzinfo) - when).total_seconds() / 3600
            out.append(_check(domain, "backup", OK if hours < 30 else WARN,
                              f"snapshot {last['snapshot']} di {hours:.0f} ore fa",
                              "" if hours < 30 else f"il cron notturno non va: orbit backup run {domain}, /var/log/srv-backup.log"))

    # un sito statico non ha .env; php e nextjs possono non averlo
    has_env = os.path.isfile(f"{site.app}/.env")
    if site.type == "laravel" and not has_env:
        out.append(_check(domain, ".env", FAIL, "manca", f"orbit site migrate {domain}, oppure orbit env set"))
    elif has_env and site.db == "mysql":
        from . import db

        if not db.installed():
            out.append(_check(domain, "database", FAIL, "MySQL non c'è", "MYSQL=1 ./bootstrap.sh"))
        elif not any(r["name"] == site.db_name for r in db.databases()):
            out.append(_check(domain, "database", FAIL, f"{site.db_name} non c'è", f"orbit db create {domain}"))
        else:
            problem = db.check_env(site)
            out.append(_check(domain, "database", FAIL if problem else OK,
                              problem or f"{site.db_name}, {db.tables(site)} tabelle; credenziali del .env valide",
                              f"orbit db create {domain} rimette le credenziali nel .env" if problem else ""))

    if site.redis:
        from . import redis

        if site.uses_php and not os.path.isfile(f"/etc/php/{site.php}/mods-available/redis.ini"):
            out.append(_check(domain, "redis", FAIL, f"manca l'estensione redis di PHP {site.php}",
                              f"orbit php install {site.php}"))
        else:
            data = redis.info(site.redis_socket)
            out.append(_check(domain, "redis", OK if data else FAIL,
                              f"attivo, {data['used_memory_human']} usati su {site.redis_memory}, {redis.keys(data)} chiavi"
                              if data else f"non risponde su {site.redis_socket}",
                              "" if data else f"orbit logs {domain} redis, poi orbit restart {domain} redis"))

    # pacchetti, configurazione ed esposizione: l'ultimo risultato di orbit audit (il cron delle 4:00)
    from . import audit

    status, detail, hint = audit.check(audit.state().get(domain))
    out.append(_check(domain, "sicurezza", status, detail, hint.replace("<sito>", domain)))
    return out


def run() -> list[dict]:
    checks = server_checks()
    extra = orphans()
    checks.append(_check("server", "configurazioni orfane", WARN if extra else OK,
                         ", ".join(extra) if extra else "nessuna",
                         "di siti che non sono più in sites/: vanno tolte a mano" if extra else ""))
    programs = ops.supervisor_programs()
    for domain in list_domains():
        try:
            checks += site_checks(domain, programs)
        except SrvError as e:
            # un controllo che non riesce non deve nascondere gli altri siti
            checks.append(_check(domain, "controlli", FAIL, e.message, e.hint or ""))
    return checks
