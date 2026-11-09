"""Inventario dei siti sul vecchio server (Ploi). Gira lì, come root, mandato da orbit via ssh:
python3 - [dominio] < old_inspect.py. Solo lettura; stampa JSON.

Deve funzionare con Python 3.10 (Ubuntu 22.04) e non importa niente da orbitctl.
Del .env legge solo i nomi dei driver (DB_CONNECTION, QUEUE_CONNECTION, CACHE_STORE o
CACHE_DRIVER, SESSION_DRIVER) e DB_DATABASE, il nome del database: niente credenziali. Dal
remote git toglie token e password."""
from __future__ import annotations

import configparser
import glob
import json
import os
import re
import sys

NGINX = "/etc/nginx/sites-enabled"
PLOI = "/etc/nginx/ploi"
# Ploi aggiunge a ogni riga di cron la redirezione nel suo log
PLOI_CRON_LOG = re.compile(r"\s*>\s*/home/[^/\s]+/\.ploi/\S+\.log 2>&1\s*$")


def read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def clean_repo(url: str) -> str:
    """git@github.com:o/r.git anche se il remote è https, e mai con token o password."""
    url = url.strip()
    m = re.match(r"^https?://(?:[^@/]+@)?([^/]+)/(.+?)(?:\.git)?/?$", url)
    if m:
        return f"git@{m.group(1)}:{m.group(2)}.git"
    return re.sub(r"^ssh://([^@/]+@)?([^/]+)/", r"git@\2:", url)


def git_info(app: str) -> dict:
    cfg = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        cfg.read_string(read(f"{app}/.git/config"))
    except configparser.Error:
        pass
    url = cfg.get('remote "origin"', "url", fallback="")
    head = read(f"{app}/.git/HEAD").strip()
    return {"repo": clean_repo(url) if url else "",
            "branch": head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else ""}


def env_value(app: str, key: str) -> str:
    for line in read(f"{app}/.env").splitlines():
        m = re.match(rf"^\s*{key}\s*=\s*(.*)$", line)
        if m:
            return m.group(1).strip().strip("\"'")
    return ""


def dir_size(path: str) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


# Le righe del modello di Ploi, con {domain}, {user} e {php}: le altre sono state aggiunte a mano
# e su orbit vanno in sites/<dominio>/nginx-extra.conf. SSL, listen e server_name li fa il modello di orbit.
PLOI_NGINX = {
    "include /etc/nginx/ploi/{domain}/before/*;", "include /etc/nginx/ploi/{domain}/server/*;",
    "include /etc/nginx/ploi/{domain}/after/*;", "include /etc/nginx/ssl/{domain};",
    "server {", "}", "root /home/{user}/{domain}/public;", "index index.php index.html;", "charset utf-8;",
    'add_header X-Frame-Options "SAMEORIGIN";', 'add_header X-XSS-Protection "1; mode=block";',
    'add_header X-Content-Type-Options "nosniff";', "location / {", "try_files $uri $uri/ /index.php?$query_string;",
    "access_log off;", "error_log /var/log/nginx/{domain}-error.log error;",
    "location = /favicon.ico { access_log off; log_not_found off; }",
    "location = /robots.txt { try_files $uri /index.php?$query_string; access_log off; log_not_found off; }",
    "location = /robots.txt { access_log off; log_not_found off; }", "error_page 404 /index.php;",
    r"location ~ \.php$ {", "try_files $uri /index.php =404;", r"fastcgi_split_path_info ^(.+\.php)(/.+)$;",
    "fastcgi_pass unix:/run/php/php{php}-fpm-{user}.sock;", "fastcgi_pass unix:/run/php/php{php}-fpm.sock;",
    "fastcgi_buffers 32 32k;", "fastcgi_buffers 16 16k;", "fastcgi_index index.php;",
    "fastcgi_param SCRIPT_FILENAME $realpath_root$fastcgi_script_name;",
    "fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;",
    "fastcgi_param DOCUMENT_ROOT $realpath_root;", "include fastcgi_params;",
    r"location ~ /\.(?!well-known).* {", "deny all;",
}
PLOI_NGINX_PREFIXES = ("ssl_", "listen ", "server_name ")
# i file di Ploi in /etc/nginx/ploi/<dominio>/ che il modello di orbit sostituisce
PLOI_INCLUDES = {"before/ssl-redirect.conf", "server/disable-basic-auth-well-known.conf"}


