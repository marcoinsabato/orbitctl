"""orbit cron: i cron del server, da /etc/cron.d. Gira sul server, come root.

Ci sono quelli dei siti (sites/<dominio>/cron, scritti da apply con il nome dell'utente del
sito), quelli di orbit (srv-backup, srv-monitor, srv-runtimes) e quelli del sistema. list li
legge con l'orario in chiaro, la prossima esecuzione e l'ultima (dal journal di cron); run ne
lancia uno adesso, con l'utente e le variabili del suo file.
"""
from __future__ import annotations

import datetime
import os
import pwd
import re
import subprocess

from .config import SrvError, list_domains, load_site

CRON_DIR = "/etc/cron.d"
MACROS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
          "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
DAY_NAMES = ["domenica", "lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato"]
_ENV = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


# --- orari ------------------------------------------------------------------

def parse_field(text: str, lo: int, hi: int, names: list[str] | None = None) -> set[int]:
    """Un campo di cron (*, */5, 1-5, 5/10, 1,3, mon-fri) come insieme di valori."""
    def value(x: str) -> int:
        return names.index(x) + lo if names and x in names else int(x)

    top = 7 if hi == 6 else hi  # i giorni della settimana accettano anche 7 per domenica
    out: set[int] = set()
    for part in text.lower().split(","):
        base, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            start, end = (value(x) for x in base.split("-", 1))
        else:
            start = value(base)
            end = hi if step_text else start  # 5/10: da 5 in poi, ogni 10
        if step < 1 or start < lo or end > top or start > end:
            raise ValueError(f"campo di cron non valido: {text}")
        out.update(range(start, end + 1, step))
    if hi == 6 and 7 in out:
        out.discard(7)
        out.add(0)
    return out


def parse_schedule(schedule: str) -> tuple[set[int], ...] | None:
    """(minuti, ore, giorni, mesi, giorni della settimana); None per @reboot."""
    if schedule == "@reboot":
        return None
    fields = MACROS.get(schedule, schedule).split()
    if len(fields) != 5:
        raise ValueError(f"orario di cron non valido: {schedule}")
    m, h, dom, mon, dow = fields
    return (parse_field(m, 0, 59), parse_field(h, 0, 23), parse_field(dom, 1, 31),
            parse_field(mon, 1, 12, MONTHS), parse_field(dow, 0, 6, DAYS))


def next_run(schedule: str, after: datetime.datetime) -> datetime.datetime | None:
    """La prossima esecuzione dopo after (ora locale, senza fuso), entro un anno."""
    parsed = parse_schedule(schedule)
    if parsed is None:
        return None
    minutes, hours, doms, months, dows = parsed
    fields = MACROS.get(schedule, schedule).split()
    dom_any, dow_any = fields[2] == "*", fields[4] == "*"
    start = after.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    day = start.date()
    for _ in range(366):
        cron_dow = (day.weekday() + 1) % 7  # cron: 0 è domenica
        if dom_any and dow_any:
            day_ok = True
        elif dom_any:
            day_ok = cron_dow in dows
        elif dow_any:
            day_ok = day.day in doms
        else:  # tutti e due: basta uno dei due, come in cron
            day_ok = day.day in doms or cron_dow in dows
        if day.month in months and day_ok:
            for h in sorted(hours):
                for m in sorted(minutes):
                    when = datetime.datetime.combine(day, datetime.time(h, m))
                    if when >= start:
                        return when
        day += datetime.timedelta(days=1)
    return None


def human(schedule: str) -> str:
    """L'orario in chiaro per i casi comuni; altrimenti com'è scritto."""
    if schedule == "@reboot":
        return "all'avvio del server"
    expr = MACROS.get(schedule, schedule)
    fields = expr.split()
    if len(fields) != 5:
        return schedule
    m, h, dom, mon, dow = fields
    if mon != "*":
        return expr
    if (m, h, dom, dow) == ("*", "*", "*", "*"):
        return "ogni minuto"
    if m.startswith("*/") and (h, dom, dow) == ("*", "*", "*"):
        return f"ogni {m[2:]} minuti"
    if re.fullmatch(r"\d+(,\d+)+", m) and (h, dom, dow) == ("*", "*", "*"):
        values = [str(int(x)) for x in m.split(",")]
        return f"ogni ora ai minuti {', '.join(values[:-1])} e {values[-1]}"
    if not m.isdigit():
        return expr
    if h == "*" and (dom, dow) == ("*", "*"):
        return f"ogni ora al minuto {int(m)}"
    if h.startswith("*/") and (dom, dow) == ("*", "*"):
        return f"ogni {h[2:]} ore al minuto {int(m)}"
    if not h.isdigit():
        return expr
    at = f"alle {int(h)}:{int(m):02d}"
    if (dom, dow) == ("*", "*"):
        return f"ogni giorno {at}"
    if dom == "*":
        try:
            days = sorted(parse_field(dow, 0, 6, DAYS), key=lambda d: (d + 6) % 7)  # da lunedì
        except ValueError:
            return expr
        if len(days) == 1:
            return f"{'la' if days[0] == 0 else 'il'} {DAY_NAMES[days[0]]} {at}"
        week = [(d + 6) % 7 for d in days]  # 0 è lunedì
        if len(days) > 2 and week == list(range(week[0], week[-1] + 1)):
            return f"dal {DAY_NAMES[days[0]]} al{'la' if days[-1] == 0 else ''} {DAY_NAMES[days[-1]]} {at}"
        return f"{', '.join(DAY_NAMES[d] for d in days)} {at}"
    if dow == "*" and dom.isdigit():
        return f"il {int(dom)} di ogni mese {at}"
    return expr


