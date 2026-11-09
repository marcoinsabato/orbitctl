"""orbit php|node|python: le versioni installate sul server, una per sito. Gira sul server, come root.

- PHP dal repository di Ondrej Sury (apt), più versioni affiancate: PHP= in site.env.
- Node dai binari ufficiali di nodejs.org, in /opt/node/<major>: NODE= in site.env.
- Python con uv, in /opt/python: PYTHON= in site.env. uv è in /opt/uv; /usr/local/bin/uv lo lancia
  con UV_PYTHON_INSTALL_DIR=/opt/python, così siti, worker e cron trovano gli stessi Python.

PHP si aggiorna con unattended-upgrades; Node e Python con orbit node update e orbit python update,
che un cron lancia ogni lunedì (CRON)."""
from __future__ import annotations

import datetime
import glob
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request

from .config import SrvError, list_domains, load_site

# Gli stessi pacchetti di bootstrap.sh (un test controlla che le due liste siano uguali)
PHP_EXTENSIONS = ("fpm", "cli", "sqlite3", "mysql", "mbstring", "xml", "curl", "zip", "intl", "bcmath", "gd", "opcache", "redis")

NODE_DIR = "/opt/node"
NODE_DIST = "https://nodejs.org/dist"

UV_DIR = "/opt/uv"
PYTHON_DIR = "/opt/python"
UV_INSTALLER = "https://astral.sh/uv/install.sh"
UV_CONFIG = "/etc/uv/uv.toml"
# i siti usano solo i Python di /opt/python, e non ne scaricano altri da soli
UV_TOML = ('# Scritto da srv python install (docs/runtimes.md)\n'
           'python-preference = "only-managed"\n'
           'python-downloads = "manual"\n')
UV_WRAPPER = """#!/bin/sh
# Scritto da srv python install: i Python dei siti sono in /opt/python, per tutti (docs/runtimes.md)
export UV_PYTHON_INSTALL_DIR="${{UV_PYTHON_INSTALL_DIR:-{python_dir}}}"
exec {uv_dir}/{name} "$@"
"""

CRON = "/etc/cron.d/srv-runtimes"
LOG = "/var/log/srv-runtimes.log"
STATE = "/var/lib/srv/runtimes.json"
_CRON_TEXT = f"""# Aggiornamenti di patch di Node e Python, scritto da srv node|python install (docs/runtimes.md)
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
0 4 * * 1 root /usr/local/bin/srv node update >> {LOG} 2>&1
15 4 * * 1 root /usr/local/bin/srv python update >> {LOG} 2>&1
"""

_APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


def _run(cmd: list[str], what: str, env: dict | None = None) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        last = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise SrvError(f"{what} fallito: {' / '.join(last) or f'codice {r.returncode}'}")
    return r.stdout


def _check(kind: str, version: str, pattern: str, example: str) -> None:
    if not re.fullmatch(pattern, version):
        raise SrvError(f"versione di {kind} non valida: {version}", f"per esempio {example}")


def users(attr: str, version: str) -> list[str]:
    """I siti che in site.env chiedono questa versione (attr: php, node o python)."""
    return [d for d in list_domains() if getattr(load_site(d), attr) == version]


def _in_use(kind: str, attr: str, version: str) -> None:
    sites = users(attr, version)
    if sites:
        raise SrvError(f"{kind} {version} lo usano {', '.join(sites)}",
                       f"cambia {attr.upper()}= in sites/<sito>/site.env, commit e orbit apply, poi riprova")


def _ensure_cron() -> None:
    if not os.path.isfile(CRON) or open(CRON).read() != _CRON_TEXT:
        with open(CRON, "w") as f:
            f.write(_CRON_TEXT)


