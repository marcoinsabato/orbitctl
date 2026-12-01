"""orbit site new|create|migrate, from your computer. new writes sites/<domain>/; create and migrate
prepare locally what is needed (deploy key on GitHub, data from the old server) and orbit --local
does the rest on the server (ops.py)."""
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
    """The domain without its extension, dots turned into dashes: staging.shop.example.net -> staging-shop-example."""
    return domain.rsplit(".", 1)[0].replace(".", "-")[:32]


def blocks(text: str, enabled: set[str]) -> str:
    """Keeps the lines between '# [name]' and '# [/name]' only if name is in enabled; removes the markers."""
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


# the Node version of new sites with npm or SSR (orbit node install 22)
DEFAULT_NODE = "22"

# workers and crons already run on the old server: two copies would run the same jobs (docs/site.md)
_WORKERS_OFF = "# programs and crons off while the site is also on the old server: turn them on at the DNS switch\nWORKERS=off\n"


def _cert_email() -> str:
    for domain in list_domains():
        return load_site(domain).cert_email
    return ""


# the first port for Next.js; later sites take the next free one
FIRST_PORT = 3000


def free_port() -> str:
    taken = {load_site(d).port for d in list_domains()}
    port = FIRST_PORT
    while str(port) in taken:
        port += 1
    return str(port)


def _check_type(kind: str, php: str | None, db: str | None, ssr: bool, storage_link: bool,
                webroot: str | None, port: str | None) -> None:
    """The site new options that do not apply to the site type."""
    if kind not in TYPES:
        raise SrvError(f"invalid --type {kind}", f"one of {', '.join(TYPES)}")
    if php and kind not in PHP_TYPES:
        raise SrvError(f"--php is not needed for a {kind} site", "PHP only for laravel and php")
    if db and kind == "static":
        raise SrvError("--db is not needed for a static site")
    for flag, on in (("--ssr", ssr), ("--storage-link", storage_link)):
        if on and kind != "laravel":
            raise SrvError(f"{flag} only applies to laravel sites")
    if webroot and kind not in ("php", "static"):
        raise SrvError(f"--webroot only applies to php and static sites", "Laravel and Next.js use public/")
    if port and kind != "nextjs":
        raise SrvError("--port only applies to nextjs sites")


