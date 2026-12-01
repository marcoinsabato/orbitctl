"""orbit ui: the dashboard in the terminal, on your computer (docs/ui.md).

This is the part that uses only the standard library: the data (orbit status, sites and doctor --json),
the steps that ask something on the terminal (the .env in the editor) and the startup. The interface is in
tui.py: only that uses Textual, installed with pip install 'orbitctl[ui]'.
"""
from __future__ import annotations

import datetime
import json
import os
import shlex
import shutil
import subprocess
import sys

from . import envfile
from .config import PROJECT, SrvError, load_site

# orbit started by the dashboard: the same Python, the same project (ORBIT_PROJECT, from config)
ORBIT = [sys.executable, "-m", "orbitctl"]
PREFS = os.path.expanduser("~/.config/orbit/ui.json")  # dashboard preferences: the theme
# the server's latest answer for each panel: at startup the dashboard shows it at once, then refreshes
CACHE_DIR = os.path.expanduser("~/.cache/orbit")

RANK = {"ok": 0, "warning": 1, "error": 2}
MARK = {None: "·", "ok": "●", "warning": "▲", "error": "✖"}

# orbit <kind>: name, example version
RUNTIMES = (("php", "PHP", "8.3"), ("node", "Node", "22"), ("python", "Python", "3.12"))

# editors that return at once unless told to wait for the file to close
WAIT_EDITORS = {"code", "code-insiders", "cursor", "windsurf", "subl", "zed"}

Row = tuple[str, str, "str | None"]  # label, value, level (ok, warning, error, dim or None)


# --- data -------------------------------------------------------------------

