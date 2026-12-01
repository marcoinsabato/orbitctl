"""orbit doctor: the checks of the server and the sites, read only. Runs on the server, as root.
Each check is ok, warning or error; an error means something does not work right now."""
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
from .config import SrvError, list_domains, load_server, load_site, read

OK, WARN, FAIL = "ok", "warning", "error"
# system files in /etc/cron.d, not a site's
SYSTEM_CRON = {"e2scrub_all", "php", "certbot", "sendmail", "sysstat", "popularity-contest", ".placeholder"}


def _check(scope: str, name: str, status: str, detail: str = "", hint: str = "") -> dict:
    return {"scope": scope, "name": name, "status": status, "detail": detail, "hint": hint}


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timed out")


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
    out.append(_check(S, "services", FAIL if down else OK,
                      f"stopped: {', '.join(down)}" if down else ", ".join(units),
                      "systemctl status <service>, then systemctl start <service>" if down else ""))

    r = _run(["nginx", "-t"])
    out.append(_check(S, "nginx -t", OK if r.returncode == 0 else FAIL, "" if r.returncode == 0 else _first_line(r)))
    for v in php:
        r = _run([f"php-fpm{v}", "-t"])
        out.append(_check(S, f"php-fpm{v} -t", OK if r.returncode == 0 else FAIL,
                          "" if r.returncode == 0 else _first_line(r)))

    r = _run(["fail2ban-client", "status", "sshd"])
    if r.returncode == 0:
        banned = re.search(r"Currently banned:\s*(\d+)", r.stdout)
        out.append(_check(S, "fail2ban sshd", OK, f"jail active, {banned.group(1) if banned else '?'} ips banned"))
    else:
        out.append(_check(S, "fail2ban sshd", FAIL, _first_line(r), "run bootstrap.sh again"))

    r = _run(["ufw", "status"])
    missing = [rule for rule in ("OpenSSH", "Nginx Full") if rule not in r.stdout]
    if "Status: active" not in r.stdout:
        out.append(_check(S, "firewall", FAIL, "ufw not active", "run bootstrap.sh again"))
    else:
        out.append(_check(S, "firewall", FAIL if missing else OK,
                          f"missing rules {', '.join(missing)}" if missing else "ufw active: 22, 80, 443",
                          "run bootstrap.sh again" if missing else ""))

    sshd = dict(line.split(None, 1) for line in _run(["sshd", "-T"]).stdout.splitlines() if " " in line)
    bad = []
    if sshd.get("passwordauthentication") != "no":
        bad.append("password login enabled")
    if sshd.get("permitrootlogin") not in ("without-password", "prohibit-password", "no"):
        bad.append(f"root with password ({sshd.get('permitrootlogin', '?')})")
    out.append(_check(S, "ssh", FAIL if bad else OK, ", ".join(bad) or "keys only, root only with a key",
                      "run bootstrap.sh again" if bad else ""))

    hidden = [u for u in [f"php{v}-fpm" for v in php] + ["supervisor", "cron"]
              if _run(["systemctl", "show", "-p", "ProtectProc", "--value", u]).stdout.strip() != "invisible"]
    out.append(_check(S, "/proc isolation", WARN if hidden else OK,
                      f"without ProtectProc=invisible: {', '.join(hidden)}" if hidden else "ProtectProc=invisible",
                      "orbit php install <version> for each one (puts the drop-in back)" if hidden else ""))

    from . import opcache, runtimes

    for v in php:
        if not runtimes.users("php", v):
            continue
        st = opcache.status(v)
        issues = opcache.problems(st) if st else []
        out.append(_check(S, f"opcache {v}", WARN if issues or not st else OK,
                          "; ".join(issues) + f" ({opcache.describe(st)})" if issues
                          else opcache.describe(st) if st else f"state not available from the www pool of PHP {v}",
                          f"orbit php install {v} puts orbit's settings back (docs/runtimes.md)" if issues
                          else "" if st else f"systemctl status php{v}-fpm"))

    node, python = runtimes.node_installed(), runtimes.python_installed()
    installed = ([f"PHP {v}" for v in php] + [f"Node {m}" for m in node] + [f"Python {m}" for m in python])
    unused = ([f"PHP {v}" for v in php if not runtimes.users("php", v)]
              + [f"Node {m}" for m in node if not runtimes.users("node", m)]
              + (["the system Node (NodeSource)"] if runtimes.node_list()["system"] and not runtimes.system_node_users() else [])
              + [f"Python {m}" for m in python if not runtimes.users("python", m) and not runtimes.venvs(m)])
    out.append(_check(S, "versions", WARN if unused else OK,
                      f"no site uses {', '.join(unused)}" if unused else ", ".join(installed),
                      "orbit php|node|python remove <version> (system for NodeSource): without --yes it shows what it removes"
                      if unused else ""))
    failed = [f"{kind}: {v['error']}" for kind, v in sorted(runtimes.state().items()) if v.get("error")]
    if failed or node or python:
        out.append(_check(S, "node/python updates", WARN if failed else OK,
                          "; ".join(failed) if failed else "every Monday at 4",
                          f"orbit node update, orbit python update; {runtimes.LOG}" if failed else ""))

    periodic = _run(["apt-config", "dump", "APT::Periodic::Unattended-Upgrade"]).stdout
    repo = runtimes.php_repository_problem() if php else None
    if '"1"' not in periodic:
        out.append(_check(S, "updates", WARN, "unattended-upgrades not fully configured", "run bootstrap.sh again"))
    elif repo:
        out.append(_check(S, "updates", WARN, repo, "orbit php repository"))
    else:
        out.append(_check(S, "updates", OK, "automatic, PHP too (packages.sury.org)", ""))

    if os.path.exists("/var/run/reboot-required"):
        out.append(_check(S, "reboot", WARN, "required by an update", "reboot when traffic is low"))

    disk = shutil.disk_usage("/")
    used = disk.used * 100 // disk.total
    out.append(_check(S, "disk", OK if used < 85 else WARN if used < 95 else FAIL, f"{used}% full",
                      "" if used < 85 else "orbit status; logs and backups in /root/backups"))
    mem = ops._meminfo()
    free = mem["MemAvailable"] * 100 // mem["MemTotal"]
    out.append(_check(S, "memory", OK if free >= 10 else WARN, f"{free}% free",
                      "" if free >= 10 else "orbit status: look at the processes"))
    out.append(_check(S, "swap", OK if mem["SwapTotal"] else WARN, "active" if mem["SwapTotal"] else "none",
                      "" if mem["SwapTotal"] else "run bootstrap.sh again"))

    # TIMEZONE in server.env: the crons and the logs follow it; without it, whatever the server has
    tz = _run(["timedatectl", "show", "-p", "Timezone", "--value"]).stdout.strip()
    wanted = load_server().get("TIMEZONE") or tz
    out.append(_check(S, "timezone", OK if tz == wanted else WARN, tz if tz == wanted else f"{tz}, server.env says {wanted}",
                      "" if tz == wanted else f"timedatectl set-timezone {wanted}"))

    if glob.glob("/etc/letsencrypt/live/*/fullchain.pem"):
        active = _active("certbot.timer")
        failed = _run(["systemctl", "is-failed", "--quiet", "certbot.service"]).returncode == 0
        if not active:
            out.append(_check(S, "certificate renewals", FAIL, "certbot.timer stopped",
                              "systemctl enable --now certbot.timer"))
        else:
            out.append(_check(S, "certificate renewals", WARN if failed else OK,
                              "the last renewal failed" if failed else "certbot.timer active",
                              "journalctl -u certbot -n 50; certbot renew --dry-run" if failed else ""))

    from . import db

    needed = any(load_site(d).db == "mysql" for d in list_domains())
    if db.installed():
        try:
            bind = db.query("select @@bind_address")[0][0]
            # with mysqlx = 0 the plugin is there but DISABLED, and @@mysqlx does not exist
            x = db.query("select plugin_status from information_schema.plugins where plugin_name = 'mysqlx'")
            x_on = bool(x) and x[0][0] == "ACTIVE"
            local = bind == "127.0.0.1" and not x_on
            out.append(_check(S, "mysql", OK if local else FAIL,
                              "active, only on 127.0.0.1" if local else f"bind_address {bind}, mysqlx {'on' if x_on else 'off'}",
                              "" if local else "templates/mysql.cnf missing: MYSQL=1 ./bootstrap.sh"))
        except SrvError as e:
            out.append(_check(S, "mysql", FAIL, e.message, "systemctl status mysql"))
    elif needed or shutil.which("mysqld"):
        out.append(_check(S, "mysql", FAIL, "not installed or stopped", "MYSQL=1 ./bootstrap.sh; systemctl status mysql"))

    from . import postgres

    if not postgres.installed() and any(load_site(d).db == "pgsql" for d in list_domains()):
        out.append(_check(S, "postgres", FAIL, "not installed, and a site has DB=pgsql", "orbit postgres install"))
    if postgres.installed():
        try:
            listen = postgres.query("show listen_addresses")[0][0]
            local = postgres.local_only(listen)
            out.append(_check(S, "postgres", OK if local else FAIL,
                              f"{postgres.version()}, active, only on localhost" if local else f"listen_addresses {listen}",
                              "" if local else "templates/postgres.conf missing or overridden: orbit postgres install"))
        except SrvError as e:
            out.append(_check(S, "postgres", FAIL, e.message, f"systemctl status {postgres.unit()}; tail -n 50 {postgres.log(postgres.cluster())}"))

    from . import redis

    if redis.installed():
        state = redis.system_state()
        ok = state == "masked"
        out.append(_check(S, "redis", OK if ok else WARN,
                          f"{redis.version()}, one Redis per site; the system one {state}",
                          "" if ok else "orbit redis install turns it off: every user can get into 127.0.0.1:6379"))
    elif any(load_site(d).redis for d in list_domains()):
        out.append(_check(S, "redis", FAIL, "not installed, and a site has REDIS=on", "orbit redis install"))

    from . import backup

    if not backup.configured():
        out.append(_check(S, "backup", WARN, "not configured", "from your computer: orbit backup init <repository> (docs/backup.md)"))
    else:
        cron = os.path.isfile(backup.CRON)
        out.append(_check(S, "backup", OK if cron else WARN, "restic, every night at 3:30" if cron else "the cron is missing",
                          "" if cron else "orbit backup init <repository>"))

    from . import monitor

    status, detail, hint = monitor.health()
    out.append(_check(S, "monitoring", status, detail, hint))

    from . import audit

    cron = os.path.isfile(audit.CRON)
    out.append(_check(S, "security checks", OK if cron else WARN,
                      "orbit audit every night at 4:00" if cron else "the cron is missing",
                      "" if cron else "orbit audit cron"))

    missing = [p for p in ("/etc/srv-server", "/usr/local/bin/orbit") if not os.path.exists(p)]
    marker = not missing
    out.append(_check(S, "orbit", OK if marker else WARN, "installed" if marker else f"missing {', '.join(missing)}",
                      "" if marker else "run bootstrap.sh again"))
    return out


