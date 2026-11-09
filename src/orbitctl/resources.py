"""Lo stato desiderato di un sito sul server: plan lo confronta con il sistema, apply lo sistema.
Gira solo sul server, come root."""
from __future__ import annotations

import contextlib
import datetime
import difflib
import fcntl
import glob
import grp
import json
import os
import pwd
import stat
import subprocess

from .config import PROJECT, Site, template_path, SrvError, list_domains, load_site, read
from .render import render

LOCK = "/var/lock/srv.lock"
APPLIED = "/var/lib/srv/applied.json"
REDIS_SERVER = "/usr/bin/redis-server"
REDIS_CONF_DIR = "/etc/srv/redis"


def _owner(path: str) -> tuple[str, str]:
    st = os.lstat(path)
    return pwd.getpwuid(st.st_uid).pw_name, grp.getgrgid(st.st_gid).gr_name


def _mode(path: str) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _tmp(path: str) -> str:
    # nascosto: nginx, supervisor e cron non leggono i file che cominciano con un punto
    return os.path.join(os.path.dirname(path), f".{os.path.basename(path)}.srv-tmp")


def _snapshot(path: str):
    if os.path.islink(path):
        return ("link", os.readlink(path))
    if os.path.isfile(path):
        st = os.stat(path)
        with open(path, "rb") as f:
            return ("file", f.read(), stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid)
    return ("absent",) if not os.path.exists(path) else ("other",)


def _restore(path: str, snap) -> None:
    if snap[0] == "other":
        return
    if os.path.lexists(path):
        os.remove(path)
    if snap[0] == "link":
        os.symlink(snap[1], path)
    elif snap[0] == "file":
        with open(path, "wb") as f:
            f.write(snap[1])
        os.chmod(path, snap[2])
        os.chown(path, snap[3], snap[4])


class Resource:
    """Una cosa sul server con lo stato che deve avere. service: cosa ricaricare se cambia."""

    service: str | None = None

    def __init__(self, path: str):
        self.path = path

    def check(self) -> list[str]:
        """Le differenze rispetto allo stato desiderato; vuota se è già a posto."""
        raise NotImplementedError

    def action(self) -> str:
        return "update"

    def diff(self) -> str | None:
        return None

    def apply(self) -> None:
        raise NotImplementedError

    def snapshot(self):
        return _snapshot(self.path)

    def restore(self, snap) -> None:
        _restore(self.path, snap)


