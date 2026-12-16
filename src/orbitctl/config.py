"""Configuration: the sites' site.env and server.env, read as NAME=value lines (not run as bash)."""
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
    """An error to show the user, with a hint on what to do."""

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
            raise SrvError(f"{source}:{n}: invalid line: {raw}", "the format is NAME=value")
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


# Site types (TYPE in site.env, docs/site-config.md): templates in templates/types/<type>/
TYPES = ("laravel", "php", "static", "nextjs")
TYPE_NAMES = {"laravel": "Laravel", "php": "PHP", "static": "static", "nextjs": "Next.js"}
# the types with PHP-FPM: a pool for the site, PHP required
PHP_TYPES = ("laravel", "php")
# the databases orbit db manages: DB= in site.env
DB_LABELS = {"mysql": "MySQL", "pgsql": "PostgreSQL"}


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
    db_locale: str = ""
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
        """The site has a PHP-FPM pool (laravel, php)."""
        return self.type in PHP_TYPES

    @property
    def docroot(self) -> str:
        """nginx's root: public/ for Laravel and Next.js, WEBROOT (or the site folder) for php and static."""
        if self.type in ("laravel", "nextjs"):
            return f"{self.app}/public"
        return f"{self.app}/{self.webroot}" if self.webroot else self.app

    @property
    def app(self) -> str:
        return f"{self.home}/{self.domain}"

    @property
    def db_label(self) -> str:
        """MySQL, PostgreSQL, or empty for SQLite."""
        return DB_LABELS.get(self.db, "")

    @property
    def redis_socket(self) -> str:
        return f"{self.home}/.redis/redis.sock"

    def vars(self) -> dict[str, str]:
        """The variables the templates can use (see render.py)."""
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
        """For the site to use the new .env: what to do and the orbit command. None: it rereads it by itself (php, static)."""
        if self.type == "laravel":
            # Laravel reads the new .env only after rebuilding the configuration cache
            return "optimize, so Laravel uses the new .env", ["artisan", self.domain, "--", "optimize"]
        if self.type == "nextjs":
            # next start reads the .env at startup; NEXT_PUBLIC_* are in the build instead: orbit deploy
            return "a Next.js restart, so it uses the new .env", ["restart", self.domain, "next"]
        return None

    def env_hint(self) -> str:
        """The sentence after a change to the .env: the command to use it, or nothing."""
        todo = self.env_reload()
        if todo is None:
            return ""
        extra = f" (NEXT_PUBLIC_* with orbit deploy {self.domain})" if self.type == "nextjs" else ""
        if self.type == "laravel" and self.file("supervisor.conf"):
            # queue workers keep the configuration they started with: without a restart they use the old values
            extra = f", then orbit restart {self.domain} (the workers keep the old .env until restarted)"
        return f" For the site to use the new .env: orbit {' '.join(todo[1])}{extra}"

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
        known = ", ".join(list_domains()) or "none"
        raise SrvError(f"unknown site: {domain}", f"configured sites: {known}")
    env = parse_env(read(env_path), f"sites/{domain}/site.env")
    missing = [k for k in REQUIRED if not env.get(k)]
    if missing:
        raise SrvError(f"sites/{domain}/site.env: missing {', '.join(missing)}")
    if env["DOMAIN"] != domain:
        raise SrvError(f"sites/{domain}/site.env: DOMAIN={env['DOMAIN']} differs from the folder name")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", env["SITE_USER"]):
        raise SrvError(f"sites/{domain}/site.env: invalid SITE_USER", "only lowercase letters, digits, - and _ (no dots)")
    kind = env.get("TYPE") or "laravel"
    if kind not in TYPES:
        raise SrvError(f"sites/{domain}/site.env: invalid TYPE={kind}", f"one of {', '.join(TYPES)}")
    php = env.get("PHP", "")
    if not php and kind in PHP_TYPES:
        raise SrvError(f"sites/{domain}/site.env: missing PHP", f"a {kind} site needs PHP, for example PHP=8.4")
    if php and not re.fullmatch(r"\d+\.\d+", php):
        raise SrvError(f"sites/{domain}/site.env: invalid PHP={php}", "for example PHP=8.4")
    webroot = env.get("WEBROOT", "").strip("/")
    if webroot and kind not in ("php", "static"):
        raise SrvError(f"sites/{domain}/site.env: WEBROOT only applies to php and static sites",
                       "Laravel and Next.js use public/; for another root: sites/<domain>/nginx.conf")
    if webroot and _bad_path(webroot):
        raise SrvError(f"sites/{domain}/site.env: invalid WEBROOT={webroot}",
                       "a path relative to the site folder, for example WEBROOT=dist")
    db = env.get("DB", "")
    if db not in ("", "sqlite", *DB_LABELS):
        raise SrvError(f"sites/{domain}/site.env: invalid DB={db}", "DB=mysql or DB=pgsql, or nothing for SQLite")
    db_name = env.get("DB_NAME") or env["SITE_USER"].replace("-", "_")
    if db in DB_LABELS and not re.fullmatch(r"[a-z0-9_]{1,32}", db_name):
        raise SrvError(f"sites/{domain}/site.env: invalid DB_NAME={db_name}", "lowercase letters, digits and _, at most 32")
    db_locale = env.get("DB_LOCALE", "")
    if db_locale and db != "pgsql":
        raise SrvError(f"sites/{domain}/site.env: DB_LOCALE only applies to DB=pgsql", "MySQL sets the collation per column")
    if db_locale and not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*", db_locale):
        raise SrvError(f"sites/{domain}/site.env: invalid DB_LOCALE={db_locale}", "an ICU locale, for example DB_LOCALE=de or DB_LOCALE=en-US")
    node, python = env.get("NODE", ""), env.get("PYTHON", "")
    if node and not re.fullmatch(r"\d{2}", node):
        raise SrvError(f"sites/{domain}/site.env: invalid NODE={node}", "the major version, for example NODE=22")
    if python and not re.fullmatch(r"3\.\d{1,2}", python):
        raise SrvError(f"sites/{domain}/site.env: invalid PYTHON={python}", "for example PYTHON=3.12")
    port = env.get("PORT", "")
    if kind == "nextjs":
        if not node:
            raise SrvError(f"sites/{domain}/site.env: missing NODE", "a nextjs site needs Node, for example NODE=22")
        if not re.fullmatch(r"[1-9]\d{3,4}", port) or not 1024 < int(port) < 65536:
            raise SrvError(f"sites/{domain}/site.env: invalid PORT={port or '(missing)'}",
                           "the local port of Next.js, one per site, for example PORT=3000")
    elif port:
        raise SrvError(f"sites/{domain}/site.env: PORT only applies to nextjs sites")
    workers = env.get("WORKERS", "on")
    if workers not in ("on", "off"):
        raise SrvError(f"sites/{domain}/site.env: invalid WORKERS={workers}", "WORKERS=off, or nothing")
    redis = env.get("REDIS", "off")
    if redis not in ("on", "off"):
        raise SrvError(f"sites/{domain}/site.env: invalid REDIS={redis}", "REDIS=on, or nothing")
    redis_memory = env.get("REDIS_MEMORY") or "128mb"
    if not re.fullmatch(r"[1-9]\d{0,4}(mb|gb)", redis_memory):
        raise SrvError(f"sites/{domain}/site.env: invalid REDIS_MEMORY={redis_memory}", "for example REDIS_MEMORY=128mb")
    paths, exclude = [], []
    for item in env.get("MIGRATE_PATHS", "").split():
        path = item[1:] if item.startswith("!") else item
        parts = path.split("/")
        if _bad_path(path) or path == ".env" or parts[0] in ("database", "vendor", "node_modules"):
            raise SrvError(f"sites/{domain}/site.env: MIGRATE_PATHS: invalid {item}",
                           "paths relative to the site folder, for example pipeline/data; !pipeline/data/cache to exclude")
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
        db=db if db in DB_LABELS else "",
        db_name=db_name if db in DB_LABELS else "",
        db_locale=db_locale,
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
        raise SrvError(f"server.env is missing in {PROJECT}", "create it with HOST=<server ip>, or set ORBIT_PROJECT=<project folder>")
    env = parse_env(read(path), "server.env")
    if not env.get("HOST"):
        raise SrvError("server.env: HOST is missing")
    env.setdefault("SSH_USER", "root")
    return env
