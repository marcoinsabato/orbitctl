"""orbit monitor: i controlli di orbit doctor ogni 5 minuti, dal cron del server, e un avviso con ntfy
quando qualcosa si rompe e quando torna a posto. Gira sul server, come root.

L'indirizzo ntfy (https://ntfy.sh/<topic>) sta in /etc/srv/monitor.env (root, 600): chi conosce il
topic legge gli avvisi, quindi fa da password e non passa né dal repository né dalla riga di comando."""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import re
import socket
import urllib.error
import urllib.request

from .config import SrvError, read

CONFIG = "/etc/srv/monitor.env"
STATE = "/var/lib/srv/monitor.json"
CRON = "/etc/cron.d/srv-monitor"
LOG = "/var/log/srv-monitor.log"
LOCK = "/var/lock/srv-monitor.lock"
EVERY = 5            # minuti tra un giro e l'altro (il cron)
CONFIRM = 2          # giri di fila con lo stesso problema prima dell'avviso: niente avvisi per un attimo
REMIND = datetime.timedelta(hours=24)  # promemoria per i problemi ancora aperti

FAIL, WARN = "errore", "avviso"
# Gli avvisi di doctor che diventano una notifica; gli altri (configurazione diversa, riavvio richiesto,
# WARN di bootstrap) si guardano con orbit doctor quando si lavora sul server.
ALERT_WARN = {"disco", "memoria", "certificato", "backup", "rinnovi certificati"}

_URL = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9_-]{1,64}$")


def configured() -> bool:
    return os.path.isfile(CONFIG)


def _url() -> str:
    if not configured():
        raise SrvError("il monitoraggio non è configurato", "dal Mac: orbit monitor init")
    for line in read(CONFIG).splitlines():
        if line.startswith("NTFY_URL="):
            return line.split("=", 1)[1].strip()
    raise SrvError(f"manca NTFY_URL in {CONFIG}", "dal Mac: orbit monitor init")


def valid_url(url: str) -> bool:
    return bool(_URL.match(url))


# --- quali controlli sono un problema -----------------------------------------

def is_problem(check: dict) -> bool:
    if check["status"] == FAIL:
        return True
    if check["status"] != WARN or check["name"] not in ALERT_WARN:
        return False
    # un certificato autofirmato è un sito non ancora passato (manca orbit cert), non un guasto
    return not (check["name"] == "certificato" and check["detail"] == "autofirmato")


def _key(check: dict) -> str:
    return f"{check['scope']} {check['name']}"


def _iso(t: datetime.datetime) -> str:
    return t.isoformat(timespec="seconds")


def evaluate(checks: list[dict], prev: dict, now: datetime.datetime) -> tuple[dict, list[dict]]:
    """Dai controlli di adesso e dai problemi del giro prima: i problemi da salvare e i messaggi da mandare."""
    current: dict[str, dict] = {}
    for c in checks:
        if is_problem(c):
            # se un sito ha due controlli con lo stesso nome vince l'errore
            k = _key(c)
            if k not in current or c["status"] == FAIL:
                current[k] = c
    problems, new, remind = {}, [], []
    for k, c in current.items():
        old = prev.get(k, {})
        entry = {"scope": c["scope"], "name": c["name"], "status": c["status"], "detail": c["detail"],
                 "hint": c.get("hint", ""), "first": old.get("first", _iso(now)),
                 "seen": old.get("seen", 0) + 1, "notified": old.get("notified")}
        if entry["notified"] is None:
            if entry["seen"] >= CONFIRM:
                entry["notified"] = _iso(now)
                new.append(entry)
        elif entry["status"] == FAIL and old.get("status") != FAIL:
            entry["notified"] = _iso(now)  # da avviso a errore: si avvisa di nuovo
            new.append(entry)
        elif now - datetime.datetime.fromisoformat(entry["notified"]) >= REMIND:
            entry["notified"] = _iso(now)
            remind.append(entry)
        problems[k] = entry
    resolved = [old for k, old in prev.items() if k not in current and old.get("notified")]

    host = socket.gethostname()
    messages = []
    if new:
        fail = any(e["status"] == FAIL for e in new)
        title = f"{new[0]['scope']}: {new[0]['name']}" if len(new) == 1 else f"{len(new)} problemi"
        messages.append({"title": f"{host} {title}", "body": _lines(new, hints=True),
                         "priority": "high" if fail else "default", "tags": "rotating_light" if fail else "warning"})
    if remind:
        messages.append({"title": f"{host} ancora aperti: {len(remind)}", "body": _lines(remind, hints=True, since=True),
                         "priority": "default", "tags": "hourglass"})
    if resolved:
        body = "\n".join(f"{e['scope']} {e['name']}: di nuovo ok (era {e['status']}: {e['detail']})" for e in resolved)
        messages.append({"title": f"{host} risolto" + (f": {len(resolved)}" if len(resolved) > 1 else ""),
                         "body": body, "priority": "low", "tags": "white_check_mark"})
    return problems, messages