def fetch(args: list[str]) -> tuple[object, str | None]:
    """orbit <args> --json; stdin closed, so ssh does not read the dashboard's keys."""
    try:
        r = subprocess.run([*ORBIT, *args, "--json"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=300)
    except subprocess.TimeoutExpired:
        return None, f"orbit {' '.join(args)}: no answer in 5 minutes"
    try:
        return json.loads(r.stdout), None
    except ValueError:
        err = [line for line in r.stderr.splitlines() if line.strip()]
        return None, f"orbit {' '.join(args)}: {err[0] if err else 'invalid answer'}"


def worst(checks: list[dict] | None) -> str | None:
    if not checks:
        return None
    return max((c["status"] for c in checks), key=lambda s: RANK.get(s, 2))


def fmt_date(iso: str | None, time: bool = True) -> str:
    try:
        when = datetime.datetime.fromisoformat(iso).astimezone()
    except (TypeError, ValueError):
        return iso or "-"
    return when.strftime("%d/%m/%Y %H:%M" if time else "%d/%m/%Y")


def _level(pct: float, warn: float, err: float) -> str:
    return "error" if pct >= err else "warning" if pct >= warn else "ok"


def gauges(status: dict) -> list[dict]:
    """CPU (load over number of cpus), memory and disk: label, percentage, text, level."""
    load, cpus = status["load"][0], status["cpus"] or 1
    out = [{"label": "CPU", "pct": min(100.0, load * 100 / cpus), "text": f"{load:.2f}",
            "level": _level(load * 100 / cpus, 80, 100)}]
    mem = status["memory"]
    if mem["total"]:
        pct = (mem["total"] - mem["available"]) * 100 / mem["total"]
        out.append({"label": "MEM", "pct": pct, "text": f"{pct:.0f}%", "level": _level(pct, 75, 90)})
    disk = status["disk"]
    if disk["total"]:
        pct = disk["used"] * 100 / disk["total"]
        out.append({"label": "DSK", "pct": pct, "text": f"{pct:.0f}%", "level": _level(pct, 80, 90)})
    return out


def alerts(status: dict) -> list[tuple[str, str]]:
    out = []
    if status["failed_units"]:
        out.append((f"stopped services: {', '.join(status['failed_units'])}", "error"))
    if status["swap"]["used"]:
        out.append((f"swap {status['swap']['used'] / 2**20:.0f}M", "warning"))
    if status["reboot_required"]:
        out.append(("reboot required", "warning"))
    return out


def env_row(domain: str, state: str | None) -> Row:
    path = f"sites/{domain}/.env"
    if state is None:
        return (".env", "no local copy", "dim")
    if state == "modified":
        return (".env", f"{path}: changes not sent to the server (e to send them)", "warning")
    return (".env", f"{path}: local copy, same as the downloaded one", None)


def cert_days(info: dict | None) -> int | None:
    cert = (info or {}).get("cert") or {}
    return cert.get("days") if cert.get("type") == "letsencrypt" else None


def site_rows(domain: str, info: dict | None, site=None, env: str | None = None) -> list[Row]:
    rows: list[Row] = []
    if site is not None:
        parts = [f"{name} {version}" for name, version in (("PHP", site.php), ("Node", getattr(site, "node", "")),
                                                            ("Python", getattr(site, "python", ""))) if version]
        versions = " · ".join(parts) or "-"
        rows.append(("type", getattr(site, "type", "laravel"), None))
        rows.append(("user", site.user, None))
        rows.append(("versions", versions + (f" · database {site.db}" if site.db else ""), None))
        if site.aliases:
            rows.append(("alias", site.aliases, None))
        rows.append(("repository", f"{site.repo} ({site.branch})", None))
        if not site.workers:
            rows.append(("programs", "programs and crons off (WORKERS=off)", "warning"))
        rows.append(env_row(domain, env))
    if info is None:
        rows.append(("server", "status on its way…", "dim"))
        return rows
    if not info.get("created"):
        rows.append(("server", "not created yet: orbit site create", "error"))
    cert = info.get("cert") or {}
    days = cert_days(info)
    if days is not None:
        level = "error" if days < 15 else "warning" if days < 30 else None
        rows.append(("certificate", f"Let's Encrypt, expires on {fmt_date(cert.get('expires'), time=False)} ({days} days)",
                     level))
    elif cert:
        rows.append(("certificate", f"{cert['type']} (after the DNS: orbit cert)", "warning"))
    for p in info.get("programs") or []:
        rows.append(("program", f"{p['name']} {p['state']}", "ok" if p["state"] == "RUNNING" else "error"))
    code = info.get("code")
    if code:
        rows.append(("code", f"{code['commit']} of {fmt_date(code['date'])} · {code['subject']}", None))
    applied = info.get("applied")
    if applied:
        rows.append(("apply", f"{applied['commit']} of {fmt_date(applied['at'])}", None))
    return rows


# The site types of the guided setup (+ on Sites): name and what it means (docs/site-config.md#site-types)
SITE_TYPES = (("laravel", "Laravel: PHP-FPM, composer, migrate, workers and SSR if needed"),
              ("php", "PHP without a framework: PHP-FPM, composer if there is a composer.json"),
              ("static", "static files, also with an npm build (Astro, Vite…)"),
              ("nextjs", "Next.js: next start behind nginx, on a local port"))
# frontend: "" nothing, "npm" npm ci and npm run build, "ssr" also Inertia's SSR (Laravel only)
FRONTENDS = ("", "npm", "ssr")


def site_new_args(domain: str, kind: str, repo: str, branch: str = "", php: str = "", db: str = "",
                  frontend: str = "", webroot: str = "", port: str = "") -> list[str]:
    """The orbit site new arguments from the guided setup's answers; empty ones keep the defaults."""
    args = ["site", "new", domain, "--type", kind, "--repo", repo]
    for flag, value in (("--branch", branch), ("--php", php), ("--webroot", webroot), ("--port", port)):
        if value:
            args += [flag, value]
    if db:  # mysql or pgsql; empty for SQLite or none
        args += ["--db", db]
    if frontend in ("npm", "ssr"):
        args.append(f"--{frontend}")
    return args


def human_uptime(seconds: int) -> str:
    days, rest = divmod(int(seconds), 86400)
    hours = rest // 3600
    return f"{days} days, {hours} hours" if days else f"{hours} hours, {rest % 3600 // 60} minutes"


def server_rows(status: dict | None) -> list[Row]:
    if status is None:
        return [("status", "on its way…", "dim")]
    mem, disk = status["memory"], status["disk"]
    load = status["load"]
    rows: list[Row] = [
        ("load", f"{load[0]:.2f} {load[1]:.2f} {load[2]:.2f} on {status['cpus']} cpu", None),
        ("memory", f"{(mem['total'] - mem['available']) / 2**30:.1f} of {mem['total'] / 2**30:.1f}G used", None),
        ("disk", f"{disk['used'] / 2**30:.1f} of {disk['total'] / 2**30:.1f}G used", None),
    ]
    system = status.get("system")
    if system:
        rows += [("system", f"{system['os']} · kernel {system['kernel']}", None),
                 ("up for", human_uptime(system["uptime"]), None),
                 ("name", f"{system['hostname']} · timezone {system['timezone'] or '?'}", None)]
    rows += [("warning", text, level) for text, level in alerts(status)]
    for p in status["programs"]:
        rows.append(("program", f"{p['name']} {p['state']}  {p.get('info', '')}",
                     "ok" if p["state"] == "RUNNING" else "error"))
    return rows


def runtime_rows(kind: str, data) -> list[tuple[str, str, str]]:
    """(version for orbit <kind> remove, version to show, sites) from orbit <kind> list --json."""
    def sites(v: dict) -> str:
        return ", ".join(v["sites"]) if v["sites"] else "no site"
    if kind == "php":
        return [(v["version"], v["version"] + (" · cli" if v.get("cli") else ""), sites(v)) for v in data]
    if kind == "node":
        rows = [(v["major"], v["version"], sites(v)) for v in data["versions"]]
        if data.get("system"):
            rows.append(("system", f"{data['system']} (NodeSource)", "the sites without NODE"))
        return rows
    return [(v["version"], v["patch"], sites(v) + (f", {len(v['venvs'])} environments" if v["venvs"] else ""))
            for v in data["versions"]]


def human_size(n: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)


# --- git: the repository's changes and the sites they touch ------------------------

# a site's files that are edited by hand (docs/site-config.md)
SITE_FILES = ("site.env", "supervisor.conf", "cron", "nginx-extra.conf", "php.conf", "deploy.sh", "nginx.conf")
# they change the generated files of all the sites
ALL_SITES = ("templates/", "keys/", "server.env")
STATUS = {"??": "new", "A": "added", "M": "modified", "D": "removed", "R": "renamed", "T": "changed"}


def _git(*args: str) -> str:
    r = subprocess.run(["git", "-C", PROJECT, *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def parse_porcelain(text: str) -> list[dict]:
    """git status --porcelain=v1: status and path of each file (for renames, the new one)."""
    out = []
    for line in text.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        key = "??" if code == "??" else (code.strip() or "M")[0]
        out.append({"code": code, "status": STATUS.get(key, "modified"), "path": path.strip('"')})
    return out


def site_of(path: str, domains: list[str]) -> str | None:
    parts = path.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == "sites" and parts[1] in domains else None


def affected_sites(paths: list[str], domains: list[str]) -> list[str]:
    """The sites whose plan may change: sites/<d>/ touches d; templates, keys and server.env all of them.
    templates/site/ and the types' deploy.sh (templates/types/<type>/deploy.sh) are only used by new sites."""
    out: set[str] = set()
    for path in paths:
        if path.startswith("templates/site/") or (path.startswith("templates/types/") and path.endswith("/deploy.sh")):
            continue
        if path in ALL_SITES or any(path.startswith(p) for p in ALL_SITES if p.endswith("/")):
            return list(domains)
        site = site_of(path, domains)
        if site:
            out.add(site)
    return [d for d in domains if d in out]


def git_changes() -> list[dict]:
    return parse_porcelain(_git("status", "--porcelain=v1", "-uall"))


def git_log(n: int = 15) -> list[dict]:
    out = []
    for line in _git("log", f"-n{n}", "--format=%h%x09%aI%x09%an%x09%s").splitlines():
        h, when, author, subject = line.split("\t", 3)
        out.append({"hash": h, "date": when, "author": author, "subject": subject})
    return out


def prefs() -> dict:
    try:
        with open(PREFS) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(**values) -> None:
    data = {**prefs(), **values}
    os.makedirs(os.path.dirname(PREFS), exist_ok=True)
    with open(PREFS, "w") as f:
        json.dump(data, f, indent=2)


def cache_path(host: str) -> str:
    return os.path.join(CACHE_DIR, f"ui-{host}.json")


def load_cache(host: str) -> tuple[dict, datetime.datetime | None]:
    """The data saved by the last session with this server, and when it arrived; ({}, None) if there is none."""
    try:
        with open(cache_path(host)) as f:
            saved = json.load(f)
        return saved["data"], datetime.datetime.fromisoformat(saved["saved"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}, None


def save_cache(host: str, data: dict, when: datetime.datetime) -> None:
    """Only for the user (600): they are the same --json answers of the commands, with no .env values."""
    os.makedirs(CACHE_DIR, mode=0o700, exist_ok=True)
    path = cache_path(host)
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"saved": when.isoformat(timespec="seconds"), "data": data}, f)
    os.replace(tmp, path)


# --- on the terminal, outside the dashboard -------------------------------------

def editor_cmd(environ=None) -> list[str]:
    """$VISUAL or $EDITOR, otherwise nano (or vi); --wait for graphical editors."""
    environ = os.environ if environ is None else environ
    cmd = shlex.split(environ.get("VISUAL") or environ.get("EDITOR") or "")
    if not cmd:
        cmd = ["nano"] if shutil.which("nano") else ["vi"]
    if os.path.basename(cmd[0]) in WAIT_EDITORS and not {"-w", "--wait"} & set(cmd[1:]):
        cmd.append("--wait")
    return cmd


def yes(question: str, default: bool = False) -> bool:
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not answer else answer in ("y", "yes")


def orbit(*args: str) -> int:
    print(f"\n$ orbit {shlex.join(args)}", flush=True)
    try:
        return subprocess.call([*ORBIT, *args])
    except KeyboardInterrupt:
        return 130


def pause() -> None:
    try:
        input("\n— enter to go back to orbit —")
    except (EOFError, KeyboardInterrupt):
        pass


def optimize(domain: str) -> None:
    """After a change to the .env: optimize for Laravel, a restart for Next.js (Site.env_reload)."""
    todo = load_site(domain).env_reload()
    if todo and yes(f"\nRun {todo[0]}?", default=True):
        orbit(*todo[1])


def env_push(domain: str) -> bool:
    """orbit env push (shows the changed names and asks for confirmation), then optimize and the local copy removed."""
    rel = os.path.relpath(envfile.paths(domain)[0], PROJECT)
    if orbit("env", "push", domain) != 0 or envfile.state(domain) == "modified":
        print(f"\nthe changes stay in {rel}")
        return False
    optimize(domain)
    if yes(f"Remove {rel} from this computer? The original stays on the server and in the backups.", default=True):
        envfile.remove_local(domain)
        print(f"removed {rel}")
    return True


def env_edit(domain: str) -> None:
    """Downloads (if there are no changes to send), opens the editor, sends. Only the editor sees the values."""
    local = envfile.paths(domain)[0]
    rel = os.path.relpath(local, PROJECT)
    if envfile.state(domain) == "modified":
        print(f"\n{rel} already has unsent changes: starting from those.")
    elif orbit("env", "pull", domain) != 0:  # even if it exists: push would reject an old copy
        return
    editor = editor_cmd()
    print(f"\n$ {shlex.join([*editor, rel])}", flush=True)
    try:
        code = subprocess.call([*editor, local])
    except FileNotFoundError:
        print(f"editor {editor[0]} not found: set EDITOR, for example export EDITOR=vim")
        return
    if code != 0:
        print(f"the editor exited with code {code}: nothing sent, the file stays in {rel}")
        return
    if envfile.state(domain) != "modified":
        print("no changes")
        if yes(f"Remove {rel} from this computer?", default=True):
            envfile.remove_local(domain)
        return
    env_push(domain)


# --- startup ----------------------------------------------------------------

def run() -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SrvError("orbit ui is interactive: it needs a terminal", "in scripts: orbit status|sites|doctor --json")
    try:
        import textual  # noqa: F401
    except ImportError:
        raise SrvError("orbit ui uses Textual, which is not installed",
                       "pipx install --force 'orbitctl[ui]', or pip install 'orbitctl[ui]'") from None
    from . import tui
    return tui.main()
