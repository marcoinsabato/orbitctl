"""orbit ui: la dashboard nel terminale, sul Mac (docs/orbit.md, "La dashboard").

Qui la parte con la sola libreria standard: i dati (orbit status, sites e doctor --json), i giri
che chiedono qualcosa sul terminale (il .env nell'editor) e l'avvio. L'interfaccia è in tui.py: solo
lei usa Textual, che si installa con pip install 'orbitctl[ui]'.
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

# orbit lanciato dalla dashboard: lo stesso Python, lo stesso progetto (ORBIT_PROJECT, da config)
ORBIT = [sys.executable, "-m", "orbitctl"]
PREFS = os.path.expanduser("~/.config/orbit/ui.json")  # preferenze della dashboard: il tema
# l'ultima risposta del server per ogni pannello: all'avvio la dashboard la mostra subito, poi aggiorna
CACHE_DIR = os.path.expanduser("~/.cache/orbit")

RANK = {"ok": 0, "avviso": 1, "errore": 2}
MARK = {None: "·", "ok": "●", "avviso": "▲", "errore": "✖"}

# orbit <kind>: nome, esempio di versione
RUNTIMES = (("php", "PHP", "8.3"), ("node", "Node", "22"), ("python", "Python", "3.12"))

# editor che tornano subito se non gli si dice di aspettare la chiusura del file
WAIT_EDITORS = {"code", "code-insiders", "cursor", "windsurf", "subl", "zed"}

Row = tuple[str, str, "str | None"]  # etichetta, valore, livello (ok, avviso, errore, dim o None)


# --- dati -------------------------------------------------------------------

def fetch(args: list[str]) -> tuple[object, str | None]:
    """orbit <args> --json; stdin chiuso, così ssh non legge i tasti della dashboard."""
    try:
        r = subprocess.run([*ORBIT, *args, "--json"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=300)
    except subprocess.TimeoutExpired:
        return None, f"orbit {' '.join(args)}: nessuna risposta in 5 minuti"
    try:
        return json.loads(r.stdout), None
    except ValueError:
        err = [line for line in r.stderr.splitlines() if line.strip()]
        return None, f"orbit {' '.join(args)}: {err[0] if err else 'risposta non valida'}"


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
    return "errore" if pct >= err else "avviso" if pct >= warn else "ok"


def gauges(status: dict) -> list[dict]:
    """CPU (carico su numero di cpu), memoria e disco: etichetta, percentuale, testo, livello."""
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
        out.append((f"servizi fermi: {', '.join(status['failed_units'])}", "errore"))
    if status["swap"]["used"]:
        out.append((f"swap {status['swap']['used'] / 2**20:.0f}M", "avviso"))
    if status["reboot_required"]:
        out.append(("riavvio richiesto", "avviso"))
    return out


def env_row(domain: str, state: str | None) -> Row:
    path = f"sites/{domain}/.env"
    if state is None:
        return (".env", "sul Mac nessuna copia", "dim")
    if state == "modificato":
        return (".env", f"{path}: modifiche non mandate al server (e per mandarle)", "avviso")
    return (".env", f"{path}: copia sul Mac, uguale a quella scaricata", None)


def cert_days(info: dict | None) -> int | None:
    cert = (info or {}).get("cert") or {}
    return cert.get("days") if cert.get("type") == "letsencrypt" else None


def site_rows(domain: str, info: dict | None, site=None, env: str | None = None) -> list[Row]:
    rows: list[Row] = []
    if site is not None:
        parts = [f"{name} {version}" for name, version in (("PHP", site.php), ("Node", getattr(site, "node", "")),
                                                            ("Python", getattr(site, "python", ""))) if version]
        versions = " · ".join(parts) or "-"
        rows.append(("tipo", getattr(site, "type", "laravel"), None))
        rows.append(("utente", site.user, None))
        rows.append(("versioni", versions + (f" · database {site.db}" if site.db else ""), None))
        if site.aliases:
            rows.append(("alias", site.aliases, None))
        rows.append(("repository", f"{site.repo} ({site.branch})", None))
        if not site.workers:
            rows.append(("processi", "processi e cron spenti (WORKERS=off)", "avviso"))
        rows.append(env_row(domain, env))
    if info is None:
        rows.append(("server", "stato in arrivo…", "dim"))
        return rows
    if not info.get("created"):
        rows.append(("server", "non ancora creato: orbit site create", "errore"))
    cert = info.get("cert") or {}
    days = cert_days(info)
    if days is not None:
        level = "errore" if days < 15 else "avviso" if days < 30 else None
        rows.append(("certificato", f"Let's Encrypt, scade il {fmt_date(cert.get('expires'), time=False)} ({days} giorni)",
                     level))
    elif cert:
        rows.append(("certificato", f"{cert['type']} (dopo il DNS: orbit cert)", "avviso"))
    for p in info.get("programs") or []:
        rows.append(("processo", f"{p['name']} {p['state']}", "ok" if p["state"] == "RUNNING" else "errore"))
    code = info.get("code")
    if code:
        rows.append(("codice", f"{code['commit']} del {fmt_date(code['date'])} · {code['subject']}", None))
    applied = info.get("applied")
    if applied:
        rows.append(("apply", f"{applied['commit']} del {fmt_date(applied['at'])}", None))
    return rows


# I tipi di sito della procedura guidata (+ su Sites): nome e cosa vuol dire (docs/site-config.md#tipi-di-sito)
SITE_TYPES = (("laravel", "Laravel: PHP-FPM, composer, migrate, worker e SSR se servono"),
              ("php", "PHP senza framework: PHP-FPM, composer se c'è composer.json"),
              ("static", "file statici, anche con una build npm (Astro, Vite…)"),
              ("nextjs", "Next.js: next start dietro nginx, su una porta locale"))
# frontend: "" niente, "npm" npm ci e npm run build, "ssr" anche l'SSR di Inertia (solo Laravel)
FRONTENDS = ("", "npm", "ssr")


def site_new_args(domain: str, kind: str, repo: str, branch: str = "", php: str = "", mysql: bool = False,
                  frontend: str = "", webroot: str = "", port: str = "") -> list[str]:
    """Gli argomenti di orbit site new dalle risposte della procedura guidata; i vuoti restano ai default."""
    args = ["site", "new", domain, "--type", kind, "--repo", repo]
    for flag, value in (("--branch", branch), ("--php", php), ("--webroot", webroot), ("--port", port)):
        if value:
            args += [flag, value]
    if mysql:
        args += ["--db", "mysql"]
    if frontend in ("npm", "ssr"):
        args.append(f"--{frontend}")
    return args


def human_uptime(seconds: int) -> str:
    days, rest = divmod(int(seconds), 86400)
    hours = rest // 3600
    return f"{days} giorni, {hours} ore" if days else f"{hours} ore, {rest % 3600 // 60} minuti"


def server_rows(status: dict | None) -> list[Row]:
    if status is None:
        return [("stato", "in arrivo…", "dim")]
    mem, disk = status["memory"], status["disk"]
    load = status["load"]
    rows: list[Row] = [
        ("carico", f"{load[0]:.2f} {load[1]:.2f} {load[2]:.2f} su {status['cpus']} cpu", None),
        ("memoria", f"{(mem['total'] - mem['available']) / 2**30:.1f} di {mem['total'] / 2**30:.1f}G usati", None),
        ("disco", f"{disk['used'] / 2**30:.1f} di {disk['total'] / 2**30:.1f}G usati", None),
    ]
    system = status.get("system")
    if system:
        rows += [("sistema", f"{system['os']} · kernel {system['kernel']}", None),
                 ("acceso da", human_uptime(system["uptime"]), None),
                 ("nome", f"{system['hostname']} · fuso {system['timezone'] or '?'}", None)]
    rows += [("avviso", text, level) for text, level in alerts(status)]
    for p in status["programs"]:
        rows.append(("processo", f"{p['name']} {p['state']}  {p.get('info', '')}",
                     "ok" if p["state"] == "RUNNING" else "errore"))
    return rows


def runtime_rows(kind: str, data) -> list[tuple[str, str, str]]:
    """(versione per orbit <kind> remove, versione da mostrare, siti) da orbit <kind> list --json."""
    def sites(v: dict) -> str:
        return ", ".join(v["sites"]) if v["sites"] else "nessun sito"
    if kind == "php":
        return [(v["version"], v["version"] + (" · cli" if v.get("cli") else ""), sites(v)) for v in data]
    if kind == "node":
        rows = [(v["major"], v["version"], sites(v)) for v in data["versions"]]
        if data.get("system"):
            rows.append(("system", f"{data['system']} (NodeSource)", "i siti senza NODE"))
        return rows
    return [(v["version"], v["patch"], sites(v) + (f", {len(v['venvs'])} ambienti" if v["venvs"] else ""))
            for v in data["versions"]]


def human_size(n: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)


# --- git: le modifiche al repository e i siti che toccano ------------------------

# i file di un sito che si cambiano a mano (docs/site-config.md)
SITE_FILES = ("site.env", "supervisor.conf", "cron", "nginx-extra.conf", "php.conf", "deploy.sh", "nginx.conf")
# cambiano i file generati di tutti i siti
ALL_SITES = ("templates/", "keys/", "server.env")
STATUS = {"??": "nuovo", "A": "aggiunto", "M": "modificato", "D": "tolto", "R": "rinominato", "T": "cambiato"}


def _git(*args: str) -> str:
    r = subprocess.run(["git", "-C", PROJECT, *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def parse_porcelain(text: str) -> list[dict]:
    """git status --porcelain=v1: stato e percorso di ogni file (per i rinominati, quello nuovo)."""
    out = []
    for line in text.splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        key = "??" if code == "??" else (code.strip() or "M")[0]
        out.append({"code": code, "status": STATUS.get(key, "modificato"), "path": path.strip('"')})
    return out


def site_of(path: str, domains: list[str]) -> str | None:
    parts = path.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == "sites" and parts[1] in domains else None


def affected_sites(paths: list[str], domains: list[str]) -> list[str]:
    """I siti il cui plan può cambiare: sites/<d>/ tocca d; codice, modelli, chiavi e server.env tutti.
    templates/site/ e i deploy.sh dei tipi (templates/types/<tipo>/deploy.sh) servono solo ai siti nuovi."""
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
    """I dati salvati dall'ultima sessione con questo server, e quando sono arrivati; ({}, None) se non ci sono."""
    try:
        with open(cache_path(host)) as f:
            saved = json.load(f)
        return saved["data"], datetime.datetime.fromisoformat(saved["saved"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}, None


def save_cache(host: str, data: dict, when: datetime.datetime) -> None:
    """Solo per l'utente (600): sono le stesse risposte --json dei comandi, senza valori dei .env."""
    os.makedirs(CACHE_DIR, mode=0o700, exist_ok=True)
    path = cache_path(host)
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"saved": when.isoformat(timespec="seconds"), "data": data}, f)
    os.replace(tmp, path)


