"""orbit php|node|python: the versions installed on the server, one per site. Runs on the server, as root.

- PHP from Ondrej Sury's repository, packages.sury.org (apt), several versions side by side: PHP= in site.env.
  It replaces his Launchpad PPA (ppa:ondrej/php), which is being retired: orbit php repository moves a server.
- Node from the official nodejs.org binaries, in /opt/node/<major>: NODE= in site.env.
- Python with uv, in /opt/python: PYTHON= in site.env. uv is in /opt/uv; /usr/local/bin/uv runs it
  with UV_PYTHON_INSTALL_DIR=/opt/python, so sites, workers and crons find the same Pythons.

PHP is updated by unattended-upgrades; Node and Python by orbit node update and orbit python update,
which a cron runs every Monday (CRON)."""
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

# The same packages as bootstrap.sh (a test checks that the two lists are equal)
PHP_EXTENSIONS = ("fpm", "cli", "sqlite3", "mysql", "mbstring", "xml", "curl", "zip", "intl", "bcmath", "gd", "opcache", "redis", "pgsql")

# packages.sury.org: the key comes as a package, which then keeps itself up to date from the repository
SURY_KEYRING = "/usr/share/keyrings/debsuryorg-archive-keyring.gpg"
SURY_KEYRING_DEB = "https://packages.sury.org/debsuryorg-archive-keyring.deb"
SURY_SOURCES = "/etc/apt/sources.list.d/php.sources"
SURY_ORIGIN = "deb.sury.org"
PPA_ORIGIN = "LP-PPA-ondrej-php"
PPA_SOURCES = "/etc/apt/sources.list.d/ondrej-*php*"
UNATTENDED_SITES = "/etc/apt/apt.conf.d/51unattended-upgrades-sites"

NODE_DIR = "/opt/node"
NODE_DIST = "https://nodejs.org/dist"

UV_DIR = "/opt/uv"
PYTHON_DIR = "/opt/python"
UV_INSTALLER = "https://astral.sh/uv/install.sh"
UV_CONFIG = "/etc/uv/uv.toml"
# the sites use only the Pythons in /opt/python, and do not download others by themselves
UV_TOML = ('# Written by orbit python install (docs/runtimes.md)\n'
           'python-preference = "only-managed"\n'
           'python-downloads = "manual"\n')
UV_WRAPPER = """#!/bin/sh
# Written by orbit python install: the sites' Pythons are in /opt/python, for everyone (docs/runtimes.md)
export UV_PYTHON_INSTALL_DIR="${{UV_PYTHON_INSTALL_DIR:-{python_dir}}}"
exec {uv_dir}/{name} "$@"
"""

CRON = "/etc/cron.d/srv-runtimes"
LOG = "/var/log/srv-runtimes.log"
STATE = "/var/lib/srv/runtimes.json"
_CRON_TEXT = f"""# Patch updates of Node and Python, written by orbit node|python install (docs/runtimes.md)
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
0 4 * * 1 root /usr/local/bin/orbit node update >> {LOG} 2>&1
15 4 * * 1 root /usr/local/bin/orbit python update >> {LOG} 2>&1
"""

_APT_ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


def _run(cmd: list[str], what: str, env: dict | None = None) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        last = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise SrvError(f"{what} failed: {' / '.join(last) or f'code {r.returncode}'}")
    return r.stdout


def _check(kind: str, version: str, pattern: str, example: str) -> None:
    if not re.fullmatch(pattern, version):
        raise SrvError(f"invalid {kind} version: {version}", f"for example {example}")


def users(attr: str, version: str) -> list[str]:
    """The sites that ask for this version in site.env (attr: php, node or python)."""
    return [d for d in list_domains() if getattr(load_site(d), attr) == version]


def _in_use(kind: str, attr: str, version: str) -> None:
    sites = users(attr, version)
    if sites:
        raise SrvError(f"{kind} {version} is used by {', '.join(sites)}",
                       f"change {attr.upper()}= in sites/<site>/site.env, commit and orbit apply, then try again")