def _get(url: str, timeout: int = 120) -> bytes:
    try:
        # releases.astral.sh rifiuta lo User-Agent di urllib (403)
        req = urllib.request.Request(url, headers={"User-Agent": "orbit"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, OSError) as e:
        raise SrvError(f"download di {url} fallito: {getattr(e, 'reason', e)}")


# --- PHP --------------------------------------------------------------------

# OPcache di tutti i pool di una versione (docs/runtimes.md). I default di Ubuntu (128 MB, 8 MB di
# stringhe) si riempivano con 7 siti Laravel su PHP 8.4 (07/11/2026: 127/128 MB, hit 92%). La memoria
# condivisa si occupa solo quando serve: una versione con pochi siti non usa i 256 MB
OPCACHE_INI = "/etc/php/{version}/fpm/conf.d/90-orbit.ini"
OPCACHE_TEXT = """; Scritto da orbit php install (docs/runtimes.md)
opcache.memory_consumption = 256
opcache.interned_strings_buffer = 32
opcache.max_accelerated_files = 32531
"""


def php_packages(version: str) -> list[str]:
    return [f"php{version}-{e}" for e in PHP_EXTENSIONS]


def php_installed() -> list[str]:
    return sorted((p.split("/")[3] for p in glob.glob("/etc/php/*/fpm")), key=_key)


def _php_cli() -> str | None:
    target = os.path.realpath("/usr/bin/php")
    m = re.fullmatch(r"/usr/bin/php(\d+\.\d+)", target)
    return m.group(1) if m else None


def php_list() -> list[dict]:
    from . import opcache

    cli = _php_cli()
    return [{"version": v, "sites": users("php", v), "cli": v == cli, "opcache": opcache.status(v)}
            for v in php_installed()]


def php_install(version: str) -> bool:
    """Pacchetti, pool generico senza processi accesi, OPcache, ProtectProc. False se c'era già (e la sistema)."""
    _check("PHP", version, r"\d\.\d", "8.4")
    present = version in php_installed()
    if not glob.glob("/etc/apt/sources.list.d/ondrej-*php*"):
        _run(["add-apt-repository", "-y", "ppa:ondrej/php"], "add-apt-repository ppa:ondrej/php", _APT_ENV)
    _run(["apt-get", "update"], "apt-get update", _APT_ENV)
    policy = _run(["apt-cache", "policy", f"php{version}-fpm"], "apt-cache policy")
    if "Candidate:" not in policy or "Candidate: (none)" in policy:
        raise SrvError(f"PHP {version} non c'è nel repository di Ondrej", "orbit php list; versioni da 5.6 in su")
    _run(["apt-get", "-y", "install", *php_packages(version)], f"installazione di PHP {version}", _APT_ENV)

    # come bootstrap.sh: il pool www resta (php-fpm non parte senza pool) ma non tiene processi accesi
    www = f"/etc/php/{version}/fpm/pool.d/www.conf"
    restart = False
    if os.path.isfile(www):
        text = open(www).read()
        if re.search(r"^pm = dynamic", text, re.M):
            with open(www, "w") as f:
                f.write(re.sub(r"^pm = dynamic", "pm = ondemand", text, flags=re.M))
            restart = True
    ini = OPCACHE_INI.format(version=version)
    if not os.path.isfile(ini) or open(ini).read() != OPCACHE_TEXT:
        with open(ini, "w") as f:
            f.write(OPCACHE_TEXT)
        restart = True  # la memoria di OPcache si crea all'avvio di PHP-FPM
    # i processi dei siti vedono in /proc solo i propri (bootstrap.sh)
    dropin = f"/etc/systemd/system/php{version}-fpm.service.d/10-protect-proc.conf"
    if not os.path.isfile(dropin):
        os.makedirs(os.path.dirname(dropin), exist_ok=True)
        with open(dropin, "w") as f:
            f.write("[Service]\nProtectProc=invisible\n")
        _run(["systemctl", "daemon-reload"], "systemctl daemon-reload")
        restart = True
    if restart:
        _run(["systemctl", "restart", f"php{version}-fpm"], f"riavvio di php{version}-fpm")
    return not present


def _php_packages_installed(version: str) -> list[str]:
    r = subprocess.run(["dpkg-query", "-W", "-f", "${Package}\t${db:Status-Abbrev}\n", f"php{version}", f"php{version}-*"],
                       capture_output=True, text=True)
    return sorted(line.split("\t")[0] for line in r.stdout.splitlines()
                  if "\t" in line and line.split("\t")[1].strip() in ("ii", "rc", "iU", "iF"))


def php_remove(version: str, yes: bool) -> dict:
    """Senza yes dice solo cosa toglierebbe. Si rifiuta se un sito la usa ancora."""
    _check("PHP", version, r"\d\.\d", "8.0")
    packages = _php_packages_installed(version)
    if not packages and version not in php_installed():
        raise SrvError(f"PHP {version} non è installato", "orbit php list")
    _in_use("PHP", "php", version)
    pools = [p for p in glob.glob(f"/etc/php/{version}/fpm/pool.d/*.conf") if os.path.basename(p) != "www.conf"]
    if pools:
        raise SrvError(f"in PHP {version} ci sono ancora pool: {', '.join(sorted(pools))}",
                       "di siti tolti a metà: orbit doctor, configurazioni orfane")
    if not yes:
        return {"version": version, "packages": packages, "done": False}
    _run(["apt-get", "-y", "purge", *packages], f"rimozione di PHP {version}", _APT_ENV)
    shutil.rmtree(f"/etc/systemd/system/php{version}-fpm.service.d", ignore_errors=True)
    _run(["systemctl", "daemon-reload"], "systemctl daemon-reload")
    shutil.rmtree(f"/etc/php/{version}", ignore_errors=True)
    return {"version": version, "packages": packages, "done": True}


# --- Node -------------------------------------------------------------------

def _node_arch() -> str:
    machine = platform.machine()
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(machine)
    if not arch:
        raise SrvError(f"architettura {machine} non prevista per Node")
    return arch


def node_installed() -> dict[str, str]:
    """{major: versione}: /opt/node/<major> è un link alla cartella della versione."""
    out = {}
    for path in glob.glob(f"{NODE_DIR}/*"):
        major = os.path.basename(path)
        if major.isdigit() and os.path.islink(path):
            m = re.match(r"node-v(\d+\.\d+\.\d+)-", os.path.basename(os.path.realpath(path)))
            if m:
                out[major] = m.group(1)
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def _system_node() -> str | None:
    """Il Node di sistema (nodesource, in /usr/bin), dei siti senza NODE in site.env."""
    if not os.path.isfile("/usr/bin/node"):
        return None
    r = subprocess.run(["/usr/bin/node", "--version"], capture_output=True, text=True)
    return r.stdout.strip().lstrip("v") or "?"


def node_list() -> dict:
    return {"versions": [{"major": m, "version": v, "sites": users("node", m)} for m, v in node_installed().items()],
            "system": _system_node()}


def node_latest(major: str, shasums: str, arch: str) -> tuple[str, str, str]:
    """Da SHASUMS256.txt di latest-v<major>.x: (versione, file, sha256)."""
    for line in shasums.splitlines():
        parts = line.split()
        if len(parts) == 2:
            m = re.fullmatch(rf"node-v({major}\.\d+\.\d+)-linux-{arch}\.tar\.xz", parts[1])
            if m:
                return m.group(1), parts[1], parts[0]
    raise SrvError(f"Node {major}: nessun pacchetto linux-{arch} su nodejs.org", "le versioni: https://nodejs.org/dist/")


def node_install(major: str) -> tuple[str | None, str]:
    """Installa o aggiorna all'ultima patch. (versione di prima o None, versione di adesso)."""
    _check("Node", major, r"\d{2}", "22")
    arch = _node_arch()
    before = node_installed().get(major)
    shasums = _get(f"{NODE_DIST}/latest-v{major}.x/SHASUMS256.txt").decode()
    version, name, sha = node_latest(major, shasums, arch)
    if before == version:
        _ensure_cron()
        return before, version
    data = _get(f"{NODE_DIST}/v{version}/{name}", timeout=600)
    if hashlib.sha256(data).hexdigest() != sha:
        raise SrvError(f"{name}: sha256 diverso da SHASUMS256.txt, non lo installo")

    os.makedirs(NODE_DIR, exist_ok=True)
    os.chmod(NODE_DIR, 0o755)
    folder = name[: -len(".tar.xz")]
    target = f"{NODE_DIR}/{folder}"
    with tempfile.TemporaryDirectory(dir=NODE_DIR, prefix=".srv-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
            tar.extractall(tmp, filter="data")  # proprietario root, niente percorsi fuori
        os.chmod(f"{tmp}/{folder}", 0o755)
        shutil.rmtree(target, ignore_errors=True)
        os.rename(f"{tmp}/{folder}", target)
    # il link cambia in un colpo: chi lancia node durante l'aggiornamento trova una versione intera
    link, tmp_link = f"{NODE_DIR}/{major}", f"{NODE_DIR}/.{major}.srv-tmp"
    if os.path.lexists(tmp_link):
        os.remove(tmp_link)
    os.symlink(folder, tmp_link)
    os.replace(tmp_link, link)
    if before:
        old = f"{NODE_DIR}/node-v{before}-linux-{arch}"
        if old != target:
            shutil.rmtree(old, ignore_errors=True)
    _ensure_cron()
    return before, version


# Il Node di sistema da NodeSource (bootstrap.sh di prima): pacchetto, repository, chiave
NODESOURCE_FILES = ("/etc/apt/sources.list.d/nodesource.list", "/etc/apt/sources.list.d/nodesource.sources",
                    "/etc/apt/keyrings/nodesource.gpg", "/usr/share/keyrings/nodesource.gpg")
UNATTENDED_SITES = "/etc/apt/apt.conf.d/51unattended-upgrades-sites"
_NODE_WORD = re.compile(r"(?<![\w/.${}-])(node|npm|npx)(?=\s|$)")


def uses_system_node(site) -> list[str]:
    """I file di un sito senza NODE che lanciano node, npm o npx dal PATH (cioè quello di sistema)."""
    if site.node:
        return []
    found = []
    for name in ("deploy.sh", "supervisor.conf", "cron"):
        path = site.file(name)
        if path and any(_NODE_WORD.search(line) for line in open(path) if not line.lstrip().startswith("#")):
            found.append(f"sites/{site.domain}/{name}")
    return found


def system_node_users() -> list[str]:
    return [f for d in list_domains() for f in uses_system_node(load_site(d))]


def _node_remove_system(yes: bool) -> dict:
    version = _system_node()
    r = subprocess.run(["dpkg-query", "-W", "-f", "${db:Status-Abbrev}", "nodejs"], capture_output=True, text=True)
    package = r.returncode == 0 and r.stdout.strip() in ("ii", "rc", "iU", "iF")
    files = [p for p in NODESOURCE_FILES if os.path.exists(p)]
    if not version and not package and not files:
        raise SrvError("il Node di sistema (NodeSource) non c'è", "orbit node list")
    users = system_node_users()
    if users:
        raise SrvError(f"il Node di sistema lo usano ancora: {', '.join(users)}",
                       "NODE=<versione> in site.env e /home/${SITE_USER}/bin/node nei processi, commit e orbit apply")
    result = {"major": "system", "version": version, "package": "nodejs" if package else None,
              "files": files, "path": "/usr/bin/node", "done": False}
    if not yes:
        return result
    if package:
        _run(["apt-get", "-y", "purge", "nodejs"], "rimozione di nodejs", _APT_ENV)
    for path in files:
        os.remove(path)
    if os.path.isfile(UNATTENDED_SITES):
        text = open(UNATTENDED_SITES).read()
        kept = "".join(line for line in text.splitlines(True) if "nodesource" not in line)
        if kept != text:
            with open(UNATTENDED_SITES, "w") as f:
                f.write(kept)
    _run(["apt-get", "update"], "apt-get update", _APT_ENV)
    result["done"] = True
    return result


def node_remove(major: str, yes: bool) -> dict:
    """major: una versione di /opt/node, oppure system per il Node di NodeSource in /usr/bin."""
    if major == "system":
        return _node_remove_system(yes)
    _check("Node", major, r"\d{2}", "18")
    installed = node_installed()
    if major not in installed:
        raise SrvError(f"Node {major} non è installato", "orbit node list")
    _in_use("Node", "node", major)
    folder = os.path.realpath(f"{NODE_DIR}/{major}")
    if not yes:
        return {"major": major, "version": installed[major], "path": folder, "done": False}
    os.remove(f"{NODE_DIR}/{major}")
    shutil.rmtree(folder, ignore_errors=True)
    return {"major": major, "version": installed[major], "path": folder, "done": True}


def node_update() -> list[tuple[str, str | None, str]]:
    out = []
    try:
        for major in node_installed():
            before, after = node_install(major)
            out.append((major, before, after))
    except SrvError as e:
        _save_state("node", e.message)
        raise
    _save_state("node", None)
    return out


# --- Python -----------------------------------------------------------------

def uv_installed() -> bool:
    return os.path.isfile(f"{UV_DIR}/uv")


def _uv_env() -> dict:
    # niente python3.x in ~/.local/bin di root: i siti usano /opt/python
    return {**os.environ, "UV_PYTHON_INSTALL_DIR": PYTHON_DIR, "UV_PYTHON_INSTALL_BIN": "0", "UV_NO_CONFIG": "1"}


def _uv(args: list[str], what: str) -> str:
    return _run([f"{UV_DIR}/uv", *args], what, _uv_env())


def uv_version() -> str | None:
    if not uv_installed():
        return None
    return _run([f"{UV_DIR}/uv", "--version"], "uv --version").split()[1]


def uv_install() -> str:
    """uv in /opt/uv con l'installatore ufficiale (senza toccare i profili), più i comandi per tutti."""
    script = _get(UV_INSTALLER)
    with tempfile.NamedTemporaryFile("wb", suffix=".sh") as f:
        f.write(script)
        f.flush()
        _run(["sh", f.name], "installazione di uv", {**os.environ, "UV_UNMANAGED_INSTALL": UV_DIR})
    if not uv_installed():
        found = ", ".join(sorted(os.listdir(UV_DIR))) if os.path.isdir(UV_DIR) else "niente"
        raise SrvError(f"l'installatore di uv non ha messo {UV_DIR}/uv (in {UV_DIR}: {found})")
    os.chmod(UV_DIR, 0o755)
    for name in ("uv", "uvx"):
        path = f"/usr/local/bin/{name}"
        text = UV_WRAPPER.format(python_dir=PYTHON_DIR, uv_dir=UV_DIR, name=name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)
    os.makedirs(os.path.dirname(UV_CONFIG), exist_ok=True)
    with open(UV_CONFIG, "w") as f:
        f.write(UV_TOML)
    os.makedirs(PYTHON_DIR, mode=0o755, exist_ok=True)
    return uv_version() or "?"


_MINOR = re.compile(r"cpython-(3\.\d+)-linux-")
_PATCH = re.compile(r"cpython-(3\.\d+)\.(\d+)-linux-")


def python_installed() -> dict[str, str]:
    """{minore: patch}, dalle cartelle di uv in /opt/python (la patch più recente di ogni minore)."""
    out: dict[str, str] = {}
    for path in glob.glob(f"{PYTHON_DIR}/cpython-*"):
        m = _PATCH.match(os.path.basename(path))
        if m and not os.path.islink(path):
            version = f"{m.group(1)}.{m.group(2)}"
            if m.group(1) not in out or _key(version) > _key(out[m.group(1)]):
                out[m.group(1)] = version
    return dict(sorted(out.items(), key=lambda kv: _key(kv[0])))


def python_path(minor: str) -> str | None:
    """L'eseguibile di un Python. Prima la cartella della versione minore (un link di uv alla patch
    più recente): gli ambienti che la usano restano validi dopo un aggiornamento di patch."""
    for path in sorted(glob.glob(f"{PYTHON_DIR}/cpython-{minor}-linux-*")):
        exe = f"{path}/bin/python{minor}"
        if os.path.islink(path) and os.path.isfile(exe):
            return exe
    patches = sorted((p for p in glob.glob(f"{PYTHON_DIR}/cpython-{minor}.*-linux-*") if _PATCH.match(os.path.basename(p))),
                     key=lambda p: int(_PATCH.match(os.path.basename(p)).group(2)))
    for path in reversed(patches):
        exe = f"{path}/bin/python{minor}"
        if os.path.isfile(exe):
            return exe
    return None


def venvs(minor: str) -> list[str]:
    """Gli ambienti (.venv) nelle cartelle dei siti che usano questo Python di /opt/python."""
    out = []
    for cfg in sorted(glob.glob("/home/*/*/.venv/pyvenv.cfg")):
        values = {}
        for line in open(cfg, errors="replace"):
            if "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip()
        home = values.get("home", "")
        version = values.get("version_info") or values.get("version") or ""
        if home.startswith(PYTHON_DIR + "/") and (version == minor or version.startswith(minor + ".")):
            out.append(os.path.dirname(cfg))
    return out


def python_list() -> dict:
    return {"uv": uv_version(),
            "versions": [{"version": m, "patch": p, "sites": users("python", m), "venvs": venvs(m)}
                         for m, p in python_installed().items()]}


def python_install(minor: str) -> tuple[bool, str]:
    """(installato adesso, patch). Installa anche uv, se manca."""
    _check("Python", minor, r"3\.\d{1,2}", "3.12")
    if not uv_installed():
        uv_install()
    present = minor in python_installed()
    _uv(["python", "install", minor], f"installazione di Python {minor}")
    # leggibile da tutti gli utenti dei siti
    _run(["chmod", "-R", "a+rX", PYTHON_DIR], "chmod di /opt/python")
    _ensure_cron()
    patch = python_installed().get(minor)
    if not patch or not python_path(minor):
        raise SrvError(f"Python {minor}: uv dice di averlo installato ma in {PYTHON_DIR} non lo trovo")
    return not present, patch


def python_remove(minor: str, yes: bool) -> dict:
    _check("Python", minor, r"3\.\d{1,2}", "3.11")
    installed = python_installed()
    if minor not in installed:
        raise SrvError(f"Python {minor} non è installato", "orbit python list")
    _in_use("Python", "python", minor)
    used = venvs(minor)
    if used:
        raise SrvError(f"Python {minor} lo usano gli ambienti {', '.join(used)}",
                       "passa il sito a un'altra versione (uv sync --python <versione>), poi riprova")
    if not yes:
        return {"version": minor, "patch": installed[minor], "done": False}
    _uv(["python", "uninstall", minor], f"rimozione di Python {minor}")
    return {"version": minor, "patch": installed[minor], "done": True}


def python_update() -> dict:
    """uv all'ultima versione, poi ogni Python all'ultima patch (uv tiene le patch vecchie per gli ambienti)."""
    if not uv_installed():
        return {"uv": None, "python": {}}
    try:
        before_uv, before = uv_version(), python_installed()
        after_uv = uv_install()
        if before:
            _uv(["python", "upgrade"], "uv python upgrade")
            _run(["chmod", "-R", "a+rX", PYTHON_DIR], "chmod di /opt/python")
        after = python_installed()
    except SrvError as e:
        _save_state("python", e.message)
        raise
    _save_state("python", None)
    return {"uv": (before_uv, after_uv),
            "python": {m: (before.get(m), p) for m, p in after.items()}}


# --- stato degli aggiornamenti, per orbit doctor ----------------------------------

def _save_state(kind: str, error: str | None) -> None:
    data = state()
    data[kind] = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "error": error}
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(data, f, indent=2)


def state() -> dict:
    try:
        with open(STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