class File(Resource):
    def __init__(self, path, content, mode=0o644, owner="root", group="root", service=None):
        super().__init__(path)
        self.content = content.encode("utf-8")
        self.mode, self.owner, self.group, self.service = mode, owner, group, service

    def _current(self) -> bytes | None:
        if os.path.islink(self.path) or not os.path.isfile(self.path):
            return None
        with open(self.path, "rb") as f:
            return f.read()

    def check(self):
        if not os.path.lexists(self.path):
            return ["nuovo file"]
        if os.path.islink(self.path) or not os.path.isfile(self.path):
            return ["non è un file normale: verrà sostituito"]
        out = []
        if self._current() != self.content:
            out.append("contenuto")
        if _mode(self.path) != self.mode:
            out.append(f"permessi {_mode(self.path):o} invece di {self.mode:o}")
        if _owner(self.path) != (self.owner, self.group):
            out.append("proprietario {}:{} invece di {}:{}".format(*_owner(self.path), self.owner, self.group))
        return out

    def action(self):
        return "update" if os.path.lexists(self.path) else "create"

    def diff(self):
        old = (self._current() or b"").decode("utf-8", "replace")
        new = self.content.decode("utf-8")
        if old == new:
            return None
        return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "attuale", "nuovo"))

    def apply(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = _tmp(self.path)
        with open(tmp, "wb") as f:
            f.write(self.content)
        os.chmod(tmp, self.mode)
        os.chown(tmp, pwd.getpwnam(self.owner).pw_uid, grp.getgrnam(self.group).gr_gid)
        os.replace(tmp, self.path)


class Link(Resource):
    def __init__(self, path, target, service=None):
        super().__init__(path)
        self.target, self.service = target, service

    def check(self):
        if not os.path.lexists(self.path):
            return [f"nuovo link a {self.target}"]
        if not os.path.islink(self.path):
            return [f"non è un link: verrà sostituito da un link a {self.target}"]
        current = os.readlink(self.path)
        return [] if current == self.target else [f"punta a {current} invece di {self.target}"]

    def action(self):
        return "update" if os.path.lexists(self.path) else "create"

    def apply(self):
        tmp = _tmp(self.path)
        if os.path.lexists(tmp):
            os.remove(tmp)
        os.symlink(self.target, tmp)
        os.replace(tmp, self.path)


class Dir(Resource):
    def __init__(self, path, mode=0o755, owner="root", group="root"):
        super().__init__(path)
        self.mode, self.owner, self.group = mode, owner, group

    def check(self):
        if not os.path.isdir(self.path):
            return ["nuova cartella"]
        out = []
        if _mode(self.path) != self.mode:
            out.append(f"permessi {_mode(self.path):o} invece di {self.mode:o}")
        if _owner(self.path) != (self.owner, self.group):
            out.append("proprietario {}:{} invece di {}:{}".format(*_owner(self.path), self.owner, self.group))
        return out

    def action(self):
        return "update" if os.path.isdir(self.path) else "create"

    def apply(self):
        os.makedirs(self.path, exist_ok=True)
        os.chmod(self.path, self.mode)
        os.chown(self.path, pwd.getpwnam(self.owner).pw_uid, grp.getgrnam(self.group).gr_gid)

    def snapshot(self):
        return None

    def restore(self, snap):
        pass


class Absent(Resource):
    def __init__(self, path, service=None):
        super().__init__(path)
        self.service = service

    def check(self):
        return ["da togliere"] if os.path.lexists(self.path) else []

    def action(self):
        return "delete"

    def diff(self):
        if os.path.isfile(self.path) and not os.path.islink(self.path):
            old = read(self.path)
            return "".join(difflib.unified_diff(old.splitlines(True), [], "attuale", "nuovo"))
        return None

    def apply(self):
        if os.path.isdir(self.path) and not os.path.islink(self.path):
            os.rmdir(self.path)  # solo se vuota: i file dentro sono risorse a parte
        else:
            os.remove(self.path)

    def snapshot(self):
        if os.path.isdir(self.path) and not os.path.islink(self.path):
            return ("dir",)
        return _snapshot(self.path)

    def restore(self, snap):
        if snap == ("dir",):
            os.makedirs(self.path, exist_ok=True)
        else:
            _restore(self.path, snap)


class Mode(Resource):
    """Permessi di un file che orbit non scrive (.env, database): solo se esiste."""

    def __init__(self, path, mode):
        super().__init__(path)
        self.mode = mode

    def check(self):
        if not os.path.exists(self.path) or _mode(self.path) == self.mode:
            return []
        return [f"permessi {_mode(self.path):o} invece di {self.mode:o}"]

    def apply(self):
        os.chmod(self.path, self.mode)

    def snapshot(self):
        return _mode(self.path)

    def restore(self, snap):
        os.chmod(self.path, snap)


class Member(Resource):
    def __init__(self, user, group, service=None):
        super().__init__(f"gruppo {group}")
        self.user, self.group, self.service = user, group, service

    def check(self):
        try:
            members = grp.getgrnam(self.group).gr_mem
        except KeyError:
            raise SrvError(f"il gruppo {self.group} non esiste", "rilancia bootstrap.sh")
        return [] if self.user in members else [f"{self.user} da aggiungere al gruppo"]

    def action(self):
        return "create"

    def apply(self):
        _run(["usermod", "-aG", self.group, self.user])

    def snapshot(self):
        return None

    def restore(self, snap):
        pass


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, text=True)


def authorized_keys(user: str) -> str:
    """Le chiavi di keys/*.pub, ognuna limitata al deploy del sito (restrict,command=)."""
    opts = f'restrict,command="/opt/deploy/{user}.sh"'
    lines = []
    for path in sorted(glob.glob(os.path.join(PROJECT, "keys", "*.pub"))):
        for line in read(path).splitlines():
            if line.strip() and not line.startswith("#"):
                lines.append(f"{opts} {line}\n")
    return "".join(lines)


# Nel modello, dentro il server HTTPS: qui va sites/<dominio>/nginx-extra.conf, se c'è
NGINX_EXTRA = "    # [nginx-extra]\n"
# Nel modello, subito dopo: qui vanno le location del tipo di sito, templates/types/<tipo>/nginx-locations.conf
NGINX_LOCATIONS = "    # [locations]\n"


