"""orbit monitor: the checks of orbit doctor every 5 minutes, from the server's cron, and an alert with ntfy
when something breaks and when it is fixed again. Runs on the server, as root.

The ntfy address (https://ntfy.sh/<topic>) lives in /etc/srv/monitor.env (root, 600): whoever knows the
topic reads the alerts, so it works as a password and never passes through the repository or the command line."""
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
EVERY = 5            # minutes between runs (the cron)
CONFIRM = 2          # runs in a row with the same problem before alerting: no alerts for a blip
REMIND = datetime.timedelta(hours=24)  # reminder for problems still open

FAIL, WARN = "error", "warning"
# The doctor warnings that become a notification; the others (configuration drift, reboot required,
# bootstrap WARN) are looked at with orbit doctor when working on the server.
ALERT_WARN = {"disk", "memory", "certificate", "backup", "certificate renewals"}

_URL = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9_-]{1,64}$")


def configured() -> bool:
    return os.path.isfile(CONFIG)


def _url() -> str:
    if not configured():
        raise SrvError("monitoring is not configured", "from your computer: orbit monitor init")
    for line in read(CONFIG).splitlines():
        if line.startswith("NTFY_URL="):
            return line.split("=", 1)[1].strip()
    raise SrvError(f"NTFY_URL is missing in {CONFIG}", "from your computer: orbit monitor init")


def valid_url(url: str) -> bool:
    return bool(_URL.match(url))


# --- which checks are a problem -----------------------------------------

def is_problem(check: dict) -> bool:
    if check["status"] == FAIL:
        return True
    if check["status"] != WARN or check["name"] not in ALERT_WARN:
        return False
    # a self-signed certificate is a site not moved yet (orbit cert missing), not a failure
    return not (check["name"] == "certificate" and check["detail"] == "self-signed")


def _key(check: dict) -> str:
    return f"{check['scope']} {check['name']}"


def _iso(t: datetime.datetime) -> str:
    return t.isoformat(timespec="seconds")


def evaluate(checks: list[dict], prev: dict, now: datetime.datetime) -> tuple[dict, list[dict]]:
    """From the current checks and the previous run's problems: the problems to save and the messages to send."""
    current: dict[str, dict] = {}
    for c in checks:
        if is_problem(c):
            # if a site has two checks with the same name the error wins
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
            entry["notified"] = _iso(now)  # from warning to error: alert again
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
        title = f"{new[0]['scope']}: {new[0]['name']}" if len(new) == 1 else f"{len(new)} problems"
        messages.append({"title": f"{host} {title}", "body": _lines(new, hints=True),
                         "priority": "high" if fail else "default", "tags": "rotating_light" if fail else "warning"})
    if remind:
        messages.append({"title": f"{host} still open: {len(remind)}", "body": _lines(remind, hints=True, since=True),
                         "priority": "default", "tags": "hourglass"})
    if resolved:
        body = "\n".join(f"{e['scope']} {e['name']}: ok again (was {e['status']}: {e['detail']})" for e in resolved)
        messages.append({"title": f"{host} resolved" + (f": {len(resolved)}" if len(resolved) > 1 else ""),
                         "body": body, "priority": "low", "tags": "white_check_mark"})
    return problems, messages


def _lines(entries: list[dict], hints: bool = False, since: bool = False) -> str:
    out = []
    for e in entries:
        out.append(f"{e['status']} {e['scope']} {e['name']}: {e['detail']}")
        if since:
            out.append(f"  since {e['first'][:16].replace('T', ' ')}")
        if hints and e["hint"]:
            out.append(f"  how to fix: {e['hint']}")
    return "\n".join(out)


# --- sending ------------------------------------------------------------------

def _ascii(text: str) -> str:
    # HTTP headers are latin-1: the title stays ASCII, the body may have accents
    return text.encode("ascii", "replace").decode()


def send(url: str, message: dict) -> None:
    req = urllib.request.Request(url, data=message["body"].encode(), method="POST", headers={
        "Title": _ascii(message["title"]), "Priority": message["priority"], "Tags": message["tags"]})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            r.read()
    except (urllib.error.URLError, OSError) as e:
        raise SrvError(f"ntfy does not answer: {getattr(e, 'reason', e)}")


# --- state --------------------------------------------------------------------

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


# --- commands ------------------------------------------------------------------

def init(url: str) -> None:
    """Writes the address, sends a test notification and installs the cron."""
    if not valid_url(url):
        raise SrvError("invalid ntfy address", "for example https://ntfy.sh/<topic>, topic with letters, digits, - and _")
    send(url, {"title": "orbit: test", "priority": "default", "tags": "wave",
               "body": f"Alerts from {socket.gethostname()} arrive here."})
    os.makedirs(os.path.dirname(CONFIG), mode=0o700, exist_ok=True)
    tmp = f"{CONFIG}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Written by orbit monitor init. Whoever knows the address reads the alerts.\n")
        f.write(f"NTFY_URL={url}\n")
    os.replace(tmp, CONFIG)
    with open(CRON, "w") as f:
        # cron's PATH has no /usr/sbin: without it, doctor does not find nginx, sshd, ufw and php-fpm
        f.write("# orbit doctor checks and alerts with ntfy (orbit monitor run), written by orbit monitor init\n"
                "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
                f"*/{EVERY} * * * * root /usr/local/bin/orbit monitor run >> {LOG} 2>&1\n")


def test() -> None:
    send(_url(), {"title": "orbit: test", "priority": "default", "tags": "wave",
                  "body": f"Test from {socket.gethostname()}: alerts arrive."})


def _checks(prev: dict) -> list[dict]:
    from . import doctor

    try:
        return doctor.run()
    except Exception as e:  # noqa: BLE001 - a broken check must become an alert, not silence
        # problems already open stay open: we do not know if they are fixed
        kept = [{k: p[k] for k in ("scope", "name", "status", "detail", "hint")} for p in prev.values()]
        return kept + [{"scope": "server", "name": "orbit monitor", "status": FAIL,
                        "detail": f"the checks are failing: {type(e).__name__}: {e}",
                        "hint": f"orbit doctor; {LOG}"}]


def run() -> list[dict]:
    """One run: the checks, the alerts, the state. Returns the messages sent."""
    url = _url()
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    with open(LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return []  # the previous run has not finished yet
        prev = state().get("problems", {})
        checks = _checks(prev)
        now = _now()
        problems, messages = evaluate(checks, prev, now)
        try:
            for m in messages:
                send(url, m)
        except SrvError as e:
            # the problems stay the previous ones: next run the alerts are retried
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
    """For orbit doctor: (status, detail, how to fix)."""
    if not configured():
        return WARN, "not configured", "from your computer: orbit monitor init (docs/monitor.md)"
    if not os.path.isfile(CRON):
        return WARN, "the cron is missing", "from your computer: orbit monitor init"
    data = state()
    if not data.get("last_run"):
        return WARN, "not started yet", f"wait {EVERY} minutes, then {LOG}"
    minutes = ((now or _now()) - datetime.datetime.fromisoformat(data["last_run"])).total_seconds() / 60
    if minutes > 3 * EVERY:
        return WARN, f"last run {minutes:.0f} minutes ago", f"the cron is not running: {LOG}"
    if data.get("last_error"):
        return WARN, data["last_error"], "orbit monitor test"
    return "ok", f"ntfy, every {EVERY} minutes; {len(data.get('problems', {}))} open problems", ""
