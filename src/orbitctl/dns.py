"""DNS from your computer (docs/dns.md), through a provider's API (DNS_PROVIDER in server.env).
For a site: show, ttl, switch. For any zone: list, add, set, rm, with every record type.

The API keys live only on your computer, in ~/.config/srv/<provider>.env (600): never in the repository
or on the server. switch changes only the A records of the domain and aliases that point to the old server.

A provider is a class with the Provider methods; records are plain dicts:
{"name": full name, "zone": zone, "id": provider's id (int or str), "type", "target", "ttl" (0: the default)}."""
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

from .config import Site, SrvError, load_server, read

CONFIG_DIR = os.path.expanduser("~/.config/srv")
TYPES = ("A", "AAAA", "CAA", "CNAME", "DKIM", "DMARC", "DNAME", "LOC", "MX", "NAPTR", "NS", "PTR", "SPF", "SRV",
         "SSHFP", "TLSA", "TXT")
# the value is a name: with a trailing dot, so no provider reads it relative to the zone
_NAME_TARGET = ("CNAME", "DNAME", "NS")
_IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


class Provider:
    """The operations orbit needs from a DNS provider."""
    name = ""
    label = ""
    KEYS: tuple[str, ...] = ()
    KEYS_HELP = ""

    def __init__(self, keys: dict, urlopen=urllib.request.urlopen):
        self.keys, self.urlopen = keys, urlopen

    def zones(self) -> list[str]:
        raise NotImplementedError

    def records(self, zone: str, sub: str | None = None, ftype: str | None = None) -> list[dict]:
        """A zone's records, filtered by subdomain ("" is the domain itself) and type."""
        raise NotImplementedError

    def create(self, zone: str, sub: str, ftype: str, target: str, ttl: int | None) -> None:
        raise NotImplementedError

    def update(self, record: dict, changes: dict) -> None:
        """changes: "target" and/or "ttl"."""
        raise NotImplementedError

    def delete(self, record: dict) -> None:
        raise NotImplementedError

    def commit(self, zones: list[str]) -> None:
        """After the changes: some providers publish a zone only when asked."""


# --- OVH ----------------------------------------------------------------------

OVH_API = "https://eu.api.ovh.com/1.0"


class Ovh:
    """Calls to the OVH API, signed the way OVH wants: $1$ + sha1 of secret, key, method,
    URL, body and their server's time."""

    # permissions only on the DNS zones; they can be narrowed further, for example /domain/zone/example.com/*
    TOKEN_URL = ("https://eu.api.ovh.com/createToken/?GET=/domain/zone&GET=/domain/zone/*"
                 "&PUT=/domain/zone/*&POST=/domain/zone/*&DELETE=/domain/zone/*")

    def __init__(self, keys: dict, urlopen=urllib.request.urlopen):
        self.keys, self.urlopen, self.delta = keys, urlopen, None

    def _now(self) -> int:
        if self.delta is None:
            with self.urlopen(f"{OVH_API}/auth/time", timeout=20) as r:
                self.delta = int(r.read()) - int(time.time())
        return int(time.time()) + self.delta

    def signature(self, method: str, url: str, body: str, stamp: int) -> str:
        k = self.keys
        raw = "+".join([k["OVH_APPLICATION_SECRET"], k["OVH_CONSUMER_KEY"], method, url, body, str(stamp)])
        return "$1$" + hashlib.sha1(raw.encode()).hexdigest()

    def call(self, method: str, path: str, body=None, query: dict | None = None):
        url = OVH_API + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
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
            hint = (f"the keys do not have this permission: create new ones at {self.TOKEN_URL}, then orbit dns init"
                    if e.code in (401, 403) else None)
            raise SrvError(f"OVH {method} {path}: {e.code} {message}".rstrip(), hint) from None
        except urllib.error.URLError as e:
            raise SrvError(f"OVH does not answer: {e.reason}") from None
        return json.loads(text) if text.strip() else None