def _ensure_cron() -> None:
    if not os.path.isfile(CRON) or open(CRON).read() != _CRON_TEXT:
        with open(CRON, "w") as f:
            f.write(_CRON_TEXT)


def _get(url: str, timeout: int = 120) -> bytes:
    try:
        # releases.astral.sh rejects urllib's User-Agent (403)
        req = urllib.request.Request(url, headers={"User-Agent": "orbit"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, OSError) as e:
        raise SrvError(f"download of {url} failed: {getattr(e, 'reason', e)}")


# --- PHP --------------------------------------------------------------------

# OPcache of all the pools of a version (docs/runtimes.md). Ubuntu's defaults (128 MB, 8 MB of
# strings) filled up with 7 Laravel sites on PHP 8.4 (127/128 MB, 92% hits). The shared memory
# is only taken when needed: a version with few sites does not use the 256 MB
OPCACHE_INI = "/etc/php/{version}/fpm/conf.d/90-orbit.ini"
OPCACHE_TEXT = """; Written by orbit php install (docs/runtimes.md)
opcache.memory_consumption = 256
opcache.interned_strings_buffer = 32
opcache.max_accelerated_files = 32531
"""


def sury_sources(codename: str) -> str:
    return ("# Written by orbit php repository (docs/runtimes.md)\n"
            "Types: deb\n"
            "URIs: https://packages.sury.org/php/\n"
            f"Suites: {codename}\n"
            "Components: main\n"
            f"Signed-By: {SURY_KEYRING}\n")


def unattended_sites(text: str | None) -> str:
    """The automatic updates' extra origins with PHP from packages.sury.org instead of the PPA; other lines stay."""
    line = f'    "origin={SURY_ORIGIN}";\n'
    if not text or "Origins-Pattern" not in text:
        return "Unattended-Upgrade::Origins-Pattern {\n" + line + "};\n"
    lines = [x for x in text.splitlines(True) if PPA_ORIGIN not in x]
    if not any(f"origin={SURY_ORIGIN}" in x for x in lines):
        at = next(i for i, x in enumerate(lines) if "Origins-Pattern" in x) + 1
        lines.insert(at, line)
    return "".join(lines)


def _codename() -> str:
    with open("/etc/os-release") as f:
        for raw in f:
            if raw.startswith("VERSION_CODENAME="):
                return raw.split("=", 1)[1].strip().strip('"')
    raise SrvError("VERSION_CODENAME missing from /etc/os-release", "orbit supports Ubuntu 24.04")


def php_repository() -> list[str]:
    """packages.sury.org with its key in place of the Launchpad PPA, and PHP in the automatic updates.
    The changes made; empty if everything was already there."""
    changes = []
    if not os.path.isfile(SURY_KEYRING):
        with tempfile.TemporaryDirectory() as tmp:
            deb = os.path.join(tmp, "debsuryorg-archive-keyring.deb")
            try:
                with urllib.request.urlopen(SURY_KEYRING_DEB, timeout=60) as r, open(deb, "wb") as f:
                    shutil.copyfileobj(r, f)
            except (urllib.error.URLError, OSError) as e:
                raise SrvError(f"download of {SURY_KEYRING_DEB} failed: {e}", "check the server's connection, then try again")
            _run(["dpkg", "-i", deb], "installation of packages.sury.org's key")
        changes.append(f"key {SURY_KEYRING}")
    text = sury_sources(_codename())
    if not os.path.isfile(SURY_SOURCES) or open(SURY_SOURCES).read() != text:
        with open(SURY_SOURCES, "w") as f:
            f.write(text)
        changes.append(f"repository {SURY_SOURCES}")
    for old in sorted(glob.glob(PPA_SOURCES)):
        os.remove(old)
        changes.append(f"removed the PPA {old}")
    current = open(UNATTENDED_SITES).read() if os.path.isfile(UNATTENDED_SITES) else None
    wanted = unattended_sites(current)
    if wanted != current:
        with open(UNATTENDED_SITES, "w") as f:
            f.write(wanted)
        changes.append(f"automatic updates from {SURY_ORIGIN} ({UNATTENDED_SITES})")
    if changes:
        _run(["apt-get", "update"], "apt-get update", _APT_ENV)
    return changes


def php_repository_problem() -> str | None:
    """What is wrong with the PHP repository, for doctor; None if it is packages.sury.org, in the automatic updates."""
    if glob.glob(PPA_SOURCES):
        return "PHP still comes from the Launchpad PPA, which is being retired"
    if not os.path.isfile(SURY_SOURCES) or not os.path.isfile(SURY_KEYRING):
        return "packages.sury.org is not configured"
    if not os.path.isfile(UNATTENDED_SITES) or f"origin={SURY_ORIGIN}" not in open(UNATTENDED_SITES).read():
        return "PHP is not among the automatic updates"
    return None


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
    """Packages, generic pool without running processes, OPcache, ProtectProc. False if it was already there (and fixes it)."""
    _check("PHP", version, r"\d\.\d", "8.4")
    present = version in php_installed()
    if not php_repository():  # it runs apt-get update only when it changed something
        _run(["apt-get", "update"], "apt-get update", _APT_ENV)
    policy = _run(["apt-cache", "policy", f"php{version}-fpm"], "apt-cache policy")
    if "Candidate:" not in policy or "Candidate: (none)" in policy:
        raise SrvError(f"PHP {version} is not in packages.sury.org", "orbit php list; versions from 5.6 up")
    _run(["apt-get", "-y", "install", *php_packages(version)], f"installation of PHP {version}", _APT_ENV)

    # like bootstrap.sh: the www pool stays (php-fpm does not start without a pool) but keeps no processes running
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
        restart = True  # OPcache's memory is created when PHP-FPM starts
    # the sites' processes see only their own in /proc (bootstrap.sh)
    dropin = f"/etc/systemd/system/php{version}-fpm.service.d/10-protect-proc.conf"
    if not os.path.isfile(dropin):
        os.makedirs(os.path.dirname(dropin), exist_ok=True)
        with open(dropin, "w") as f:
            f.write("[Service]\nProtectProc=invisible\n")
        _run(["systemctl", "daemon-reload"], "systemctl daemon-reload")
        restart = True
    if restart:
        _run(["systemctl", "restart", f"php{version}-fpm"], f"restart of php{version}-fpm")
    return not present


def _php_packages_installed(version: str) -> list[str]:
    r = subprocess.run(["dpkg-query", "-W", "-f", "${Package}\t${db:Status-Abbrev}\n", f"php{version}", f"php{version}-*"],
                       capture_output=True, text=True)
    return sorted(line.split("\t")[0] for line in r.stdout.splitlines()
                  if "\t" in line and line.split("\t")[1].strip() in ("ii", "rc", "iU", "iF"))


def php_remove(version: str, yes: bool) -> dict:
    """Without yes it only says what it would remove. Refuses if a site still uses it."""
    _check("PHP", version, r"\d\.\d", "8.0")
    packages = _php_packages_installed(version)
    if not packages and version not in php_installed():
        raise SrvError(f"PHP {version} is not installed", "orbit php list")
    _in_use("PHP", "php", version)
    pools = [p for p in glob.glob(f"/etc/php/{version}/fpm/pool.d/*.conf") if os.path.basename(p) != "www.conf"]
    if pools:
        raise SrvError(f"PHP {version} still has pools: {', '.join(sorted(pools))}",
                       "from half-removed sites: orbit doctor, orphan configurations")
    if not yes:
        return {"version": version, "packages": packages, "done": False}
    _run(["apt-get", "-y", "purge", *packages], f"removal of PHP {version}", _APT_ENV)
    shutil.rmtree(f"/etc/systemd/system/php{version}-fpm.service.d", ignore_errors=True)
    _run(["systemctl", "daemon-reload"], "systemctl daemon-reload")
    shutil.rmtree(f"/etc/php/{version}", ignore_errors=True)
    return {"version": version, "packages": packages, "done": True}


# --- Node -------------------------------------------------------------------

def _node_arch() -> str:
    machine = platform.machine()
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(machine)
    if not arch:
        raise SrvError(f"architecture {machine} not supported for Node")
    return arch


def node_installed() -> dict[str, str]:
    """{major: version}: /opt/node/<major> is a link to the version's folder."""
    out = {}
    for path in glob.glob(f"{NODE_DIR}/*"):
        major = os.path.basename(path)
        if major.isdigit() and os.path.islink(path):
            m = re.match(r"node-v(\d+\.\d+\.\d+)-", os.path.basename(os.path.realpath(path)))
            if m:
                out[major] = m.group(1)
    return dict(sorted(out.items(), key=lambda kv: int(kv[0])))


def _system_node() -> str | None:
    """The system Node (nodesource, in /usr/bin), for sites without NODE in site.env."""
    if not os.path.isfile("/usr/bin/node"):
        return None
    r = subprocess.run(["/usr/bin/node", "--version"], capture_output=True, text=True)
    return r.stdout.strip().lstrip("v") or "?"


def node_list() -> dict:
    return {"versions": [{"major": m, "version": v, "sites": users("node", m)} for m, v in node_installed().items()],
            "system": _system_node()}


def node_latest(major: str, shasums: str, arch: str) -> tuple[str, str, str]:
    """From SHASUMS256.txt of latest-v<major>.x: (version, file, sha256)."""
    for line in shasums.splitlines():
        parts = line.split()
        if len(parts) == 2:
            m = re.fullmatch(rf"node-v({major}\.\d+\.\d+)-linux-{arch}\.tar\.xz", parts[1])
            if m:
                return m.group(1), parts[1], parts[0]
    raise SrvError(f"Node {major}: no linux-{arch} package on nodejs.org", "the versions: https://nodejs.org/dist/")


def node_install(major: str) -> tuple[str | None, str]:
    """Installs or updates to the latest patch. (previous version or None, current version)."""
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
        raise SrvError(f"{name}: sha256 differs from SHASUMS256.txt, not installing it")

    os.makedirs(NODE_DIR, exist_ok=True)
    os.chmod(NODE_DIR, 0o755)
    folder = name[: -len(".tar.xz")]
    target = f"{NODE_DIR}/{folder}"
    with tempfile.TemporaryDirectory(dir=NODE_DIR, prefix=".srv-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as tar:
            tar.extractall(tmp, filter="data")  # owned by root, no paths outside
        os.chmod(f"{tmp}/{folder}", 0o755)
        shutil.rmtree(target, ignore_errors=True)
        os.rename(f"{tmp}/{folder}", target)
    # the link changes in one go: whoever starts node during the update finds a whole version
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


# The system Node from NodeSource (older bootstrap.sh): package, repository, key
NODESOURCE_FILES = ("/etc/apt/sources.list.d/nodesource.list", "/etc/apt/sources.list.d/nodesource.sources",
                    "/etc/apt/keyrings/nodesource.gpg", "/usr/share/keyrings/nodesource.gpg")
_NODE_WORD = re.compile(r"(?<![\w/.${}-])(node|npm|npx)(?=\s|$)")


def uses_system_node(site) -> list[str]:
    """The files of a site without NODE that run node, npm or npx from the PATH (that is, the system one)."""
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
        raise SrvError("the system Node (NodeSource) is not there", "orbit node list")
    users = system_node_users()
    if users:
        raise SrvError(f"the system Node is still used by: {', '.join(users)}",
                       "NODE=<version> in site.env and /home/${SITE_USER}/bin/node in the programs, commit and orbit apply")
    result = {"major": "system", "version": version, "package": "nodejs" if package else None,
              "files": files, "path": "/usr/bin/node", "done": False}
    if not yes:
        return result
    if package:
        _run(["apt-get", "-y", "purge", "nodejs"], "removal of nodejs", _APT_ENV)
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
    """major: a version in /opt/node, or system for NodeSource's Node in /usr/bin."""
    if major == "system":
        return _node_remove_system(yes)
    _check("Node", major, r"\d{2}", "18")
    installed = node_installed()
    if major not in installed:
        raise SrvError(f"Node {major} is not installed", "orbit node list")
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
    # no python3.x in root's ~/.local/bin: the sites use /opt/python
    return {**os.environ, "UV_PYTHON_INSTALL_DIR": PYTHON_DIR, "UV_PYTHON_INSTALL_BIN": "0", "UV_NO_CONFIG": "1"}


def _uv(args: list[str], what: str) -> str:
    return _run([f"{UV_DIR}/uv", *args], what, _uv_env())


def uv_version() -> str | None:
    if not uv_installed():
        return None
    return _run([f"{UV_DIR}/uv", "--version"], "uv --version").split()[1]


def uv_install() -> str:
    """uv in /opt/uv with the official installer (without touching the profiles), plus the commands for everyone."""
    script = _get(UV_INSTALLER)
    with tempfile.NamedTemporaryFile("wb", suffix=".sh") as f:
        f.write(script)
        f.flush()
        _run(["sh", f.name], "installation of uv", {**os.environ, "UV_UNMANAGED_INSTALL": UV_DIR})
    if not uv_installed():
        found = ", ".join(sorted(os.listdir(UV_DIR))) if os.path.isdir(UV_DIR) else "nothing"
        raise SrvError(f"uv's installer did not put {UV_DIR}/uv (in {UV_DIR}: {found})")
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
    """{minor: patch}, from uv's folders in /opt/python (the latest patch of each minor)."""
    out: dict[str, str] = {}
    for path in glob.glob(f"{PYTHON_DIR}/cpython-*"):
        m = _PATCH.match(os.path.basename(path))
        if m and not os.path.islink(path):
            version = f"{m.group(1)}.{m.group(2)}"
            if m.group(1) not in out or _key(version) > _key(out[m.group(1)]):
                out[m.group(1)] = version
    return dict(sorted(out.items(), key=lambda kv: _key(kv[0])))


def python_path(minor: str) -> str | None:
    """A Python's executable. The minor version's folder first (a uv link to the latest
    patch): the environments using it stay valid after a patch update."""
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
    """The environments (.venv) in the sites' folders that use this Python from /opt/python."""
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
    """(installed now, patch). Installs uv too, if missing."""
    _check("Python", minor, r"3\.\d{1,2}", "3.12")
    if not uv_installed():
        uv_install()
    present = minor in python_installed()
    _uv(["python", "install", minor], f"installation of Python {minor}")
    # readable by all the sites' users
    _run(["chmod", "-R", "a+rX", PYTHON_DIR], "chmod of /opt/python")
    _ensure_cron()
    patch = python_installed().get(minor)
    if not patch or not python_path(minor):
        raise SrvError(f"Python {minor}: uv says it installed it but it is not in {PYTHON_DIR}")
    return not present, patch


def python_remove(minor: str, yes: bool) -> dict:
    _check("Python", minor, r"3\.\d{1,2}", "3.11")
    installed = python_installed()
    if minor not in installed:
        raise SrvError(f"Python {minor} is not installed", "orbit python list")
    _in_use("Python", "python", minor)
    used = venvs(minor)
    if used:
        raise SrvError(f"Python {minor} is used by the environments {', '.join(used)}",
                       "move the site to another version (uv sync --python <version>), then try again")
    if not yes:
        return {"version": minor, "patch": installed[minor], "done": False}
    _uv(["python", "uninstall", minor], f"removal of Python {minor}")
    return {"version": minor, "patch": installed[minor], "done": True}


def python_update() -> dict:
    """uv to the latest version, then each Python to the latest patch (uv keeps the old patches for the environments)."""
    if not uv_installed():
        return {"uv": None, "python": {}}
    try:
        before_uv, before = uv_version(), python_installed()
        after_uv = uv_install()
        if before:
            _uv(["python", "upgrade"], "uv python upgrade")
            _run(["chmod", "-R", "a+rX", PYTHON_DIR], "chmod of /opt/python")
        after = python_installed()
    except SrvError as e:
        _save_state("python", e.message)
        raise
    _save_state("python", None)
    return {"uv": (before_uv, after_uv),
            "python": {m: (before.get(m), p) for m, p in after.items()}}


# --- update status, for orbit doctor ----------------------------------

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
