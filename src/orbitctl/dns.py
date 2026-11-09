"""DNS on OVH, from your computer (docs/dns.md). For a site: show, ttl, switch. For any zone:
list, add, set, rm, with every record type.

The API keys live only on your computer, in ~/.config/srv/ovh.env (600): never in the repository or on
the server. switch changes only the A records of the domain and aliases that point to the old server."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import Site, SrvError, read

CONFIG = os.path.expanduser("~/.config/srv/ovh.env")
API = "https://eu.api.ovh.com/1.0"
# permissions only on the DNS zones; they can be narrowed further, for example /domain/zone/example.com/*
TOKEN_URL = ("https://eu.api.ovh.com/createToken/?GET=/domain/zone&GET=/domain/zone/*"
             "&PUT=/domain/zone/*&POST=/domain/zone/*&DELETE=/domain/zone/*")
TYPES = ("A", "AAAA", "CAA", "CNAME", "DKIM", "DMARC", "DNAME", "LOC", "MX", "NAPTR", "NS", "PTR", "SPF", "SRV",
         "SSHFP", "TLSA", "TXT")
# the value is a name: without the trailing dot OVH reads it relative to the zone (www -> x.it becomes x.it.x.it.)
_NAME_TARGET = ("CNAME", "DNAME", "NS")
_KEYS = ("OVH_APPLICATION_KEY", "OVH_APPLICATION_SECRET", "OVH_CONSUMER_KEY")
_IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


class Ovh:
    """Calls to the OVH API, signed the way OVH wants: $1$ + sha1 of secret, key, method,
    URL, body and their server's time."""

    def __init__(self, keys: dict, urlopen=urllib.request.urlopen):
        self.keys, self.urlopen, self.delta = keys, urlopen, None

    def _now(self) -> int:
        if self.delta is None:
            with self.urlopen(f"{API}/auth/time", timeout=20) as r:
                self.delta = int(r.read()) - int(time.time())
        return int(time.time()) + self.delta

    def signature(self, method: str, url: str, body: str, stamp: int) -> str:
        k = self.keys
        raw = "+".join([k["OVH_APPLICATION_SECRET"], k["OVH_CONSUMER_KEY"], method, url, body, str(stamp)])
        return "$1$" + hashlib.sha1(raw.encode()).hexdigest()

    def call(self, method: str, path: str, body=None, query: dict | None = None):
        url = API + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
        data = "" if body is None else json.dumps(body)
        stamp = self._now()
        req = urllib.request.Request(url, data=data.encode() if data else None, method=method, headers={
            "X-Ovh-Application": self.keys["OVH_APPLICATION_KEY"],
            "X-Ovh-Consumer": self.keys["OVH_CONSUMER_KEY"],
            "X-Ovh-Timestamp": str(stamp),
            "X-Ovh-Signature": self.signature(method, url, data, stamp),
            "Content-Type": "application/json",
        })
        try:
            with self.urlopen(req, timeout=30) as r:
                text = r.read().decode()
        except urllib.error.HTTPError as e:
            try:
                message = json.loads(e.read().decode()).get("message", "")
            except (ValueError, AttributeError):
                message = ""
            hint = (f"the keys do not have this permission: create new ones at {TOKEN_URL}, then orbit dns init"
                    if e.code in (401, 403) else None)
            raise SrvError(f"OVH {method} {path}: {e.code} {message}".rstrip(), hint) from None
        except urllib.error.URLError as e:
            raise SrvError(f"OVH does not answer: {e.reason}") from None
        return json.loads(text) if text.strip() else None


# --- keys -------------------------------------------------------------------

def configured() -> bool:
    return os.path.isfile(CONFIG)


def _keys() -> dict:
    if not configured():
        raise SrvError("the OVH API keys are missing", f"create them at {TOKEN_URL}, then orbit dns init")
    keys = {}
    for line in read(CONFIG).splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            keys[key] = value
    missing = [k for k in _KEYS if not keys.get(k)]
    if missing:
        raise SrvError(f"{CONFIG}: missing {', '.join(missing)}", "orbit dns init")
    return keys


def init(keys: dict) -> list[str]:
    """Tests the keys and saves them; returns the zones that are visible."""
    zones = Ovh(keys).call("GET", "/domain/zone")
    os.makedirs(os.path.dirname(CONFIG), mode=0o700, exist_ok=True)
    tmp = f"{CONFIG}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Written by orbit dns init: OVH API keys, DNS zones only\n")
        f.write("".join(f"{k}={keys[k]}\n" for k in _KEYS))
    os.replace(tmp, CONFIG)
    return sorted(zones)