def _nginx_extra(site: Site, nginx: str, extra: str | None) -> str:
    if extra is None:
        return nginx.replace(NGINX_EXTRA, "")
    if NGINX_EXTRA not in nginx:
        raise SrvError(f"sites/{site.domain}/nginx-extra.conf: nel nginx.conf del sito manca la riga "
                       f"'{NGINX_EXTRA.strip()}'", "aggiungila dove va il contenuto, oppure mettilo direttamente in nginx.conf")
    lines = [f"    {line}" if line.strip() else line for line in extra.rstrip("\n").split("\n")]
    block = f"    # da sites/{site.domain}/nginx-extra.conf\n" + "\n".join(lines) + "\n\n"
    return nginx.replace(NGINX_EXTRA, block)


def site_files(site: Site) -> dict[str, str | None]:
    """Il contenuto dei file generati per il sito, da modelli e sites/<dominio>/. Non legge il server."""
    v = site.vars()

    def own(name):
        path = site.file(name)
        return render(read(path), v) if path else None

    def template(name):
        return render(read(template_path(name)), v)

    def nginx_template():
        locations = template(f"types/{site.type}/nginx-locations.conf")
        return template("nginx.conf").replace(NGINX_LOCATIONS, locations)

    # REDIS=on: il programma di Redis va in testa al file di supervisor del sito, anche con WORKERS=off
    programs = [template("redis-program.conf")] if site.redis else []
    # Next.js: il processo è il sito, acceso anche con WORKERS=off
    if site.type == "nextjs":
        programs.append(template("types/nextjs/program.conf"))
    if site.workers and own("supervisor.conf") is not None:
        programs.append(own("supervisor.conf"))
    deploy = own("deploy.sh")
    if deploy is None:
        raise SrvError(f"manca sites/{site.domain}/deploy.sh")
    nginx = own("nginx.conf")
    return {
        "nginx": _nginx_extra(site, nginx if nginx is not None else nginx_template(), own("nginx-extra.conf")),
        # solo laravel e php hanno un pool PHP-FPM
        "pool": template("fpm.conf") + (own("php.conf") or "") if site.uses_php else None,
        # WORKERS=off: processi e cron spenti, per esempio finché il sito vero è ancora sul vecchio server
        "supervisor": "\n".join(programs) if programs else None,
        "cron": own("cron") if site.workers else None,
        "deploy": deploy,
        "authorized_keys": authorized_keys(site.user),
        "logrotate": template("logrotate.conf"),
        "redis": template("redis.conf") if site.redis else None,
    }


def port_taken(site: Site) -> str | None:
    """L'altro sito con la stessa PORT, se c'è: due Next.js sulla stessa porta, uno non parte."""
    if not site.port:
        return None
    for domain in list_domains():
        if domain != site.domain and load_site(domain).port == site.port:
            return domain
    return None