class OvhProvider(Provider):
    name = "ovh"
    label = "OVH"
    KEYS = ("OVH_APPLICATION_KEY", "OVH_APPLICATION_SECRET", "OVH_CONSUMER_KEY")
    KEYS_HELP = f"Keys from {Ovh.TOKEN_URL}"

    def __init__(self, keys: dict, urlopen=urllib.request.urlopen):
        super().__init__(keys, urlopen)
        self.api = Ovh(keys, urlopen)

    def zones(self) -> list[str]:
        return sorted(self.api.call("GET", "/domain/zone"))

    def records(self, zone: str, sub: str | None = None, ftype: str | None = None) -> list[dict]:
        query = {k: v for k, v in (("subDomain", sub), ("fieldType", ftype)) if v is not None}
        out = []
        for rid in self.api.call("GET", f"/domain/zone/{zone}/record", query=query or None):
            r = self.api.call("GET", f"/domain/zone/{zone}/record/{rid}")
            out.append({"name": f"{r['subDomain']}.{zone}" if r["subDomain"] else zone, "zone": zone, "id": r["id"],
                        "type": r["fieldType"], "target": r["target"], "ttl": r.get("ttl") or 0})
        return out

    def create(self, zone: str, sub: str, ftype: str, target: str, ttl: int | None) -> None:
        body = {"fieldType": ftype, "subDomain": sub, "target": target}
        if ttl:
            body["ttl"] = ttl
        self.api.call("POST", f"/domain/zone/{zone}/record", body=body)

    def update(self, record: dict, changes: dict) -> None:
        self.api.call("PUT", f"/domain/zone/{record['zone']}/record/{record['id']}", body=changes)

    def delete(self, record: dict) -> None:
        self.api.call("DELETE", f"/domain/zone/{record['zone']}/record/{record['id']}")

    def commit(self, zones: list[str]) -> None:
        # OVH publishes the zone only after a refresh
        for zone in sorted(set(zones)):
            self.api.call("POST", f"/domain/zone/{zone}/refresh")


PROVIDERS: dict[str, type[Provider]] = {"ovh": OvhProvider}


# --- keys and provider --------------------------------------------------------

def config_path(name: str) -> str:
    return os.path.join(CONFIG_DIR, f"{name}.env")


def provider_name() -> str:
    """DNS_PROVIDER in server.env; without it, the only provider with keys on this computer."""
    try:
        name = load_server().get("DNS_PROVIDER", "").lower()
    except SrvError:
        name = ""
    if not name:
        found = [n for n in PROVIDERS if os.path.isfile(config_path(n))]
        if len(found) != 1:
            raise SrvError("which DNS provider? DNS_PROVIDER is not set in server.env",
                           f"DNS_PROVIDER=<{'|'.join(PROVIDERS)}> in server.env, then orbit dns init")
        name = found[0]
    if name not in PROVIDERS:
        raise SrvError(f"unknown DNS provider: {name}", f"one of {', '.join(PROVIDERS)}")
    return name


def configured() -> bool:
    try:
        return os.path.isfile(config_path(provider_name()))
    except SrvError:
        return False


def label() -> str:
    try:
        return PROVIDERS[provider_name()].label
    except SrvError:
        return "not configured"


def _keys(name: str) -> dict:
    path = config_path(name)
    cls = PROVIDERS[name]
    if not os.path.isfile(path):
        raise SrvError(f"the {cls.label} API keys are missing", f"orbit dns init {name}")
    keys = {}
    for line in read(path).splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            keys[key] = value
    missing = [k for k in cls.KEYS if not keys.get(k)]
    if missing:
        raise SrvError(f"{path}: missing {', '.join(missing)}", f"orbit dns init {name}")
    return keys


def _provider() -> Provider:
    name = provider_name()
    return PROVIDERS[name](_keys(name))


def init(name: str, keys: dict) -> list[str]:
    """Tests the keys and saves them; returns the zones that are visible."""
    cls = PROVIDERS[name]
    zones = cls(keys).zones()
    path = config_path(name)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.srv-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"# Written by orbit dns init: {cls.label} API keys, DNS zones only\n")
        f.write("".join(f"{k}={keys[k]}\n" for k in cls.KEYS))
    os.replace(tmp, path)
    return sorted(zones)


# --- records ------------------------------------------------------------------

def names(site: Site) -> list[str]:
    return [site.domain, *site.aliases.split()]


def zone_of(name: str, zones: list[str]) -> str | None:
    found = [z for z in zones if name == z or name.endswith("." + z)]
    return max(found, key=len) if found else None


def _sub(name: str, zone: str) -> str:
    return name[: -len(zone)].rstrip(".")


def zone_records(p: Provider, zone: str, sub: str | None = None, ftype: str | None = None) -> list[dict]:
    return sorted(p.records(zone, sub, ftype), key=lambda r: (r["name"] != zone, r["name"], r["type"], r["target"]))