# --- record -----------------------------------------------------------------

def names(site: Site) -> list[str]:
    return [site.domain, *site.aliases.split()]


def zone_of(name: str, zones: list[str]) -> str | None:
    found = [z for z in zones if name == z or name.endswith("." + z)]
    return max(found, key=len) if found else None


def _sub(name: str, zone: str) -> str:
    return name[: -len(zone)].rstrip(".")


def zone_records(client: Ovh, zone: str, sub: str | None = None, ftype: str | None = None) -> list[dict]:
    """A zone's records, filtered by subdomain ("" is the domain itself) and type."""
    query = {k: v for k, v in (("subDomain", sub), ("fieldType", ftype)) if v is not None}
    out = []
    for rid in client.call("GET", f"/domain/zone/{zone}/record", query=query or None):
        r = client.call("GET", f"/domain/zone/{zone}/record/{rid}")
        out.append({"name": f"{r['subDomain']}.{zone}" if r["subDomain"] else zone, "zone": zone, "id": r["id"],
                    "type": r["fieldType"], "target": r["target"], "ttl": r.get("ttl") or 0})
    return sorted(out, key=lambda r: (r["name"] != zone, r["name"], r["type"], r["target"]))


def records(client: Ovh, site: Site) -> list[dict]:
    """The A, AAAA and CNAME records of the domain and aliases; zone None if the name is not on this OVH account."""
    zones = client.call("GET", "/domain/zone")
    out = []
    for name in names(site):
        zone = zone_of(name, zones)
        if zone is None:
            out.append({"name": name, "zone": None})
            continue
        out += [r for r in zone_records(client, zone, _sub(name, zone)) if r["type"] in ("A", "AAAA", "CNAME")]
    return out


def plan(recs: list[dict], old_ip: str, new_ip: str) -> tuple[list[dict], list[str]]:
    """The A records to change, and the problems switch does not solve by itself."""
    changes, problems = [], []
    by_name: dict[str, list[dict]] = {}
    for r in recs:
        by_name.setdefault(r["name"], []).append(r)
    for name, rs in by_name.items():
        if rs[0]["zone"] is None:
            problems.append(f"{name}: not on this OVH account, change it by hand")
            continue
        if not any(r["type"] in ("A", "CNAME") for r in rs):
            problems.append(f"{name}: no A or CNAME record")
        for r in rs:
            if r["type"] == "A" and r["target"] == old_ip:
                changes.append(r)
            elif r["type"] == "A" and r["target"] != new_ip:
                problems.append(f"{name}: A {r['target']}, neither the old nor the new server: leaving it alone")
            elif r["type"] == "AAAA":
                # Let's Encrypt tries IPv6 first: an AAAA pointing elsewhere makes orbit cert fail
                problems.append(f"{name}: AAAA {r['target']}: remove it on OVH, the new server does not use it")
    return changes, problems


def _ttl(r: dict) -> str:
    return f"ttl {r['ttl']}s" if r.get("ttl") else "zone ttl"


# --- resolution --------------------------------------------------------------

# the first that answers: 1.1.1.1 cannot be reached from some networks
PUBLIC = ("1.1.1.1", "8.8.8.8", "9.9.9.9")


def _dig(name: str, server: str | None = None) -> list[str] | None:
    """The A addresses; None if the DNS server does not answer."""
    cmd = ["dig", "+short", "+time=3", "+tries=1", name, "A"] + ([f"@{server}"] if server else [])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return sorted(line for line in r.stdout.split() if _IPV4.fullmatch(line))


