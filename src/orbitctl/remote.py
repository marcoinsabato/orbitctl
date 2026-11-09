"""Dal Mac al server: spedisce il progetto e il pacchetto orbitctl (tar via ssh) e richiama orbit --local sul server."""
from __future__ import annotations

import hashlib
import io
import os
import shlex
import subprocess
import tarfile
import time

from . import __version__
from .config import ENGINE, PROJECT, SrvError

REMOTE_ROOT = "/root/server"

HASH_FILE = ".srv-hash"

# Sostituisce /root/server per intero, sotto lo stesso lock di apply.
_RECEIVE = f"""set -e
exec 9>/var/lock/srv.lock
flock 9
new=$(mktemp -d /root/.srv-new.XXXXXX)
tar -xzf - -C "$new"
rm -rf /root/.srv-old
if [ -d {REMOTE_ROOT} ]; then mv {REMOTE_ROOT} /root/.srv-old; fi
mv "$new" {REMOTE_ROOT}
rm -rf /root/.srv-old
# orbit nel PATH anche sui server installati quando si chiamava srv (srv resta, per i cron)
if [ -e /etc/srv-server ]; then ln -sfn {REMOTE_ROOT}/orbit /usr/local/bin/orbit; fi
"""

# I percorsi del progetto che vanno sul server: apply rifiuta di partire se hanno modifiche non in commit.
SERVER_PATHS = ("sites", "templates", "keys", "server.env")

# Sul server il pacchetto sta accanto al progetto, in /root/server/orbitctl; orbit lo lancia da lì.
LAUNCHER = b"""#!/usr/bin/env python3
\"\"\"orbit sul server: il pacchetto orbitctl spedito qui accanto, il progetto e' questa cartella.\"\"\"
import os
import sys

here = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, here)
os.environ["ORBIT_PROJECT"] = here
from orbitctl.cli import main  # noqa: E402

sys.exit(main(sys.argv[1:]))
"""
# il vecchio nome, per i cron scritti prima di orbit (/usr/local/bin/srv)
LEGACY_LAUNCHER = b"""#!/usr/bin/env python3
import os
import sys

orbit = os.path.join(os.path.dirname(os.path.realpath(__file__)), "orbit")
os.execv(sys.executable, [sys.executable, orbit, *sys.argv[1:]])
"""


def _git(*args: str, cwd: str = PROJECT) -> str:
    r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise SrvError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def _engine_in_git() -> bool:
    """orbitctl installato da una copia in git (pip install -e): le sue modifiche contano come quelle del progetto."""
    return subprocess.run(["git", "-C", ENGINE, "rev-parse"], capture_output=True).returncode == 0


def uncommitted() -> list[str]:
    out = _git("status", "--porcelain", "--", *SERVER_PATHS)
    dirty = [line[3:] for line in out.splitlines()]
    if _engine_in_git():
        out = _git("status", "--porcelain", "--", ".", cwd=ENGINE)
        dirty += [f"orbitctl: {line[3:]}" for line in out.splitlines()]
    return dirty


def _commit_id() -> str:
    head = _git("rev-parse", "--short", "HEAD").strip()
    return f"{head}-dirty" if _git("status", "--porcelain", "--", *SERVER_PATHS).strip() else head


def engine_version() -> str:
    if not _engine_in_git():
        return __version__
    r = subprocess.run(["git", "-C", ENGINE, "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    head = r.stdout.strip() if r.returncode == 0 else "nocommit"
    dirty = "-dirty" if _git("status", "--porcelain", "--", ".", cwd=ENGINE).strip() else ""
    return f"{__version__}+{head}{dirty}"


def _engine_files() -> list[tuple[str, int, bytes]]:
    files = []
    for top, dirs, names in os.walk(ENGINE):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(names):
            path = os.path.join(top, name)
            if name.endswith(".pyc") or os.path.islink(path):
                continue
            with open(path, "rb") as f:
                files.append((os.path.join("orbitctl", os.path.relpath(path, ENGINE)), os.stat(path).st_mode & 0o7777,
                              f.read()))
    return files


def shipped(name: str) -> bool:
    """I .env scaricati da orbit env pull restano sul Mac, anche se il .gitignore non li coprisse."""
    return os.path.basename(name) not in (".env", ".env.pulled")


def _archive() -> tuple[bytes, str]:
    """Il progetto (i SERVER_PATHS: file in git e nuovi non ignorati) e il pacchetto orbitctl, con root come
    proprietario, e la loro impronta: sha256 di nomi, permessi e contenuti, scritta anche nel pacchetto (HASH_FILE)."""
    names = [n for n in _git("ls-files", "-z", "-co", "--exclude-standard", "--", *SERVER_PATHS).split("\0") if n]
    files: list[tuple[str, int, bytes]] = []
    for name in sorted(set(names)):
        path = os.path.join(PROJECT, name)
        if shipped(name) and os.path.isfile(path) and not os.path.islink(path):
            with open(path, "rb") as f:
                files.append((name, os.stat(path).st_mode & 0o7777, f.read()))
    files += _engine_files()
    files += [("orbit", 0o755, LAUNCHER), ("srv", 0o755, LEGACY_LAUNCHER)]
    files.append((".srv-commit", 0o644, (_commit_id() + "\n").encode()))
    files.append((".orbit-version", 0o644, (engine_version() + "\n").encode()))
    digest = hashlib.sha256()
    for name, mode, data in files:
        digest.update(f"{name}\0{mode:o}\0{len(data)}\0".encode())
        digest.update(data)
    fingerprint = digest.hexdigest()
    files.append((HASH_FILE, 0o644, (fingerprint + "\n").encode()))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, mode, data in files:
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), mode, int(time.time())
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue(), fingerprint


def ssh_cmd(server: dict, tty: bool = False) -> list[str]:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/srv-%C",
           "-o", "ControlPersist=60"]
    cmd.append("-t" if tty else "-T")
    return cmd + [f"{server['SSH_USER']}@{server['HOST']}"]