# --- sul terminale, fuori dalla dashboard -------------------------------------

def editor_cmd(environ=None) -> list[str]:
    """$VISUAL o $EDITOR, altrimenti nano (o vi); --wait agli editor grafici."""
    environ = os.environ if environ is None else environ
    cmd = shlex.split(environ.get("VISUAL") or environ.get("EDITOR") or "")
    if not cmd:
        cmd = ["nano"] if shutil.which("nano") else ["vi"]
    if os.path.basename(cmd[0]) in WAIT_EDITORS and not {"-w", "--wait"} & set(cmd[1:]):
        cmd.append("--wait")
    return cmd


def yes(question: str, default: bool = False) -> bool:
    answer = input(f"{question} [{'S/n' if default else 's/N'}] ").strip().lower()
    return default if not answer else answer in ("s", "si", "sì", "y", "yes")


def orbit(*args: str) -> int:
    print(f"\n$ orbit {shlex.join(args)}", flush=True)
    try:
        return subprocess.call([*ORBIT, *args])
    except KeyboardInterrupt:
        return 130


def pause() -> None:
    try:
        input("\n— invio per tornare a orbit —")
    except (EOFError, KeyboardInterrupt):
        pass


def optimize(domain: str) -> None:
    """Dopo una modifica al .env: optimize per Laravel, il riavvio per Next.js (Site.env_reload)."""
    todo = load_site(domain).env_reload()
    if todo and yes(f"\nLancio {todo[0]}?", default=True):
        orbit(*todo[1])