def _nameserver(zone: str) -> str | None:
    try:
        out = subprocess.run(["dig", "+short", zone, "NS"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    ns = sorted(line.rstrip(".") for line in out.split())
    return ns[0] if ns else None


def resolve(name: str, zone: str | None) -> dict:
    """What OVH's DNS answers (updated at once) and what a public resolver answers (with the ttl cache)."""
    ns = _nameserver(zone) if zone else None
    public, used = None, None
    for server in PUBLIC:
        public = _dig(name, server)
        if public is not None:
            used = server
            break
    return {"ovh": (_dig(name, ns) or []) if ns else [], "public": public or [], "public_server": used}


# --- commands ----------------------------------------------------------------

def show(site: Site) -> dict:
    client = Ovh(_keys())
    recs = records(client, site)
    zones = {r["name"]: r["zone"] for r in recs}
    return {"records": recs, "resolve": {n: resolve(n, zones.get(n)) for n in names(site)}}


def _confirm(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _apply(client: Ovh, recs: list[dict], body_of) -> None:
    for r in recs:
        client.call("PUT", f"/domain/zone/{r['zone']}/record/{r['id']}", body=body_of(r))
    for zone in sorted({r["zone"] for r in recs}):
        client.call("POST", f"/domain/zone/{zone}/refresh")


def _ask(yes: bool, question: str) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise SrvError("changes the DNS", "add --yes to confirm")
    return _confirm(question)


def switch(site: Site, old_ip: str, new_ip: str, yes: bool, wait: int = 120) -> int:
    client = Ovh(_keys())
    recs = records(client, site)
    changes, problems = plan(recs, old_ip, new_ip)
    for p in problems:
        print(f"  warning: {p}")
    if not changes:
        print(f"{site.domain}: no A record points to the old server ({old_ip})")
        return 1 if problems else 0
    print(f"{site.domain}: A records to change on OVH")
    for r in changes:
        print(f"  {r['name']}: {old_ip} -> {new_ip} ({_ttl(r)})")
    if not _ask(yes, "Change the DNS?"):
        print("nothing done")
        return 1
    _apply(client, changes, lambda r: {"target": new_ip})
    print("done on OVH; waiting for OVH's DNS to answer with the new address...")
    pending = sorted({r["name"] for r in changes})
    zones = {r["name"]: r["zone"] for r in changes}
    deadline = time.time() + wait
    while pending and time.time() < deadline:
        time.sleep(5)
        pending = [n for n in pending if resolve(n, zones[n])["ovh"] != [new_ip]]
    if pending:
        print(f"  still old after {wait}s: {', '.join(pending)}. Check with orbit dns show {site.domain}")
        return 1
    longest = max((r["ttl"] or 3600) for r in changes)
    print(f"OVH's DNS answers {new_ip}. Caching resolvers may lag behind for up to {longest}s.")
    print(f"Poi: orbit cert {site.domain}")
    return 0


def ttl(site: Site, seconds: int, yes: bool) -> int:
    if not 60 <= seconds <= 86400:
        raise SrvError("ttl out of range", "between 60 and 86400 seconds; 300 before a switch, 3600 after")
    client = Ovh(_keys())
    recs = [r for r in records(client, site) if r["zone"] and r.get("ttl") != seconds]
    if not recs:
        print(f"{site.domain}: ttl already {seconds}s")
        return 0
    print(f"{site.domain}: ttl of the records on OVH")
    for r in recs:
        print(f"  {r['name']} {r['type']} {r['target']}: {_ttl(r)} -> ttl {seconds}s")
    if not _ask(yes, "Change the ttl?"):
        print("nothing done")
        return 1
    _apply(client, recs, lambda r: {"ttl": seconds})
    print(f"done. The new ttl applies once the old one expires: wait {max(r['ttl'] or 3600 for r in recs)}s"
          " before orbit dns switch")
    return 0


# --- a zone's records: list, add, set, rm -----------------------------------

def zones() -> list[str]:
    return sorted(Ovh(_keys()).call("GET", "/domain/zone"))


def _locate(client: Ovh, name: str) -> tuple[str, str]:
    name = name.lower().rstrip(".")
    zone = zone_of(name, client.call("GET", "/domain/zone"))
    if zone is None:
        raise SrvError(f"{name}: no zone on this OVH account", "orbit dns list for the zones")
    return zone, _sub(name, zone)


def value(ftype: str, target: str) -> tuple[str, str]:
    """Type and value checked: valid addresses, trailing dot on names."""
    ftype = ftype.upper()
    if ftype not in TYPES:
        raise SrvError(f"unknown record type: {ftype}", ", ".join(TYPES))
    target = target.strip()
    if not target:
        raise SrvError("empty value")
    if ftype in ("A", "AAAA"):
        try:
            ip = ipaddress.ip_address(target)
        except ValueError:
            raise SrvError(f"{target} is not an address") from None
        if (ip.version == 4) != (ftype == "A"):
            raise SrvError(f"{target}: a {ftype} record needs an IPv{6 if ftype == 'AAAA' else 4} address")
    if ftype in _NAME_TARGET and not target.endswith("."):
        target += "."
    return ftype, target


def _same(r: dict, target: str) -> bool:
    """OVH stores TXT values in quotes: "v=spf1 ..." and v=spf1 ... are the same value."""
    return r["target"].strip('"') == target.strip('"')


def _ttl_value(seconds: int | None) -> int | None:
    if seconds is not None and seconds != 0 and not 60 <= seconds <= 86400:
        raise SrvError("ttl out of range", "0 (the zone's) or between 60 and 86400 seconds")
    return seconds


def line(r: dict) -> str:
    return f"{r['name']:<36} {r['type']:<6} {r['target']}  ({_ttl(r)}, id {r['id']})"


def zone_list(zone: str) -> list[dict]:
    client = Ovh(_keys())
    zone, sub = _locate(client, zone)
    return zone_records(client, zone, sub or None)


def add(name: str, ftype: str, target: str, seconds: int | None, yes: bool) -> int:
    client = Ovh(_keys())
    zone, sub = _locate(client, name)
    ftype, target = value(ftype, target)
    seconds = _ttl_value(seconds)
    same = [r for r in zone_records(client, zone, sub, ftype) if _same(r, target)]
    if same:
        print(f"already there: {line(same[0])}")
        return 0
    full = f"{sub}.{zone}" if sub else zone
    print(f"to add on OVH: {full} {ftype} {target} ({_ttl({'ttl': seconds})})")
    if not _ask(yes, "Add the record?"):
        print("nothing done")
        return 1
    body = {"fieldType": ftype, "subDomain": sub, "target": target}
    if seconds:
        body["ttl"] = seconds
    client.call("POST", f"/domain/zone/{zone}/record", body=body)
    client.call("POST", f"/domain/zone/{zone}/refresh")
    print("done")
    return 0


def _pick(matches: list[dict], rid: int | None, what: str) -> list[dict]:
    if rid is not None:
        matches = [r for r in matches if r["id"] == rid]
    if not matches:
        raise SrvError(f"no record {what}", "orbit dns list <zone> to see them")
    return matches


def _one(matches: list[dict], what: str) -> dict:
    if len(matches) > 1:
        listed = "\n  ".join(line(r) for r in matches)
        raise SrvError(f"several records {what}:\n  {listed}", "choose with --id")
    return matches[0]


def set_record(name: str, ftype: str, target: str, seconds: int | None, rid: int | None, yes: bool) -> int:
    """Replaces the value (and the ttl) of an existing record."""
    client = Ovh(_keys())
    zone, sub = _locate(client, name)
    ftype, target = value(ftype, target)
    seconds = _ttl_value(seconds)
    what = f"{name} {ftype}"
    r = _one(_pick(zone_records(client, zone, sub, ftype), rid, what), what)
    body = {} if _same(r, target) else {"target": target}
    if seconds is not None and seconds != r["ttl"]:
        body["ttl"] = seconds
    if not body:
        print(f"already like this: {line(r)}")
        return 0
    print(f"to change on OVH: {line(r)}")
    print(f"  -> {r['type']} {body.get('target', r['target'])} ({_ttl({'ttl': body.get('ttl', r['ttl'])})})")
    if not _ask(yes, "Change the record?"):
        print("nothing done")
        return 1
    _apply(client, [r], lambda _: body)
    print("done")
    return 0


def rm(name: str, ftype: str, target: str | None, rid: int | None, yes: bool) -> int:
    """Removes a record; with several records of the same name and type it needs the value or --id."""
    client = Ovh(_keys())
    zone, sub = _locate(client, name)
    ftype = value(ftype, target)[0] if target else ftype.upper()
    matches = zone_records(client, zone, sub, ftype)
    what = f"{name} {ftype}"
    if target:
        target = value(ftype, target)[1]
        matches = [r for r in matches if _same(r, target)]
        what += f" {target}"
    r = _one(_pick(matches, rid, what), what)
    print(f"to remove on OVH: {line(r)}")
    if not _ask(yes, "Remove the record?"):
        print("nothing done")
        return 1
    client.call("DELETE", f"/domain/zone/{zone}/record/{r['id']}")
    client.call("POST", f"/domain/zone/{zone}/refresh")
    print("done")
    return 0