# --- file -------------------------------------------------------------------

def parse_file(text: str) -> tuple[dict[str, str], list[dict]]:
    """Le variabili (PATH=...) e le righe di un file di /etc/cron.d: orario, utente, comando."""
    env: dict[str, str] = {}
    rows = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV.match(line)  # una riga di cron comincia con un numero, * o @: mai con un nome
        if m:
            env[m.group(1)] = m.group(2).strip().strip("\"'")
            continue
        parts = line.split(None, 1 if line.startswith("@") else 5)
        if line.startswith("@"):
            if len(parts) < 2 or len(parts[1].split(None, 1)) < 2:
                continue
            user, command = parts[1].split(None, 1)
            schedule = parts[0]
        else:
            if len(parts) < 6 or len(parts[5].split(None, 1)) < 2:
                continue
            schedule = " ".join(parts[:5])
            user, command = parts[5].split(None, 1)
        rows.append({"schedule": schedule, "user": user, "command": command, "env": dict(env)})
    return env, rows


def _owners() -> dict[str, str]:
    users = {}
    for domain in list_domains():
        try:
            users[load_site(domain).user] = domain
        except SrvError:
            pass
    return users


def last_runs(journal: str) -> dict[tuple[str, str], str]:
    """Dal journal di cron (journalctl -u cron -o short-iso): ultima esecuzione per (utente, comando)."""
    out = {}
    pattern = re.compile(r"^(\S+) \S+ CRON\[\d+\]: \((\S+)\) CMD \((.*)\)$")
    for line in journal.splitlines():
        m = pattern.match(line)
        if m:
            out[(m.group(2), m.group(3).strip())] = m.group(1)
    return out


def _journal() -> str:
    try:
        r = subprocess.run(["journalctl", "-u", "cron", "--since", "-8 days", "-o", "short-iso", "--no-pager", "-q"],
                           capture_output=True, text=True, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    return r.stdout


def entries(cron_dir: str = CRON_DIR, now: datetime.datetime | None = None, journal: str | None = None) -> list[dict]:
    now = now or datetime.datetime.now()
    owners = _owners()
    last = last_runs(_journal() if journal is None else journal)
    out = []
    for name in sorted(os.listdir(cron_dir)) if os.path.isdir(cron_dir) else []:
        path = os.path.join(cron_dir, name)
        if name.startswith(".") or not os.path.isfile(path):
            continue
        try:
            with open(path) as f:
                _, rows = parse_file(f.read())
        except (OSError, UnicodeDecodeError):
            continue
        kind = "sito" if name in owners else "orbit" if name.startswith("srv-") else "sistema"
        for n, row in enumerate(rows, 1):
            try:
                nxt = next_run(row["schedule"], now)
            except ValueError:
                nxt = None
            out.append({"id": f"{name}:{n}", "file": name, "kind": kind, "site": owners.get(name),
                        "schedule": row["schedule"], "human": human(row["schedule"]), "user": row["user"],
                        "command": row["command"],
                        "next": nxt.astimezone().isoformat() if nxt else None,
                        "last": last.get((row["user"], row["command"].strip()))})
    return out


def run(entry_id: str, cron_dir: str = CRON_DIR) -> int:
    """Il comando di un cron adesso, con l'utente, la cartella home e le variabili del suo file."""
    name, _, n = entry_id.rpartition(":")
    path = os.path.join(cron_dir, name)
    if not name or "/" in name or not n.isdigit() or not os.path.isfile(path):
        raise SrvError(f"cron sconosciuto: {entry_id}", "orbit cron list per gli id")
    with open(path) as f:
        _, rows = parse_file(f.read())
    if not 1 <= int(n) <= len(rows):
        raise SrvError(f"cron sconosciuto: {entry_id}", "orbit cron list per gli id")
    row = rows[int(n) - 1]
    try:
        home = pwd.getpwnam(row["user"]).pw_dir
    except KeyError:
        raise SrvError(f"l'utente {row['user']} non esiste")
    env = {"PATH": "/usr/bin:/bin", "SHELL": "/bin/sh", "HOME": home, "LOGNAME": row["user"], "LANG": "C.UTF-8",
           **row["env"]}
    print(f"{row['user']}: {row['command']}", flush=True)
    return subprocess.call(["runuser", "-u", row["user"], "--", env.get("SHELL", "/bin/sh"), "-c", row["command"]],
                           env=env, cwd=home)
