"""Configurazione: site.env dei siti e server.env, letti come righe NOME=valore (non eseguiti come bash)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

# The orbitctl package: code, templates and bootstrap.sh.
ENGINE = os.path.dirname(os.path.realpath(__file__))


def find_project(start: str | None = None) -> str:
    """The project folder (server.env, sites/, keys/): ORBIT_PROJECT if set, otherwise the first
    folder with a server.env from the current directory up; if there is none, the current directory."""
    if os.environ.get("ORBIT_PROJECT"):
        return os.path.realpath(os.environ["ORBIT_PROJECT"])
    here = os.path.realpath(start or os.getcwd())
    path = here
    while not os.path.isfile(os.path.join(path, "server.env")):
        parent = os.path.dirname(path)
        if parent == path:
            return here
        path = parent
    return path


PROJECT = find_project()
# orbit started by orbit (the dashboard, ssh pipes) works on the same project
os.environ["ORBIT_PROJECT"] = PROJECT
SITES_DIR = os.path.join(PROJECT, "sites")


def template_path(name: str) -> str:
    """A template: the project's own copy in templates/ if there is one, otherwise the package's."""
    own = os.path.join(PROJECT, "templates", name)
    return own if os.path.isfile(own) else os.path.join(ENGINE, "templates", name)


class SrvError(Exception):
    """Errore da mostrare all'utente, con un suggerimento su cosa fare."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint


_LINE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def parse_env(text: str, source: str) -> dict[str, str]:
    values = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            raise SrvError(f"{source}:{n}: riga non valida: {raw}", "il formato è NOME=valore")
        key, value = m.group(1), m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# I tipi di sito (TYPE in site.env, docs/site-config.md): modelli in templates/types/<tipo>/
TYPES = ("laravel", "php", "static", "nextjs")
TYPE_NAMES = {"laravel": "Laravel", "php": "PHP", "static": "statico", "nextjs": "Next.js"}
# i tipi con PHP-FPM: pool del sito e PHP obbligatorio
PHP_TYPES = ("laravel", "php")


@dataclass
class Site:
    domain: str
    aliases: str
    user: str
    php: str
    repo: str
    branch: str
    cert_email: str
    upload_max: str
    dir: str
    db: str = ""
    db_name: str = ""
    workers: bool = True
    node: str = ""
    python: str = ""
    redis: bool = False
    redis_memory: str = "128mb"
    migrate_paths: tuple[str, ...] = ()
    migrate_exclude: tuple[str, ...] = ()
    type: str = "laravel"
    webroot: str = ""
    port: str = ""

    @property
    def home(self) -> str:
        return f"/home/{self.user}"

    @property
    def uses_php(self) -> bool:
        """Il sito ha un pool PHP-FPM (laravel, php)."""
        return self.type in PHP_TYPES

    @property
    def docroot(self) -> str:
        """La root di nginx: public/ per Laravel e Next.js, WEBROOT (o la cartella del sito) per php e static."""
        if self.type in ("laravel", "nextjs"):
            return f"{self.app}/public"
        return f"{self.app}/{self.webroot}" if self.webroot else self.app

    @property
    def app(self) -> str:
        return f"{self.home}/{self.domain}"

    @property
    def redis_socket(self) -> str:
        return f"{self.home}/.redis/redis.sock"

    def vars(self) -> dict[str, str]:
        """Le variabili che i modelli possono usare (vedi render.py)."""
        return {
            "DOMAIN": self.domain,
            "ALIASES": self.aliases,
            "SITE_USER": self.user,
            "PHP": self.php,
            "NODE": self.node,
            "PYTHON": self.python,
            "BRANCH": self.branch,
            "UPLOAD_MAX": self.upload_max,
            "REDIS_MEMORY": self.redis_memory,
            "DOCROOT": self.docroot,
            "PORT": self.port,
            "TYPE_NAME": TYPE_NAMES[self.type],
        }

    def env_reload(self) -> tuple[str, list[str]] | None:
        """Perché il sito usi il .env nuovo: cosa fare e il comando di orbit. None: lo rilegge da solo (php, static)."""
        if self.type == "laravel":
            # Laravel legge il .env nuovo solo dopo aver rifatto la cache della configurazione
            return "optimize, perché Laravel usi il .env nuovo", ["artisan", self.domain, "--", "optimize"]
        if self.type == "nextjs":
            # next start legge il .env all'avvio; le NEXT_PUBLIC_* invece sono nella build: orbit deploy
            return "il riavvio di Next.js, perché usi il .env nuovo", ["restart", self.domain, "next"]
        return None

    def env_hint(self) -> str:
        """La frase dopo una modifica al .env: il comando per usarlo, o niente."""
        todo = self.env_reload()
        if todo is None:
            return ""
        extra = f" (le NEXT_PUBLIC_* con orbit deploy {self.domain})" if self.type == "nextjs" else ""
        return f" Perché il sito usi il .env nuovo: orbit {' '.join(todo[1])}{extra}"

    def file(self, name: str) -> str | None:
        path = os.path.join(self.dir, name)
        return path if os.path.isfile(path) else None