def ssh_env() -> dict:
    # ssh inoltra LANG e LC_*: quelli del Mac (LC_CTYPE=UTF-8) sul server non esistono
    env = {k: v for k, v in os.environ.items() if not k.startswith("LC_")}
    env["LANG"] = env["LC_ALL"] = "C.UTF-8"
    return env


def remote_fingerprint(server: dict) -> str | None:
    r = subprocess.run(ssh_cmd(server) + [f"cat {REMOTE_ROOT}/{HASH_FILE} 2>/dev/null || true"],
                       capture_output=True, text=True, env=ssh_env())
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def ship(server: dict) -> None:
    """Il repository in /root/server. Prima chiede l'impronta di quello che c'è (una richiesta corta sulla
    connessione già aperta): se è la stessa non spedisce niente, perché il pacchetto è il tempo lungo."""
    data, fingerprint = _archive()
    if remote_fingerprint(server) == fingerprint:
        return
    r = subprocess.run(ssh_cmd(server) + [_RECEIVE], input=data, capture_output=True, env=ssh_env())
    if r.returncode != 0:
        raise SrvError(f"spedizione al server {server['HOST']} fallita: {r.stderr.decode().strip()}",
                       f"prova: ssh {server['SSH_USER']}@{server['HOST']}")


def _srv(args: list[str]) -> str:
    return shlex.join(["python3", "-u", f"{REMOTE_ROOT}/orbit", "--local", *args])


def run(server: dict, args: list[str], tty: bool = False, stdin: bytes | None = None,
        stdin_file=None, stdout_file=None) -> int:
    """stdin: dati da mandare; stdin_file e stdout_file: file aperti in binario, letti o scritti in streaming."""
    cmd = ssh_cmd(server, tty) + [_srv(args)]
    if stdin is not None:
        return subprocess.run(cmd, input=stdin, stdout=stdout_file, env=ssh_env()).returncode
    return subprocess.call(cmd, stdin=stdin_file, stdout=stdout_file, env=ssh_env())


def capture(server: dict, args: list[str], stdin: bytes | None = None, binary: bool = False) -> str | bytes:
    """Come run, ma restituisce lo stdout (binary: i byte così come sono); stderr resta sul terminale."""
    r = subprocess.run(ssh_cmd(server) + [_srv(args)], input=stdin, stdout=subprocess.PIPE, env=ssh_env())
    if r.returncode != 0:
        raise SrvError(f"orbit {' '.join(args)} sul server è fallito (codice {r.returncode})")
    return r.stdout if binary else r.stdout.decode()


def pipe(source: list[str], source_stdin: bytes, server: dict, args: list[str]) -> int:
    """L'output di un comando (per esempio ssh verso il vecchio server) diventa lo stdin di orbit sul server.
    I dati passano dal Mac senza essere scritti su disco né mostrati."""
    src = subprocess.Popen(source, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=ssh_env())
    dst = subprocess.Popen(ssh_cmd(server) + [_srv(args)], stdin=src.stdout, env=ssh_env())
    src.stdout.close()
    src.stdin.write(source_stdin)
    src.stdin.close()
    dst_code, src_code = dst.wait(), src.wait()
    if src_code != 0:
        raise SrvError(f"lettura dal vecchio server fallita (codice {src_code})")
    return dst_code
