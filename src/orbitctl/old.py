"""The old server (Ploi), from your computer: inventory of the sites, conversion of workers and crons
into the sites/<domain>/ format, data export. On the old server Python runs old_inspect.py and
old_export.py, sent over ssh: orbit is not installed there."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess

from . import remote
from .config import ENGINE, SrvError, load_server

_HERE = ENGINE


def server() -> dict:
    env = load_server()
    if not env.get("OLD_HOST"):
        raise SrvError("server.env: OLD_HOST is missing, the old server's address",
                       "add OLD_HOST=<ip> (and OLD_SSH_USER, default root)")
    return {"HOST": env["OLD_HOST"], "SSH_USER": env.get("OLD_SSH_USER") or "root"}


def _script(name: str) -> bytes:
    with open(os.path.join(_HERE, name), "rb") as f:
        return f.read()


def inspect(domains: list[str] | None = None) -> list[dict]:
    old = server()
    cmd = remote.ssh_cmd(old) + [shlex.join(["python3", "-", *(domains or [])])]
    r = subprocess.run(cmd, input=_script("old_inspect.py"), capture_output=True, env=remote.ssh_env())
    if r.returncode != 0:
        raise SrvError(f"inventory of the old server {old['HOST']} failed: {r.stderr.decode().strip()}",
                       f"try: ssh {old['SSH_USER']}@{old['HOST']}")
    return json.loads(r.stdout)


def find(domain: str) -> dict:
    found = inspect([domain])
    if not found:
        raise SrvError(f"{domain} is not on the old server", "orbit old sites for the list")
    return found[0]


def export_command(info: dict, down: bool, mysql: str | None = None,
                   paths: tuple[str, ...] = (), exclude: tuple[str, ...] = ()) -> list[str]:
    args = ["python3", "-", info["app"]]
    if down:
        args += ["--down", info["user"], info["php"]]
    if mysql:
        args += ["--mysql", mysql]
    for p in paths:
        args += ["--path", p]
    for p in exclude:
        args += ["--exclude", p]
    return remote.ssh_cmd(server()) + [shlex.join(args)]


def export_script() -> bytes:
    return _script("old_export.py")


# --- conversion into the sites/<domain>/ format ------------------------------

APP = "/home/${SITE_USER}/${DOMAIN}"


def convert_command(command: str, info: dict) -> str:
    """Paths of the old user and the system php become site.env variables; node becomes
    the site's version (~/bin/node, from NODE in site.env)."""
    command = command.replace(info["app"], APP)
    command = command.replace(f"/home/{info['user']}/", "/home/${SITE_USER}/")
    command = re.sub(r"(?<![\w/.-])(?:/usr/(?:local/)?bin/)?node(?=\s)", "/home/${SITE_USER}/bin/node", command)
    return re.sub(r"(?<![\w/.-])(?:/usr/bin/)?php(?:\d+\.\d+)?(?=\s)", "php${PHP}", command)


def program_name(command: str) -> str:
    if "inertia:start-ssr" in command or "bootstrap/ssr" in command:
        return "ssr"
    if "queue:work" in command:
        m = re.search(r"--queue=[\"']?([\w,-]+)", command)
        queue = m.group(1) if m else "default"
        return "queue" if queue == "default" else "queue-" + queue.replace(",", "-")
    return "worker"


def program_conf(name: str, command: str, numprocs: int = 1) -> str:
    lines = [
        f"[program:${{SITE_USER}}-{name}]",
        f"command={command}",
        f"directory={APP}",
        "user=${SITE_USER}",
    ]
    if numprocs > 1:
        lines += [f"numprocs={numprocs}", "process_name=%(program_name)s_%(process_num)02d"]
    lines += ["autostart=true", "autorestart=true"]
    if "queue:work" in command:
        # a running job has time to finish before the stop
        lines.append("stopwaitsecs=3600")
    lines += ["redirect_stderr=true", f"stdout_logfile=/home/${{SITE_USER}}/{name}.log",
              "stdout_logfile_maxbytes=5MB"]
    return "\n".join(lines) + "\n"


def supervisor_conf(info: dict) -> str | None:
    blocks, used = [], set()
    for p in info["programs"]:
        command = convert_command(p["command"], info)
        name = base = program_name(command)
        n = 2
        while name in used:
            name, n = f"{base}-{n}", n + 1
        used.add(name)
        blocks.append(program_conf(name, command, p["numprocs"]))
    return "\n".join(blocks) or None


def cron_file(info: dict) -> str | None:
    lines = []
    for line in info["cron"]:
        fields = line.split(None, 6)
        lines.append(" ".join(fields[:5] + ["${SITE_USER}", convert_command(fields[6], info)]))
    return "\n".join(lines) + "\n" if lines else None


def nginx_extra_conf(info: dict) -> tuple[str | None, list[str]]:
    """The nginx lines added by hand on Ploi: simple directives go to nginx-extra.conf,
    the rest becomes a note to fix by hand."""
    keep, notes = [], []
    for line in info.get("nginx_extra", []):
        if line.startswith("root "):
            notes.append(f"nginx: {line} is not Laravel's public/: the site needs its own nginx.conf")
        elif line.startswith("client_max_body_size "):
            notes.append(f"nginx: {line} on the old server; here UPLOAD_MAX in site.env decides (default 64M)")
        elif line.endswith(";") and "{" not in line and "}" not in line and not line.startswith("include "):
            keep.append(line)
        else:
            notes.append(f"nginx: copy by hand into nginx-extra.conf: {line}")
    for path in info.get("nginx_includes", []):
        notes.append(f"nginx: Ploi file to copy by hand: {path}")
    if not keep:
        return None, notes
    if any(line.startswith(("fastcgi_buffer_size ", "fastcgi_busy_buffers_size ")) for line in keep) and \
            not any(line.startswith("fastcgi_buffers ") for line in keep):
        # in the server block, not only in PHP's location: with the default buffers (8 x 4k) nginx -t refuses
        keep.insert(0, "fastcgi_buffers 32 32k;")
    return "# From the old server (orbit site new --from-old): lines Ploi's template does not have\n" + \
        "\n".join(keep) + "\n", notes