def env_push(domain: str) -> bool:
    """orbit env push (mostra i nomi cambiati e chiede conferma), poi optimize e la copia via dal Mac."""
    rel = os.path.relpath(envfile.paths(domain)[0], PROJECT)
    if orbit("env", "push", domain) != 0 or envfile.state(domain) == "modificato":
        print(f"\nle modifiche restano in {rel}")
        return False
    optimize(domain)
    if yes(f"Tolgo {rel} dal Mac? L'originale resta sul server e nei backup.", default=True):
        envfile.remove_local(domain)
        print(f"tolto {rel}")
    return True


def env_edit(domain: str) -> None:
    """Scarica (se non ci sono modifiche da mandare), apre l'editor, manda. I valori li vede solo l'editor."""
    local = envfile.paths(domain)[0]
    rel = os.path.relpath(local, PROJECT)
    if envfile.state(domain) == "modificato":
        print(f"\n{rel} ha già modifiche non mandate: riparto da quelle.")
    elif orbit("env", "pull", domain) != 0:  # anche se c'è: una copia vecchia push la rifiuterebbe
        return
    editor = editor_cmd()
    print(f"\n$ {shlex.join([*editor, rel])}", flush=True)
    try:
        code = subprocess.call([*editor, local])
    except FileNotFoundError:
        print(f"editor {editor[0]} non trovato: imposta EDITOR, per esempio export EDITOR=vim")
        return
    if code != 0:
        print(f"l'editor è uscito con il codice {code}: non mando niente, il file resta in {rel}")
        return
    if envfile.state(domain) != "modificato":
        print("nessuna modifica")
        if yes(f"Tolgo {rel} dal Mac?", default=True):
            envfile.remove_local(domain)
        return
    env_push(domain)


# --- avvio ------------------------------------------------------------------

def run() -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SrvError("orbit ui è interattivo: serve un terminale", "negli script: orbit status|sites|doctor --json")
    try:
        import textual  # noqa: F401
    except ImportError:
        raise SrvError("orbit ui usa Textual, che non è installato",
                       "pipx install --force 'orbitctl[ui]', oppure pip install 'orbitctl[ui]'") from None
    from . import tui
    return tui.main()