def nginx_extra(conf: str, domain: str, user: str, php: str) -> list[str]:
    """Le righe del sito che il modello di Ploi non ha."""
    extra = []
    for line in conf.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line or line.startswith("#") or line.startswith(PLOI_NGINX_PREFIXES):
            continue
        norm = line.replace(domain, "{domain}").replace(f"/home/{user}/", "/home/{user}/")
        norm = norm.replace(f"-fpm-{user}.sock", "-fpm-{user}.sock")
        if php:
            norm = norm.replace(f"php{php}-fpm", "php{php}-fpm")
        if norm not in PLOI_NGINX:
            extra.append(line)
    return extra


def nginx_includes(domain: str) -> list[str]:
    """I file aggiunti in /etc/nginx/ploi/<dominio>/, con qualcosa dentro."""
    found = []
    for path in sorted(glob.glob(f"{PLOI}/{domain}/*/*")):
        rel = os.path.relpath(path, f"{PLOI}/{domain}")
        lines = [l for l in read(path).splitlines() if l.strip() and not l.lstrip().startswith("#")]
        if rel not in PLOI_INCLUDES and lines:
            found.append(f"{PLOI}/{domain}/{rel}")
    return found


def aliases(domain: str) -> list[str]:
    names = set()
    for path in glob.glob(f"{PLOI}/{domain}/before/*"):
        for m in re.finditer(r"server_name\s+([^;]+);", read(path)):
            names.update(n for n in m.group(1).split() if not n.startswith("."))
    names.discard(domain)
    return sorted(names)


def programs(user: str, app: str) -> list[dict]:
    out = []
    for path in sorted(glob.glob("/etc/supervisor/conf.d/*.conf")):
        cfg = configparser.ConfigParser(strict=False, interpolation=None)
        try:
            cfg.read_string(read(path))
        except configparser.Error:
            continue
        for section in cfg.sections():
            if not section.startswith("program:"):
                continue
            s = cfg[section]
            if s.get("user") != user and app not in s.get("command", ""):
                continue
            out.append({"name": section[len("program:"):], "command": s.get("command", ""),
                        "numprocs": int(s.get("numprocs", "1") or 1), "file": path})
    return out


def cron(user: str, app: str) -> list[str]:
    lines = []
    sources = ["/etc/crontab"] + sorted(glob.glob("/etc/cron.d/*"))
    for path in sources:
        for line in read(path).splitlines():
            fields = line.split(None, 6)
            if len(fields) == 7 and not line.lstrip().startswith("#") and (fields[5] == user or app in line):
                lines.append(PLOI_CRON_LOG.sub("", line))
    # crontab dell'utente: senza il campo utente, lo aggiungiamo
    for line in read(f"/var/spool/cron/crontabs/{user}").splitlines():
        fields = line.split(None, 5)
        if len(fields) == 6 and not line.lstrip().startswith("#"):
            lines.append(PLOI_CRON_LOG.sub("", " ".join(fields[:5] + [user, fields[5]])))
    return lines


def site(domain: str) -> dict | None:
    conf = read(f"{NGINX}/{domain}")
    root = re.search(r"^\s*root\s+(/home/([^/]+)/[^;\s]+?)(?:/public)?;", conf, re.M)
    if not root:
        return None
    app, user = root.group(1), root.group(2)
    php = re.search(r"php(\d+\.\d+)-fpm", conf)
    sqlite = sorted(glob.glob(f"{app}/database/*.sqlite"))
    return {
        "domain": domain,
        "user": user,
        "app": app,
        "php": php.group(1) if php else "",
        "aliases": aliases(domain),
        **git_info(app),
        "db": env_value(app, "DB_CONNECTION") or "?",
        "db_name": env_value(app, "DB_DATABASE") if env_value(app, "DB_CONNECTION") == "mysql" else "",
        "drivers": {"queue": env_value(app, "QUEUE_CONNECTION"),
                    "cache": env_value(app, "CACHE_STORE") or env_value(app, "CACHE_DRIVER"),
                    "session": env_value(app, "SESSION_DRIVER")},
        "sqlite": [{"file": os.path.basename(p), "size": os.path.getsize(p)} for p in sqlite],
        "storage_app_size": dir_size(f"{app}/storage/app"),
        "has_env": os.path.isfile(f"{app}/.env"),
        "package_json": os.path.isfile(f"{app}/package.json"),
        "ssr": os.path.isdir(f"{app}/bootstrap/ssr"),
        "storage_link": os.path.islink(f"{app}/public/storage"),
        "nginx_extra": nginx_extra(conf, domain, user, php.group(1) if php else ""),
        "nginx_includes": nginx_includes(domain),
        "programs": programs(user, app),
        "cron": cron(user, app),
    }


def main(argv: list[str]) -> int:
    domains = argv or sorted(d for d in os.listdir(NGINX) if d not in ("default", "catch-all"))
    sites = [s for s in (site(d) for d in domains) if s]
    json.dump(sites, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