def records(p: Provider, site: Site) -> list[dict]:
    """The A, AAAA and CNAME records of the domain and aliases; zone None if the name is not on this account."""
    zones = p.zones()
    out = []
    for name in names(site):
        zone = zone_of(name, zones)
        if zone is None:
            out.append({"name": name, "zone": None})
            continue
        out += [r for r in zone_records(p, zone, _sub(name, zone)) if r["type"] in ("A", "AAAA", "CNAME")]
    return out


def plan(recs: list[dict], old_ip: str, new_ip: str, where: str = "the DNS provider") -> tuple[list[dict], list[str]]:
    """The A records to change, and the problems switch does not solve by itself."""
    changes, problems = [], []
    by_name: dict[str, list[dict]] = {}
    for r in recs:
        by_name.setdefault(r["name"], []).append(r)
    for name, rs in by_name.items():
        if rs[0]["zone"] is None:
            problems.append(f"{name}: not on this {where} account, change it by hand")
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
                problems.append(f"{name}: AAAA {r['target']}: remove it on {where}, the new server does not use it")
    return changes, problems


def _ttl(r: dict) -> str:
    return f"ttl {r['ttl']}s" if r.get("ttl") else "zone ttl"


# --- resolution ----------------------------------------------------------------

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
    """What the zone's own nameserver answers (updated at once) and what a public resolver answers (with the ttl cache)."""
    ns = _nameserver(zone) if zone else None
    public, used = None, None
    for server in PUBLIC:
        public = _dig(name, server)
        if public is not None:
            used = server
            break
    return {"authoritative": (_dig(name, ns) or []) if ns else [], "public": public or [], "public_server": used}


# --- commands --------------------------------------------------------------------

def show(site: Site) -> dict:
    p = _provider()
    recs = records(p, site)
    zones = {r["name"]: r["zone"] for r in recs}
    return {"provider": p.name, "records": recs, "resolve": {n: resolve(n, zones.get(n)) for n in names(site)}}


