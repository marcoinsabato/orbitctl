"""orbit's commands. From your computer it ships the project and forwards to the server; on the server it runs them."""
from __future__ import annotations

import argparse
import datetime
import getpass
import json
import os
import sys

from . import remote
from .config import TYPES, SrvError, list_domains, load_server, load_site

SERVER_MARKER = "/etc/srv-server"

USAGE = """orbit: the server and its sites, managed from files in git

terminal dashboard, from your computer:
  ui                      mission control: server and site status, commands on one key (Textual: orbitctl[ui])

commands that read:
  status                  load, memory, disk, stopped services, programs
  doctor                  checks of the server and the sites: ok, warning, error
  sites                   sites: PHP, certificate, programs, latest deploy and apply
  plan <site>|--all       what apply would change, without touching anything
  logs <site> [type]      without a type: the list of the site's logs
  env keys <site>         the names of the .env variables, without values
  db list                 the MySQL and PostgreSQL databases: size, tables, site
  old sites               the sites on the old server (Ploi): user, PHP, DB, workers, crons
  old show <site>         the same for one site, in detail

commands that change things:
  apply <site>|--all      applies the committed configuration
  deploy <site>           runs the site's deploy
  deploy --repo <name>    every site of that repository, one after the other; stops at the first failure
  cert <site>             Let's Encrypt certificate (after the DNS switch)
  restart <site> [what]   the site's programs under supervisor (all but redis, or one), or php
  env set <site> KEY      the value from stdin (or asked without echo)
  env unset <site> KEY --yes
  env copy <site> <new> [--except KEY...]   <site>'s .env as <new>'s first, on the server
  artisan <site> -- ...   php artisan as the site's user

the .env as a local file, outside git:
  env pull <site>               downloads the .env to sites/<site>/.env
  env push <site>               shows what changes (names only), asks and sends it back; --rm removes the local copy

site backups with restic (docs/backup.md):
  backup init <repository>      configures the storage (keys asked without echo) and the nightly cron
  backup run <site>|--all       backup now: .env, database, storage/app
  backup list <site>            the site's snapshots
  backup restore <site> --yes   restores the data of a snapshot (--snapshot ID, default the latest)
  backup check                  checks the repository's integrity
  backup status                 repository, schedule, retention (no keys or passwords)

PHP, Node and Python versions, one per site in site.env (docs/runtimes.md):
  php list                      the installed versions and the sites using them
  php install <version>         one more version (8.3), with bootstrap.sh's packages
  php remove <version> --yes    removes it, if no site uses it; without --yes shows what it removes
  php repository                PHP from packages.sury.org (in place of the old Launchpad PPA), in the automatic updates
  node list|install|remove      the same for Node (major version: 22), in /opt/node;
                                remove system removes NodeSource's Node
  node update                   each Node to the latest patch (a cron does it, on Mondays)
  python list|install|remove    the same for Python (3.12), with uv, in /opt/python
  python update                 uv and each Python to the latest patch (a cron does it, on Mondays)

Redis, one per site with REDIS=on in site.env (docs/redis.md):
  redis list                    the sites' Redis: active, memory, keys
  redis install                 the redis-server package; the system Redis stays off

PostgreSQL, only on localhost (docs/postgres.md):
  postgres list                 version, state and databases: size, owner
  postgres install              PostgreSQL (POSTGRES_VERSION in server.env) with orbit's settings (templates/postgres.conf)

site security, by kind of project:
  audit run <site>|--all        packages (lockfiles and the OSV database), Laravel configuration, exposed files
  audit show [site]             the latest result, without running the checks again
  audit cron                    the check every night at 4:00; critical problems arrive through monitor

server security:
  security show                 firewall, fail2ban, ssh, keys, logins, pending updates
  security unban <ip>           unblocks an IP banned by fail2ban
  reboot --yes                  reboots the server (in 5 seconds)

the server's services and crons:
  service list                  nginx, PHP-FPM, MySQL, PostgreSQL, supervisor, cron, fail2ban, ssh and the sites' workers
  service reload|restart <name> after the configuration test (nginx -t, php-fpm -t); ssh reload only
  service logs <name> [-n] [-f] the service's journal
  cron list                     the crons of the sites, of orbit and of the system: plain schedule, next and last run
  cron run <id>                 a cron now, as its user (id from cron list: file:line)

alerts on your phone with ntfy, from the server's cron every 5 minutes (docs/monitor.md):
  monitor init                  ntfy address (asked without echo, or a new one), test and cron
  monitor status                last run and open problems
  monitor test                  sends a test notification
  monitor run                   one run now: doctor's checks and the alerts

databases of the sites with DB=mysql or DB=pgsql (docs/db.md):
  db create <site>              database and user; the credentials go into the .env
  db dump <site> -o <file>      compressed dump into a local file
  db import <site> <file> --yes replaces the data with a dump (.sql or .sql.gz)
  db shell <site>               mysql or psql client with the site's user
  db password <site> --yes      new password, in the database and in the .env
  db drop <site> --yes          backup, then database and user removed

the sites' DNS through the provider's API (DNS_PROVIDER in server.env: ovh), from your computer (docs/dns.md):
  dns init [provider]           the provider's API keys (asked without echo), saved only on your computer
  dns show <site>               records at the provider and what the DNS answers, for domain and aliases
  dns ttl <site> <seconds>      ttl of the records: 300 a few hours before switch
  dns switch <site> [--from IP] the A records from the old server (OLD_HOST) to this one, with confirmation;
                                then orbit cert
  dns list [zone|name]          the account's zones, or the records of a zone (or of a name)
  dns add <name> <type> <value>    a new record (--ttl N); full name: www.example.com, example.com
  dns set <name> <type> <value>    changes the value of an existing record (--ttl N, --id if more than one)
  dns rm <name> <type> [value]     removes a record (--id if more than one)

a new site (docs/site.md):
  site new <site> [--type T]    creates sites/<site>/ here, without touching the servers; types: laravel (default),
                                php, static, nextjs. --from-old: the values from the old server
  site create <site>            user, deploy key on GitHub, clone, apply
  site migrate <site>           .env, database, storage/app and MIGRATE_PATHS from the old server
  site remove <site> --yes      removes the site from the server; --purge also user and home
"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="orbit", description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", metavar="<command>")

    sub.add_parser("ui", help="terminal dashboard")
    s = sub.add_parser("status", help="server status")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("doctor", help="checks of the server and the sites")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("sites", help="status of the sites")
    s.add_argument("--json", action="store_true")
    for name in ("plan", "apply"):
        s = sub.add_parser(name, help=f"{name} of one site or all")
        s.add_argument("site", nargs="?")
        s.add_argument("--all", action="store_true")
        if name == "plan":
            s.add_argument("--json", action="store_true")
    s = sub.add_parser("deploy", help="deploy of a site, or of every site of a repository (--repo)")
    s.add_argument("site", nargs="?")
    s.add_argument("--repo", help="every site with this REPO (URL, owner/name or name), one after the other")
    s.add_argument("--branch", default="main", help="with --repo: only the sites on this BRANCH (default main)")
    s.add_argument("--first", nargs="+", default=[], metavar="SITE", help="with --repo: these sites first, in order")
    s.add_argument("--check", default="/", metavar="PATH",
                   help="with --repo: after each deploy GET https://<site><PATH> must answer below 400 (default /)")
    s = sub.add_parser("cert", help="Let's Encrypt certificate of a site")
    s.add_argument("site")
    s = sub.add_parser("logs", help="logs of a site")
    s.add_argument("site")
    s.add_argument("kind", nargs="?")
    s.add_argument("-n", type=int, default=100, dest="lines")
    s.add_argument("-f", action="store_true", dest="follow")
    s = sub.add_parser("restart", help="restart of a site's programs")
    s.add_argument("site")
    s.add_argument("what", nargs="?")
    s = sub.add_parser("artisan", help="php artisan as the site's user")
    s.add_argument("site")
    s.add_argument("args", nargs=argparse.REMAINDER)

    env = sub.add_parser("env", help="a site's .env").add_subparsers(
        dest="env_command", metavar="<keys|set|unset|copy|pull|push>")
    s = env.add_parser("keys")
    s.add_argument("site")
    s.add_argument("--json", action="store_true")
    s = env.add_parser("set")
    s.add_argument("site")
    s.add_argument("key")
    s = env.add_parser("unset")
    s.add_argument("site")
    s.add_argument("key")
    s.add_argument("--yes", action="store_true")
    s = env.add_parser("copy")
    s.add_argument("site", help="the site whose .env is copied")
    s.add_argument("to", help="the new site, without a .env yet")
    s.add_argument("--except", dest="blank", nargs="+", default=[], metavar="KEY",
                   help="keys left empty in the copy: the new site's own values")
    s = env.add_parser("pull")
    s.add_argument("site")
    s.add_argument("--force", action="store_true")
    s = env.add_parser("push")
    s.add_argument("site")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--rm", action="store_true")
    # on the server, for pull and push: the .env on stdout, the new .env from stdin
    s = env.add_parser("read")
    s.add_argument("site")
    s = env.add_parser("write")
    s.add_argument("site")
    first = s.add_mutually_exclusive_group(required=True)
    first.add_argument("--base")
    first.add_argument("--new", action="store_true", help="the site's first .env: only if the server has none")
    s.add_argument("--check", action="store_true")

    dnsp = sub.add_parser("dns", help="the sites' DNS at the provider").add_subparsers(
        dest="dns_command", metavar="<init|show|ttl|switch|list|add|set|rm>")
    s = dnsp.add_parser("init")
    s.add_argument("provider", nargs="?")
    s = dnsp.add_parser("show")
    s.add_argument("site")
    s.add_argument("--json", action="store_true")
    s = dnsp.add_parser("ttl")
    s.add_argument("site")
    s.add_argument("seconds", type=int)
    s.add_argument("--yes", action="store_true")
    s = dnsp.add_parser("switch")
    s.add_argument("site")
    s.add_argument("--from", dest="from_ip", help="the address the records point to now (default: OLD_HOST)")
    s.add_argument("--yes", action="store_true")
    s = dnsp.add_parser("list")
    s.add_argument("zone", nargs="?")
    s.add_argument("--json", action="store_true")
    for name in ("add", "set", "rm"):
        s = dnsp.add_parser(name)
        s.add_argument("name")
        s.add_argument("type")
        s.add_argument("value", nargs="?" if name == "rm" else None)
        if name != "rm":
            s.add_argument("--ttl", type=int)
        if name != "add":
            s.add_argument("--id", dest="record_id")
        s.add_argument("--yes", action="store_true")

    dbp = sub.add_parser("db", help="the sites' databases (MySQL, PostgreSQL)").add_subparsers(
        dest="db_command", metavar="<list|create|dump|import|shell|password|drop>")
    s = dbp.add_parser("list")
    s.add_argument("--json", action="store_true")
    for name in ("create", "shell"):
        dbp.add_parser(name).add_argument("site")
    s = dbp.add_parser("dump")
    s.add_argument("site")
    s.add_argument("-o", dest="output")
    s = dbp.add_parser("import")
    s.add_argument("site")
    s.add_argument("file")
    s.add_argument("--yes", action="store_true")
    for name in ("password", "drop"):
        s = dbp.add_parser(name)
        s.add_argument("site")
        s.add_argument("--yes", action="store_true")

    bk = sub.add_parser("backup", help="site backups (restic)").add_subparsers(
        dest="backup_command", metavar="<init|run|list|restore|check|status>")
    bk.add_parser("status").add_argument("--json", action="store_true")
    bk.add_parser("init").add_argument("repository")
    s = bk.add_parser("run")
    s.add_argument("site", nargs="?")
    s.add_argument("--all", action="store_true")
    s = bk.add_parser("list")
    s.add_argument("site")
    s.add_argument("--json", action="store_true")
    s = bk.add_parser("restore")
    s.add_argument("site")
    s.add_argument("--snapshot", default="latest")
    s.add_argument("--yes", action="store_true")
    bk.add_parser("check")

    for name, example in (("php", "8.4"), ("node", "22"), ("python", "3.12")):
        rt = sub.add_parser(name, help=f"{name} versions").add_subparsers(
            dest=f"{name}_command", metavar="<list|install|remove" + ("|repository" if name == "php" else "|update") + ">")
        rt.add_parser("list").add_argument("--json", action="store_true")
        rt.add_parser("install").add_argument("version", metavar=example)
        s = rt.add_parser("remove")
        s.add_argument("version", metavar=example)
        s.add_argument("--yes", action="store_true")
        if name != "php":
            rt.add_parser("update")
        else:
            rt.add_parser("repository")

    rd = sub.add_parser("redis", help="the sites' Redis").add_subparsers(dest="redis_command", metavar="<list|install>")
    rd.add_parser("list").add_argument("--json", action="store_true")
    rd.add_parser("install")

    pg = sub.add_parser("postgres", help="PostgreSQL").add_subparsers(dest="postgres_command", metavar="<list|install>")
    pg.add_parser("list").add_argument("--json", action="store_true")
    pg.add_parser("install")

    au = sub.add_parser("audit", help="site security: packages, configuration, exposure").add_subparsers(
        dest="audit_command", metavar="<run|show|cron>")
    s = au.add_parser("run")
    s.add_argument("site", nargs="?")
    s.add_argument("--all", action="store_true")
    s = au.add_parser("show")
    s.add_argument("site", nargs="?")
    s.add_argument("--json", action="store_true")
    au.add_parser("cron")

    sec = sub.add_parser("security", help="server security").add_subparsers(
        dest="security_command", metavar="<show|unban>")
    sec.add_parser("show").add_argument("--json", action="store_true")
    sec.add_parser("unban").add_argument("ip")
    sub.add_parser("reboot", help="server reboot").add_argument("--yes", action="store_true")

    svc = sub.add_parser("service", help="the server's services").add_subparsers(
        dest="service_command", metavar="<list|reload|restart|logs>")
    svc.add_parser("list").add_argument("--json", action="store_true")
    for name in ("reload", "restart"):
        svc.add_parser(name).add_argument("name")
    s = svc.add_parser("logs")
    s.add_argument("name")
    s.add_argument("-n", type=int, default=100, dest="lines")
    s.add_argument("-f", action="store_true", dest="follow")

    cr = sub.add_parser("cron", help="the server's crons").add_subparsers(dest="cron_command", metavar="<list|run>")
    cr.add_parser("list").add_argument("--json", action="store_true")
    cr.add_parser("run").add_argument("id")

    mon = sub.add_parser("monitor", help="alerts with ntfy").add_subparsers(
        dest="monitor_command", metavar="<init|status|test|run>")
    for name in ("init", "test", "run"):
        mon.add_parser(name)
    mon.add_parser("status").add_argument("--json", action="store_true")

    old = sub.add_parser("old", help="the old server (Ploi)").add_subparsers(dest="old_command", metavar="<sites|show>")
    s = old.add_parser("sites")
    s.add_argument("--json", action="store_true")
    s = old.add_parser("show")
    s.add_argument("site")
    s.add_argument("--json", action="store_true")

    site = sub.add_parser("site", help="create and migrate a site").add_subparsers(
        dest="site_command", metavar="<new|create|migrate|remove>")
    s = site.add_parser("new")
    s.add_argument("site")
    s.add_argument("--type", default="laravel", choices=TYPES, dest="kind")
    s.add_argument("--webroot", help="php and static: nginx's root inside the site folder, for example dist")
    s.add_argument("--port", help="nextjs: the local port of next start (default: the first free one from 3000)")
    s.add_argument("--from-old", action="store_true", dest="from_old")
    s.add_argument("--user")
    s.add_argument("--php")
    s.add_argument("--repo")
    s.add_argument("--branch")
    s.add_argument("--aliases")
    s.add_argument("--npm", action="store_true")
    s.add_argument("--ssr", action="store_true")
    s.add_argument("--storage-link", action="store_true", dest="storage_link")
    s.add_argument("--cert-email", dest="cert_email")
    s.add_argument("--db", choices=["mysql", "pgsql"])
    s = site.add_parser("create")
    s.add_argument("site")
    s.add_argument("--prepare", action="store_true", help=argparse.SUPPRESS)
    s = site.add_parser("migrate")
    s.add_argument("site")
    s.add_argument("--from", dest="from_user")
    s.add_argument("--overwrite", action="store_true")
    s.add_argument("--down", action="store_true")
    s = site.add_parser("remove")
    s.add_argument("site")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--purge", action="store_true")
    # on the server: receives migrate's data from stdin
    s = site.add_parser("receive")
    s.add_argument("site")
    s.add_argument("--old-home", dest="old_home")
    s.add_argument("--overwrite", action="store_true")
    s.add_argument("--check", action="store_true")
    return p


def _domains(a) -> list[str]:
    if a.all:
        return list_domains()
    if not a.site:
        raise SrvError("give a site or --all", f"sites: {', '.join(list_domains())}")
    return [a.site]


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _when(iso: str) -> str:
    return datetime.datetime.fromisoformat(iso).astimezone().strftime("%d/%m/%Y %H:%M")


def _size(n: int) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)


# --- on your computer ----------------------------------------------------------------

def _require_committed() -> None:
    dirty = remote.uncommitted()
    if dirty:
        raise SrvError("uncommitted changes: apply only applies what is committed\n  " + "\n  ".join(dirty),
                       "orbit plan to see them, then git commit")


def _old_line(s: dict) -> str:
    extra = []
    if s["programs"]:
        n = len(s["programs"])
        extra.append(f"{n} programs" if n > 1 else "1 program")
    if s["cron"]:
        extra.append(f"{len(s['cron'])} cron")
    if s.get("nginx_extra") or s.get("nginx_includes"):
        extra.append("custom nginx")
    redis = [k for k, v in s.get("drivers", {}).items() if v == "redis"]
    if redis:
        extra.append(f"redis ({', '.join(redis)})")
    return f"{s['domain']:<32} {s['user']:<28} php {s['php']:<4} db {s['db']:<7} {', '.join(extra)}"


def _dns(a) -> int:
    from . import dns, old

    if a.dns_command == "init":
        if not sys.stdin.isatty():
            raise SrvError("dns init asks for the keys on the terminal")
        name = (a.provider or dns.provider_name()).lower()
        if name not in dns.PROVIDERS:
            raise SrvError(f"unknown DNS provider: {name}", f"one of {', '.join(dns.PROVIDERS)}")
        cls = dns.PROVIDERS[name]
        print(cls.KEYS_HELP)
        keys = {k: getpass.getpass(f"{k}: ").strip() for k in cls.KEYS}
        zones = dns.init(name, keys)
        print(f"keys saved in {dns.config_path(name)}; visible zones: {', '.join(zones) or 'none'}")
        if not load_server().get("DNS_PROVIDER"):
            print(f"add DNS_PROVIDER={name} to server.env")
        return 0
    if a.dns_command == "list":
        data = dns.zone_list(a.zone) if a.zone else dns.zones()
        if a.json:
            _print_json(data)
        elif not a.zone:
            print("\n".join(data) or "no zones")
        else:
            print("\n".join(dns.line(r) for r in data) or "no records")
        return 0
    if a.dns_command == "add":
        return dns.add(a.name, a.type, a.value, a.ttl, a.yes)
    if a.dns_command == "set":
        return dns.set_record(a.name, a.type, a.value, a.ttl, a.record_id, a.yes)
    if a.dns_command == "rm":
        return dns.rm(a.name, a.type, a.value, a.record_id, a.yes)
    site = load_site(a.site)
    if a.dns_command == "show":
        data = dns.show(site)
        if a.json:
            _print_json(data)
            return 0
        for r in data["records"]:
            if r["zone"] is None:
                print(f"{r['name']:<36} not on this {dns.label()} account")
            else:
                print(f"{r['name']:<36} {r['type']:<5} {r['target']:<20} {dns._ttl(r)}")
        env = load_server()
        server, previous = env["HOST"], env.get("OLD_HOST")
        for name, res in data["resolve"].items():
            state = "this server" if res["public"] == [server] else "old server" \
                if previous and res["public"] == [previous] else ", ".join(res["public"]) or "does not resolve"
            if not res["public_server"]:
                state = "none reachable"
            print(f"  {name}: nameserver {', '.join(res['authoritative']) or '-'}; "
                  f"public resolver ({res['public_server'] or '-'}) {state}")
        return 0
    if a.dns_command == "ttl":
        return dns.ttl(site, a.seconds, a.yes)
    if not a.from_ip and not load_server().get("OLD_HOST"):
        raise SrvError("which address do the records point to now?", "orbit dns switch <site> --from <ip>, or OLD_HOST in server.env")
    return dns.switch(site, a.from_ip or old.server()["HOST"], load_server()["HOST"], a.yes)


def _mac(a) -> int:
    from . import envfile, old
    from . import site as sitecmd

    if a.command == "dns":
        return _dns(a)

    if a.command == "deploy":
        return _release(a)

    if a.command == "env":
        load_site(a.site)
        if a.env_command == "pull":
            path = envfile.pull(a.site, a.force)
            print(f"{os.path.relpath(path)}: edit it, then orbit env push {a.site}")
            return 0
        return envfile.push(a.site, a.yes, a.rm)

    if a.command == "old" and a.old_command == "sites":
        data = old.inspect()
        if a.json:
            _print_json(data)
        else:
            print("\n".join(_old_line(s) for s in data))
        return 0

    if a.command == "old" and a.old_command == "show":
        s = old.find(a.site)
        if a.json:
            _print_json(s)
            return 0
        print(_old_line(s))
        print(f"  folder      {s['app']}")
        print(f"  alias       {' '.join(s['aliases']) or '-'}")
        print(f"  repository  {s['repo'] or '-'} ({s['branch'] or '-'})")
        sqlite = ", ".join(f"{d['file']} ({_size(d['size'])})" for d in s["sqlite"])
        print(f"  data        .env {'yes' if s['has_env'] else 'missing'}; sqlite {sqlite or '-'}; storage/app {_size(s['storage_app_size'])}")
        print(f"  frontend    package.json {'yes' if s['package_json'] else 'no'}; ssr {'yes' if s['ssr'] else 'no'}")
        d = s.get("drivers", {})
        print(f"  driver      queue {d.get('queue') or '-'}, cache {d.get('cache') or '-'}, session {d.get('session') or '-'}")
        for p in s["programs"]:
            print(f"  program     {p['name']} (x{p['numprocs']}): {p['command']}")
        for line in s["cron"]:
            print(f"  cron        {line}")
        for line in s.get("nginx_extra", []):
            print(f"  nginx       {line}")
        for path in s.get("nginx_includes", []):
            print(f"  nginx       include {path}")
        return 0

    if a.site_command == "new":
        r = sitecmd.new(a.site, from_old=a.from_old, user=a.user, php=a.php, repo=a.repo, branch=a.branch,
                        aliases=a.aliases, npm=a.npm, ssr=a.ssr, cert_email=a.cert_email, db=a.db,
                        storage_link=a.storage_link, kind=a.kind, webroot=a.webroot, port=a.port)
        v = r["values"]
        print(f"{r['dir']}/: {', '.join(r['files'])}")
        print(f"  type {v['TYPE']}, user {v['SITE_USER']}, php {v['PHP'] or '-'}, aliases {v['ALIASES'] or '-'}")
        print(f"  repository {v['REPO']} ({v['BRANCH']})")
        for n in r["notes"]:
            print(f"  warning: {n}")
        print(f"\nCheck the files, then:\n  git add {r['dir']} && git commit -m \"feat: {a.site}\"\n  orbit site create {a.site}")
        return 0

    if a.site_command == "migrate":
        if a.down and load_site(a.site).type != "laravel":
            raise SrvError("--down puts the site in maintenance mode with artisan down: only for laravel sites",
                           "turn the old site off by hand, then orbit site migrate without --down")
        load_site(a.site)
        _require_committed()
        return sitecmd.migrate(a.site, a.from_user, a.overwrite, a.down)

    if a.site_command == "create":
        load_site(a.site)
        _require_committed()
        return sitecmd.create(a.site)

    if a.site_command == "remove":
        return sitecmd.remove(a.site, a.yes, a.purge)
    raise SrvError("incomplete command", "orbit --help")

def _forward(a, argv: list[str]) -> int:
    # configuration errors at once, before connecting
    if a.command in ("plan", "apply"):
        for domain in _domains(a):
            load_site(domain)
    elif getattr(a, "site", None):
        load_site(a.site)
    if a.command == "env" and a.env_command == "copy":
        load_site(a.to)
    if a.command in ("apply", "cert"):  # cert ends with an apply
        _require_committed()
    server = load_server()
    stdin = None
    if a.command == "env" and a.env_command == "set":
        value = getpass.getpass(f"{a.key}: ") if sys.stdin.isatty() else sys.stdin.read().rstrip("\n")
        stdin = value.encode()
    if a.command == "backup" and a.backup_command == "run" and (a.all or a.site):
        for domain in _domains(a):
            load_site(domain)
    if a.command == "backup" and a.backup_command == "init":
        stdin = json.dumps(_backup_secrets()).encode()
    if a.command == "monitor" and a.monitor_command == "init":
        stdin = json.dumps({"url": _monitor_url()}).encode()
    if a.command == "db" and a.db_command == "dump":
        return _dump(server, a)
    if a.command == "db" and a.db_command == "import":
        if not a.yes:
            raise SrvError(f"db import replaces the data of {a.site}'s database", "add --yes to confirm")
        if not os.path.isfile(a.file):
            raise SrvError(f"file {a.file} does not exist")
        remote.ship(server)
        with open(a.file, "rb") as f:
            return remote.run(server, ["db", "import", a.site, "-", "--yes"], stdin_file=f)
    remote.ship(server)
    tty = ((a.command == "logs" and a.follow and sys.stdout.isatty()) or (a.command == "db" and a.db_command == "shell")
           or (a.command == "service" and a.service_command == "logs" and a.follow and sys.stdout.isatty()))
    return remote.run(server, argv, tty=tty, stdin=stdin)


def _release(a) -> int:
    from . import release

    domains = release.sites(a.repo, a.branch, a.first)
    print(f"{a.repo} ({a.branch}): {', '.join(domains)}")
    server = load_server()
    remote.ship(server)

    def deploy(domain: str) -> int:
        print(f"\n--- {domain}", flush=True)
        return remote.run(server, ["deploy", domain])

    done = release.run(domains, a.check, deploy)
    print()
    if done["updated"]:
        print(f"updated: {', '.join(done['updated'])}")
    if not done["failed"]:
        return 0
    print(f"failed: {done['failed']}: {done['reason']} (state not known: orbit logs {done['failed']})")
    if done["not_reached"]:
        print(f"still on the previous release: {', '.join(done['not_reached'])}")
    return 1


def _monitor_url() -> str:
    from . import monitor

    if not sys.stdin.isatty():
        raise SrvError("monitor init asks for the ntfy address on the terminal", "run it yourself, not from a script")
    url = getpass.getpass("ntfy address (enter to create a new one on ntfy.sh): ").strip()
    if not url:
        import secrets

        topic = "srv-" + secrets.token_urlsafe(18).replace("_", "-")
        url = f"https://ntfy.sh/{topic}"
        print(f"Nell'app ntfy: + → topic {topic} (server ntfy.sh).")
        print("Save it in your password manager: whoever knows the topic reads the alerts.")
        input("Subscribe, then press enter to send the test... ")
    if not monitor.valid_url(url):
        raise SrvError("invalid ntfy address", "for example https://ntfy.sh/<topic>")
    return url


def _monitor(a) -> int:
    from . import monitor

    if a.monitor_command == "init":
        monitor.init(json.loads(sys.stdin.read())["url"])
        print(f"test notification sent; checks every {monitor.EVERY} minutes from the cron ({monitor.CRON})")
        return 0
    if a.monitor_command == "test":
        monitor.test()
        print("test notification sent")
        return 0
    if a.monitor_command == "run":
        for m in monitor.run():
            print(f"{datetime.datetime.now():%Y-%m-%d %H:%M} sent: {m['title']}")
        return 0
    if a.monitor_command == "status":
        data = monitor.status()
        if a.json:
            _print_json(data)
            return 0
        if not data["configured"]:
            print("monitoring not configured: from your computer, orbit monitor init")
            return 0
        print(f"ntfy, every {data['every_minutes']} minutes" + ("" if data["cron"] else " (the cron is missing)"))
        print(f"last run     {_when(data['last_run']) if data['last_run'] else 'never'}")
        if data["last_error"]:
            print(f"error        {data['last_error']}")
        if not data["problems"]:
            print("problems     none")
        for p in data["problems"]:
            state = f"notified {_when(p['notified'])}" if p["notified"] else "waiting for confirmation"
            print(f"  {p['status']:<7} {p['scope']} {p['name']}: {p['detail']} ({state})")
        return 0
    raise SrvError("incomplete command", "orbit monitor --help")


def _sites(names: list[str]) -> str:
    return ", ".join(names) if names else "no site"


def _runtime(a) -> int:
    from . import runtimes

    kind = a.command
    cmd = getattr(a, f"{kind}_command")
    label = {"php": "PHP", "node": "Node", "python": "Python"}[kind]

    if cmd == "list":
        data = {"php": runtimes.php_list, "node": runtimes.node_list, "python": runtimes.python_list}[kind]()
        if a.json:
            _print_json(data)
            return 0
        if kind == "php":
            from . import opcache

            for v in data:
                print(f"PHP {v['version']:<6} {_sites(v['sites'])}" + ("  (php on the command line)" if v["cli"] else ""))
                if v.get("opcache"):
                    print(f"           opcache: {opcache.describe(v['opcache'])}")
        elif kind == "node":
            for v in data["versions"]:
                print(f"Node {v['major']:<4} {v['version']:<9} {_sites(v['sites'])}")
            if data["system"]:
                print(f"System Node {data['system']} (nodesource, /usr/bin/node): the sites without NODE in site.env")
            if not data["versions"] and not data["system"]:
                print("no Node: orbit node install 22")
        else:
            print(f"uv {data['uv']}" if data["uv"] else "uv not installed: it comes with orbit python install <version>")
            for v in data["versions"]:
                envs = f"; environments: {', '.join(v['venvs'])}" if v["venvs"] else ""
                print(f"Python {v['version']:<5} {v['patch']:<8} {_sites(v['sites'])}{envs}")
        return 0

    if cmd == "repository":
        changes = runtimes.php_repository()
        for c in changes:
            print(f"  {c}")
        print("PHP from packages.sury.org, updated by unattended-upgrades" +("" if changes else ": already so"))
        return 0

    if cmd == "install":
        if kind == "php":
            done = "installed" if runtimes.php_install(a.version) else "already there: packages and settings checked"
            print(f"PHP {a.version} {done}")
        elif kind == "node":
            before, after = runtimes.node_install(a.version)
            print(f"Node {a.version}: " + (f"already at the latest version, {after}" if before == after
                                           else f"{before} → {after}" if before else f"{after} installed in {runtimes.NODE_DIR}/{a.version}"))
        else:
            new, patch = runtimes.python_install(a.version)
            print(f"Python {a.version}: {patch} " + ("installed in " + runtimes.PYTHON_DIR if new else "(already there)"))
        print(f"To use it: {kind.upper()}={a.version} in sites/<site>/site.env, commit, orbit apply <site>")
        return 0

    if cmd == "remove":
        fn = {"php": runtimes.php_remove, "node": runtimes.node_remove, "python": runtimes.python_remove}[kind]
        r = fn(a.version, a.yes)
        what = {"php": lambda: f"the packages {' '.join(r['packages'])}",
                "node": lambda: (f"Node {r['version']} ({r['path']})" if r["major"] != "system" else
                                 "the system Node " + (r["version"] or "") + ": " + ", ".join(
                                     ([f"the {r['package']} package"] if r["package"] else []) + r["files"]
                                     + ["NodeSource's line from the automatic updates"])),
                "python": lambda: f"Python {r['patch']} from {runtimes.PYTHON_DIR}"}[kind]()
        if not r["done"]:
            name = "the system Node" if a.version == "system" else f"{label} {a.version}"
            print(f"{name}: no site uses it. orbit {kind} remove {a.version} --yes removes {what}")
            return 0
        print(f"removed {what}" if a.version == "system" else f"{label} {a.version} removed: {what}")
        return 0

    if cmd == "update":
        if kind == "node":
            done = runtimes.node_update()
            for major, before, after in done:
                print(f"Node {major}: {before} → {after}" if before != after else f"Node {major}: {after}, already up to date")
            if not done:
                print("no Node in /opt/node")
            return 0
        r = runtimes.python_update()
        if r["uv"] is None:
            print("uv not installed: nothing to update")
            return 0
        print(f"uv: {r['uv'][0]} → {r['uv'][1]}" if r["uv"][0] != r["uv"][1] else f"uv {r['uv'][1]}, already up to date")
        for minor, (before, after) in r["python"].items():
            print(f"Python {minor}: {before} → {after}" if before != after else f"Python {minor}: {after}, already up to date")
        return 0
    raise SrvError("incomplete command", f"orbit {kind} --help")


def _backup_secrets() -> dict:
    if not sys.stdin.isatty():
        raise SrvError("backup init asks for the keys on the terminal", "run it yourself, not from a script")
    print("The keys of the S3 bucket (any S3 storage: AWS, DigitalOcean Spaces, Backblaze B2, Hetzner, R2...)"
          " and a password for the restic repository.")
    print("Save the password in your password manager: without it the backups can no longer be read.")
    key_id = getpass.getpass("Access key: ").strip()
    secret = getpass.getpass("Secret key: ").strip()
    password = getpass.getpass("Repository password: ")
    if password != getpass.getpass("Repeat the password: "):
        raise SrvError("the two passwords differ")
    if len(password) < 16:
        raise SrvError("password too short", "at least 16 characters")
    return {"key_id": key_id, "secret": secret, "password": password}


def _dump(server: dict, a) -> int:
    if not a.output:
        raise SrvError("the dump goes to a file", f"orbit db dump {a.site} -o {a.site}.sql.gz")
    if os.path.exists(a.output):
        raise SrvError(f"{a.output} already exists", "choose another name")
    remote.ship(server)
    tmp = f"{a.output}.srv-tmp"
    # it contains the site's data: readable only by whoever downloaded it
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            code = remote.run(server, ["db", "dump", a.site], stdout_file=f)
        if code != 0:
            return code
        os.replace(tmp, a.output)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    print(f"{a.output}: {_size(os.path.getsize(a.output))}")
    return 0


# --- on the server -------------------------------------------------------------

def _apply(site) -> None:
    from . import resources

    changes, reloaded = resources.apply(site)
    if not changes:
        print(f"{site.domain}: no changes")
    else:
        print(f"{site.domain}: {len(changes)} changes applied")
        for r, details in changes:
            print(f"  {r.path}: {', '.join(details)}")
        if reloaded:
            print(f"  reloaded: {', '.join(reloaded)}")
    for w in resources.warnings(site):
        print(f"  warning: {w}")


def _db_created(site, done: dict) -> None:
    print(f"{site.domain}: {site.db_label} database {site.db_name} {'created' if done['database'] else 'already there'}, "
          f"user {site.user} {'created' if done['user'] else 'already there'}")
    if done["env"]:
        print(f"  credentials in the .env (DB_*).{site.env_hint()}")
    else:
        print("  there is no .env yet: orbit site migrate, or write it to sites/<site>/.env and orbit env push; then orbit db create writes the credentials")


def _db(a, site) -> int:
    from . import db

    if a.db_command == "create":
        _db_created(site, db.create(site))
        return 0
    if a.db_command == "shell":
        db.shell(site)
    if a.db_command == "dump":
        if a.output:
            fd = os.open(a.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                db.dump(site, f)
            print(f"{a.output}: {_size(os.path.getsize(a.output))}")
        else:
            db.dump_to_stdout(site)
        return 0
    if not a.yes:
        raise SrvError(f"db {a.db_command} changes the database of {site.domain}", "add --yes to confirm")
    if a.db_command == "import":
        if a.file == "-":
            saved = db.load(site, sys.stdin.buffer)
        else:
            with open(a.file, "rb") as f:
                saved = db.load(site, f)
        print(f"{site.domain}: imported into {site.db_name}, {db.tables(site)} tables")
        if saved:
            print(f"  the previous data: {saved['path']} ({_size(saved['size'])})")
        return 0
    if a.db_command == "password":
        env = db.password(site)
        print(f"{site.domain}: new password" + (f", in the .env.{site.env_hint()}" if env else "; there is no .env"))
        return 0
    if a.db_command == "drop":
        saved = db.drop(site)
        if saved is None:
            print(f"{site.domain}: nothing to remove")
        else:
            print(f"{site.domain}: removed database {site.db_name} and user {site.user}")
            if saved.get("path"):
                print(f"  backup: {saved['path']} ({_size(saved['size'])})")
        return 0
    raise SrvError("incomplete command", "orbit db --help")


def _backup(a) -> int:
    from . import backup

    if a.backup_command == "init":
        print(f"repository restic {backup.init(a.repository, json.loads(sys.stdin.read()))}; "
              "backups every night at 3:30. Try now: orbit backup run --all")
        return 0
    if a.backup_command == "run":
        failed = 0
        for domain, result in backup.run(_domains(a)):
            if isinstance(result, str):
                failed += 1
                print(f"{domain}: backup failed: {result}")
            else:
                print(f"{domain}: snapshot {result['snapshot']} ({', '.join(result['files'])}), "
                      f"{_size(result['size'])}, {_size(result['added'])} new")
        return 1 if failed else 0
    if a.backup_command == "check":
        print(backup.check())
        return 0
    if a.backup_command == "status":
        data = backup.status()
        if a.json:
            _print_json(data)
            return 0
        if not data["configured"]:
            print("backups not configured: from your computer, orbit backup init <repository>")
            return 0
        k = data["keep"]
        print(f"repository  {data['repository']}")
        print(f"when        {data['schedule'] or 'the cron is missing'}")
        print(f"kept        {k['daily']} daily, {k['weekly']} weekly, {k['monthly']} monthly")
        return 0
    site = load_site(a.site)
    if a.backup_command == "list":
        snaps = backup.snapshots(site)
        if a.json:
            _print_json(snaps)
        else:
            for s in snaps:
                print(f"{s['id']}  {_when(s['time'])}")
            if not snaps:
                print(f"{site.domain}: no snapshots")
        return 0
    if a.backup_command == "restore":
        if not a.yes:
            raise SrvError(f"backup restore replaces .env, database and storage/app of {site.domain}",
                           "add --yes to confirm")
        r = backup.restore(site, a.snapshot)
        print(f"{site.domain}: restored {', '.join(r['restored']) or 'nothing'} from snapshot {r['snapshot']}")
        print(f"  the data before the restore is in snapshot {r['before']}")
        _apply(site)
        return 0
    raise SrvError("incomplete command", "orbit backup --help")


def _service(a) -> int:
    from . import services

    if a.service_command == "list":
        data = services.services()
        if a.json:
            _print_json(data)
            return 0
        for s in data["services"]:
            since = _when(s["since"]) if s["since"] else "-"
            memory = _size(s["memory"]) if s["memory"] is not None else "-"
            print(f"{s['name']:<20} {s['active'] + '/' + s['sub']:<18} since {since:<14} {memory:>7}  {s['description']}")
        for w in data["workers"]:
            print(f"{'worker ' + w['program']:<20} {w['state']:<18} {w['site'] or '-':<20} {w['info']}")
        return 0
    if a.service_command == "logs":
        services.logs(a.name, a.lines, a.follow)
        return 0
    print(f"{a.service_command}: {services.act(a.name, a.service_command)}")
    return 0


def _audit(a) -> int:
    from . import audit

    if a.audit_command == "cron":
        audit.install_cron()
        print(f"{audit.CRON}: orbit audit run --all every night at 4:00 (log in {audit.LOG})")
        return 0
    if a.audit_command == "run":
        results = audit.run(_domains(a))
    else:
        data = audit.state()
        if a.site:
            load_site(a.site)
            data = {a.site: data.get(a.site)} if a.site in data else {}
        results = data
        if a.json:
            _print_json(results)
            return 0
    stamp = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    if a.audit_command == "run":
        print(f"orbit audit {stamp}")
    for domain, r in results.items():
        status, detail, _ = audit.check(r)
        types = ", ".join(r["types"]) or "unknown type"
        packages = ", ".join(f"{name} {n}" for name, n in r["packages"].items()) or "no lockfile"
        print(f"{domain}  [{status}] {detail}")
        print(f"  {types}; {packages}; checked on {_when(r['at'])}")
        if r.get("error"):
            print(f"  warning: {r['error']}")
        if a.audit_command == "run":
            if r["findings"]:
                print(f"  details: orbit audit show {domain}")
            continue
        for f in r["findings"]:
            what = f"{f['package']} {f['version']}" if f["kind"] == "package" else f["id"]
            fixed = f"  → {', '.join(f['fixed'])}" if f.get("fixed") else ""
            build = " (build only)" if f.get("scope") == "build" else ""
            print(f"  {f['severity'] + build:<24} {what}: {f['summary']}{fixed}")
            if f.get("url"):
                print(f"  {'':<24} {f['url']}")
    critical = sum(audit.counts(r)["critical"] for r in results.values())
    return 1 if a.audit_command == "run" and critical else 0


def _security(a) -> int:
    from . import security

    if a.security_command == "unban":
        print(f"unbanned: {security.unban(a.ip)}")
        return 0
    data = security.report()
    if a.json:
        _print_json(data)
        return 0
    fw, f2b, ssh, up = data["firewall"], data["fail2ban"], data["ssh"], data["updates"]
    print(f"firewall    {'active' if fw['active'] else 'OFF'}; {fw['default']}")
    for r in fw["rules"]:
        print(f"            {r['to']:<20} {r['action']:<10} {r['from']}")
    print(f"fail2ban    {f2b['banned_now']} IPs banned now ({f2b['banned_total']} in total), "
          f"{f2b['failed_now']} attempts in progress")
    for ip in f2b["banned"]:
        print(f"            banned {ip}")
    print("ssh         " + ", ".join(f"{k} {v}" for k, v in ssh.items()))
    for k in data["root_keys"]:
        print(f"root key    {k['type']} {k['bits']} {k['fingerprint']} {k['comment']}")
    print(f"deploy      {sum(data['deploy_keys'].values())} keys in /etc/ssh/authorized_keys ({len(data['deploy_keys'])} users)")
    logins = data["logins"]
    print(f"logins      {logins['failed_24h']} failed attempts in the last 24 hours")
    for x in logins["accepted"]:
        print(f"            {_when(x['time'])} {x['user']} from {x['ip']} ({x['method']})")
    pending = "?" if up["pending"] is None else f"{up['pending']} ({up['security']} security)"
    print(f"pending updates {pending}; reboot {'required' if up['reboot_required'] else 'not needed'}")
    return 0


def _cron(a) -> int:
    from . import crons

    if a.cron_command == "run":
        return crons.run(a.id)
    rows = crons.entries()
    if a.json:
        _print_json(rows)
        return 0
    for r in rows:
        owner = r["site"] or r["kind"]
        nxt = _when(r["next"]) if r["next"] else "-"
        last = _when(r["last"]) if r["last"] else "-"
        print(f"{r['id']:<28} {owner:<28} {r['human']}")
        print(f"{'':<28} next {nxt}, last {last}; {r['user']}: {r['command']}")
    return 0


def _redis(a) -> int:
    from . import redis

    if a.redis_command == "install":
        new = redis.install()
        print(f"Redis {redis.version()} " + ("installed" if new else "already there") + "; the system Redis is off and masked")
        php = sorted({load_site(d).php for d in list_domains() if load_site(d).redis})
        for v in php:
            if not os.path.isfile(f"/etc/php/{v}/mods-available/redis.ini"):
                print(f"PHP {v}'s redis extension is missing: orbit php install {v}")
        print("To use it: REDIS=on in sites/<site>/site.env, commit, orbit apply <site> (docs/redis.md)")
        return 0
    data = redis.site_list()
    if a.json:
        _print_json({"version": redis.version(), "system": redis.system_state() if redis.installed() else None,
                     "sites": data})
        return 0
    if not redis.installed():
        print("Redis not installed: orbit redis install")
    else:
        print(f"Redis {redis.version()}; system service {redis.system_state()}")
    for r in data:
        state = (f"active, {_size(r['used_memory'])} used of {r['maxmemory']}, {r['keys']} keys"
                 if r["running"] else "does not answer")
        print(f"{r['site']:<32} {state}")
    if not data:
        print("no site with REDIS=on")
    return 0


def _postgres(a) -> int:
    from . import postgres
    from .runtimes import php_installed

    if a.postgres_command == "install":
        done = postgres.install()
        for change in done["repository"]:
            print(change)
        if done["replaced"]:
            print(f"PostgreSQL {done['replaced']} removed: its cluster was empty")
        print(f"PostgreSQL {postgres.version()} " + ("installed" if done["installed"] else "already there")
              + f"; settings in {postgres.conf_path(postgres.cluster())}, only on localhost")
        for v in php_installed():
            if not os.path.isfile(f"/etc/php/{v}/mods-available/pgsql.ini"):
                print(f"PHP {v}'s pgsql extension is missing: orbit php install {v}")
        return 0
    if not postgres.installed():
        if a.json:
            _print_json({"version": None, "active": False, "databases": []})
        else:
            print("PostgreSQL not installed: orbit postgres install")
        return 0
    active = postgres.active()
    data = postgres.databases() if active else []
    if a.json:
        _print_json({"version": postgres.version(), "active": active, "databases": data})
        return 0
    print(f"PostgreSQL {postgres.version()}; " + ("active" if active else f"stopped: orbit service restart {postgres.unit()}"))
    for r in data:
        print(f"{r['name']:<32} {_size(r['size']):>10}  owner {r['owner']}")
    if active and not data:
        print("no database yet")
    return 0


def _local(a) -> int:
    from . import ops, resources

    if os.geteuid() != 0:
        raise SrvError("on the server orbit runs as root")

    if a.command == "status":
        data = ops.status()
        if a.json:
            _print_json(data)
            return 0
        m, s, d = data["memory"], data["swap"], data["disk"]
        print(f"load        {' '.join(f'{x:.2f}' for x in data['load'])}  ({data['cpus']} cpu)")
        print(f"memory      {_size(m['available'])} free of {_size(m['total'])}")
        print(f"swap        {_size(s['used'])} used of {_size(s['total'])}")
        print(f"disk        {_size(d['free'])} free of {_size(d['total'])} ({d['used'] * 100 // d['total']}% full)")
        print(f"services    {'stopped: ' + ', '.join(data['failed_units']) if data['failed_units'] else 'all running'}")
        if data["reboot_required"]:
            print("reboot      required by an update (reboot when traffic is low)")
        for p in data["programs"]:
            print(f"program     {p['name']:<28} {p['state']:<9} {p['info']}")
        return 0

    if a.command == "doctor":
        from . import doctor

        checks = doctor.run()
        if a.json:
            _print_json(checks)
        else:
            scope = None
            for c in checks:
                if c["scope"] != scope:
                    print(("\n" if scope else "") + c["scope"])
                    scope = c["scope"]
                print(f"  {c['status']:<7} {c['name']:<22} {c['detail']}")
                if c["hint"] and c["status"] != doctor.OK:
                    print(f"  {'':<7} {'':<22} how to fix: {c['hint']}")
            fails = sum(c["status"] == doctor.FAIL for c in checks)
            warns = sum(c["status"] == doctor.WARN for c in checks)
            print(f"\n{fails} errors, {warns} warnings")
        return 1 if any(c["status"] == doctor.FAIL for c in checks) else 0

    if a.command == "sites":
        data = ops.sites()
        if a.json:
            _print_json(data)
            return 0
        for s in data:
            print(s["domain"])
            if not s["created"]:
                print("  not created on the server yet: orbit site create " + s["domain"])
                continue
            cert = s["cert"]
            cert_text = f"Let's Encrypt, expires on {cert['expires']} ({cert['days']} days)" if cert["type"] == "letsencrypt" else "self-signed (orbit cert missing)"
            print(f"  type        {s['type']}   php {s['php'] or '-'}   user {s['user']}")
            print(f"  certificate {cert_text}")
            for p in s["programs"]:
                print(f"  program     {p['name']} {p['state']}")
            if s["code"]:
                c = s["code"]
                print(f"  code        {c['commit']} of {_when(c['date'])}  {c['subject']}")
            ap = s["applied"]
            print(f"  apply       {ap['commit']} of {_when(ap['at'])}" if ap else "  apply       never done with orbit")
        return 0

    if a.command == "plan":
        result = []
        for domain in _domains(a):
            site = load_site(domain)
            changes = resources.plan(site)
            result.append(resources.plan_json(site, changes))
            if a.json:
                continue
            print(f"{domain}: {len(changes)} changes" if changes else f"{domain}: no changes")
            for r, details in changes:
                sign = {"create": "+", "update": "~", "delete": "-"}[r.action()]
                print(f"  {sign} {r.path}: {', '.join(details)}")
                diff = r.diff()
                if diff:
                    print("".join(f"      {line}" for line in diff.splitlines(True)), end="" if diff.endswith("\n") else "\n")
            for w in resources.warnings(site):
                print(f"  warning: {w}")
        if a.json:
            _print_json(result)
        return 0

    if a.command == "apply":
        for domain in _domains(a):
            _apply(load_site(domain))
        return 0

    if a.command == "backup":
        return _backup(a)

    if a.command == "monitor":
        return _monitor(a)

    if a.command in ("php", "node", "python"):
        return _runtime(a)

    if a.command == "service":
        return _service(a)

    if a.command == "redis":
        return _redis(a)

    if a.command == "postgres":
        return _postgres(a)

    if a.command == "security":
        return _security(a)

    if a.command == "audit":
        return _audit(a)

    if a.command == "reboot":
        from . import security

        if not a.yes:
            raise SrvError("reboot restarts the server: the sites stay down for a minute or two", "add --yes")
        security.reboot()
        print("reboot in 5 seconds; then orbit status")
        return 0

    if a.command == "cron":
        return _cron(a)

    if a.command == "db" and a.db_command == "list":
        from . import db

        from . import postgres

        rows = db.databases()
        if a.json:
            _print_json(rows)
        elif not db.installed() and not postgres.installed():
            print("neither MySQL nor PostgreSQL is installed (MYSQL=1 ./bootstrap.sh, or orbit postgres install)")
        elif not rows:
            print("no databases")
        else:
            labels = {"mysql": "MySQL", "pgsql": "PostgreSQL"}
            for r in rows:
                print(f"{r['name']:<28} {labels[r['engine']]:<10} {_size(r['size']):>7}  {r['tables']:>3} tables  "
                      f"{r['site'] or 'no site'}")
        return 0

    site = load_site(a.site)

    if a.command == "db":
        return _db(a, site)

    if a.command == "deploy":
        return ops.deploy(site)

    if a.command == "cert":
        code = ops.cert(site)
        if code == 0:
            # nginx's links move from the self-signed certificate to the real one
            _apply(site)
        return code

    if a.command == "logs":
        if not a.kind:
            for name, path in ops.available_logs(site).items():
                print(f"{name:<10} {path}")
            return 0
        ops.logs(site, a.kind, a.lines, a.follow)
        return 0

    if a.command == "restart":
        print("restarted: " + ", ".join(ops.restart(site, a.what)))
        return 0

    if a.command == "artisan":
        if site.type != "laravel":
            raise SrvError(f"{site.domain} is a {site.type} site: artisan exists only in laravel sites")
        args = a.args[1:] if a.args[:1] == ["--"] else a.args
        return ops.artisan(site, args)

    if a.command == "site" and a.site_command == "create":
        state = ops.site_prepare(site)
        if a.prepare:
            _print_json(state)
            return 0
        if ops.site_clone(site, state["pubkey"]):
            print(f"cloned {site.repo} ({site.branch}) into {site.app}")
        _apply(site)
        if site.db:
            from . import db

            _db_created(site, db.create(site))
        env = f"  orbit site migrate {site.domain}     (or a new .env: sites/{site.domain}/.env, then orbit env push {site.domain})\n" if site.type != "static" else ""
        print(f"\nNext steps:\n{env}"
              f"  orbit deploy {site.domain}\n  curl -k --resolve {site.domain}:443:<ip-server> https://{site.domain}/\n"
              f"  DNS switch, then orbit cert {site.domain}")
        return 0

    if a.command == "site" and a.site_command == "remove":
        preview = ops.remove_preview(site, a.purge)
        if not a.yes:
            print(f"orbit site remove {site.domain} would remove:" if preview else f"{site.domain}: nothing to remove")
            for p in preview:
                print(f"  - {p}")
            if not a.purge:
                print(f"user {site.user} and {site.home} stay (code, .env, data): --purge removes them, after a backup")
            raise SrvError("nothing removed", "add --yes to confirm")
        done = ops.site_remove(site, a.purge)
        print(f"{site.domain}: removed {len(done['removed'])} files")
        for path in done["removed"]:
            print(f"  - {path}")
        if done["reloaded"]:
            print(f"  reloaded: {', '.join(done['reloaded'])}")
        if done["cert"]:
            print("  Let's Encrypt certificate removed")
        if done.get("db_backup"):
            print(f"  database {site.db_name} removed, backup: {done['db_backup']['path']}")
        if done["backup"]:
            b = done["backup"]
            print(f"  backup of {site.home}: {b['path']} ({_size(b['size'])}), then user and home removed")
        else:
            print(f"  user {site.user} and {site.home} stay")
        return 0

    if a.command == "site" and a.site_command == "receive":
        if a.check:
            ops.receive_check(site, a.overwrite)
            return 0
        done = ops.receive(site, a.overwrite, a.old_home)
        copied = [".env"] if done["env"] else []
        copied += [f"{d['file']} ({_size(d['size'])})" for d in done["sqlite"]]
        if done["mysql"]:
            m = done["mysql"]
            copied.append(f"MySQL {site.db_name} ({m['tables']} tables, dump of {_size(m['size'])})")
        copied.append(f"storage/app ({done['storage_files']} files, {_size(done['storage_bytes'])})")
        if site.migrate_paths:
            copied.append(f"{' '.join(site.migrate_paths)} ({done['extra_files']} files, {_size(done['extra_bytes'])})")
        print(f"{site.domain}: copied {', '.join(copied)}")
        if done["mysql"] and done["mysql"]["backup"]:
            print(f"  the previous MySQL data: {done['mysql']['backup']['path']}")
        if done["db_env"]:
            print("  credentials of the new database in the .env (DB_*), instead of the old server's")
        if done["stale_keys"]:
            print(f"  warning: in the .env these still point to the old server: {', '.join(done['stale_keys'])}"
                  f" (orbit env set {site.domain} <KEY>)")
        _apply(site)
        return 0

    if a.command == "env":
        if a.env_command == "keys":
            keys = ops.env_keys(site)
            if a.json:
                _print_json(keys)
            else:
                print("\n".join(keys))
            return 0
        if a.env_command == "set":
            value = getpass.getpass(f"{a.key}: ") if sys.stdin.isatty() else sys.stdin.read().rstrip("\n")
            existed = ops.env_set(site, a.key, value)
            print(f"{a.key} {'updated' if existed else 'added'}.{site.env_hint()}")
            return 0
        if a.env_command == "unset":
            if not a.yes:
                raise SrvError(f"env unset removes {a.key} from the .env of {site.domain}", "add --yes to confirm")
            print(f"{a.key} removed" if ops.env_unset(site, a.key) else f"{a.key} was not there")
            return 0
        if a.env_command == "copy":
            target = load_site(a.to)
            done = ops.env_copy(site, target, a.blank)
            print(f"{target.domain}: .env copied from {site.domain}, {len(done['copied'])} variables")
            if done["emptied"]:
                print(f"  left empty: {', '.join(done['emptied'])}")
            if done["absent"]:
                print(f"  not in {site.domain}: {', '.join(done['absent'])}")
            print(f"Next: orbit db create {target.domain} (DB_*), orbit artisan {target.domain} -- key:generate --force,"
                  f" orbit env set {target.domain} <KEY> for the others left empty")
            return 0
        if a.env_command == "read":
            ops.env_read(site)
            return 0
        if a.env_command == "write":
            _print_json(ops.env_write(site, sys.stdin.buffer.read(), None if a.new else a.base, a.check))
            return 0
    raise SrvError("incomplete command", "orbit --help")


def main(argv: list[str]) -> int:
    parser = _parser()
    a = parser.parse_args(argv)
    if not a.command or any(a.command == c and not getattr(a, f"{c}_command") for c in ("env", "old", "site", "db", "backup", "dns", "monitor", "php", "node", "python", "redis", "postgres", "service", "cron",
                                                         "security", "audit")):
        parser.print_help()
        return 2
    try:
        on_server = a.local or os.path.exists(SERVER_MARKER)
        if a.command == "ui":
            if on_server:
                raise SrvError("orbit ui runs on your computer, not on the server")
            from . import ui
            return ui.run()
        if a.command == "deploy" and bool(a.site) == bool(a.repo):
            raise SrvError("give a site or --repo", "orbit deploy <site>, or orbit deploy --repo <name>")
        mac_only = (a.command == "old" or (a.command == "site" and a.site_command in ("new", "migrate"))
                    or (a.command == "deploy" and a.repo)
                    or (a.command == "env" and a.env_command in ("pull", "push")) or a.command == "dns")
        if mac_only and on_server:
            raise SrvError(f"orbit {a.command} {getattr(a, a.command + '_command', '--repo')} runs on your computer, not on the server",
                           "the server has neither the git repository nor access to the old server")
        if mac_only or (a.command == "site" and a.site_command in ("create", "remove") and not on_server):
            return _mac(a)
        if a.command == "site" and a.site_command == "receive" and not on_server:
            raise SrvError("site receive is used by orbit site migrate, on the server")
        if a.command == "env" and a.env_command in ("read", "write") and not on_server:
            raise SrvError(f"env {a.env_command} is used by orbit env pull and push, on the server")
        if on_server:
            return _local(a)
        return _forward(a, argv)
    except SrvError as e:
        sys.stdout.flush()  # over ssh the output already printed must arrive before the error
        print(f"error: {e.message}", file=sys.stderr)
        if e.hint:
            print(f"how to fix: {e.hint}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def entry() -> None:
    """The orbit command installed by pip (pyproject.toml)."""
    sys.exit(main(sys.argv[1:]))