def _lines(entries: list[dict], hints: bool = False, since: bool = False) -> str:
    out = []
    for e in entries:
        out.append(f"{e['status']} {e['scope']} {e['name']}: {e['detail']}")
        if since:
            out.append(f"  dal {e['first'][:16].replace('T', ' ')}")
        if hints and e["hint"]:
            out.append(f"  come fare: {e['hint']}")
    return "\n".join(out)


# --- invio --------------------------------------------------------------------

def _ascii(text: str) -> str:
    # le intestazioni HTTP sono latin-1: il titolo resta in ASCII, il testo può avere gli accenti
    return text.encode("ascii", "replace").decode()


def send(url: str, message: dict) -> None:
    req = urllib.request.Request(url, data=message["body"].encode(), method="POST", headers={
        "Title": _ascii(message["title"]), "Priority": message["priority"], "Tags": message["tags"]})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
    except (urllib.error.URLError, OSError) as e:
        raise SrvError(f"ntfy non risponde: {getattr(e, 'reason', e)}")


# --- stato --------------------------------------------------------------------

def state() -> dict:
    try:
        with open(STATE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = f"{STATE}.srv-tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, STATE)


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


# --- comandi ------------------------------------------------------------------

def init(url: str) -> None:
    """Scrive l'indirizzo, manda una notifica di prova e mette il cron."""
    if not valid_url(url):
        raise SrvError("indirizzo ntfy non valido", "per esempio https://ntfy.sh/<topic>, topic con lettere, cifre, - e _")
    send(url, {"title": "orbit: prova", "priority": "default", "tags": "wave",
               "body": f"Gli avvisi di {socket.gethostname()} arrivano qui."})
    os.makedirs(os.path.dirname(CONFIG), mode=0o700, exist_ok=True)
    tmp = f"{CONFIG}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Scritto da srv monitor init. Chi conosce l'indirizzo legge gli avvisi.\n")
        f.write(f"NTFY_URL={url}\n")
    os.replace(tmp, CONFIG)
    with open(CRON, "w") as f:
        # il PATH del cron non ha /usr/sbin: senza, doctor non trova nginx, sshd, ufw e php-fpm
        f.write("# Controlli di srv doctor e avvisi con ntfy (srv monitor run), scritto da srv monitor init\n"
                "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
                f"*/{EVERY} * * * * root /usr/local/bin/srv monitor run >> {LOG} 2>&1\n")


def test() -> None:
    send(_url(), {"title": "orbit: prova", "priority": "default", "tags": "wave",
                  "body": f"Prova da {socket.gethostname()}: gli avvisi arrivano."})


def _checks(prev: dict) -> list[dict]:
    from . import doctor

    try:
        return doctor.run()
    except Exception as e:  # noqa: BLE001 - un controllo rotto deve diventare un avviso, non un silenzio
        # i problemi già aperti restano aperti: non si sa se sono risolti
        kept = [{k: p[k] for k in ("scope", "name", "status", "detail", "hint")} for p in prev.values()]
        return kept + [{"scope": "server", "name": "orbit monitor", "status": FAIL,
                        "detail": f"i controlli non riescono: {type(e).__name__}: {e}",
                        "hint": f"orbit doctor; {LOG}"}]


def run() -> list[dict]:
    """Un giro: i controlli, gli avvisi, lo stato. Restituisce i messaggi mandati."""
    url = _url()
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return []  # il giro prima non ha ancora finito
        prev = state().get("problems", {})
        checks = _checks(prev)
        now = _now()
        problems, messages = evaluate(checks, prev, now)
        try:
            for m in messages:
                send(url, m)
        except SrvError as e:
            # i problemi restano quelli di prima: al prossimo giro gli avvisi si riprovano
            _save({"problems": prev, "last_run": _iso(now), "last_error": e.message})
            raise
        _save({"problems": problems, "last_run": _iso(now), "last_error": None})
        return messages


def status() -> dict:
    data = state()
    return {"configured": configured(), "cron": os.path.isfile(CRON), "every_minutes": EVERY,
            "last_run": data.get("last_run"), "last_error": data.get("last_error"),
            "problems": sorted(data.get("problems", {}).values(), key=lambda p: (p["scope"], p["name"]))}


def health(now: datetime.datetime | None = None) -> tuple[str, str, str]:
    """Per orbit doctor: (stato, dettaglio, come fare)."""
    if not configured():
        return WARN, "non configurato", "dal Mac: orbit monitor init (docs/monitor.md)"
    if not os.path.isfile(CRON):
        return WARN, "manca il cron", "dal Mac: orbit monitor init"
    data = state()
    if not data.get("last_run"):
        return WARN, "non ancora partito", f"aspetta {EVERY} minuti, poi {LOG}"
    minutes = ((now or _now()) - datetime.datetime.fromisoformat(data["last_run"])).total_seconds() / 60
    if minutes > 3 * EVERY:
        return WARN, f"ultimo giro {minutes:.0f} minuti fa", f"il cron non va: {LOG}"
    if data.get("last_error"):
        return WARN, data["last_error"], "orbit monitor test"
    return "ok", f"ntfy, ogni {EVERY} minuti; {len(data.get('problems', {}))} problemi aperti", ""
