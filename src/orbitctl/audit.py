"""orbit audit: i controlli di sicurezza dei siti, in base al tipo di progetto. Gira sul server, come root.

- pacchetti: dai lockfile del sito (composer.lock, package-lock.json, uv.lock, requirements.txt) le
  versioni installate in produzione, confrontate con il database OSV (api.osv.dev, che raccoglie i
  GitHub Security Advisories): vulnerabilità note, gravità, versione che le corregge;
- configurazione (Laravel): APP_DEBUG, APP_ENV e APP_KEY del .env, letti senza mostrarne i valori;
- esposizione: .env, .git, composer.lock e i log non devono essere leggibili dal web. Della risposta
  guarda solo se è il file vero; il contenuto non lo salva e non lo stampa.

Il risultato va in /var/lib/srv/audit.json. doctor lo legge: errore per i problemi critici, che
diventano una notifica con monitor; avviso per gli altri. Il cron (orbit audit cron) lo rifà ogni
notte alle 4:00.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import tomllib
import urllib.error
import urllib.request

from .config import Site, SrvError, list_domains, load_site, read

STATE = "/var/lib/srv/audit.json"
CRON = "/etc/cron.d/srv-audit"
LOG = "/var/log/srv-audit.log"
OSV_BATCH = "https://api.osv.dev/v1/querybatch"
OSV_VULN = "https://api.osv.dev/v1/vulns/"
SEVERITIES = ("critica", "alta", "media", "bassa", "non indicata")
_GHSA = {"CRITICAL": "critica", "HIGH": "alta", "MODERATE": "media", "MEDIUM": "media", "LOW": "bassa"}
STALE = datetime.timedelta(days=3)  # oltre, doctor dice che il cron non va

# percorso, come riconoscere il file vero dai primi byte
EXPOSED = (
    ("/.env", re.compile(r"^\s*(APP_KEY|APP_ENV|DB_PASSWORD|DB_CONNECTION)\s*=", re.M)),
    ("/.git/HEAD", re.compile(r"^ref: refs/")),
    ("/.git/config", re.compile(r"^\[core\]", re.M)),
    ("/composer.lock", re.compile(r'"content-hash"')),
    ("/storage/logs/laravel.log", re.compile(r"^\[\d{4}-\d{2}-\d{2}[ T]", re.M)),
)


# --- lockfile -----------------------------------------------------------------

def _clean(version: str) -> str | None:
    version = version.strip().lstrip("vV")
    return version if version[:1].isdigit() else None  # dev-main e simili: niente da confrontare


def composer_packages(text: str) -> list[tuple[str, str]]:
    """composer.lock: solo "packages", quelli di produzione (packages-dev non sono installati)."""
    out = []
    for p in json.loads(text).get("packages", []):
        version = _clean(p.get("version", ""))
        if version:
            out.append((p["name"], version))
    return out


def npm_packages(text: str) -> list[tuple[str, str]]:
    """package-lock.json (v1, v2, v3), senza le dipendenze di sviluppo."""
    data = json.loads(text)
    out = set()
    if "packages" in data:
        for path, p in data["packages"].items():
            if not path or p.get("dev") or p.get("link"):
                continue
            name = p.get("name") or path.rsplit("node_modules/", 1)[-1]
            version = _clean(p.get("version", ""))
            if version:
                out.add((name, version))
    else:
        def walk(deps: dict) -> None:
            for name, p in deps.items():
                version = _clean(p.get("version", ""))
                if version and not p.get("dev"):
                    out.add((name, version))
                walk(p.get("dependencies", {}))
        walk(data.get("dependencies", {}))
    return sorted(out)


def uv_packages(text: str) -> list[tuple[str, str]]:
    out = []
    for p in tomllib.loads(text).get("package", []):
        source = p.get("source", {})
        version = _clean(p.get("version", ""))
        if version and "editable" not in source and "virtual" not in source:
            out.append((p["name"], version))
    return out


def requirements_packages(text: str) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\-\[\]]+)\s*==\s*([0-9][^\s;#]*)", line)
        if m:
            out.append((re.sub(r"\[.*\]", "", m.group(1)), m.group(2)))
    return out


LOCKFILES = (("composer.lock", "Packagist", composer_packages), ("package-lock.json", "npm", npm_packages),
             ("uv.lock", "PyPI", uv_packages), ("requirements.txt", "PyPI", requirements_packages))


def project_types(app: str) -> list[str]:
    types = []
    if os.path.isfile(f"{app}/artisan"):
        types.append("laravel")
    elif os.path.isfile(f"{app}/composer.json"):
        types.append("php")
    if os.path.isfile(f"{app}/package.json"):
        types.append("node")
    if any(os.path.isfile(f"{app}/{f}") for f in ("uv.lock", "requirements.txt", "pyproject.toml")):
        types.append("python")
    return types


# --- OSV ----------------------------------------------------------------------

def severity(vuln: dict) -> str:
    level = (vuln.get("database_specific") or {}).get("severity")
    if isinstance(level, str) and level.upper() in _GHSA:
        return _GHSA[level.upper()]
    for affected in vuln.get("affected", []):
        level = (affected.get("ecosystem_specific") or {}).get("severity") or \
                (affected.get("database_specific") or {}).get("severity")
        if isinstance(level, str) and level.upper() in _GHSA:
            return _GHSA[level.upper()]
    return "non indicata"


def fixed_versions(vuln: dict, name: str, ecosystem: str, installed: str) -> list[str]:
    """Le versioni che correggono la vulnerabilità per questo pacchetto; prima quelle della stessa major."""
    fixed = []
    for affected in vuln.get("affected", []):
        pkg = affected.get("package", {})
        if pkg.get("name", "").lower() != name.lower() or pkg.get("ecosystem") != ecosystem:
            continue
        for r in affected.get("ranges", []):
            fixed += [e["fixed"].lstrip("vV") for e in r.get("events", []) if "fixed" in e]
    major = installed.split(".")[0]
    same = [v for v in fixed if v.split(".")[0] == major]
    return sorted(set(same or fixed), key=_version_key)


def _version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", v))


def _post(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def osv(packages: list[tuple[str, str, str]]) -> list[dict]:
    """(ecosistema, nome, versione) → le vulnerabilità note, una per pacchetto anche se OSV ne ha alias."""
    found = []
    details: dict[str, dict] = {}
    for start in range(0, len(packages), 500):
        chunk = packages[start:start + 500]
        queries = [{"package": {"ecosystem": eco, "name": name}, "version": version} for eco, name, version in chunk]
        results = _post(OSV_BATCH, {"queries": queries}).get("results", [])
        for (eco, name, version), result in zip(chunk, results):
            seen: set[str] = set()
            for v in result.get("vulns", []):
                if v["id"] in seen:
                    continue
                if v["id"] not in details:
                    details[v["id"]] = _get(OSV_VULN + v["id"])
                vuln = details[v["id"]]
                aliases = vuln.get("aliases", [])
                seen.update([v["id"], *aliases])
                found.append({"kind": "pacchetto", "severity": severity(vuln), "ecosystem": eco, "package": name,
                              "version": version, "id": v["id"], "aliases": aliases,
                              "summary": (vuln.get("summary") or vuln.get("details") or "")[:200].strip(),
                              "fixed": fixed_versions(vuln, name, eco, version),
                              "url": f"https://osv.dev/vulnerability/{v['id']}"})
    return found


# --- configurazione ed esposizione -----------------------------------------------

def laravel_config(env_text: str) -> list[dict]:
    """APP_DEBUG, APP_ENV, APP_KEY: solo se ci sono problemi, mai i valori."""
    values = {}
    for line in env_text.splitlines():
        m = re.match(r"^\s*(APP_DEBUG|APP_ENV|APP_KEY)\s*=\s*(.*?)\s*$", line)
        if m:
            values[m.group(1)] = m.group(2).strip("\"'")
    out = []
    if values.get("APP_DEBUG", "").lower() in ("true", "1", "(true)", "on", "yes"):
        out.append({"kind": "configurazione", "severity": "critica", "id": "APP_DEBUG",
                    "summary": "APP_DEBUG attivo: le pagine di errore mostrano codice, query e variabili",
                    "fixed": ["APP_DEBUG=false"]})
    if values.get("APP_ENV", "production") != "production":
        out.append({"kind": "configurazione", "severity": "media", "id": "APP_ENV",
                    "summary": "APP_ENV non è production", "fixed": ["APP_ENV=production"]})
    if not values.get("APP_KEY"):
        out.append({"kind": "configurazione", "severity": "alta", "id": "APP_KEY",
                    "summary": "APP_KEY vuota: sessioni e dati cifrati non sono protetti",
                    "fixed": ["php artisan key:generate"]})
    return out


def exposed(path: str, code: str, body: str) -> bool:
    """La risposta è il file vero? Un 200 con la pagina di Laravel (una rotta catch-all) non conta."""
    pattern = dict(EXPOSED).get(path)
    return code == "200" and pattern is not None and bool(pattern.search(body))


def _exposure(domain: str) -> list[dict]:
    out = []
    for path, _ in EXPOSED:
        r = subprocess.run(["curl", "-sk", "--max-time", "10", "-r", "0-2047", "-w", "\n%{http_code}",
                            "--resolve", f"{domain}:443:127.0.0.1", f"https://{domain}{path}"],
                           capture_output=True, text=True, errors="replace")
        body, _, code = r.stdout.rpartition("\n")
        if code.strip() == "206":  # risposta parziale per -r: è comunque il file
            code = "200"
        if exposed(path, code.strip(), body):
            out.append({"kind": "esposizione", "severity": "critica", "id": path,
                        "summary": f"https://{domain}{path} si legge dal web",
                        "fixed": ["la root di nginx non deve essere la cartella del sito: public/, o WEBROOT in site.env"]})
    return out


# --- un sito, tutti ---------------------------------------------------------------

def node_runtime(supervisor_conf: str) -> bool:
    """Node gira in produzione (SSR, worker) se un processo di supervisor del sito lo usa; altrimenti
    i pacchetti npm servono solo a costruire gli asset durante il deploy."""
    return bool(re.search(r"^command\s*=.*\b(node|npm|npx|ssr)\b", supervisor_conf, re.M))


def active(finding: dict) -> bool:
    """Conta per doctor e per gli avvisi: tutto, tranne i pacchetti che servono solo alla build."""
    return finding.get("scope") != "build"


def audit_site(site: Site) -> dict:
    app = site.app
    result = {"at": datetime.datetime.now().astimezone().isoformat(), "types": project_types(app),
              "packages": {}, "findings": [], "error": None}
    if not os.path.isdir(app):
        result["error"] = "il codice del sito non c'è ancora"
        return result
    packages = []
    for name, eco, parse in LOCKFILES:
        path = f"{app}/{name}"
        if os.path.isfile(path):
            try:
                found = parse(read(path))
            except (ValueError, tomllib.TOMLDecodeError, KeyError) as e:
                result["error"] = f"{name} non si legge: {e}"
                continue
            result["packages"][name] = len(found)
            packages += [(eco, n, v) for n, v in found]
    conf = f"/etc/supervisor/conf.d/{site.user}.conf"
    result["node_runtime"] = node_runtime(read(conf)) if os.path.isfile(conf) else False
    try:
        found = osv(packages)
    except (urllib.error.URLError, OSError, ValueError) as e:
        found = []
        result["error"] = f"OSV non risponde: {getattr(e, 'reason', e)}"
    for f in found:
        if f["ecosystem"] == "npm" and not result["node_runtime"]:
            f["scope"] = "build"
    result["findings"] += found
    if "laravel" in result["types"] and os.path.isfile(f"{app}/.env"):
        result["findings"] += laravel_config(read(f"{app}/.env"))
    result["findings"] += _exposure(site.domain)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    result["findings"].sort(key=lambda f: (order.get(f["severity"], 9), f.get("package", f["id"])))
    return result


def state() -> dict:
    return json.loads(read(STATE)) if os.path.isfile(STATE) else {}


def run(domains: list[str]) -> dict:
    data = state()
    for domain in domains:
        data[domain] = audit_site(load_site(domain))
    for domain in list(data):
        if domain not in list_domains():
            del data[domain]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = f"{STATE}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, STATE)
    return {d: data[d] for d in domains}


def counts(result: dict, build: bool = False) -> dict[str, int]:
    """Quanti per gravità; con build=True solo quelli dei pacchetti che servono alla build."""
    out = {s: 0 for s in SEVERITIES}
    for f in result.get("findings", []):
        if active(f) != build:
            out[f["severity"]] = out.get(f["severity"], 0) + 1
    return out


def check(result: dict | None, now: datetime.datetime | None = None) -> tuple[str, str, str]:
    """Per doctor: (stato, dettaglio, come fare). Errore solo per i problemi critici."""
    if not result:
        return "avviso", "mai controllato", "orbit audit cron (ogni notte alle 4:00), oppure orbit audit run <sito>"
    now = now or datetime.datetime.now().astimezone()
    c = counts(result)
    critical = [f for f in result["findings"] if f["severity"] == "critica" and active(f)]
    if critical:
        names = ", ".join(sorted({f.get("package") or f["id"] for f in critical}))
        return "errore", f"{len(critical)} critici: {names}", "orbit audit show <sito> per i dettagli e le versioni"
    age = now - datetime.datetime.fromisoformat(result["at"])
    if result.get("error"):
        return "avviso", result["error"], f"orbit audit run; {LOG}"
    if age > STALE:
        return "avviso", f"ultimo controllo {age.days} giorni fa", f"il cron non va: {LOG}"
    build = sum(counts(result, build=True).values())
    note = f"; {build} solo nella build (npm)" if build else ""
    others = {s: n for s, n in c.items() if n}
    if others:
        return "avviso", ", ".join(f"{n} {s}" for s, n in others.items()) + note, "orbit audit show <sito>"
    total = sum(result.get("packages", {}).values())
    return "ok", f"{total} pacchetti, niente di noto" + note, ""


def install_cron() -> None:
    with open(CRON, "w") as f:
        f.write("# Controlli di sicurezza dei siti (orbit audit), scritto da orbit audit cron\n"
                "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
                f"0 4 * * * root /usr/local/bin/orbit audit run --all >> {LOG} 2>&1\n")
