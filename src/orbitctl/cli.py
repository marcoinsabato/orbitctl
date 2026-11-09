"""I comandi di srv. Sul Mac spedisce il repository e inoltra al server; sul server esegue."""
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

USAGE = """orbit: gestione del server e dei siti (docs/orbit.md)

dashboard nel terminale, dal Mac:
  ui                      mission control: stato di server e siti, comandi con un tasto (Textual, in .venv)

comandi che leggono:
  status                  carico, memoria, disco, servizi fermi, processi
  doctor                  controlli del server e dei siti: ok, avviso, errore
  sites                   siti: PHP, certificato, processi, ultimo deploy e apply
  plan <sito>|--all       cosa cambierebbe apply, senza toccare niente
  logs <sito> [tipo]      senza tipo: l'elenco dei log del sito
  env keys <sito>         i nomi delle variabili del .env, senza valori
  db list                 i database MySQL: dimensione, tabelle, sito
  old sites               i siti sul vecchio server (Ploi): utente, PHP, DB, worker, cron
  old show <sito>         lo stesso per un sito, in dettaglio

comandi che cambiano:
  apply <sito>|--all      applica la configurazione in commit
  deploy <sito>           lancia il deploy del sito
  cert <sito>             certificato Let's Encrypt (dopo il cambio DNS)
  restart <sito> [cosa]   processi del sito sotto supervisor (tutti tranne redis, o uno), oppure php
  env set <sito> KEY      il valore da stdin (o chiesto senza eco)
  env unset <sito> KEY --yes
  artisan <sito> -- ...   php artisan come utente del sito

il .env come file sul Mac, fuori da git (docs/operazioni.md):
  env pull <sito>               scarica il .env in sites/<sito>/.env
  env push <sito>               mostra cosa cambia (solo i nomi), chiede conferma e lo rimanda; --rm lo toglie dal Mac

backup dei siti con restic (docs/backup.md):
  backup init <repository>      configura lo storage (chiavi chieste senza eco) e il cron notturno
  backup run <sito>|--all       backup adesso: .env, database, storage/app
  backup list <sito>            gli snapshot del sito
  backup restore <sito> --yes   rimette i dati di uno snapshot (--snapshot ID, default l'ultimo)
  backup check                  controlla l'integrità del repository
  backup status                 repository, orario, conservazione (senza chiavi né password)

versioni di PHP, Node e Python, una per sito in site.env (docs/runtimes.md):
  php list                      le versioni installate e i siti che le usano
  php install <versione>        una versione in più (8.3), con i pacchetti di bootstrap.sh
  php remove <versione> --yes   la toglie, se nessun sito la usa; senza --yes mostra cosa toglie
  node list|install|remove      lo stesso per Node (versione principale: 22), in /opt/node;
                                remove system toglie il Node di NodeSource
  node update                   ogni Node all'ultima patch (lo fa un cron, il lunedì)
  python list|install|remove    lo stesso per Python (3.12), con uv, in /opt/python
  python update                 uv e ogni Python all'ultima patch (lo fa un cron, il lunedì)

Redis, uno per sito con REDIS=on in site.env (docs/redis.md):
  redis list                    i Redis dei siti: attivo, memoria, chiavi
  redis install                 il pacchetto redis-server; il Redis di sistema resta spento

sicurezza dei siti, per tipo di progetto (docs/orbit.md):
  audit run <sito>|--all        pacchetti (lockfile e database OSV), configurazione Laravel, file esposti
  audit show [sito]             l'ultimo risultato, senza rifare i controlli
  audit cron                    il controllo ogni notte alle 4:00; i problemi critici arrivano con monitor

sicurezza del server (docs/orbit.md):
  security show                 firewall, fail2ban, ssh, chiavi, accessi, aggiornamenti in attesa
  security unban <ip>           sblocca un IP bloccato da fail2ban
  reboot --yes                  riavvia il server (fra 5 secondi)

servizi e cron del server (docs/orbit.md):
  service list                  nginx, PHP-FPM, MySQL, supervisor, cron, fail2ban, ssh e i worker dei siti
  service reload|restart <nome> dopo il controllo della configurazione (nginx -t, php-fpm -t); ssh solo reload
  service logs <nome> [-n] [-f] il journal del servizio
  cron list                     i cron dei siti, di orbit e del sistema: orario in chiaro, prossima e ultima volta
  cron run <id>                 un cron adesso, con il suo utente (id da cron list: file:riga)

avvisi sul telefono con ntfy, dal cron del server ogni 5 minuti (docs/monitor.md):
  monitor init                  indirizzo ntfy (chiesto senza eco, o uno nuovo), prova e cron
  monitor status                ultimo giro e problemi aperti
  monitor test                  manda una notifica di prova
  monitor run                   un giro adesso: i controlli di doctor e gli avvisi

database MySQL dei siti con DB=mysql (docs/db.md):
  db create <sito>              database e utente; le credenziali vanno nel .env
  db dump <sito> -o <file>      dump compresso in un file sul Mac
  db import <sito> <file> --yes sostituisce i dati con un dump (.sql o .sql.gz)
  db shell <sito>               client mysql con l'utente del sito
  db password <sito> --yes      password nuova, in MySQL e nel .env
  db drop <sito> --yes          backup, poi via database e utente

DNS dei siti su OVH, dal Mac (docs/dns.md):
  dns init                      chiavi dell'API di OVH (chieste senza eco), salvate solo sul Mac
  dns show <sito>               record su OVH e cosa risponde il DNS, per dominio e alias
  dns ttl <sito> <secondi>      ttl dei record: 300 qualche ora prima di switch
  dns switch <sito>             i record A dal vecchio server al nuovo, con conferma; poi orbit cert
  dns list [zona|nome]          le zone dell'account, o i record di una zona (o di un nome)
  dns add <nome> <tipo> <valore>   un record nuovo (--ttl N); nome intero: www.x.it, x.it
  dns set <nome> <tipo> <valore>   cambia il valore di un record che c'è (--ttl N, --id se più d'uno)
  dns rm <nome> <tipo> [valore]    toglie un record (--id se più d'uno)

un sito nuovo (docs/site.md):
  site new <sito> [--type T]    crea sites/<sito>/ qui, senza toccare i server; tipi: laravel (default),
                                php, static, nextjs. --from-old: i valori dal vecchio server
  site create <sito>            utente, deploy key su GitHub, clone, apply
  site migrate <sito>           .env, database, storage/app e MIGRATE_PATHS dal vecchio server
  site remove <sito> --yes      toglie il sito dal server; --purge anche utente e home
"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="orbit", description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="command", metavar="<comando>")

    sub.add_parser("ui", help="dashboard nel terminale")
    s = sub.add_parser("status", help="stato del server")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("doctor", help="controlli del server e dei siti")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("sites", help="stato dei siti")
    s.add_argument("--json", action="store_true")
    for name in ("plan", "apply"):
        s = sub.add_parser(name, help=f"{name} di un sito o di tutti")
        s.add_argument("site", nargs="?")
        s.add_argument("--all", action="store_true")
        if name == "plan":
            s.add_argument("--json", action="store_true")
    s = sub.add_parser("deploy", help="deploy di un sito")
    s.add_argument("site")
    s = sub.add_parser("cert", help="certificato Let's Encrypt di un sito")
    s.add_argument("site")
    s = sub.add_parser("logs", help="log di un sito")
    s.add_argument("site")
    s.add_argument("kind", nargs="?")
    s.add_argument("-n", type=int, default=100, dest="lines")
    s.add_argument("-f", action="store_true", dest="follow")
    s = sub.add_parser("restart", help="riavvio dei processi di un sito")
    s.add_argument("site")
    s.add_argument("what", nargs="?")
    s = sub.add_parser("artisan", help="php artisan come utente del sito")
    s.add_argument("site")
    s.add_argument("args", nargs=argparse.REMAINDER)

    env = sub.add_parser("env", help=".env di un sito").add_subparsers(
        dest="env_command", metavar="<keys|set|unset|pull|push>")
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
    s = env.add_parser("pull")
    s.add_argument("site")
    s.add_argument("--force", action="store_true")
    s = env.add_parser("push")
    s.add_argument("site")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--rm", action="store_true")
    # sul server, per pull e push: il .env su stdout, il .env nuovo da stdin
    s = env.add_parser("read")
    s.add_argument("site")
    s = env.add_parser("write")
    s.add_argument("site")
    s.add_argument("--base", required=True)
    s.add_argument("--check", action="store_true")

    dnsp = sub.add_parser("dns", help="DNS dei siti su OVH").add_subparsers(
        dest="dns_command", metavar="<init|show|ttl|switch|list|add|set|rm>")
    dnsp.add_parser("init")
    s = dnsp.add_parser("show")
    s.add_argument("site")
    s.add_argument("--json", action="store_true")
    s = dnsp.add_parser("ttl")
    s.add_argument("site")
    s.add_argument("seconds", type=int)
    s.add_argument("--yes", action="store_true")
    s = dnsp.add_parser("switch")
    s.add_argument("site")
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
            s.add_argument("--id", type=int, dest="record_id")
        s.add_argument("--yes", action="store_true")

    dbp = sub.add_parser("db", help="database MySQL dei siti").add_subparsers(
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

    bk = sub.add_parser("backup", help="backup dei siti (restic)").add_subparsers(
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
        rt = sub.add_parser(name, help=f"versioni di {name}").add_subparsers(
            dest=f"{name}_command", metavar="<list|install|remove" + ("" if name == "php" else "|update") + ">")
        rt.add_parser("list").add_argument("--json", action="store_true")
        rt.add_parser("install").add_argument("version", metavar=example)
        s = rt.add_parser("remove")
        s.add_argument("version", metavar=example)
        s.add_argument("--yes", action="store_true")
        if name != "php":
            rt.add_parser("update")

    rd = sub.add_parser("redis", help="Redis dei siti").add_subparsers(dest="redis_command", metavar="<list|install>")
    rd.add_parser("list").add_argument("--json", action="store_true")
    rd.add_parser("install")

    au = sub.add_parser("audit", help="sicurezza dei siti: pacchetti, configurazione, esposizione").add_subparsers(
        dest="audit_command", metavar="<run|show|cron>")
    s = au.add_parser("run")
    s.add_argument("site", nargs="?")
    s.add_argument("--all", action="store_true")
    s = au.add_parser("show")
    s.add_argument("site", nargs="?")
    s.add_argument("--json", action="store_true")
    au.add_parser("cron")

    sec = sub.add_parser("security", help="sicurezza del server").add_subparsers(
        dest="security_command", metavar="<show|unban>")
    sec.add_parser("show").add_argument("--json", action="store_true")
    sec.add_parser("unban").add_argument("ip")
    sub.add_parser("reboot", help="riavvio del server").add_argument("--yes", action="store_true")

    svc = sub.add_parser("service", help="servizi del server").add_subparsers(
        dest="service_command", metavar="<list|reload|restart|logs>")
    svc.add_parser("list").add_argument("--json", action="store_true")
    for name in ("reload", "restart"):
        svc.add_parser(name).add_argument("name")
    s = svc.add_parser("logs")
    s.add_argument("name")
    s.add_argument("-n", type=int, default=100, dest="lines")
    s.add_argument("-f", action="store_true", dest="follow")

    cr = sub.add_parser("cron", help="cron del server").add_subparsers(dest="cron_command", metavar="<list|run>")
    cr.add_parser("list").add_argument("--json", action="store_true")
    cr.add_parser("run").add_argument("id")

    mon = sub.add_parser("monitor", help="avvisi con ntfy").add_subparsers(
        dest="monitor_command", metavar="<init|status|test|run>")
    for name in ("init", "test", "run"):
        mon.add_parser(name)
    mon.add_parser("status").add_argument("--json", action="store_true")

    old = sub.add_parser("old", help="il vecchio server (Ploi)").add_subparsers(dest="old_command", metavar="<sites|show>")
    s = old.add_parser("sites")
    s.add_argument("--json", action="store_true")
    s = old.add_parser("show")
    s.add_argument("site")
    s.add_argument("--json", action="store_true")

    site = sub.add_parser("site", help="creare e migrare un sito").add_subparsers(
        dest="site_command", metavar="<new|create|migrate|remove>")
    s = site.add_parser("new")
    s.add_argument("site")
    s.add_argument("--type", default="laravel", choices=TYPES, dest="kind")
    s.add_argument("--webroot", help="php e static: la root di nginx nella cartella del sito, per esempio dist")
    s.add_argument("--port", help="nextjs: la porta locale di next start (default: la prima libera da 3000)")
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
    s.add_argument("--db", choices=["mysql"])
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
    # sul server: riceve da stdin i dati di migrate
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
        raise SrvError("indica un sito o --all", f"siti: {', '.join(list_domains())}")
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


# --- sul Mac ----------------------------------------------------------------

def _require_committed() -> None:
    dirty = remote.uncommitted()
    if dirty:
        raise SrvError("modifiche non in commit: apply applica solo ciò che è in commit\n  " + "\n  ".join(dirty),
                       "orbit plan per vederle, poi git commit")


def _old_line(s: dict) -> str:
    extra = []
    if s["programs"]:
        n = len(s["programs"])
        extra.append(f"{n} processi" if n > 1 else "1 processo")
    if s["cron"]:
        extra.append(f"{len(s['cron'])} cron")
    if s.get("nginx_extra") or s.get("nginx_includes"):
        extra.append("nginx su misura")
    redis = [k for k, v in s.get("drivers", {}).items() if v == "redis"]
    if redis:
        extra.append(f"redis ({', '.join(redis)})")
    return f"{s['domain']:<32} {s['user']:<28} php {s['php']:<4} db {s['db']:<7} {', '.join(extra)}"


def _dns(a) -> int:
    from . import dns, old

    if a.dns_command == "init":
        if not sys.stdin.isatty():
            raise SrvError("dns init chiede le chiavi sul terminale")
        print(f"Chiavi da {dns.TOKEN_URL}")
        keys = {k: getpass.getpass(f"{k}: ").strip() for k in dns._KEYS}
        zones = dns.init(keys)
        print(f"chiavi salvate in {dns.CONFIG}; zone visibili: {', '.join(zones) or 'nessuna'}")
        return 0
    if a.dns_command == "list":
        data = dns.zone_list(a.zone) if a.zone else dns.zones()
        if a.json:
            _print_json(data)
        elif not a.zone:
            print("\n".join(data) or "nessuna zona")
        else:
            print("\n".join(dns.line(r) for r in data) or "nessun record")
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
                print(f"{r['name']:<36} non è su questo account OVH")
            else:
                print(f"{r['name']:<36} {r['type']:<5} {r['target']:<20} {dns._ttl(r)}")
        server = load_server()["HOST"]
        for name, res in data["resolve"].items():
            state = "nuovo server" if res["public"] == [server] else "vecchio server" \
                if res["public"] == [old.server()["HOST"]] else ", ".join(res["public"]) or "non risolve"
            if not res["public_server"]:
                state = "nessuno raggiungibile"
            print(f"  {name}: DNS di OVH {', '.join(res['ovh']) or '-'}; "
                  f"resolver pubblico ({res['public_server'] or '-'}) {state}")
        return 0
    if a.dns_command == "ttl":
        return dns.ttl(site, a.seconds, a.yes)
    return dns.switch(site, old.server()["HOST"], load_server()["HOST"], a.yes)


def _mac(a) -> int:
    from . import envfile, old
    from . import site as sitecmd

    if a.command == "dns":
        return _dns(a)

    if a.command == "env":
        load_site(a.site)
        if a.env_command == "pull":
            path = envfile.pull(a.site, a.force)
            print(f"{os.path.relpath(path)}: modificalo, poi orbit env push {a.site}")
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
        print(f"  cartella    {s['app']}")
        print(f"  alias       {' '.join(s['aliases']) or '-'}")
        print(f"  repository  {s['repo'] or '-'} ({s['branch'] or '-'})")
        sqlite = ", ".join(f"{d['file']} ({_size(d['size'])})" for d in s["sqlite"])
        print(f"  dati        .env {'sì' if s['has_env'] else 'manca'}; sqlite {sqlite or '-'}; storage/app {_size(s['storage_app_size'])}")
        print(f"  frontend    package.json {'sì' if s['package_json'] else 'no'}; ssr {'sì' if s['ssr'] else 'no'}")
        d = s.get("drivers", {})
        print(f"  driver      queue {d.get('queue') or '-'}, cache {d.get('cache') or '-'}, session {d.get('session') or '-'}")
        for p in s["programs"]:
            print(f"  processo    {p['name']} (x{p['numprocs']}): {p['command']}")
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
        print(f"  tipo {v['TYPE']}, utente {v['SITE_USER']}, php {v['PHP'] or '-'}, alias {v['ALIASES'] or '-'}")
        print(f"  repository {v['REPO']} ({v['BRANCH']})")
        for n in r["notes"]:
            print(f"  attenzione: {n}")
        print(f"\nControlla i file, poi:\n  git add {r['dir']} && git commit -m \"feat: {a.site}\"\n  orbit site create {a.site}")
        return 0

    if a.site_command == "migrate":
        if a.down and load_site(a.site).type != "laravel":
            raise SrvError("--down mette in manutenzione con artisan down: vale solo per i siti laravel",
                           "spegni il vecchio sito a mano, poi orbit site migrate senza --down")
        load_site(a.site)
        _require_committed()
        return sitecmd.migrate(a.site, a.from_user, a.overwrite, a.down)

    if a.site_command == "create":
        load_site(a.site)
        _require_committed()
        return sitecmd.create(a.site)

    if a.site_command == "remove":
        return sitecmd.remove(a.site, a.yes, a.purge)
    raise SrvError("comando incompleto", "orbit --help")

def _forward(a, argv: list[str]) -> int:
    # errori di configurazione subito, prima di collegarsi
    if a.command in ("plan", "apply"):
        for domain in _domains(a):
            load_site(domain)
    elif getattr(a, "site", None):
        load_site(a.site)
    if a.command in ("apply", "cert"):  # cert finisce con un apply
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
            raise SrvError(f"db import sostituisce i dati del database di {a.site}", "aggiungi --yes per confermare")
        if not os.path.isfile(a.file):
            raise SrvError(f"il file {a.file} non c'è")
        remote.ship(server)
        with open(a.file, "rb") as f:
            return remote.run(server, ["db", "import", a.site, "-", "--yes"], stdin_file=f)
    remote.ship(server)
    tty = ((a.command == "logs" and a.follow and sys.stdout.isatty()) or (a.command == "db" and a.db_command == "shell")
           or (a.command == "service" and a.service_command == "logs" and a.follow and sys.stdout.isatty()))
    return remote.run(server, argv, tty=tty, stdin=stdin)


def _monitor_url() -> str:
    from . import monitor

    if not sys.stdin.isatty():
        raise SrvError("monitor init chiede l'indirizzo ntfy sul terminale", "lancialo tu, non da uno script")
    url = getpass.getpass("Indirizzo ntfy (invio per crearne uno nuovo su ntfy.sh): ").strip()
    if not url:
        import secrets

        topic = "srv-" + secrets.token_urlsafe(18).replace("_", "-")
        url = f"https://ntfy.sh/{topic}"
        print(f"Nell'app ntfy: + → topic {topic} (server ntfy.sh).")
        print("Salvalo nel gestore di password: chi conosce il topic legge gli avvisi.")
        input("Iscriviti, poi premi invio per mandare la prova... ")
    if not monitor.valid_url(url):
        raise SrvError("indirizzo ntfy non valido", "per esempio https://ntfy.sh/<topic>")
    return url


def _monitor(a) -> int:
    from . import monitor

    if a.monitor_command == "init":
        monitor.init(json.loads(sys.stdin.read())["url"])
        print(f"notifica di prova mandata; controlli ogni {monitor.EVERY} minuti dal cron ({monitor.CRON})")
        return 0
    if a.monitor_command == "test":
        monitor.test()
        print("notifica di prova mandata")
        return 0
    if a.monitor_command == "run":
        for m in monitor.run():
            print(f"{datetime.datetime.now():%Y-%m-%d %H:%M} mandato: {m['title']}")
        return 0
    if a.monitor_command == "status":
        data = monitor.status()
        if a.json:
            _print_json(data)
            return 0
        if not data["configured"]:
            print("monitoraggio non configurato: dal Mac, orbit monitor init")
            return 0
        print(f"ntfy, ogni {data['every_minutes']} minuti" + ("" if data["cron"] else " (manca il cron)"))
        print(f"ultimo giro  {_when(data['last_run']) if data['last_run'] else 'mai'}")
        if data["last_error"]:
            print(f"errore       {data['last_error']}")
        if not data["problems"]:
            print("problemi     nessuno")
        for p in data["problems"]:
            state = f"avvisato {_when(p['notified'])}" if p["notified"] else "in attesa di conferma"
            print(f"  {p['status']:<7} {p['scope']} {p['name']}: {p['detail']} ({state})")
        return 0
    raise SrvError("comando incompleto", "orbit monitor --help")


def _sites(names: list[str]) -> str:
    return ", ".join(names) if names else "nessun sito"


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
                print(f"PHP {v['version']:<6} {_sites(v['sites'])}" + ("  (php da riga di comando)" if v["cli"] else ""))
                if v.get("opcache"):
                    print(f"           opcache: {opcache.describe(v['opcache'])}")
        elif kind == "node":
            for v in data["versions"]:
                print(f"Node {v['major']:<4} {v['version']:<9} {_sites(v['sites'])}")
            if data["system"]:
                print(f"Node di sistema {data['system']} (nodesource, /usr/bin/node): i siti senza NODE in site.env")
            if not data["versions"] and not data["system"]:
                print("nessun Node: orbit node install 22")
        else:
            print(f"uv {data['uv']}" if data["uv"] else "uv non installato: arriva con orbit python install <versione>")
            for v in data["versions"]:
                envs = f"; ambienti: {', '.join(v['venvs'])}" if v["venvs"] else ""
                print(f"Python {v['version']:<5} {v['patch']:<8} {_sites(v['sites'])}{envs}")
        return 0

    if cmd == "install":
        if kind == "php":
            done = "installato" if runtimes.php_install(a.version) else "c'era già: pacchetti e impostazioni controllati"
            print(f"PHP {a.version} {done}")
        elif kind == "node":
            before, after = runtimes.node_install(a.version)
            print(f"Node {a.version}: " + (f"già all'ultima versione, {after}" if before == after
                                           else f"{before} → {after}" if before else f"{after} installato in {runtimes.NODE_DIR}/{a.version}"))
        else:
            new, patch = runtimes.python_install(a.version)
            print(f"Python {a.version}: {patch} " + ("installato in " + runtimes.PYTHON_DIR if new else "(c'era già)"))
        print(f"Per usarlo: {kind.upper()}={a.version} in sites/<sito>/site.env, commit, orbit apply <sito>")
        return 0

    if cmd == "remove":
        fn = {"php": runtimes.php_remove, "node": runtimes.node_remove, "python": runtimes.python_remove}[kind]
        r = fn(a.version, a.yes)
        what = {"php": lambda: f"i pacchetti {' '.join(r['packages'])}",
                "node": lambda: (f"Node {r['version']} ({r['path']})" if r["major"] != "system" else
                                 "il Node di sistema " + (r["version"] or "") + ": " + ", ".join(
                                     ([f"il pacchetto {r['package']}"] if r["package"] else []) + r["files"]
                                     + ["la riga di NodeSource dagli aggiornamenti automatici"])),
                "python": lambda: f"Python {r['patch']} da {runtimes.PYTHON_DIR}"}[kind]()
        if not r["done"]:
            name = "il Node di sistema" if a.version == "system" else f"{label} {a.version}"
            print(f"{name}: nessun sito lo usa. orbit {kind} remove {a.version} --yes toglie {what}")
            return 0
        print(f"tolto {what}" if a.version == "system" else f"{label} {a.version} tolto: {what}")
        return 0

    if cmd == "update":
        if kind == "node":
            done = runtimes.node_update()
            for major, before, after in done:
                print(f"Node {major}: {before} → {after}" if before != after else f"Node {major}: {after}, già aggiornato")
            if not done:
                print("nessun Node in /opt/node")
            return 0
        r = runtimes.python_update()
        if r["uv"] is None:
            print("uv non installato: niente da aggiornare")
            return 0
        print(f"uv: {r['uv'][0]} → {r['uv'][1]}" if r["uv"][0] != r["uv"][1] else f"uv {r['uv'][1]}, già aggiornato")
        for minor, (before, after) in r["python"].items():
            print(f"Python {minor}: {before} → {after}" if before != after else f"Python {minor}: {after}, già aggiornato")
        return 0
    raise SrvError("comando incompleto", f"orbit {kind} --help")


def _backup_secrets() -> dict:
    if not sys.stdin.isatty():
        raise SrvError("backup init chiede le chiavi sul terminale", "lancialo tu, non da uno script")
    print("Chiavi di Spaces (Settings → API → Spaces Keys) e una password per il repository restic.")
    print("Salva la password nel tuo gestore di password: senza, i backup non si leggono più.")
    key_id = getpass.getpass("Access key: ").strip()
    secret = getpass.getpass("Secret key: ").strip()
    password = getpass.getpass("Password del repository: ")
    if password != getpass.getpass("Ripeti la password: "):
        raise SrvError("le due password sono diverse")
    if len(password) < 16:
        raise SrvError("password troppo corta", "almeno 16 caratteri")
    return {"key_id": key_id, "secret": secret, "password": password}


def _dump(server: dict, a) -> int:
    if not a.output:
        raise SrvError("il dump va in un file", f"orbit db dump {a.site} -o {a.site}.sql.gz")
    if os.path.exists(a.output):
        raise SrvError(f"{a.output} esiste già", "scegli un altro nome")
    remote.ship(server)
    tmp = f"{a.output}.srv-tmp"
    # dentro ci sono i dati del sito: leggibile solo da chi l'ha scaricato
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


# --- sul server -------------------------------------------------------------

def _apply(site) -> None:
    from . import resources

    changes, reloaded = resources.apply(site)
    if not changes:
        print(f"{site.domain}: nessuna modifica")
    else:
        print(f"{site.domain}: {len(changes)} modifiche applicate")
        for r, details in changes:
            print(f"  {r.path}: {', '.join(details)}")
        if reloaded:
            print(f"  ricaricati: {', '.join(reloaded)}")
    for w in resources.warnings(site):
        print(f"  attenzione: {w}")


def _db_created(site, done: dict) -> None:
    print(f"{site.domain}: database {site.db_name} {'creato' if done['database'] else 'già presente'}, "
          f"utente {site.user} {'creato' if done['user'] else 'già presente'}")
    if done["env"]:
        print(f"  credenziali nel .env (DB_*).{site.env_hint()}")
    else:
        print("  il .env non c'è ancora: le credenziali le scrive orbit site migrate, o orbit db create quando c'è")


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
        raise SrvError(f"db {a.db_command} cambia il database di {site.domain}", "aggiungi --yes per confermare")
    if a.db_command == "import":
        if a.file == "-":
            saved = db.load(site, sys.stdin.buffer)
        else:
            with open(a.file, "rb") as f:
                saved = db.load(site, f)
        print(f"{site.domain}: importato in {site.db_name}, {db.tables(site)} tabelle")
        if saved:
            print(f"  i dati di prima: {saved['path']} ({_size(saved['size'])})")
        return 0
    if a.db_command == "password":
        env = db.password(site)
        print(f"{site.domain}: password nuova" + (f", nel .env.{site.env_hint()}" if env else "; il .env non c'è"))
        return 0
    if a.db_command == "drop":
        saved = db.drop(site)
        if saved is None:
            print(f"{site.domain}: niente da togliere")
        else:
            print(f"{site.domain}: tolti database {site.db_name} e utente {site.user}")
            if saved.get("path"):
                print(f"  backup: {saved['path']} ({_size(saved['size'])})")
        return 0
    raise SrvError("comando incompleto", "orbit db --help")


def _backup(a) -> int:
    from . import backup

    if a.backup_command == "init":
        print(f"repository restic {backup.init(a.repository, json.loads(sys.stdin.read()))}; "
              "backup ogni notte alle 3:30. Prova adesso: orbit backup run --all")
        return 0
    if a.backup_command == "run":
        failed = 0
        for domain, result in backup.run(_domains(a)):
            if isinstance(result, str):
                failed += 1
                print(f"{domain}: backup fallito: {result}")
            else:
                print(f"{domain}: snapshot {result['snapshot']} ({', '.join(result['files'])}), "
                      f"{_size(result['size'])}, {_size(result['added'])} nuovi")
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
            print("backup non configurati: dal Mac, orbit backup init <repository>")
            return 0
        k = data["keep"]
        print(f"repository  {data['repository']}")
        print(f"quando      {data['schedule'] or 'manca il cron'}")
        print(f"conservati  {k['daily']} giornalieri, {k['weekly']} settimanali, {k['monthly']} mensili")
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
                print(f"{site.domain}: nessuno snapshot")
        return 0
    if a.backup_command == "restore":
        if not a.yes:
            raise SrvError(f"backup restore sostituisce .env, database e storage/app di {site.domain}",
                           "aggiungi --yes per confermare")
        r = backup.restore(site, a.snapshot)
        print(f"{site.domain}: rimessi {', '.join(r['restored']) or 'niente'} dallo snapshot {a.snapshot}")
        print(f"  i dati di prima del ripristino sono nello snapshot {r['before']}")
        _apply(site)
        return 0
    raise SrvError("comando incompleto", "orbit backup --help")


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
            print(f"{s['name']:<20} {s['active'] + '/' + s['sub']:<18} da {since:<17} {memory:>7}  {s['description']}")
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
        print(f"{audit.CRON}: orbit audit run --all ogni notte alle 4:00 (log in {audit.LOG})")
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
        types = ", ".join(r["types"]) or "tipo sconosciuto"
        packages = ", ".join(f"{name} {n}" for name, n in r["packages"].items()) or "nessun lockfile"
        print(f"{domain}  [{status}] {detail}")
        print(f"  {types}; {packages}; controllato il {_when(r['at'])}")
        if r.get("error"):
            print(f"  attenzione: {r['error']}")
        if a.audit_command == "run":
            if r["findings"]:
                print(f"  i dettagli: orbit audit show {domain}")
            continue
        for f in r["findings"]:
            what = f"{f['package']} {f['version']}" if f["kind"] == "pacchetto" else f["id"]
            fixed = f"  → {', '.join(f['fixed'])}" if f.get("fixed") else ""
            build = " (solo build)" if f.get("scope") == "build" else ""
            print(f"  {f['severity'] + build:<24} {what}: {f['summary']}{fixed}")
            if f.get("url"):
                print(f"  {'':<24} {f['url']}")
    critical = sum(audit.counts(r)["critica"] for r in results.values())
    return 1 if a.audit_command == "run" and critical else 0


def _security(a) -> int:
    from . import security

    if a.security_command == "unban":
        print(f"sbloccato: {security.unban(a.ip)}")
        return 0
    data = security.report()
    if a.json:
        _print_json(data)
        return 0
    fw, f2b, ssh, up = data["firewall"], data["fail2ban"], data["ssh"], data["updates"]
    print(f"firewall    {'attivo' if fw['active'] else 'SPENTO'}; {fw['default']}")
    for r in fw["rules"]:
        print(f"            {r['to']:<20} {r['action']:<10} {r['from']}")
    print(f"fail2ban    {f2b['banned_now']} IP bloccati adesso ({f2b['banned_total']} in tutto), "
          f"{f2b['failed_now']} tentativi in corso")
    for ip in f2b["banned"]:
        print(f"            bloccato {ip}")
    print("ssh         " + ", ".join(f"{k} {v}" for k, v in ssh.items()))
    for k in data["root_keys"]:
        print(f"chiave root {k['type']} {k['bits']} {k['fingerprint']} {k['comment']}")
    print(f"deploy      {sum(data['deploy_keys'].values())} chiavi in /etc/ssh/authorized_keys ({len(data['deploy_keys'])} utenti)")
    logins = data["logins"]
    print(f"accessi     {logins['failed_24h']} tentativi falliti nelle ultime 24 ore")
    for x in logins["accepted"]:
        print(f"            {_when(x['time'])} {x['user']} da {x['ip']} ({x['method']})")
    pending = "?" if up["pending"] is None else f"{up['pending']} ({up['security']} di sicurezza)"
    print(f"aggiornamenti in attesa {pending}; riavvio {'richiesto' if up['reboot_required'] else 'non serve'}")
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
        print(f"{'':<28} prossima {nxt}, ultima {last}; {r['user']}: {r['command']}")
    return 0


def _redis(a) -> int:
    from . import redis

    if a.redis_command == "install":
        new = redis.install()
        print(f"Redis {redis.version()} " + ("installato" if new else "c'era già") + "; il Redis di sistema è spento e mascherato")
        php = sorted({load_site(d).php for d in list_domains() if load_site(d).redis})
        for v in php:
            if not os.path.isfile(f"/etc/php/{v}/mods-available/redis.ini"):
                print(f"manca l'estensione redis di PHP {v}: orbit php install {v}")
        print("Per usarlo: REDIS=on in sites/<sito>/site.env, commit, orbit apply <sito> (docs/redis.md)")
        return 0
    data = redis.site_list()
    if a.json:
        _print_json({"version": redis.version(), "system": redis.system_state() if redis.installed() else None,
                     "sites": data})
        return 0
    if not redis.installed():
        print("Redis non installato: orbit redis install")
    else:
        print(f"Redis {redis.version()}; servizio di sistema {redis.system_state()}")
    for r in data:
        state = (f"attivo, {_size(r['used_memory'])} usati su {r['maxmemory']}, {r['keys']} chiavi"
                 if r["running"] else "non risponde")
        print(f"{r['site']:<32} {state}")
    if not data:
        print("nessun sito con REDIS=on")
    return 0


def _local(a) -> int:
    from . import ops, resources

    if os.geteuid() != 0:
        raise SrvError("sul server orbit gira come root")

    if a.command == "status":
        data = ops.status()
        if a.json:
            _print_json(data)
            return 0
        m, s, d = data["memory"], data["swap"], data["disk"]
        print(f"carico      {' '.join(f'{x:.2f}' for x in data['load'])}  ({data['cpus']} cpu)")
        print(f"memoria     {_size(m['available'])} libera su {_size(m['total'])}")
        print(f"swap        {_size(s['used'])} usata su {_size(s['total'])}")
        print(f"disco       {_size(d['free'])} libero su {_size(d['total'])} ({d['used'] * 100 // d['total']}% pieno)")
        print(f"servizi     {'fermi: ' + ', '.join(data['failed_units']) if data['failed_units'] else 'tutti attivi'}")
        if data["reboot_required"]:
            print("riavvio     richiesto da un aggiornamento (reboot quando c'è poco traffico)")
        for p in data["programs"]:
            print(f"processo    {p['name']:<28} {p['state']:<9} {p['info']}")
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
                    print(f"  {'':<7} {'':<22} come fare: {c['hint']}")
            fails = sum(c["status"] == doctor.FAIL for c in checks)
            warns = sum(c["status"] == doctor.WARN for c in checks)
            print(f"\n{fails} errori, {warns} avvisi")
        return 1 if any(c["status"] == doctor.FAIL for c in checks) else 0

    if a.command == "sites":
        data = ops.sites()
        if a.json:
            _print_json(data)
            return 0
        for s in data:
            print(s["domain"])
            if not s["created"]:
                print("  non ancora creato sul server: orbit site create " + s["domain"])
                continue
            cert = s["cert"]
            cert_text = f"Let's Encrypt, scade il {cert['expires']} ({cert['days']} giorni)" if cert["type"] == "letsencrypt" else "autofirmato (manca orbit cert)"
            print(f"  tipo        {s['type']}   php {s['php'] or '-'}   utente {s['user']}")
            print(f"  certificato {cert_text}")
            for p in s["programs"]:
                print(f"  processo    {p['name']} {p['state']}")
            if s["code"]:
                c = s["code"]
                print(f"  codice      {c['commit']} del {_when(c['date'])}  {c['subject']}")
            ap = s["applied"]
            print(f"  apply       {ap['commit']} del {_when(ap['at'])}" if ap else "  apply       mai fatto con orbit")
        return 0

    if a.command == "plan":
        result = []
        for domain in _domains(a):
            site = load_site(domain)
            changes = resources.plan(site)
            result.append(resources.plan_json(site, changes))
            if a.json:
                continue
            print(f"{domain}: {len(changes)} modifiche" if changes else f"{domain}: nessuna modifica")
            for r, details in changes:
                sign = {"create": "+", "update": "~", "delete": "-"}[r.action()]
                print(f"  {sign} {r.path}: {', '.join(details)}")
                diff = r.diff()
                if diff:
                    print("".join(f"      {line}" for line in diff.splitlines(True)), end="" if diff.endswith("\n") else "\n")
            for w in resources.warnings(site):
                print(f"  attenzione: {w}")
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

    if a.command == "security":
        return _security(a)

    if a.command == "audit":
        return _audit(a)

    if a.command == "reboot":
        from . import security

        if not a.yes:
            raise SrvError("reboot riavvia il server: i siti restano giù per un minuto o due", "aggiungi --yes")
        security.reboot()
        print("riavvio fra 5 secondi; poi orbit status")
        return 0

    if a.command == "cron":
        return _cron(a)

    if a.command == "db" and a.db_command == "list":
        from . import db

        rows = db.databases()
        if a.json:
            _print_json(rows)
        elif not db.installed():
            print("MySQL non è installato (MYSQL=1 ./bootstrap.sh)")
        elif not rows:
            print("nessun database")
        else:
            for r in rows:
                print(f"{r['name']:<28} {_size(r['size']):>7}  {r['tables']:>3} tabelle  {r['site'] or 'nessun sito'}")
        return 0

    site = load_site(a.site)

    if a.command == "db":
        return _db(a, site)

    if a.command == "deploy":
        return ops.deploy(site)

    if a.command == "cert":
        code = ops.cert(site)
        if code == 0:
            # i link di nginx passano dal certificato autofirmato a quello vero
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
        print("riavviati: " + ", ".join(ops.restart(site, a.what)))
        return 0

    if a.command == "artisan":
        if site.type != "laravel":
            raise SrvError(f"{site.domain} è un sito {site.type}: artisan c'è solo nei siti laravel")
        args = a.args[1:] if a.args[:1] == ["--"] else a.args
        return ops.artisan(site, args)

    if a.command == "site" and a.site_command == "create":
        state = ops.site_prepare(site)
        if a.prepare:
            _print_json(state)
            return 0
        if ops.site_clone(site, state["pubkey"]):
            print(f"clonato {site.repo} ({site.branch}) in {site.app}")
        _apply(site)
        if site.db == "mysql":
            from . import db

            _db_created(site, db.create(site))
        env = f"  orbit site migrate {site.domain}     (oppure copia il .env a mano)\n" if site.type != "static" else ""
        print(f"\nProssimi passi:\n{env}"
              f"  orbit deploy {site.domain}\n  curl -k --resolve {site.domain}:443:<ip-server> https://{site.domain}/\n"
              f"  cambio DNS, poi orbit cert {site.domain}")
        return 0

    if a.command == "site" and a.site_command == "remove":
        preview = ops.remove_preview(site, a.purge)
        if not a.yes:
            print(f"orbit site remove {site.domain} toglierebbe:" if preview else f"{site.domain}: niente da togliere")
            for p in preview:
                print(f"  - {p}")
            if not a.purge:
                print(f"restano l'utente {site.user} e {site.home} (codice, .env, dati): --purge li toglie, dopo un backup")
            raise SrvError("niente tolto", "aggiungi --yes per confermare")
        done = ops.site_remove(site, a.purge)
        print(f"{site.domain}: tolti {len(done['removed'])} file")
        for path in done["removed"]:
            print(f"  - {path}")
        if done["reloaded"]:
            print(f"  ricaricati: {', '.join(done['reloaded'])}")
        if done["cert"]:
            print("  certificato Let's Encrypt tolto")
        if done.get("db_backup"):
            print(f"  database {site.db_name} tolto, backup: {done['db_backup']['path']}")
        if done["backup"]:
            b = done["backup"]
            print(f"  backup di {site.home}: {b['path']} ({_size(b['size'])}), poi utente e home tolti")
        else:
            print(f"  restano l'utente {site.user} e {site.home}")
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
            copied.append(f"MySQL {site.db_name} ({m['tables']} tabelle, dump di {_size(m['size'])})")
        copied.append(f"storage/app ({done['storage_files']} file, {_size(done['storage_bytes'])})")
        if site.migrate_paths:
            copied.append(f"{' '.join(site.migrate_paths)} ({done['extra_files']} file, {_size(done['extra_bytes'])})")
        print(f"{site.domain}: copiati {', '.join(copied)}")
        if done["mysql"] and done["mysql"]["backup"]:
            print(f"  i dati MySQL di prima: {done['mysql']['backup']['path']}")
        if done["db_env"]:
            print("  credenziali del database nuovo nel .env (DB_*), al posto di quelle del vecchio server")
        if done["stale_keys"]:
            print(f"  attenzione: nel .env puntano ancora al vecchio server: {', '.join(done['stale_keys'])}"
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
            print(f"{a.key} {'aggiornata' if existed else 'aggiunta'}.{site.env_hint()}")
            return 0
        if a.env_command == "unset":
            if not a.yes:
                raise SrvError(f"env unset toglie {a.key} dal .env di {site.domain}", "aggiungi --yes per confermare")
            print(f"{a.key} tolta" if ops.env_unset(site, a.key) else f"{a.key} non c'era")
            return 0
        if a.env_command == "read":
            ops.env_read(site)
            return 0
        if a.env_command == "write":
            _print_json(ops.env_write(site, sys.stdin.buffer.read(), a.base, a.check))
            return 0
    raise SrvError("comando incompleto", "orbit --help")


def main(argv: list[str]) -> int:
    parser = _parser()
    a = parser.parse_args(argv)
    if not a.command or any(a.command == c and not getattr(a, f"{c}_command") for c in ("env", "old", "site", "db", "backup", "dns", "monitor", "php", "node", "python", "redis", "service", "cron",
                                                         "security", "audit")):
        parser.print_help()
        return 2
    try:
        on_server = a.local or os.path.exists(SERVER_MARKER)
        if a.command == "ui":
            if on_server:
                raise SrvError("orbit ui si lancia dal Mac")
            from . import ui
            return ui.run()
        mac_only = (a.command == "old" or (a.command == "site" and a.site_command in ("new", "migrate"))
                    or (a.command == "env" and a.env_command in ("pull", "push")) or a.command == "dns")
        if mac_only and on_server:
            raise SrvError(f"orbit {a.command} {getattr(a, a.command + '_command')} si lancia dal Mac",
                           "sul server non ci sono il repository in git né l'accesso al vecchio server")
        if mac_only or (a.command == "site" and a.site_command in ("create", "remove") and not on_server):
            return _mac(a)
        if a.command == "site" and a.site_command == "receive" and not on_server:
            raise SrvError("site receive lo usa orbit site migrate, sul server")
        if a.command == "env" and a.env_command in ("read", "write") and not on_server:
            raise SrvError(f"env {a.env_command} lo usano orbit env pull e push, sul server")
        if on_server:
            return _local(a)
        return _forward(a, argv)
    except SrvError as e:
        sys.stdout.flush()  # via ssh l'output già stampato deve arrivare prima dell'errore
        print(f"errore: {e.message}", file=sys.stderr)
        if e.hint:
            print(f"come fare: {e.hint}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def entry() -> None:
    """The orbit command installed by pip (pyproject.toml)."""
    sys.exit(main(sys.argv[1:]))