def orphans() -> list[str]:
    """Configurations of sites no longer in sites/ (for example after a half-done removal)."""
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
    found += [f"user {u}" for u in sorted(site_users - users)]
    return sorted(found)


# --- sites -------------------------------------------------------------------

def _app_log(site) -> str:
    """The log to look at if the site does not answer (orbit logs <site> <type>)."""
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
        return [_check(domain, "created", WARN, f"user {site.user} does not exist", f"orbit site create {domain}")]

    try:
        changes = resources.plan(site)
        out.append(_check(domain, "configuration", WARN if changes else OK,
                          f"{len(changes)} differences from the committed one" if changes else "same as the committed one",
                          f"orbit plan {domain}, then orbit apply {domain}" if changes else ""))
    except SrvError as e:
        out.append(_check(domain, "configuration", FAIL, e.message, e.hint or ""))

    cert = ops._cert(site)
    if cert["type"] != "letsencrypt":
        out.append(_check(domain, "certificate", WARN, "self-signed", f"after the DNS switch: orbit cert {domain}"))
    else:
        days = cert["days"]
        out.append(_check(domain, "certificate", OK if days >= 20 else WARN if days >= 7 else FAIL,
                          f"expires on {cert['expires']} ({days} days)",
                          "" if days >= 20 else "automatic renewal is not working: certbot renew --dry-run"))

    if not site.workers and (site.file("supervisor.conf") or site.file("cron")):
        out.append(_check(domain, "programs", WARN, "off with WORKERS=off, the cron too",
                          f"when the site is only here: remove WORKERS=off from site.env, then orbit apply {domain}"))
    # Next.js's deploy.sh stops next start with fuser (psmisc, bootstrap.sh)
    if site.type == "nextjs" and not shutil.which("fuser"):
        out.append(_check(domain, "deploy", FAIL, "fuser is missing: the deploy does not restart Next.js",
                          "apt-get install psmisc, or run bootstrap.sh again"))
    mine = ops.site_programs(site, programs)
    stopped = [p["name"] for p in mine if p["state"] != "RUNNING"]
    if mine:
        out.append(_check(domain, "programs", FAIL if stopped else OK,
                          f"stopped: {', '.join(stopped)}" if stopped else f"{len(mine)} running" if len(mine) > 1 else "1 running",
                          f"orbit logs {domain} <program>, then orbit restart {domain}" if stopped else ""))

    # the deploy from GitHub gets in only with the restricted keys of the root-owned file (bootstrap.sh, 90-sites.conf)
    r = _run(["sshd", "-T", "-C", f"user={site.user},host=localhost,addr=127.0.0.1"])
    keys = next((line.split(None, 1)[1] for line in r.stdout.splitlines() if line.startswith("authorizedkeysfile ")), "?")
    ok = keys.startswith("/etc/ssh/authorized_keys/")
    out.append(_check(domain, "ssh keys", OK if ok else FAIL, keys,
                      "" if ok else "90-sites.conf is missing or the user is not in the sites group: bootstrap.sh, orbit apply"))

    r = _run(["curl", "-sk", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10",
              "--resolve", f"{domain}:443:127.0.0.1", f"https://{domain}/"])
    code = r.stdout.strip()
    ok = code.isdigit() and code != "000" and int(code) < 500
    out.append(_check(domain, "https response", OK if ok else FAIL, f"HTTP {code or '?'}",
                      "" if ok else f"orbit logs {domain} {_app_log(site)}; orbit logs {domain} nginx"))
    from . import backup

    if backup.configured():
        last = backup.last(site)
        if last is None:
            out.append(_check(domain, "backup", WARN, "never done", f"orbit backup run {domain}"))
        elif not last["ok"]:
            out.append(_check(domain, "backup", FAIL, f"the last one failed: {last['error']}", f"orbit backup run {domain}"))
        else:
            when = datetime.datetime.fromisoformat(last["at"])
            hours = (datetime.datetime.now(when.tzinfo) - when).total_seconds() / 3600
            out.append(_check(domain, "backup", OK if hours < 30 else WARN,
                              f"snapshot {last['snapshot']} from {hours:.0f} hours ago",
                              "" if hours < 30 else f"the nightly cron is not running: orbit backup run {domain}, /var/log/srv-backup.log"))

    # a static site has no .env; php and nextjs may not have one
    has_env = os.path.isfile(f"{site.app}/.env")
    if site.type == "laravel" and not has_env:
        out.append(_check(domain, ".env", FAIL, "missing", f"orbit site migrate {domain}, or orbit env set"))
    elif has_env and site.db:
        from . import db, postgres

        pg = site.db == "pgsql"
        if pg and site.uses_php and not os.path.isfile(f"/etc/php/{site.php}/mods-available/pgsql.ini"):
            out.append(_check(domain, "database", FAIL, f"PHP {site.php}'s pgsql extension is missing",
                              f"orbit php install {site.php}"))
        elif not (postgres.installed() and postgres.active() if pg else db.installed()):
            out.append(_check(domain, "database", FAIL, f"{site.db_label} is not there or is stopped",
                              "orbit postgres install" if pg else "MYSQL=1 ./bootstrap.sh"))
        elif not any(r["name"] == site.db_name and r["engine"] == site.db for r in db.databases()):
            out.append(_check(domain, "database", FAIL, f"{site.db_name} does not exist", f"orbit db create {domain}"))
        else:
            problem = db.check_env(site)
            out.append(_check(domain, "database", FAIL if problem else OK,
                              problem or f"{site.db_label} {site.db_name}, {db.tables(site)} tables; .env credentials valid",
                              f"orbit db create {domain} puts the credentials back in the .env" if problem else ""))

    if site.redis:
        from . import redis

        if site.uses_php and not os.path.isfile(f"/etc/php/{site.php}/mods-available/redis.ini"):
            out.append(_check(domain, "redis", FAIL, f"PHP {site.php}'s redis extension is missing",
                              f"orbit php install {site.php}"))
        else:
            data = redis.info(site.redis_socket)
            out.append(_check(domain, "redis", OK if data else FAIL,
                              f"active, {data['used_memory_human']} used of {site.redis_memory}, {redis.keys(data)} keys"
                              if data else f"does not answer on {site.redis_socket}",
                              "" if data else f"orbit logs {domain} redis, then orbit restart {domain} redis"))

    # packages, configuration and exposure: the latest result of orbit audit (the 4:00 cron)
    from . import audit

    status, detail, hint = audit.check(audit.state().get(domain))
    out.append(_check(domain, "security", status, detail, hint.replace("<site>", domain)))
    return out


def run() -> list[dict]:
    checks = server_checks()
    extra = orphans()
    checks.append(_check("server", "orphan configurations", WARN if extra else OK,
                         ", ".join(extra) if extra else "none",
                         "from sites no longer in sites/: remove them by hand" if extra else ""))
    programs = ops.supervisor_programs()
    for domain in list_domains():
        try:
            checks += site_checks(domain, programs)
        except SrvError as e:
            # a failing check must not hide the other sites
            checks.append(_check(domain, "checks", FAIL, e.message, e.hint or ""))
    return checks