def _confirm(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _apply(p: Provider, recs: list[dict], changes_of) -> None:
    for r in recs:
        p.update(r, changes_of(r))
    p.commit([r["zone"] for r in recs])


def _ask(yes: bool, question: str) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise SrvError("changes the DNS", "add --yes to confirm")
    return _confirm(question)


def switch(site: Site, old_ip: str, new_ip: str, yes: bool, wait: int = 120) -> int:
    p = _provider()
    recs = records(p, site)
    changes, problems = plan(recs, old_ip, new_ip, p.label)
    for problem in problems:
        print(f"  warning: {problem}")
    if not changes:
        print(f"{site.domain}: no A record points to the old server ({old_ip})")
        return 1 if problems else 0
    print(f"{site.domain}: A records to change on {p.label}")
    for r in changes:
        print(f"  {r['name']}: {old_ip} -> {new_ip} ({_ttl(r)})")
    if not _ask(yes, "Change the DNS?"):
        print("nothing done")
        return 1
    _apply(p, changes, lambda r: {"target": new_ip})
    print(f"done on {p.label}; waiting for the zone's nameserver to answer with the new address...")
    pending = sorted({r["name"] for r in changes})
    zones = {r["name"]: r["zone"] for r in changes}
    deadline = time.time() + wait
    while pending and time.time() < deadline:
        time.sleep(5)
        pending = [n for n in pending if resolve(n, zones[n])["authoritative"] != [new_ip]]
    if pending:
        print(f"  still old after {wait}s: {', '.join(pending)}. Check with orbit dns show {site.domain}")
        return 1
    longest = max((r["ttl"] or 3600) for r in changes)
    print(f"The nameserver answers {new_ip}. Caching resolvers may lag behind for up to {longest}s.")
    print(f"Then: orbit cert {site.domain}")
    return 0


def ttl(site: Site, seconds: int, yes: bool) -> int:
    if not 60 <= seconds <= 86400:
        raise SrvError("ttl out of range", "between 60 and 86400 seconds; 300 before a switch, 3600 after")
    p = _provider()
    recs = [r for r in records(p, site) if r["zone"] and r.get("ttl") != seconds]
    if not recs:
        print(f"{site.domain}: ttl already {seconds}s")
        return 0
    print(f"{site.domain}: ttl of the records on {p.label}")
    for r in recs:
        print(f"  {r['name']} {r['type']} {r['target']}: {_ttl(r)} -> ttl {seconds}s")
    if not _ask(yes, "Change the ttl?"):
        print("nothing done")
        return 1
    _apply(p, recs, lambda r: {"ttl": seconds})
    print(f"done. The new ttl applies once the old one expires: wait {max(r['ttl'] or 3600 for r in recs)}s"
          " before orbit dns switch")
    return 0


# --- a zone's records: list, add, set, rm ---------------------------------------

def zones() -> list[str]:
    return _provider().zones()


def _locate(p: Provider, name: str) -> tuple[str, str]:
    name = name.lower().rstrip(".")
    zone = zone_of(name, p.zones())
    if zone is None:
        raise SrvError(f"{name}: no zone on this {p.label} account", "orbit dns list for the zones")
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
    """Some providers store TXT values in quotes, and names with or without the trailing dot."""
    return r["target"].strip('"').rstrip(".") == target.strip('"').rstrip(".")


def _ttl_value(seconds: int | None) -> int | None:
    if seconds is not None and seconds != 0 and not 60 <= seconds <= 86400:
        raise SrvError("ttl out of range", "0 (the zone's) or between 60 and 86400 seconds")
    return seconds


def line(r: dict) -> str:
    return f"{r['name']:<36} {r['type']:<6} {r['target']}  ({_ttl(r)}, id {r['id']})"


def zone_list(zone: str) -> list[dict]:
    p = _provider()
    zone, sub = _locate(p, zone)
    return zone_records(p, zone, sub or None)


def add(name: str, ftype: str, target: str, seconds: int | None, yes: bool) -> int:
    p = _provider()
    zone, sub = _locate(p, name)
    ftype, target = value(ftype, target)
    seconds = _ttl_value(seconds)
    same = [r for r in zone_records(p, zone, sub, ftype) if _same(r, target)]
    if same:
        print(f"already there: {line(same[0])}")
        return 0
    full = f"{sub}.{zone}" if sub else zone
    print(f"to add on {p.label}: {full} {ftype} {target} ({_ttl({'ttl': seconds})})")
    if not _ask(yes, "Add the record?"):
        print("nothing done")
        return 1
    p.create(zone, sub, ftype, target, seconds)
    p.commit([zone])
    print("done")
    return 0


def _pick(matches: list[dict], rid: str | None, what: str) -> list[dict]:
    if rid is not None:
        matches = [r for r in matches if str(r["id"]) == str(rid)]
    if not matches:
        raise SrvError(f"no record {what}", "orbit dns list <zone> to see them")
    return matches


def _one(matches: list[dict], what: str) -> dict:
    if len(matches) > 1:
        listed = "\n  ".join(line(r) for r in matches)
        raise SrvError(f"several records {what}:\n  {listed}", "choose with --id")
    return matches[0]


def set_record(name: str, ftype: str, target: str, seconds: int | None, rid: str | None, yes: bool) -> int:
    """Replaces the value (and the ttl) of an existing record."""
    p = _provider()
    zone, sub = _locate(p, name)
    ftype, target = value(ftype, target)
    seconds = _ttl_value(seconds)
    what = f"{name} {ftype}"
    r = _one(_pick(zone_records(p, zone, sub, ftype), rid, what), what)
    changes = {} if _same(r, target) else {"target": target}
    if seconds is not None and seconds != r["ttl"]:
        changes["ttl"] = seconds
    if not changes:
        print(f"already like this: {line(r)}")
        return 0
    print(f"to change on {p.label}: {line(r)}")
    print(f"  -> {r['type']} {changes.get('target', r['target'])} ({_ttl({'ttl': changes.get('ttl', r['ttl'])})})")
    if not _ask(yes, "Change the record?"):
        print("nothing done")
        return 1
    _apply(p, [r], lambda _: changes)
    print("done")
    return 0


def rm(name: str, ftype: str, target: str | None, rid: str | None, yes: bool) -> int:
    """Removes a record; with several records of the same name and type it needs the value or --id."""
    p = _provider()
    zone, sub = _locate(p, name)
    ftype = value(ftype, target)[0] if target else ftype.upper()
    matches = zone_records(p, zone, sub, ftype)
    what = f"{name} {ftype}"
    if target:
        target = value(ftype, target)[1]
        matches = [r for r in matches if _same(r, target)]
        what += f" {target}"
    r = _one(_pick(matches, rid, what), what)
    print(f"to remove on {p.label}: {line(r)}")
    if not _ask(yes, "Remove the record?"):
        print("nothing done")
        return 1
    p.delete(r)
    p.commit([zone])
    print("done")
    return 0