_PATH = re.compile(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*")

REQUIRED = ("DOMAIN", "SITE_USER", "REPO", "BRANCH", "CERT_EMAIL")


def _bad_path(path: str) -> bool:
    parts = path.split("/")
    return not _PATH.fullmatch(path) or ".." in parts or "." in parts or parts[0] == ".git"


def load_site(domain: str) -> Site:
    site_dir = os.path.join(SITES_DIR, domain)
    env_path = os.path.join(site_dir, "site.env")
    if not os.path.isfile(env_path):
        known = ", ".join(list_domains()) or "nessuno"
        raise SrvError(f"sito sconosciuto: {domain}", f"siti configurati: {known}")
    env = parse_env(read(env_path), f"sites/{domain}/site.env")
    missing = [k for k in REQUIRED if not env.get(k)]
    if missing:
        raise SrvError(f"sites/{domain}/site.env: mancano {', '.join(missing)}")
    if env["DOMAIN"] != domain:
        raise SrvError(f"sites/{domain}/site.env: DOMAIN={env['DOMAIN']} diverso dal nome della cartella")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", env["SITE_USER"]):
        raise SrvError(f"sites/{domain}/site.env: SITE_USER non valido", "solo minuscole, cifre, - e _ (niente punti)")
    kind = env.get("TYPE") or "laravel"
    if kind not in TYPES:
        raise SrvError(f"sites/{domain}/site.env: TYPE={kind} non valido", f"uno tra {', '.join(TYPES)}")
    php = env.get("PHP", "")
    if not php and kind in PHP_TYPES:
        raise SrvError(f"sites/{domain}/site.env: manca PHP", f"un sito {kind} ha bisogno di PHP, per esempio PHP=8.4")
    if php and not re.fullmatch(r"\d+\.\d+", php):
        raise SrvError(f"sites/{domain}/site.env: PHP={php} non valido", "per esempio PHP=8.4")
    webroot = env.get("WEBROOT", "").strip("/")
    if webroot and kind not in ("php", "static"):
        raise SrvError(f"sites/{domain}/site.env: WEBROOT vale solo per i siti php e static",
                       "Laravel e Next.js usano public/; per un'altra root: sites/<dominio>/nginx.conf")
    if webroot and _bad_path(webroot):
        raise SrvError(f"sites/{domain}/site.env: WEBROOT={webroot} non valido",
                       "un percorso relativo alla cartella del sito, per esempio WEBROOT=dist")
    db = env.get("DB", "")
    if db not in ("", "sqlite", "mysql"):
        raise SrvError(f"sites/{domain}/site.env: DB={db} non valido", "DB=mysql, oppure niente per SQLite")
    db_name = env.get("DB_NAME") or env["SITE_USER"].replace("-", "_")
    if db == "mysql" and not re.fullmatch(r"[a-z0-9_]{1,32}", db_name):
        raise SrvError(f"sites/{domain}/site.env: DB_NAME={db_name} non valido", "minuscole, cifre e _, al massimo 32")
    node, python = env.get("NODE", ""), env.get("PYTHON", "")
    if node and not re.fullmatch(r"\d{2}", node):
        raise SrvError(f"sites/{domain}/site.env: NODE={node} non valido", "la versione principale, per esempio NODE=22")
    if python and not re.fullmatch(r"3\.\d{1,2}", python):
        raise SrvError(f"sites/{domain}/site.env: PYTHON={python} non valido", "per esempio PYTHON=3.12")
    port = env.get("PORT", "")
    if kind == "nextjs":
        if not node:
            raise SrvError(f"sites/{domain}/site.env: manca NODE", "un sito nextjs ha bisogno di Node, per esempio NODE=22")
        if not re.fullmatch(r"[1-9]\d{3,4}", port) or not 1024 < int(port) < 65536:
            raise SrvError(f"sites/{domain}/site.env: PORT={port or '(manca)'} non valido",
                           "la porta locale di Next.js, una per sito, per esempio PORT=3000")
    elif port:
        raise SrvError(f"sites/{domain}/site.env: PORT vale solo per i siti nextjs")
    workers = env.get("WORKERS", "on")
    if workers not in ("on", "off"):
        raise SrvError(f"sites/{domain}/site.env: WORKERS={workers} non valido", "WORKERS=off, oppure niente")
    redis = env.get("REDIS", "off")
    if redis not in ("on", "off"):
        raise SrvError(f"sites/{domain}/site.env: REDIS={redis} non valido", "REDIS=on, oppure niente")
    redis_memory = env.get("REDIS_MEMORY") or "128mb"
    if not re.fullmatch(r"[1-9]\d{0,4}(mb|gb)", redis_memory):
        raise SrvError(f"sites/{domain}/site.env: REDIS_MEMORY={redis_memory} non valido", "per esempio REDIS_MEMORY=128mb")
    paths, exclude = [], []
    for item in env.get("MIGRATE_PATHS", "").split():
        path = item[1:] if item.startswith("!") else item
        parts = path.split("/")
        if _bad_path(path) or path == ".env" or parts[0] in ("database", "vendor", "node_modules"):
            raise SrvError(f"sites/{domain}/site.env: MIGRATE_PATHS: {item} non valido",
                           "percorsi relativi alla cartella del sito, per esempio pipeline/data; !pipeline/data/cache per escludere")
        (exclude if item.startswith("!") else paths).append(path)
    return Site(
        domain=domain,
        aliases=env.get("ALIASES", ""),
        user=env["SITE_USER"],
        php=php,
        repo=env["REPO"],
        branch=env["BRANCH"],
        cert_email=env["CERT_EMAIL"],
        upload_max=env.get("UPLOAD_MAX") or "64M",
        dir=site_dir,
        db="mysql" if db == "mysql" else "",
        db_name=db_name if db == "mysql" else "",
        workers=workers == "on",
        node=node,
        python=python,
        redis=redis == "on",
        redis_memory=redis_memory,
        migrate_paths=tuple(paths),
        migrate_exclude=tuple(exclude),
        type=kind,
        webroot=webroot,
        port=port,
    )


def list_domains() -> list[str]:
    if not os.path.isdir(SITES_DIR):
        return []
    return sorted(d for d in os.listdir(SITES_DIR) if os.path.isfile(os.path.join(SITES_DIR, d, "site.env")))


def load_server() -> dict[str, str]:
    path = os.path.join(PROJECT, "server.env")
    if not os.path.isfile(path):
        raise SrvError(f"manca server.env in {PROJECT}", "crealo con HOST=<ip del server>, oppure ORBIT_PROJECT=<cartella del progetto>")
    env = parse_env(read(path), "server.env")
    if not env.get("HOST"):
        raise SrvError("server.env: manca HOST")
    env.setdefault("SSH_USER", "root")
    return env
