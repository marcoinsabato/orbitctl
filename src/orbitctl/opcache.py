"""OPcache di PHP-FPM: quanto è pieno, e le impostazioni di orbit. Gira sul server, come root.

OPcache tiene in memoria i file PHP già compilati. La memoria è una per versione di PHP: tutti i
pool di quella versione (tutti i siti con PHP=8.4) la dividono. Se si riempie, PHP la svuota e
ricompila tutto da capo (oom_restarts): i siti rallentano per un momento.

Lo stato si legge solo da dentro PHP-FPM (opcache_get_status): orbit chiede uno script piccolo al
pool generico www della versione, sul suo socket, con il protocollo FastCGI. Lo script è in
/usr/local/lib/orbit, fuori dalle cartelle dei siti: dal web non si raggiunge. docs/runtimes.md"""
from __future__ import annotations

import json
import os
import socket
import struct

SCRIPT_DIR = "/usr/local/lib/orbit"
SCRIPT = f"{SCRIPT_DIR}/opcache-status.php"
SCRIPT_TEXT = """<?php
// Scritto da orbit (orbitctl/opcache.py): lo stato di OPcache per orbit doctor e orbit php list.
// Lo chiede solo orbit, sul socket del pool www; non è in nessuna cartella dei siti.
header('Content-Type: application/json');
$status = function_exists('opcache_get_status') ? opcache_get_status(false) : false;
$config = function_exists('opcache_get_configuration') ? opcache_get_configuration() : false;
echo json_encode(['status' => $status, 'directives' => $config ? $config['directives'] : null]);
"""

_BEGIN, _END, _PARAMS, _STDIN, _STDOUT, _STDERR = 1, 3, 4, 5, 6, 7


def _ensure_script() -> None:
    if os.path.isfile(SCRIPT) and open(SCRIPT).read() == SCRIPT_TEXT:
        return
    os.makedirs(SCRIPT_DIR, mode=0o755, exist_ok=True)
    tmp = f"{SCRIPT}.tmp"
    with open(tmp, "w") as f:
        f.write(SCRIPT_TEXT)
    os.chmod(tmp, 0o644)
    os.replace(tmp, SCRIPT)


def _record(kind: int, content: bytes = b"", request: int = 1) -> bytes:
    return struct.pack("!BBHHBx", 1, kind, request, len(content), 0) + content


def _pair(name: str, value: str) -> bytes:
    def size(n: int) -> bytes:
        return struct.pack("!B", n) if n < 128 else struct.pack("!I", n | 0x80000000)
    n, v = name.encode(), value.encode()
    return size(len(n)) + size(len(v)) + n + v


def fastcgi(sock_path: str, script: str, timeout: float = 5) -> bytes:
    """Una richiesta GET a PHP-FPM; il corpo della risposta, senza intestazioni."""
    params = b"".join(_pair(k, v) for k, v in {
        "SCRIPT_FILENAME": script, "SCRIPT_NAME": "/" + os.path.basename(script), "REQUEST_METHOD": "GET",
        "SERVER_PROTOCOL": "HTTP/1.1", "GATEWAY_INTERFACE": "CGI/1.1", "QUERY_STRING": "",
    }.items())
    request = (_record(_BEGIN, struct.pack("!HB5x", 1, 0)) + _record(_PARAMS, params) + _record(_PARAMS)
               + _record(_STDIN))
    out = b""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(sock_path)
        s.sendall(request)
        buf = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 8:
                _, kind, _, length, padding = struct.unpack("!BBHHB", buf[:7])
                if len(buf) < 8 + length + padding:
                    break
                content, buf = buf[8:8 + length], buf[8 + length + padding:]
                if kind == _STDOUT:
                    out += content
                elif kind == _END:
                    return out.split(b"\r\n\r\n", 1)[-1]
    return out.split(b"\r\n\r\n", 1)[-1]


def socket_path(version: str) -> str:
    return f"/run/php/php{version}-fpm.sock"  # il pool www di Ubuntu (bootstrap.sh lo lascia, in ondemand)


def status(version: str) -> dict | None:
    """Lo stato in breve; None se il pool www non risponde o OPcache è spento."""
    try:
        _ensure_script()
        data = json.loads(fastcgi(socket_path(version), SCRIPT))
    except (OSError, ValueError):
        return None
    return summary(data)


def summary(data: dict) -> dict | None:
    st, conf = data.get("status"), data.get("directives") or {}
    if not st or not st.get("opcache_enabled"):
        return None
    mem, stats, strings = st["memory_usage"], st["opcache_statistics"], st.get("interned_strings_usage") or {}
    total = mem["used_memory"] + mem["free_memory"] + mem["wasted_memory"]
    hits, misses = stats["hits"], stats["misses"]
    return {
        "memory_total": total,
        "memory_used": mem["used_memory"],
        "memory_wasted": mem["wasted_memory"],
        "strings_total": strings.get("buffer_size"),
        "strings_used": strings.get("used_memory"),
        "scripts": stats["num_cached_scripts"],
        "keys": stats["num_cached_keys"],
        "max_keys": stats["max_cached_keys"],
        "hit_rate": round(100 * hits / (hits + misses), 2) if hits + misses else None,
        "oom_restarts": stats["oom_restarts"],
        "hash_restarts": stats["hash_restarts"],
        "start_time": stats["start_time"],
        "validate_timestamps": bool(conf.get("opcache.validate_timestamps")),
        "revalidate_freq": conf.get("opcache.revalidate_freq"),
        "jit": st.get("jit", {}).get("on", False),
    }


def problems(s: dict) -> list[str]:
    """Quello che va sistemato: la memoria o le chiavi quasi finite, o già svuotate per mancanza di spazio."""
    out = []
    if s["oom_restarts"] or s["hash_restarts"]:
        out.append(f"svuotata {s['oom_restarts'] + s['hash_restarts']} volte per mancanza di spazio")
    if s["memory_used"] + s["memory_wasted"] > 0.9 * s["memory_total"]:
        out.append("memoria quasi piena")
    if s["keys"] > 0.9 * s["max_keys"]:
        out.append("file quasi al massimo")
    if s["strings_total"] and s["strings_used"] > 0.9 * s["strings_total"]:
        out.append("buffer delle stringhe quasi pieno")
    return out


def describe(s: dict) -> str:
    mb = 1024 * 1024
    strings = (f", stringhe {s['strings_used'] // mb}/{s['strings_total'] // mb} MB" if s["strings_total"] else "")
    return (f"memoria {s['memory_used'] // mb}/{s['memory_total'] // mb} MB, file {s['scripts']} "
            f"(chiavi {s['keys']}/{s['max_keys']}){strings}, hit {s['hit_rate']}%")