def new(domain: str, from_old: bool = False, user: str | None = None, php: str | None = None,
        repo: str | None = None, branch: str | None = None, aliases: str | None = None,
        npm: bool = False, ssr: bool = False, cert_email: str | None = None, db: str | None = None,
        storage_link: bool = False, kind: str = "laravel", webroot: str | None = None,
        port: str | None = None) -> dict:
    if not _DOMAIN.fullmatch(domain):
        raise SrvError(f"invalid domain: {domain}")
    _check_type(kind, php, db, ssr, storage_link, webroot, port)
    site_dir = os.path.join(SITES_DIR, domain)
    if os.path.exists(site_dir):
        raise SrvError(f"sites/{domain}/ already exists", f"edit the files by hand, or orbit plan {domain}")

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
        raise SrvError("the repository is missing", "--repo git@github.com:<user>/<repo>.git")
    if not values["CERT_EMAIL"]:
        raise SrvError("the email for Let's Encrypt is missing", "--cert-email <email>")
    taken = {load_site(d).user: d for d in list_domains()}
    if values["SITE_USER"] in taken:
        raise SrvError(f"user {values['SITE_USER']} already belongs to {taken[values['SITE_USER']]}", "--user <other name>")
    if kind == "nextjs":
        ports = {load_site(d).port: d for d in list_domains()}
        if port and port in ports:
            raise SrvError(f"port {port} already belongs to {ports[port]}", "--port <other port>, or nothing for the first free one")
        port = port or free_port()

    supervisor = cron = nginx_extra = None
    queue = sqlite = False
    if info:
        supervisor, cron = old.supervisor_conf(info), old.cron_file(info)
        nginx_extra, nginx_notes = old.nginx_extra_conf(info)
        notes += nginx_notes
        # Inertia SSR: Laravel only
        ssr = kind == "laravel" and (ssr or info["ssr"] or "${SITE_USER}-ssr]" in (supervisor or ""))
        queue = "queue:work" in (supervisor or "")
        storage_link = storage_link or info.get("storage_link", False)
        sqlite = info["db"] == "sqlite"
        if info["db"] == "mysql":
            db = db or "mysql"
            notes.append(f"uses MySQL ({info['db_name']}): site create creates the database, site migrate copies the data")
        elif info["db"] not in ("sqlite", "?"):
            notes.append(f"uses {info['db']}: orbit only handles SQLite and MySQL")
        if info["package_json"] and not (npm or ssr) and kind != "nextjs":
            notes.append("there is a package.json: if the assets are not in the repository, run again with --npm")
        if "queue:work" in (cron or ""):
            notes.append("the cron runs queue:work: better a worker in supervisor.conf")
        if supervisor or cron:
            notes.append("WORKERS=off in site.env: programs and crons start only when you remove it, at the DNS switch")
        if info["repo"] and not info["repo"].startswith("git@github.com:"):
            notes.append(f"repository not on GitHub ({info['repo']}): add the deploy key by hand")
    if ssr and "${SITE_USER}-ssr]" not in (supervisor or ""):
        ssr_block = old.program_conf("ssr", "/home/${SITE_USER}/bin/node /home/${SITE_USER}/${DOMAIN}/bootstrap/ssr/app.js")
        supervisor = ssr_block + ("\n" + supervisor if supervisor else "")

    if db not in (None, "mysql", "pgsql"):
        raise SrvError(f"invalid --db {db}", "--db mysql or --db pgsql, or nothing for SQLite")
    # the parts of deploy.sh: all for Laravel, only npm for php and static (templates/types/<type>/deploy.sh)
    enabled = {name for name, on in (("npm", npm or ssr), ("build", npm and not ssr), ("ssr", ssr),
                                    ("sqlite", kind == "laravel" and not db and (sqlite or not info)),
                                    ("queue", queue), ("storage", storage_link)) if on}
    node = kind == "nextjs" or npm or ssr or "/bin/node " in (supervisor or "") + (cron or "")
    site_env = blocks(read(template_path("site/site.env")), {"php"} if values["PHP"] else set())
    files = {
        "site.env": render(site_env, values) + (f"DB={db}\n" if db else "")
                    + (f"NODE={DEFAULT_NODE}\n" if node else "")
                    + (f"WEBROOT={webroot.strip('/')}\n" if webroot else "")
                    + (f"# the local port of next start, one per site\nPORT={port}\n" if kind == "nextjs" else "")
                    + (_WORKERS_OFF if info and (supervisor or cron) else ""),
        "deploy.sh": blocks(read(template_path(f"types/{kind}/deploy.sh")), enabled),
    }
    if kind == "static" and npm and not webroot:
        notes.append("with --npm the build must be served from its own folder: WEBROOT=dist (or the project's) in site.env")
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
    """Adds the site's key to the repository's deploy keys, read only, with gh."""
    repo = github_repo(repo_url)
    if not repo:
        raise SrvError(f"{repo_url} is not on GitHub: add the deploy key by hand", pubkey)
    if not shutil.which("gh"):
        raise SrvError("gh is not installed: add the deploy key by hand",
                       f"on GitHub, {repo} → Settings → Deploy keys, read only:\n  {pubkey}")
    r = subprocess.run(["gh", "repo", "deploy-key", "list", "-R", repo, "--json", "key"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"gh cannot read the deploy keys of {repo}: {r.stderr.strip()}", "gh auth status")
    body = pubkey.split()[1]
    if any(body in k["key"] for k in json.loads(r.stdout or "[]")):
        return "already there"
    with tempfile.NamedTemporaryFile("w", suffix=".pub") as f:
        f.write(pubkey + "\n")
        f.flush()
        r = subprocess.run(["gh", "repo", "deploy-key", "add", f.name, "-R", repo, "-t", title],
                           capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"gh did not add the deploy key to {repo}: {r.stderr.strip()}", "gh auth status")
    return "added"


def create(domain: str) -> int:
    site = load_site(domain)
    server = load_server()
    remote.ship(server)
    state = json.loads(remote.capture(server, ["site", "create", domain, "--prepare"]))
    if not state["cloned"]:
        title = f"srv {server['HOST']} {site.user}"
        print(f"deploy key on GitHub: {ensure_deploy_key(site.repo, state['pubkey'], title)}")
    return remote.run(server, ["site", "create", domain])


# --- remove -----------------------------------------------------------------

def remove_deploy_key(repo_url: str, title: str) -> str:
    repo = github_repo(repo_url)
    if not repo or not shutil.which("gh"):
        return f"remove it from the repository by hand ({title})"
    r = subprocess.run(["gh", "repo", "deploy-key", "list", "-R", repo, "--json", "id,title"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return f"gh cannot read the deploy keys of {repo}: {r.stderr.strip()}"
    ids = [str(k["id"]) for k in json.loads(r.stdout or "[]") if k["title"] == title]
    for key_id in ids:
        subprocess.run(["gh", "repo", "deploy-key", "delete", key_id, "-R", repo], capture_output=True, check=True)
    return "removed" if ids else "was not there"


def remove(domain: str, yes: bool, purge: bool) -> int:
    site = load_site(domain)
    server = load_server()
    remote.ship(server)
    code = remote.run(server, ["site", "remove", domain] + (["--yes"] if yes else []) + (["--purge"] if purge else []))
    if code == 0 and yes:
        if purge:
            # the site's key no longer exists: the deploy key on GitHub is not needed
            title = f"srv {server['HOST']} {site.user}"
            print(f"deploy key on GitHub: {remove_deploy_key(site.repo, title)}")
        print(f"\nTo finish, if the site is not coming back: git rm -r sites/{domain} && git commit -m \"chore: remove {domain}\"")
    return code


# --- migrate ----------------------------------------------------------------

def migrate(domain: str, from_user: str | None, overwrite: bool, down: bool) -> int:
    site = load_site(domain)
    info = old.find(domain)
    if from_user:
        info["user"], info["app"] = from_user, f"/home/{from_user}/{domain}"
    mysql = info["db"] == "mysql"
    if info["db"] not in ("sqlite", "mysql", "?"):
        raise SrvError(f"{domain} uses {info['db']}: orbit site migrate only copies SQLite and MySQL")
    if mysql and site.db != "mysql":
        raise SrvError(f"on the old server {domain} uses MySQL, but site.env has no DB=mysql",
                       f"add DB=mysql to sites/{domain}/site.env, commit, orbit db create {domain}")
    if mysql and not info["db_name"]:
        raise SrvError("the old server's .env does not say which database (DB_DATABASE)")
    if not info["has_env"]:
        raise SrvError(f"{info['app']}/.env is missing on the old server", "--from <user> if the site is elsewhere")
    server = load_server()
    remote.ship(server)
    receive = ["site", "receive", domain, "--old-home", f"/home/{info['user']}"] + (["--overwrite"] if overwrite else [])
    # before --down, which turns the old site off: the new site must be able to receive
    remote.capture(server, receive + ["--check"])
    if down:
        print(f"{domain} in maintenance mode on the old server (artisan down); to turn it back on: artisan up")
    if site.migrate_paths:
        print(f"also {', '.join(site.migrate_paths)}" + (f", except {', '.join(site.migrate_exclude)}" if site.migrate_exclude else ""))
    return remote.pipe(old.export_command(info, down, info["db_name"] if mysql else None,
                                          site.migrate_paths, site.migrate_exclude),
                       old.export_script(), server, receive)