def site_resources(site: Site) -> list[Resource]:
    from . import runtimes

    if site.uses_php and not os.path.isdir(f"/etc/php/{site.php}/fpm"):
        raise SrvError(f"PHP {site.php} non è installato", f"orbit php install {site.php}")
    if site.php and not site.uses_php and not os.path.isfile(f"/usr/bin/php{site.php}"):
        raise SrvError(f"PHP {site.php} non è installato", f"orbit php install {site.php}, oppure togli PHP da site.env")
    other = port_taken(site)
    if other:
        raise SrvError(f"PORT={site.port} è già di {other}", f"un'altra porta in sites/{site.domain}/site.env")
    bins = {}
    if site.node:
        if not os.path.isfile(f"{runtimes.NODE_DIR}/{site.node}/bin/node"):
            raise SrvError(f"Node {site.node} non è installato", f"orbit node install {site.node}")
        # dal link /opt/node/<major>: un aggiornamento di patch non cambia niente qui
        bins.update({n: f"{runtimes.NODE_DIR}/{site.node}/bin/{n}" for n in ("node", "npm", "npx")})
    if site.python:
        exe = runtimes.python_path(site.python)
        if exe is None:
            raise SrvError(f"Python {site.python} non è installato", f"orbit python install {site.python}")
        bins.update({"python": exe, "python3": exe})
    if site.redis and not os.path.isfile(REDIS_SERVER):
        raise SrvError("Redis non è installato", "orbit redis install")
    try:
        pwd.getpwnam(site.user)
    except KeyError:
        raise SrvError(f"l'utente {site.user} non esiste: il sito non è ancora creato sul server",
                       f"orbit site create {site.domain}")
    files = site_files(site)
    res: list[Resource] = []

    # isolamento: gli altri siti non entrano nella home; nginx (www-data) sì, dal gruppo del sito
    res.append(Mode(site.home, 0o750))
    res.append(Member("www-data", site.user, service="nginx-restart"))
    # segreti e database: solo l'utente del sito, neanche nginx
    for path in [f"{site.app}/.env"] + sorted(glob.glob(f"{site.app}/database/*.sqlite")):
        res.append(Mode(path, 0o600))

    # certificato: Let's Encrypt se c'è (orbit cert), altrimenti autofirmato per le prove
    certs = f"/etc/nginx/certs/{site.domain}"
    live = f"/etc/letsencrypt/live/{site.domain}"
    if os.path.isdir(live):
        fullchain, privkey = f"{live}/fullchain.pem", f"{live}/privkey.pem"
    else:
        fullchain, privkey = "/etc/ssl/certs/ssl-cert-snakeoil.pem", "/etc/ssl/private/ssl-cert-snakeoil.key"
    res += [Dir(certs), Link(f"{certs}/fullchain.pem", fullchain, "nginx"), Link(f"{certs}/privkey.pem", privkey, "nginx")]

    res.append(File(f"/etc/nginx/sites-enabled/{site.domain}.conf", files["nginx"], service="nginx"))
    if files["pool"] is not None:
        res.append(File(f"/etc/php/{site.php}/fpm/pool.d/{site.user}.conf", files["pool"], service=f"php{site.php}"))
    # cambio di versione, o un sito senza PHP-FPM (static, nextjs): i pool in più vanno tolti
    for pool in sorted(glob.glob(f"/etc/php/*/fpm/pool.d/{site.user}.conf")):
        version = pool.split("/")[3]
        if version != site.php or files["pool"] is None:
            res.append(Absent(pool, service=f"php{version}"))
    # php della versione del sito per la shell dell'utente (sudo -u <utente> -i); niente PHP in site.env, niente php
    res.append(Dir(f"{site.home}/bin", owner=site.user, group=site.user))
    php_link = f"{site.home}/bin/php"
    res.append(Link(php_link, f"/usr/bin/php{site.php}") if site.php else Absent(php_link))
    # node, npm, npx e python della versione del sito (NODE, PYTHON): deploy.sh mette ~/bin nel PATH
    for name in ("node", "npm", "npx", "python", "python3"):
        path = f"{site.home}/bin/{name}"
        res.append(Link(path, bins[name]) if name in bins else Absent(path))

    # Redis del sito: configurazione di root (l'utente non cambia il limite di memoria), dati nella home
    redis_conf = f"{REDIS_CONF_DIR}/{site.user}.conf"
    if files["redis"] is not None:
        res += [Dir(REDIS_CONF_DIR), File(redis_conf, files["redis"], service=f"redis:{site.user}"),
                Dir(f"{site.home}/.redis", mode=0o700, owner=site.user, group=site.user)]
    else:
        res.append(Absent(redis_conf))

    supervisor = f"/etc/supervisor/conf.d/{site.user}.conf"
    if files["supervisor"] is not None:
        res.append(File(supervisor, files["supervisor"], service="supervisor"))
    else:
        res.append(Absent(supervisor, service="supervisor"))
    # il nome in /etc/cron.d non può avere punti: si usa l'utente del sito
    cron = f"/etc/cron.d/{site.user}"
    res.append(File(cron, files["cron"]) if files["cron"] is not None else Absent(cron))
    res.append(File(f"/etc/logrotate.d/srv-{site.user}", files["logrotate"]))

    # deploy: di root e fuori dalla home, l'utente lo esegue ma non lo può cambiare
    res += [Dir("/opt/deploy"), File(f"/opt/deploy/{site.user}.sh", files["deploy"], mode=0o755),
            Absent(f"{site.home}/deploy.sh")]
    # chi può lanciare il deploy da fuori: file di root, letto da sshd per il gruppo sites (bootstrap.sh)
    res += [Member(site.user, "sites"), File(f"/etc/ssh/authorized_keys/{site.user}", files["authorized_keys"]),
            Absent(f"{site.home}/.ssh/authorized_keys")]
    return res


def plan(site: Site) -> list[tuple[Resource, list[str]]]:
    changes = []
    for r in site_resources(site):
        diffs = r.check()
        if diffs:
            changes.append((r, diffs))
    return changes


def plan_json(site: Site, changes) -> dict:
    return {
        "site": site.domain,
        "changes": [{"path": r.path, "action": r.action(), "details": d, "diff": r.diff()} for r, d in changes],
    }


def warnings(site: Site) -> list[str]:
    out = []
    if not authorized_keys(site.user):
        out.append("keys/ è vuota: il deploy da GitHub Actions non potrà entrare")
    return out


