"""orbit site new|create|migrate, dal Mac. new scrive sites/<dominio>/; create e migrate
preparano sul Mac quello che serve (deploy key su GitHub, dati dal vecchio server) e il
resto lo fa orbit --local sul server (ops.py)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile

from . import old, remote
from .config import PHP_TYPES, SITES_DIR, template_path, TYPES, SrvError, list_domains, load_server, load_site, read
from .render import render
from .resources import site_files

_DOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
_BLOCK = re.compile(r"^# \[(/?)([a-z]+)\]$")


# --- new --------------------------------------------------------------------

def default_user(domain: str) -> str:
    """Il dominio senza estensione, con i punti in trattini: staging.shop.example.net -> staging-shop-example."""
    return domain.rsplit(".", 1)[0].replace(".", "-")[:32]


def blocks(text: str, enabled: set[str]) -> str:
    """Tiene le righe tra '# [nome]' e '# [/nome]' solo se nome è in enabled; toglie i marcatori."""
    out, skip = [], []
    for line in text.splitlines(True):
        m = _BLOCK.match(line.rstrip("\n"))
        if m:
            if m.group(1):
                skip.pop()
            else:
                skip.append(m.group(2) not in enabled)
            continue
        if not any(skip):
            out.append(line)
    return "".join(out)


# la versione di Node dei siti nuovi con npm o SSR (orbit node install 22)
DEFAULT_NODE = "22"

# worker e cron girano già sul vecchio server: due copie farebbero gli stessi job (docs/site.md)
_WORKERS_OFF = "# processi e cron spenti finché il sito è anche sul vecchio server: via al cambio DNS\nWORKERS=off\n"


def _cert_email() -> str:
    for domain in list_domains():
        return load_site(domain).cert_email
    return ""


# la prima porta per Next.js; i siti dopo prendono la successiva libera
FIRST_PORT = 3000


def free_port() -> str:
    taken = {load_site(d).port for d in list_domains()}
    port = FIRST_PORT
    while str(port) in taken:
        port += 1
    return str(port)


def _check_type(kind: str, php: str | None, db: str | None, ssr: bool, storage_link: bool,
                webroot: str | None, port: str | None) -> None:
    """Le opzioni di site new che non valgono per il tipo di sito."""
    if kind not in TYPES:
        raise SrvError(f"--type {kind} non valido", f"uno tra {', '.join(TYPES)}")
    if php and kind not in PHP_TYPES:
        raise SrvError(f"--php non serve per un sito {kind}", "PHP solo per laravel e php")
    if db and kind == "static":
        raise SrvError("--db non serve per un sito static")
    for flag, on in (("--ssr", ssr), ("--storage-link", storage_link)):
        if on and kind != "laravel":
            raise SrvError(f"{flag} vale solo per i siti laravel")
    if webroot and kind not in ("php", "static"):
        raise SrvError(f"--webroot vale solo per i siti php e static", "Laravel e Next.js usano public/")
    if port and kind != "nextjs":
        raise SrvError("--port vale solo per i siti nextjs")


def new(domain: str, from_old: bool = False, user: str | None = None, php: str | None = None,
        repo: str | None = None, branch: str | None = None, aliases: str | None = None,
        npm: bool = False, ssr: bool = False, cert_email: str | None = None, db: str | None = None,
        storage_link: bool = False, kind: str = "laravel", webroot: str | None = None,
        port: str | None = None) -> dict:
    if not _DOMAIN.fullmatch(domain):
        raise SrvError(f"dominio non valido: {domain}")
    _check_type(kind, php, db, ssr, storage_link, webroot, port)
    site_dir = os.path.join(SITES_DIR, domain)
    if os.path.exists(site_dir):
        raise SrvError(f"sites/{domain}/ esiste già", f"modifica i file a mano, oppure orbit plan {domain}")

    info = old.find(domain) if from_old else None
    notes = []
    values = {
        "DOMAIN": domain,
        "TYPE": kind,
        "ALIASES": aliases if aliases is not None else " ".join(info["aliases"]) if info
                   else f"www.{domain}" if domain.count(".") == 1 else "",
        "SITE_USER": user or default_user(domain),
        "PHP": (php or (info and info["php"]) or "8.4") if kind in PHP_TYPES else "",
        "REPO": repo or (info and info["repo"]) or "",
        "BRANCH": branch or (info and info["branch"]) or "main",
        "CERT_EMAIL": cert_email or _cert_email(),
    }
    if not values["REPO"]:
        raise SrvError("manca il repository", "--repo git@github.com:<utente>/<repo>.git")
    if not values["CERT_EMAIL"]:
        raise SrvError("manca l'email per Let's Encrypt", "--cert-email <email>")
    taken = {load_site(d).user: d for d in list_domains()}
    if values["SITE_USER"] in taken:
        raise SrvError(f"l'utente {values['SITE_USER']} è già di {taken[values['SITE_USER']]}", "--user <altro nome>")
    if kind == "nextjs":
        ports = {load_site(d).port: d for d in list_domains()}
        if port and port in ports:
            raise SrvError(f"la porta {port} è già di {ports[port]}", "--port <altra porta>, oppure niente per la prima libera")
        port = port or free_port()

    supervisor = cron = nginx_extra = None
    queue = sqlite = False
    if info:
        supervisor, cron = old.supervisor_conf(info), old.cron_file(info)
        nginx_extra, nginx_notes = old.nginx_extra_conf(info)
        notes += nginx_notes
        # SSR di Inertia: solo Laravel
        ssr = kind == "laravel" and (ssr or info["ssr"] or "${SITE_USER}-ssr]" in (supervisor or ""))
        queue = "queue:work" in (supervisor or "")
        storage_link = storage_link or info.get("storage_link", False)
        sqlite = info["db"] == "sqlite"
        if info["db"] == "mysql":
            db = db or "mysql"
            notes.append(f"usa MySQL ({info['db_name']}): site create crea il database, site migrate copia i dati")
        elif info["db"] not in ("sqlite", "?"):
            notes.append(f"usa {info['db']}: orbit gestisce solo SQLite e MySQL")
        if info["package_json"] and not (npm or ssr) and kind != "nextjs":
            notes.append("c'è package.json: se gli asset non sono nel repository, rilancia con --npm")
        if "queue:work" in (cron or ""):
            notes.append("il cron lancia queue:work: meglio un worker in supervisor.conf")
        if supervisor or cron:
            notes.append("WORKERS=off in site.env: processi e cron partono solo quando lo togli, al cambio DNS")
        if info["repo"] and not info["repo"].startswith("git@github.com:"):
            notes.append(f"repository non su GitHub ({info['repo']}): la deploy key va aggiunta a mano")
    if ssr and "${SITE_USER}-ssr]" not in (supervisor or ""):
        ssr_block = old.program_conf("ssr", "/home/${SITE_USER}/bin/node /home/${SITE_USER}/${DOMAIN}/bootstrap/ssr/app.js")
        supervisor = ssr_block + ("\n" + supervisor if supervisor else "")

    if db not in (None, "mysql"):
        raise SrvError(f"--db {db} non valido", "--db mysql, oppure niente per SQLite")
    # le parti di deploy.sh: tutte per Laravel, solo npm per php e static (templates/types/<tipo>/deploy.sh)
    enabled = {name for name, on in (("npm", npm or ssr), ("build", npm and not ssr), ("ssr", ssr),
                                    ("sqlite", kind == "laravel" and db != "mysql" and (sqlite or not info)),
                                    ("queue", queue), ("storage", storage_link)) if on}
    node = kind == "nextjs" or npm or ssr or "/bin/node " in (supervisor or "") + (cron or "")
    site_env = blocks(read(template_path("site/site.env")), {"php"} if values["PHP"] else set())
    files = {
        "site.env": render(site_env, values) + ("DB=mysql\n" if db == "mysql" else "")
                    + (f"NODE={DEFAULT_NODE}\n" if node else "")
                    + (f"WEBROOT={webroot.strip('/')}\n" if webroot else "")
                    + (f"# la porta locale di next start, una per sito\nPORT={port}\n" if kind == "nextjs" else "")
                    + (_WORKERS_OFF if info and (supervisor or cron) else ""),
        "deploy.sh": blocks(read(template_path(f"types/{kind}/deploy.sh")), enabled),
    }
    if kind == "static" and npm and not webroot:
        notes.append("con --npm la build va servita da una sua cartella: WEBROOT=dist (o quella del progetto) in site.env")
    if supervisor:
        files["supervisor.conf"] = supervisor
    if cron:
        files["cron"] = cron
    if nginx_extra:
        files["nginx-extra.conf"] = nginx_extra

    os.makedirs(site_dir)
    for name, text in files.items():
        path = os.path.join(site_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if name == "deploy.sh":
            os.chmod(path, 0o755)
    try:
        site_files(load_site(domain))
    except SrvError:
        shutil.rmtree(site_dir)
        raise
    return {"dir": f"sites/{domain}", "files": sorted(files), "values": values, "notes": notes}


# --- create -----------------------------------------------------------------

def github_repo(url: str) -> str | None:
    m = re.fullmatch(r"(?:ssh://)?git@github\.com[:/](.+?)(?:\.git)?", url)
    return m.group(1) if m else None


def ensure_deploy_key(repo_url: str, pubkey: str, title: str) -> str:
    """Aggiunge la chiave del sito alle deploy key del repository, in sola lettura, con gh."""
    repo = github_repo(repo_url)
    if not repo:
        raise SrvError(f"{repo_url} non è su GitHub: la deploy key va aggiunta a mano", pubkey)
    if not shutil.which("gh"):
        raise SrvError("gh non è installato: la deploy key va aggiunta a mano",
                       f"su GitHub, {repo} → Settings → Deploy keys, sola lettura:\n  {pubkey}")
    r = subprocess.run(["gh", "repo", "deploy-key", "list", "-R", repo, "--json", "key"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"gh non legge le deploy key di {repo}: {r.stderr.strip()}", "gh auth status")
    body = pubkey.split()[1]
    if any(body in k["key"] for k in json.loads(r.stdout or "[]")):
        return "già presente"
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(pubkey + "\n")
        f.flush()
        r = subprocess.run(["gh", "repo", "deploy-key", "add", f.name, "-R", repo, "-t", title],
                           capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"gh non ha aggiunto la deploy key a {repo}: {r.stderr.strip()}", "gh auth status")
    return "aggiunta"


def create(domain: str) -> int:
    site = load_site(domain)
    server = load_server()
    remote.ship(server)
    state = json.loads(remote.capture(server, ["site", "create", domain, "--prepare"]))
    if not state["cloned"]:
        title = f"srv {server['HOST']} {site.user}"
        print(f"deploy key su GitHub: {ensure_deploy_key(site.repo, state['pubkey'], title)}")
    return remote.run(server, ["site", "create", domain])


# --- remove -----------------------------------------------------------------

def remove_deploy_key(repo_url: str, title: str) -> str:
    repo = github_repo(repo_url)
    if not repo or not shutil.which("gh"):
        return f"da togliere a mano dal repository ({title})"
    r = subprocess.run(["gh", "repo", "deploy-key", "list", "-R", repo, "--json", "id,title"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return f"gh non legge le deploy key di {repo}: {r.stderr.strip()}"
    ids = [str(k["id"]) for k in json.loads(r.stdout or "[]") if k["title"] == title]
    for key_id in ids:
        subprocess.run(["gh", "repo", "deploy-key", "delete", key_id, "-R", repo], capture_output=True, check=True)
    return "tolta" if ids else "non c'era"


def remove(domain: str, yes: bool, purge: bool) -> int:
    site = load_site(domain)
    server = load_server()
    remote.ship(server)
    code = remote.run(server, ["site", "remove", domain] + (["--yes"] if yes else []) + (["--purge"] if purge else []))
    if code == 0 and yes:
        if purge:
            # la chiave del sito non esiste più: la deploy key su GitHub non serve
            print(f"deploy key su GitHub: {remove_deploy_key(site.repo, f'srv {server['HOST']} {site.user}')}")
        print(f"\nPer finire, se il sito non torna: git rm -r sites/{domain} && git commit -m \"chore: tolto {domain}\"")
    return code


# --- migrate ----------------------------------------------------------------

def migrate(domain: str, from_user: str | None, overwrite: bool, down: bool) -> int:
    site = load_site(domain)
    info = old.find(domain)
    if from_user:
        info["user"], info["app"] = from_user, f"/home/{from_user}/{domain}"
    mysql = info["db"] == "mysql"
    if info["db"] not in ("sqlite", "mysql", "?"):
        raise SrvError(f"{domain} usa {info['db']}: orbit site migrate copia solo SQLite e MySQL")
    if mysql and site.db != "mysql":
        raise SrvError(f"sul vecchio server {domain} usa MySQL, ma in site.env manca DB=mysql",
                       f"aggiungi DB=mysql in sites/{domain}/site.env, commit, orbit db create {domain}")
    if mysql and not info["db_name"]:
        raise SrvError("il .env del vecchio server non dice quale database (DB_DATABASE)")
    if not info["has_env"]:
        raise SrvError(f"sul vecchio server manca {info['app']}/.env", "--from <utente> se il sito è altrove")
    server = load_server()
    remote.ship(server)
    receive = ["site", "receive", domain, "--old-home", f"/home/{info['user']}"] + (["--overwrite"] if overwrite else [])
    # prima del --down, che spegne il vecchio sito: il sito nuovo deve poter ricevere
    remote.capture(server, receive + ["--check"])
    if down:
        print(f"{domain} in manutenzione sul vecchio server (artisan down); per riaccenderlo: artisan up")
    if site.migrate_paths:
        print(f"anche {', '.join(site.migrate_paths)}" + (f", tranne {', '.join(site.migrate_exclude)}" if site.migrate_exclude else ""))
    return remote.pipe(old.export_command(info, down, info["db_name"] if mysql else None,
                                          site.migrate_paths, site.migrate_exclude),
                       old.export_script(), server, receive)