def _test(services: set[str]) -> None:
    tests = []
    if services & {"nginx", "nginx-restart"}:
        tests.append(["nginx", "-t"])
    tests += [[f"php-fpm{s[3:]}", "-t"] for s in sorted(services) if s.startswith("php")]
    for cmd in tests:
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise SrvError(f"{' '.join(cmd)} fallito:\n{(r.stdout + r.stderr).strip()}")


def _reload(services: set[str]) -> list[str]:
    done = []
    if "nginx-restart" in services:
        # un gruppo nuovo per www-data: nginx lo vede solo con un restart
        _run(["systemctl", "restart", "nginx"])
        done.append("nginx (restart)")
    elif "nginx" in services:
        _run(["systemctl", "reload", "nginx"])
        done.append("nginx")
    for s in sorted(services):
        if s.startswith("php"):
            _run(["systemctl", "reload", f"php{s[3:]}-fpm"])
            done.append(f"php{s[3:]}-fpm")
    if "supervisor" in services:
        _run(["supervisorctl", "reread"])
        _run(["supervisorctl", "update"])
        done.append("supervisor")
    # configurazione di Redis cambiata: supervisor non se ne accorge, il programma è lo stesso
    for s in sorted(services):
        if s.startswith("redis:"):
            name = f"{s[len('redis:'):]}-redis"
            r = subprocess.run(["supervisorctl", "restart", name], capture_output=True, text=True)
            if r.returncode != 0:
                raise SrvError(f"{name} non riparte: {(r.stdout + r.stderr).strip()}",
                               f"orbit logs <sito> redis; i file sono già applicati")
            done.append(name)
    return done


@contextlib.contextmanager
def _locked():
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    with open(LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _transaction(changes: list, what: str) -> list[str]:
    """Applica le modifiche e ricarica i servizi. Se un test fallisce rimette i file com'erano, senza ricaricare."""
    snapshots = [(r, r.snapshot()) for r, _ in changes]
    services = {r.service for r, _ in changes if r.service}
    try:
        for r, _ in changes:
            r.apply()
        _test(services)
    except Exception as e:
        for r, snap in reversed(snapshots):
            r.restore(snap)
        if isinstance(e, SrvError):
            e.message += "\nfile rimessi com'erano, nessun servizio ricaricato"
            raise
        raise SrvError(f"{what} fallito: {e}; file rimessi com'erano")
    return _reload(services)


def apply(site: Site) -> tuple[list, list[str]]:
    with _locked():
        changes = plan(site)
        reloaded = _transaction(changes, "apply")
        _record(site)
        return changes, reloaded


def removal(site: Site) -> list[tuple[Resource, list[str]]]:
    """Quello che orbit apply ha scritto per il sito fuori dalla home, da togliere. Utente e home restano."""
    certs = f"/etc/nginx/certs/{site.domain}"
    res: list[Resource] = [
        Absent(f"/etc/supervisor/conf.d/{site.user}.conf", service="supervisor"),
        Absent(f"/etc/cron.d/{site.user}"),
        Absent(f"/etc/logrotate.d/srv-{site.user}"),
        Absent(f"{REDIS_CONF_DIR}/{site.user}.conf"),
        Absent(f"/etc/nginx/sites-enabled/{site.domain}.conf", service="nginx"),
        Absent(f"{certs}/fullchain.pem", service="nginx"),
        Absent(f"{certs}/privkey.pem", service="nginx"),
        Absent(certs),
    ]
    for pool in sorted(glob.glob(f"/etc/php/*/fpm/pool.d/{site.user}.conf")):
        res.append(Absent(pool, service=f"php{pool.split('/')[3]}"))
    res += [Absent(f"/opt/deploy/{site.user}.sh"), Absent(f"/etc/ssh/authorized_keys/{site.user}")]
    return [(r, d) for r in res for d in [r.check()] if d]


def remove(site: Site) -> tuple[list, list[str]]:
    with _locked():
        changes = removal(site)
        reloaded = _transaction(changes, "remove")
        data = applied()
        if data.pop(site.domain, None) is not None:
            _write_applied(data)
        return changes, reloaded


def commit() -> str:
    path = os.path.join(PROJECT, ".srv-commit")
    return read(path).strip() if os.path.isfile(path) else "sconosciuto"


def applied() -> dict:
    return json.loads(read(APPLIED)) if os.path.isfile(APPLIED) else {}


def _record(site: Site) -> None:
    data = applied()
    data[site.domain] = {"commit": commit(), "at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    _write_applied(data)


def _write_applied(data: dict) -> None:
    os.makedirs(os.path.dirname(APPLIED), exist_ok=True)
    with open(APPLIED, "w") as f:
        json.dump(data, f, indent=2)
