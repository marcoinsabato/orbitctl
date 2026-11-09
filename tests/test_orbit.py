"""Tests without a server: configuration, templates, generated files, .env.  python3 -m unittest"""
import contextlib
import dataclasses
import datetime
import glob
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import project  # noqa: E402

project.setup()

from orbitctl import audit, cli, crons, db, dns, envfile, monitor, old, old_inspect, opcache, ops, redis, remote, resources, runtimes, security, services, ui  # noqa: E402
from orbitctl import site as sitecmd  # noqa: E402
from orbitctl.config import ENGINE, PROJECT, SrvError, list_domains, load_site, parse_env  # noqa: E402
from orbitctl.render import render  # noqa: E402
from orbitctl.resources import Absent, authorized_keys, site_files  # noqa: E402

VARS = ("DOMAIN", "ALIASES", "SITE_USER", "PHP", "BRANCH", "UPLOAD_MAX", "DOCROOT", "PORT", "TYPE_NAME")


class ParseEnv(unittest.TestCase):
    def test_values(self):
        env = parse_env('A=1\n# commento\n\nB="due parole"\nexport C=\'x\'\nD=valore # nota\nE=\n', "t")
        self.assertEqual(env, {"A": "1", "B": "due parole", "C": "x", "D": "valore", "E": ""})

    def test_invalid_line(self):
        with self.assertRaises(SrvError):
            parse_env("non valida\n", "t")


class Render(unittest.TestCase):
    def test_only_known_variables(self):
        text = "server_name ${DOMAIN} $DOMAIN; return 301 https://${DOMAIN}$request_uri; ${HOME} $DOMAINX"
        out = render(text, {"DOMAIN": "a.it"})
        self.assertEqual(out, "server_name a.it a.it; return 301 https://a.it$request_uri; ${HOME} $DOMAINX")

    @unittest.skipUnless(shutil.which("envsubst"), "envsubst non installato")
    def test_same_as_envsubst(self):
        site = load_site("example.com")
        values = site.vars()
        shell_format = " ".join(f"${{{k}}}" for k in VARS)
        paths = [os.path.join(ENGINE, "templates", n) for n in ("nginx.conf", "fpm.conf")]
        paths += glob.glob(os.path.join(ENGINE, "templates", "types", "*", "*"))
        paths += [os.path.join(site.dir, n) for n in ("deploy.sh", "supervisor.conf")]
        for path in paths:
            with open(path) as f:
                text = f.read()
            expected = subprocess.run(["envsubst", shell_format], input=text, capture_output=True, text=True,
                                      env={**os.environ, **values}).stdout
            self.assertEqual(render(text, values), expected, path)



class Project(unittest.TestCase):
    def test_find_project(self):
        from orbitctl import config
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            deep = os.path.join(tmp, "sites", "a.it")
            os.makedirs(deep)
            with unittest.mock.patch.dict(os.environ, {"ORBIT_PROJECT": ""}):
                self.assertEqual(config.find_project(deep), deep)  # no server.env: where you are
                open(os.path.join(tmp, "server.env"), "w").close()
                self.assertEqual(config.find_project(deep), tmp)
            with unittest.mock.patch.dict(os.environ, {"ORBIT_PROJECT": deep}):
                self.assertEqual(config.find_project(tmp), deep)

    def test_template_override(self):
        from orbitctl import config
        self.assertEqual(config.template_path("nginx.conf"), os.path.join(ENGINE, "templates", "nginx.conf"))
        own = os.path.join(PROJECT, "templates", "nginx.conf")
        os.makedirs(os.path.dirname(own))
        self.addCleanup(shutil.rmtree, os.path.join(PROJECT, "templates"))
        with open(own, "w") as f:
            f.write("# mio\n")
        self.assertEqual(config.template_path("nginx.conf"), own)
        self.assertEqual(config.template_path("fpm.conf"), os.path.join(ENGINE, "templates", "fpm.conf"))

class Sites(unittest.TestCase):
    def test_all_sites_load(self):
        for domain in list_domains():
            site = load_site(domain)
            self.assertNotIn(".", site.user)
            site_files(site)

    def test_example_files(self):
        files = site_files(load_site("example.com"))
        self.assertIn("php8.4 artisan migrate --force", files["deploy"])
        self.assertIn("git pull --ff-only origin main", files["deploy"])
        self.assertIn("listen = /run/php/php8.4-fpm-example.sock", files["pool"])
        self.assertIn("php_admin_value[upload_max_filesize] = 64M", files["pool"])
        self.assertIn("client_max_body_size 64M;", files["nginx"])
        self.assertIn("$request_uri", files["nginx"])
        self.assertIn("[program:example-ssr]", files["supervisor"])
        self.assertIsNone(files["cron"])
        self.assertIn("/home/example/example.com/storage/logs/*.log {", files["logrotate"])
        self.assertIn("su example example", files["logrotate"])

    def test_authorized_keys_restricted(self):
        for line in authorized_keys("prova").splitlines():
            self.assertTrue(line.startswith('restrict,command="/opt/deploy/prova.sh" ssh-'), line)

    def test_unknown_site(self):
        with self.assertRaises(SrvError):
            load_site("non-esiste.it")


class EnvValue(unittest.TestCase):
    def test_format(self):
        self.assertEqual(ops.format_env_value("abc-123_./:@"), "abc-123_./:@")
        self.assertEqual(ops.format_env_value("due parole"), "'due parole'")
        self.assertEqual(ops.format_env_value("p$ss#1"), "'p$ss#1'")
        self.assertEqual(ops.format_env_value(""), "")
        with self.assertRaises(SrvError):
            ops.format_env_value("l'apice")


class EnvFile(unittest.TestCase):
    def test_diff_names_only(self):
        old_env = "APP_NAME=x\nMAIL_HOST=a\nOLD=1\n"
        diff = ops.env_diff(old_env, "APP_NAME=x\nMAIL_HOST=b\nNEW=2\n")
        self.assertEqual((diff["added"], diff["removed"], diff["changed"], diff["other"]),
                         (["NEW"], ["OLD"], ["MAIL_HOST"], False))
        self.assertTrue(ops.env_diff(old_env, "# nota\n" + old_env)["other"])
        self.assertFalse(any(ops.env_diff(old_env, old_env).values()))

    def test_archive_fingerprint(self):
        data, fingerprint = remote._archive()
        self.assertEqual(remote._archive()[1], fingerprint)  # stessi file, stessa impronta
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = tar.getnames()
            self.assertEqual(tar.extractfile(remote.HASH_FILE).read().decode().strip(), fingerprint)
            self.assertEqual(tar.getmember("orbit").uid, 0)
            self.assertEqual(tar.getmember("orbit").mode, 0o755)
            launcher = tar.extractfile("orbit").read()
        self.assertIn(".srv-commit", names)
        self.assertIn(".orbit-version", names)
        # the package next to the project, with its templates; no bytecode
        self.assertIn("orbitctl/cli.py", names)
        self.assertIn("orbitctl/templates/nginx.conf", names)
        self.assertIn("orbitctl/bootstrap.sh", names)
        self.assertFalse([n for n in names if "__pycache__" in n or n.endswith(".pyc")])
        self.assertIn("sites/example.com/site.env", names)
        self.assertIn("server.env", names)
        self.assertNotIn(".gitignore", names)  # only the project paths the server needs
        self.assertIn(b'os.environ["ORBIT_PROJECT"] = here', launcher)
        self.assertNotIn("sites/example.com/.env", names)
        server = {"SSH_USER": "root", "HOST": "h"}
        with unittest.mock.patch.object(remote, "_archive", return_value=(data, fingerprint)), \
                unittest.mock.patch.object(remote, "remote_fingerprint", return_value=fingerprint), \
                unittest.mock.patch.object(remote.subprocess, "run") as run:
            remote.ship(server)  # c'è già: niente spedizione
            run.assert_not_called()
        with unittest.mock.patch.object(remote, "_archive", return_value=(data, fingerprint)), \
                unittest.mock.patch.object(remote, "remote_fingerprint", return_value="altro"), \
                unittest.mock.patch.object(remote.subprocess, "run", return_value=unittest.mock.Mock(returncode=0)) as run:
            remote.ship(server)
            self.assertEqual(run.call_args.kwargs["input"][:2], b"\x1f\x8b")  # il pacchetto gzip

    def test_not_shipped_nor_committed(self):
        self.assertFalse(remote.shipped("sites/example.com/.env"))
        self.assertFalse(remote.shipped("sites/example.com/.env.pulled"))
        self.assertTrue(remote.shipped("sites/example.com/site.env"))
        for path in envfile.paths("example.com"):
            self.assertTrue(envfile._ignored(path), path)

    def test_pull_keeps_local_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, envfile.SITES = envfile.SITES, tmp
            try:
                os.makedirs(f"{tmp}/x.it")
                local, base = envfile.paths("x.it")
                envfile._write_private(local, b"A=1\n")
                envfile._write_private(base, (ops.env_hash(b"A=1\n") + "\n").encode())
                self.assertFalse(envfile.modified("x.it"))
                self.assertEqual(os.stat(local).st_mode & 0o777, 0o600)
                envfile._write_private(local, b"A=2\n")
                self.assertTrue(envfile.modified("x.it"))
                with self.assertRaises(SrvError):
                    envfile.pull("x.it", force=False)
            finally:
                envfile.SITES = saved


class FakeOvh:
    """L'API di OVH in memoria: zone, record, e le chiamate ricevute."""

    def __init__(self):
        self.calls = []
        self.records = {1: {"id": 1, "zone": "x.it", "subDomain": "", "fieldType": "A", "target": "1.1.1.1", "ttl": 0},
                        2: {"id": 2, "zone": "x.it", "subDomain": "www", "fieldType": "CNAME", "target": "x.it.", "ttl": 0},
                        3: {"id": 3, "zone": "x.it", "subDomain": "", "fieldType": "MX", "target": "mx.ovh.net.", "ttl": 0}}

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        method = "GET" if isinstance(req, str) else req.get_method()
        path = url.split("/1.0", 1)[1]
        self.calls.append((method, path, None if isinstance(req, str) or req.data is None else json.loads(req.data)))
        if path == "/auth/time":
            body = str(int(time.time()))
        elif path == "/domain/zone":
            body = json.dumps(["x.it", "altro.it"])
        elif method == "GET" and path.split("?")[0] == "/domain/zone/x.it/record":
            q = urllib.parse.parse_qs(path.partition("?")[2], keep_blank_values=True)
            body = json.dumps([i for i, r in self.records.items()
                               if r["subDomain"] == q.get("subDomain", [r["subDomain"]])[0]
                               and r["fieldType"] == q.get("fieldType", [r["fieldType"]])[0]])
        elif path.startswith("/domain/zone/x.it/record/"):
            body = json.dumps(self.records[int(path.rsplit("/", 1)[1])])
        elif method == "POST" and path == "/domain/zone/x.it/record":
            rid = max(self.records) + 1
            self.records[rid] = {"id": rid, "zone": "x.it", "ttl": 0, **self.calls[-1][2]}
            body = json.dumps(self.records[rid])
        else:
            body = "null"
        return io.BytesIO(body.encode())


class OvhDns(unittest.TestCase):
    KEYS = {"OVH_APPLICATION_KEY": "ak", "OVH_APPLICATION_SECRET": "as", "OVH_CONSUMER_KEY": "ck"}

    def test_signature(self):
        client = dns.Ovh(self.KEYS)
        expected = "$1$" + hashlib.sha1(b"as+ck+GET+https://eu.api.ovh.com/1.0/domain/zone++1700000000").hexdigest()
        self.assertEqual(client.signature("GET", "https://eu.api.ovh.com/1.0/domain/zone", "", 1700000000), expected)

    def test_zone_of(self):
        zones = ["example.org", "shop.example.net"]
        self.assertEqual(dns.zone_of("app.example.org", zones), "example.org")
        self.assertEqual(dns.zone_of("example.org", zones), "example.org")
        self.assertIsNone(dns.zone_of("xexample.org", zones))

    def test_records_and_plan(self):
        fake = FakeOvh()
        site = load_site("example.com")
        site = dataclasses.replace(site, domain="x.it", aliases="www.x.it shop.y.it")
        recs = dns.records(dns.Ovh(self.KEYS, urlopen=fake), site)
        self.assertEqual([(r["name"], r.get("type")) for r in recs],
                         [("x.it", "A"), ("www.x.it", "CNAME"), ("shop.y.it", None)])
        changes, problems = dns.plan(recs, "1.1.1.1", "2.2.2.2")
        self.assertEqual([r["id"] for r in changes], [1])
        self.assertEqual(len(problems), 1)
        self.assertIn("shop.y.it", problems[0])
        recs.append({"name": "x.it", "zone": "x.it", "id": 9, "type": "AAAA", "target": "::1", "ttl": 0})
        self.assertTrue(any("AAAA" in p for p in dns.plan(recs, "1.1.1.1", "2.2.2.2")[1]))

    def test_apply_puts_and_refreshes(self):
        fake = FakeOvh()
        client = dns.Ovh(self.KEYS, urlopen=fake)
        dns._apply(client, [{"zone": "x.it", "id": 1}], lambda r: {"target": "2.2.2.2"})
        self.assertIn(("PUT", "/domain/zone/x.it/record/1", {"target": "2.2.2.2"}), fake.calls)
        self.assertEqual(fake.calls[-1][:2], ("POST", "/domain/zone/x.it/refresh"))


class OvhCrud(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOvh()
        real = dns.Ovh
        self.addCleanup(setattr, dns, "Ovh", real)
        self.addCleanup(setattr, dns, "_keys", dns._keys)
        dns.Ovh = lambda keys: real(keys, urlopen=self.fake)
        dns._keys = lambda: OvhDns.KEYS

    def test_value(self):
        self.assertEqual(dns.value("cname", "x.it"), ("CNAME", "x.it."))
        self.assertEqual(dns.value("TXT", "v=spf1 -all"), ("TXT", "v=spf1 -all"))
        for ftype, target in (("A", "::1"), ("AAAA", "1.2.3.4"), ("A", "x.it"), ("BOH", "x")):
            with self.assertRaises(SrvError):
                dns.value(ftype, target)

    def test_list_add_set_rm(self):
        self.assertEqual([r["type"] for r in dns.zone_list("x.it")], ["A", "MX", "CNAME"])
        with contextlib.redirect_stdout(io.StringIO()):
            dns.add("blog.x.it", "cname", "x.it", None, yes=True)
            self.assertEqual(self.fake.records[4]["target"], "x.it.")
            dns.add("blog.x.it", "CNAME", "x.it.", None, yes=True)  # c'è già: niente
            self.assertEqual(len(self.fake.records), 4)
            dns.set_record("x.it", "A", "2.2.2.2", 300, None, yes=True)
            self.assertIn(("PUT", "/domain/zone/x.it/record/1", {"target": "2.2.2.2", "ttl": 300}), self.fake.calls)
            dns.rm("www.x.it", "CNAME", None, None, yes=True)
        self.assertIn(("DELETE", "/domain/zone/x.it/record/2", None), self.fake.calls)
        self.assertEqual(self.fake.calls[-1][:2], ("POST", "/domain/zone/x.it/refresh"))
        with self.assertRaises(SrvError):
            dns.set_record("nuovo.x.it", "A", "2.2.2.2", None, None, yes=True)

    def test_rm_ambiguous(self):
        self.fake.records[5] = {"id": 5, "zone": "x.it", "subDomain": "", "fieldType": "TXT", "target": "a", "ttl": 0}
        self.fake.records[6] = {"id": 6, "zone": "x.it", "subDomain": "", "fieldType": "TXT", "target": '"b"', "ttl": 0}
        with self.assertRaises(SrvError):
            dns.rm("x.it", "TXT", None, None, yes=True)
        with contextlib.redirect_stdout(io.StringIO()):
            dns.rm("x.it", "TXT", "b", None, yes=True)
        self.assertIn(("DELETE", "/domain/zone/x.it/record/6", None), self.fake.calls)


class Dns(unittest.TestCase):
    def test_mismatches(self):
        records = {"a.it": ["203.0.113.10"], "www.a.it": ["198.51.100.7"],
                   "v6.a.it": ["203.0.113.10", "2a01::1"], "ok6.a.it": ["203.0.113.10", "2a01::2"]}

        def resolve(name, port):
            if name not in records:
                raise ops.socket.gaierror(name)
            return [(None, None, None, "", (ip, 0)) for ip in records[name]]

        wrong = ops.dns_mismatches(["a.it", "www.a.it", "v6.a.it", "ok6.a.it", "nuovo.a.it"],
                                   {"203.0.113.10", "2a01::2"}, resolve)
        self.assertEqual(wrong, {"www.a.it": ["198.51.100.7"], "v6.a.it": ["203.0.113.10", "2a01::1"], "nuovo.a.it": []})


OLD_STAGING = {
    "domain": "staging.esempio.it", "user": "staging-kjhue", "app": "/home/staging-kjhue/staging.esempio.it",
    "php": "8.4", "programs": [
        {"name": "worker-1", "numprocs": 1, "command": '/usr/bin/php /home/staging-kjhue/staging.esempio.it/artisan '
                                                       'queue:work database --queue="default"'},
        {"name": "worker-2", "numprocs": 2, "command": "/usr/bin/php8.4 /home/staging-kjhue/staging.esempio.it/artisan "
                                                       "queue:work --queue=mail,sdi"},
        {"name": "worker-3", "numprocs": 1, "command": "node /home/staging-kjhue/staging.esempio.it/bootstrap/ssr/app.js"},
    ],
    "cron": ["* * * * * staging-kjhue cd /home/staging-kjhue/staging.esempio.it && php8.4 artisan schedule:run "
             ">> /home/staging-kjhue/cron.log 2>&1"],
}


class Old(unittest.TestCase):
    def test_clean_repo(self):
        self.assertEqual(old_inspect.clean_repo("https://gho_segreto@github.com/example/site.git"),
                         "git@github.com:example/site.git")
        self.assertEqual(old_inspect.clean_repo("https://utente:password@github.com/example/site"),
                         "git@github.com:example/site.git")
        self.assertEqual(old_inspect.clean_repo("git@github.com:example/site.git"), "git@github.com:example/site.git")

    def test_ploi_cron_log_removed(self):
        line = "* * * * * u php8.4 /home/u/s/artisan schedule:run >> /dev/null 2>&1 > /home/u/.ploi/scheduled-1.log 2>&1"
        self.assertEqual(old_inspect.PLOI_CRON_LOG.sub("", line), "* * * * * u php8.4 /home/u/s/artisan schedule:run >> /dev/null 2>&1")

    def test_supervisor_conf(self):
        conf = old.supervisor_conf(OLD_STAGING)
        self.assertIn("[program:${SITE_USER}-queue]\ncommand=php${PHP} /home/${SITE_USER}/${DOMAIN}/artisan queue:work database", conf)
        self.assertIn("[program:${SITE_USER}-queue-mail-sdi]\ncommand=php${PHP} /home/${SITE_USER}/${DOMAIN}/artisan", conf)
        self.assertIn("numprocs=2\nprocess_name=%(program_name)s_%(process_num)02d", conf)
        self.assertIn("[program:${SITE_USER}-ssr]\ncommand=/home/${SITE_USER}/bin/node /home/${SITE_USER}/${DOMAIN}/bootstrap/ssr/app.js", conf)
        self.assertNotIn("staging-kjhue", conf)
        self.assertNotIn("/usr/bin/php", conf)

    def test_cron_file(self):
        self.assertEqual(old.cron_file(OLD_STAGING),
                         "* * * * * ${SITE_USER} cd /home/${SITE_USER}/${DOMAIN} && php${PHP} artisan schedule:run "
                         ">> /home/${SITE_USER}/cron.log 2>&1\n")
        self.assertIsNone(old.cron_file({**OLD_STAGING, "cron": []}))

    def test_export(self):
        with tempfile.TemporaryDirectory() as app:
            os.makedirs(f"{app}/database")
            os.makedirs(f"{app}/storage/app/public")
            with open(f"{app}/.env", "w") as f:
                f.write("APP_KEY=x\n")
            with open(f"{app}/storage/app/public/foto.jpg", "wb") as f:
                f.write(b"jpg")
            os.symlink("/etc/passwd", f"{app}/storage/app/link")
            db = sqlite3.connect(f"{app}/database/database.sqlite")
            db.execute("create table t (x)")
            db.execute("insert into t values (42)")
            db.commit()
            out = subprocess.run([sys.executable, "-I", "-", app], input=old.export_script(),
                                 capture_output=True, check=True).stdout
            db.close()
        with tarfile.open(fileobj=io.BytesIO(out)) as tar:
            names = tar.getnames()
            self.assertEqual(names, [".env", "database/database.sqlite", "storage/app/public/foto.jpg"])
            for name in names:
                self.assertTrue(ops._DATA.fullmatch(name), name)
            with tempfile.TemporaryDirectory() as tmp:
                with open(f"{tmp}/db", "wb") as f:
                    f.write(tar.extractfile("database/database.sqlite").read())
                copy = sqlite3.connect(f"{tmp}/db")
                self.assertEqual(copy.execute("select x from t").fetchone(), (42,))
                copy.close()

    def test_export_migrate_paths(self):
        with tempfile.TemporaryDirectory() as app:
            for d in ("pipeline/data/cache", "pipeline/data/batches", "pipeline/prospecting"):
                os.makedirs(f"{app}/{d}")
            for name in ("pipeline/.env", "pipeline/data/state.db", "pipeline/data/cache/x.json",
                         "pipeline/data/batches/.gitkeep", "pipeline/prospecting/cli.py"):
                with open(f"{app}/{name}", "w") as f:
                    f.write("x")
            args = old.export_command({"app": app}, False, None, ("pipeline/.env", "pipeline/data", "manca"),
                                      ("pipeline/data/cache",))[-1].split()[2:]
            out = subprocess.run([sys.executable, "-I", "-", *args], input=old.export_script(),
                                 capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(out)) as tar:
            self.assertEqual(sorted(tar.getnames()),
                             ["pipeline/.env", "pipeline/data/batches/.gitkeep", "pipeline/data/state.db"])

    def test_receive_migrate_paths(self):
        site = dataclasses.replace(load_site("example.com"), migrate_paths=("pipeline/data", "pipeline/.env"))
        for name in ("pipeline/data/state.db", "pipeline/data/cache/x.json", "pipeline/.env"):
            self.assertTrue(ops._extra(site, name), name)
        for name in ("pipeline/database", "pipeline/.env.old", "pipeline/prospecting/cli.py", "vendor/x"):
            self.assertFalse(ops._extra(site, name), name)
        self.assertTrue(ops._private("pipeline/.env"))
        self.assertTrue(ops._private("pipeline/data/state.db"))
        self.assertFalse(ops._private("pipeline/data/cache/x.json"))

    def test_export_command_mysql(self):
        cmd = old.export_command(OLD_STAGING, down=False, mysql="shop_staging")
        self.assertTrue(cmd[-1].endswith("--mysql shop_staging"), cmd[-1])
        self.assertTrue(ops._DATA.fullmatch(ops.MYSQL_DUMP))

    def test_nginx_extra(self):
        conf = ("server {\n    root /home/ploi/x.it/public;\n    include /etc/nginx/ploi/x.it/server/*;\n"
                "    fastcgi_pass unix:/run/php/php8.3-fpm-ploi.sock;\n    fastcgi_read_timeout 300s;\n"
                "    add_header X-Robots-Tag \"noindex\" always;\n    location /api { return 404; }\n}\n")
        extra = old_inspect.nginx_extra(conf, "x.it", "ploi", "8.3")
        self.assertEqual(extra, ["fastcgi_read_timeout 300s;", 'add_header X-Robots-Tag "noindex" always;',
                                 "location /api { return 404; }"])
        text, notes = old.nginx_extra_conf({"nginx_extra": extra, "nginx_includes": ["/etc/nginx/ploi/x.it/server/c"]})
        self.assertIn("fastcgi_read_timeout 300s;\n", text)
        text, _ = old.nginx_extra_conf({"nginx_extra": ["fastcgi_buffer_size 32k;"]})
        self.assertIn("fastcgi_buffers 32 32k;\nfastcgi_buffer_size 32k;\n", text)
        self.assertNotIn("location", text)
        self.assertEqual(len(notes), 2)

    def test_receive_accepts_only_data(self):
        for name in ("storage/framework/x", "vendor/autoload.php", "database/x.php", "../.env", ".env.backup"):
            self.assertFalse(ops._DATA.fullmatch(name), name)


class Remove(unittest.TestCase):
    def test_absent_dir_and_links_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            certs = f"{tmp}/certs"
            os.makedirs(certs)
            os.symlink("/etc/ssl/a.pem", f"{certs}/fullchain.pem")
            with open(f"{tmp}/pool.conf", "w") as f:
                f.write("[pool]\n")
            res = [Absent(f"{certs}/fullchain.pem"), Absent(certs), Absent(f"{tmp}/pool.conf")]
            snaps = [(r, r.snapshot()) for r in res]
            for r in res:
                self.assertEqual(r.check(), ["da togliere"])
                r.apply()
            self.assertEqual(os.listdir(tmp), [])
            for r, snap in reversed(snaps):
                r.restore(snap)
            self.assertEqual(os.readlink(f"{certs}/fullchain.pem"), "/etc/ssl/a.pem")
            with open(f"{tmp}/pool.conf") as f:
                self.assertEqual(f.read(), "[pool]\n")


class SiteNew(unittest.TestCase):
    DOMAIN = "prova-srv.it"

    def tearDown(self):
        shutil.rmtree(os.path.join(PROJECT, "sites", self.DOMAIN), ignore_errors=True)

    def test_default_user(self):
        self.assertEqual(sitecmd.default_user("example.com"), "example")
        self.assertEqual(sitecmd.default_user("staging.shop.example.net"), "staging-shop-example")

    def test_blocks(self):
        text = "a\n# [npm]\nnpm ci\n# [/npm]\n# [ssr]\nssr\n# [/ssr]\nb\n"
        self.assertEqual(sitecmd.blocks(text, {"npm"}), "a\nnpm ci\nb\n")
        self.assertEqual(sitecmd.blocks(text, set()), "a\nb\n")

    def test_github_repo(self):
        self.assertEqual(sitecmd.github_repo("git@github.com:example/site.git"), "example/site")
        self.assertIsNone(sitecmd.github_repo("git@gitlab.com:example/site.git"))

    def test_new(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", ssr=True)
        self.assertEqual(r["files"], ["deploy.sh", "site.env", "supervisor.conf"])
        site = load_site(self.DOMAIN)
        self.assertEqual((site.user, site.php, site.aliases), ("prova-srv", "8.4", "www.prova-srv.it"))
        files = site_files(site)
        self.assertIn("npm run build:ssr", files["deploy"])
        self.assertNotIn("npm run build\n", files["deploy"])
        self.assertIn("touch database/database.sqlite", files["deploy"])
        self.assertNotIn("storage:link", files["deploy"])
        self.assertIn("[program:prova-srv-ssr]", files["supervisor"])
        self.assertIn("command=/home/prova-srv/bin/node /home/prova-srv/prova-srv.it/bootstrap/ssr/app.js", files["supervisor"])
        self.assertEqual(site.node, sitecmd.DEFAULT_NODE)
        self.assertIn('export PATH="$HOME/bin:$PATH"', files["deploy"])
        with self.assertRaises(SrvError):
            sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git")

    def test_node_python_values(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git")
        path = os.path.join(load_site(self.DOMAIN).dir, "site.env")
        self.assertEqual(load_site(self.DOMAIN).node, "")  # senza npm né SSR
        base = open(path).read()
        with open(path, "w") as f:
            f.write(base + "NODE=24\nPYTHON=3.12\n")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.node, site.python), ("24", "3.12"))
        self.assertEqual(site.vars()["NODE"], "24")
        for bad in ("NODE=v22", "NODE=22.11", "PYTHON=3", "PYTHON=2.7"):
            with open(path, "w") as f:
                f.write(base + bad + "\n")
            with self.assertRaises(SrvError, msg=bad):
                load_site(self.DOMAIN)

    def test_nginx_extra_in_https_server(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git")
        site = load_site(self.DOMAIN)
        self.assertNotIn("[nginx-extra]", site_files(site)["nginx"])
        with open(os.path.join(site.dir, "nginx-extra.conf"), "w") as f:
            f.write("add_header X-Robots-Tag \"noindex\" always;\nlocation /old { return 301 https://${DOMAIN}/new; }\n")
        nginx = site_files(site)["nginx"]
        https = nginx.index("listen 443")
        self.assertGreater(nginx.index('    add_header X-Robots-Tag "noindex" always;'), https)
        self.assertIn(f"    location /old {{ return 301 https://{self.DOMAIN}/new; }}\n", nginx)
        with open(os.path.join(site.dir, "nginx.conf"), "w") as f:
            f.write("server { }\n")
        with self.assertRaises(SrvError):
            site_files(site)

    def test_workers_off(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", ssr=True)
        site = load_site(self.DOMAIN)
        self.assertIsNotNone(site_files(site)["supervisor"])
        with open(os.path.join(site.dir, "site.env"), "a") as f:
            f.write("WORKERS=off\n")
        site = load_site(self.DOMAIN)
        self.assertFalse(site.workers)
        self.assertIsNone(site_files(site)["supervisor"])
        with open(os.path.join(site.dir, "site.env"), "a") as f:
            f.write("WORKERS=boh\n")
        with self.assertRaises(SrvError):
            load_site(self.DOMAIN)

    def test_migrate_paths(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git")
        path = os.path.join(load_site(self.DOMAIN).dir, "site.env")
        with open(path) as f:
            base = f.read()
        with open(path, "w") as f:
            f.write(base + 'MIGRATE_PATHS="pipeline/data pipeline/.env !pipeline/data/cache"\n')
        site = load_site(self.DOMAIN)
        self.assertEqual(site.migrate_paths, ("pipeline/data", "pipeline/.env"))
        self.assertEqual(site.migrate_exclude, ("pipeline/data/cache",))
        for bad in ("/etc", "../x", "a/../b", ".git", ".env", "database", "vendor/x", "a b/c$"):
            with open(path, "w") as f:
                f.write(base + f'MIGRATE_PATHS="{bad}"\n')
            with self.assertRaises(SrvError, msg=bad):
                load_site(self.DOMAIN)

    def test_redis(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", ssr=True)
        site = load_site(self.DOMAIN)
        self.assertFalse(site.redis)
        self.assertIsNone(site_files(site)["redis"])
        self.assertNotIn("redis", site_files(site)["supervisor"])
        path = os.path.join(site.dir, "site.env")
        base = open(path).read()
        with open(path, "w") as f:
            f.write(base + "REDIS=on\n")
        site = load_site(self.DOMAIN)
        files = site_files(site)
        self.assertEqual(site.redis_socket, "/home/prova-srv/.redis/redis.sock")
        self.assertIn("port 0\n", files["redis"])
        self.assertIn("unixsocket /home/prova-srv/.redis/redis.sock\n", files["redis"])
        self.assertIn("maxmemory 128mb\n", files["redis"])
        self.assertIn("maxmemory-policy volatile-lru\n", files["redis"])
        self.assertNotIn("${", files["redis"])
        # Redis in testa, prima dei worker, e i worker restano
        sup = files["supervisor"]
        self.assertLess(sup.index("[program:prova-srv-redis]"), sup.index("[program:prova-srv-ssr]"))
        self.assertIn("command=/usr/bin/redis-server /etc/srv/redis/prova-srv.conf\nuser=prova-srv\n",
                      sup.replace("directory=/home/prova-srv/.redis\n", ""))
        # WORKERS=off spegne i worker, non Redis
        with open(path, "w") as f:
            f.write(base + "REDIS=on\nREDIS_MEMORY=1gb\nWORKERS=off\n")
        files = site_files(load_site(self.DOMAIN))
        self.assertIn("[program:prova-srv-redis]", files["supervisor"])
        self.assertNotIn("-ssr]", files["supervisor"])
        self.assertIn("maxmemory 1gb\n", files["redis"])
        for bad in ("REDIS=1", "REDIS=yes", "REDIS=on\nREDIS_MEMORY=128", "REDIS=on\nREDIS_MEMORY=0mb"):
            with open(path, "w") as f:
                f.write(base + bad + "\n")
            with self.assertRaises(SrvError, msg=bad):
                load_site(self.DOMAIN)

    def test_new_storage_link(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", storage_link=True)
        self.assertIn("php8.4 artisan storage:link\n", site_files(load_site(self.DOMAIN))["deploy"])

    def test_new_mysql(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", db="mysql")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.db, site.db_name), ("mysql", "prova_srv"))
        self.assertNotIn("database.sqlite", site_files(site)["deploy"])
        env = db.env_values(site, "segreta")
        self.assertEqual((env["DB_DATABASE"], env["DB_USERNAME"], env["DB_HOST"]), ("prova_srv", "prova-srv", "127.0.0.1"))

    def test_db_config(self):
        path = os.path.join(PROJECT, "sites", self.DOMAIN)
        os.makedirs(path)
        base = "DOMAIN=prova-srv.it\nSITE_USER=prova-srv\nPHP=8.4\nREPO=git@github.com:m/p.git\nBRANCH=main\nCERT_EMAIL=a@b.it\n"
        for extra, expected in (("", ("", "")), ("DB=mysql\n", ("mysql", "prova_srv")),
                                ("DB=mysql\nDB_NAME=vecchio_nome\n", ("mysql", "vecchio_nome"))):
            with open(f"{path}/site.env", "w") as f:
                f.write(base + extra)
            site = load_site(self.DOMAIN)
            self.assertEqual((site.db, site.db_name), expected)
        for bad in ("DB=postgres\n", "DB=mysql\nDB_NAME=con-trattino\n"):
            with open(f"{path}/site.env", "w") as f:
                f.write(base + bad)
            with self.assertRaises(SrvError):
                load_site(self.DOMAIN)

    def test_type_static(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", kind="static")
        self.assertEqual(r["files"], ["deploy.sh", "site.env"])
        with open(os.path.join(PROJECT, "sites", self.DOMAIN, "site.env")) as f:
            env = f.read()
        self.assertIn("TYPE=static\n", env)
        self.assertNotIn("PHP", env)
        site = load_site(self.DOMAIN)
        self.assertEqual((site.type, site.php, site.uses_php), ("static", "", False))
        files = site_files(site)
        self.assertIsNone(files["pool"])
        self.assertIn("# Sito statico.", files["nginx"])
        self.assertIn("    root /home/prova-srv/prova-srv.it;\n", files["nginx"])
        self.assertIn("try_files $uri $uri/ $uri.html =404;", files["nginx"])
        self.assertNotIn("fastcgi", files["nginx"])
        self.assertNotIn("[locations]", files["nginx"])
        self.assertNotIn("${", files["nginx"].split("\n", 1)[1])
        self.assertNotIn("composer", files["deploy"])
        self.assertNotIn("npm ci", files["deploy"])
        self.assertEqual(site.env_reload(), None)

    def test_type_static_npm_webroot(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", kind="static", npm=True, webroot="dist/")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.webroot, site.node), ("dist", sitecmd.DEFAULT_NODE))
        files = site_files(site)
        self.assertIn("    root /home/prova-srv/prova-srv.it/dist;\n", files["nginx"])
        self.assertIn("npm ci\nnpm run build\n", files["deploy"])
        self.assertEqual(r["notes"], [])

    def test_type_php(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", kind="php", php="8.3", db="mysql")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.type, site.php, site.db), ("php", "8.3", "mysql"))
        files = site_files(site)
        self.assertIn("[prova-srv]", files["pool"])
        self.assertIn("    root /home/prova-srv/prova-srv.it;\n", files["nginx"])
        self.assertIn("fastcgi_pass unix:/run/php/php8.3-fpm-prova-srv.sock;", files["nginx"])
        # con la root nella cartella del sito vendor/ non si legge; la regola va prima di \.php$
        self.assertLess(files["nginx"].index("^/(vendor|node_modules)/"), files["nginx"].index("location ~ \\.php$"))
        self.assertIn("if [ -f composer.json ]; then\n    php8.3 /usr/local/bin/composer install", files["deploy"])
        self.assertNotIn("artisan", files["deploy"])
        self.assertNotIn("database.sqlite", files["deploy"])

    def test_type_nextjs(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", kind="nextjs")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.type, site.php, site.port, site.node), ("nextjs", "", "3000", sitecmd.DEFAULT_NODE))
        self.assertEqual(r["values"]["PHP"], "")
        files = site_files(site)
        self.assertIsNone(files["pool"])
        self.assertIn("proxy_pass http://127.0.0.1:3000;", files["nginx"])
        self.assertNotIn("fastcgi", files["nginx"])
        self.assertIn("[program:prova-srv-next]", files["supervisor"])
        self.assertIn("next/dist/bin/next start -H 127.0.0.1 -p 3000\n", files["supervisor"])
        self.assertIn("npm run build\n", files["deploy"])
        self.assertIn("fuser -k -TERM 3000/tcp || true\n", files["deploy"])
        self.assertEqual(site.env_reload()[1], ["restart", self.DOMAIN, "next"])
        # il processo è il sito: acceso anche con WORKERS=off
        with open(os.path.join(site.dir, "site.env"), "a") as f:
            f.write("WORKERS=off\n")
        self.assertIn("[program:prova-srv-next]", site_files(load_site(self.DOMAIN))["supervisor"])

    def test_type_nextjs_ports(self):
        other = "prova-srv-due.it"
        self.addCleanup(shutil.rmtree, os.path.join(PROJECT, "sites", other), True)
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", kind="nextjs")
        sitecmd.new(other, repo="git@github.com:example/prova.git", kind="nextjs")
        self.assertEqual(load_site(other).port, "3001")
        self.assertEqual(sitecmd.free_port(), "3002")
        path = os.path.join(PROJECT, "sites", other, "site.env")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("PORT=3001", "PORT=3000"))
        self.assertEqual(resources.port_taken(load_site(other)), self.DOMAIN)
        with self.assertRaises(SrvError):
            sitecmd.new("prova-srv-tre.it", repo="git@github.com:example/prova.git", kind="nextjs", port="3000")
        self.assertFalse(os.path.exists(os.path.join(PROJECT, "sites", "prova-srv-tre.it")))

    def test_type_options(self):
        repo = "git@github.com:example/prova.git"
        for kind, extra in (("static", {"php": "8.4"}), ("static", {"db": "mysql"}), ("php", {"ssr": True}),
                            ("nextjs", {"storage_link": True}), ("laravel", {"webroot": "dist"}),
                            ("php", {"port": "3000"}), ("wordpress", {})):
            with self.assertRaises(SrvError, msg=(kind, extra)):
                sitecmd.new(self.DOMAIN, repo=repo, kind=kind, **extra)
            self.assertFalse(os.path.exists(os.path.join(PROJECT, "sites", self.DOMAIN)))

    def test_type_config(self):
        path = os.path.join(PROJECT, "sites", self.DOMAIN)
        os.makedirs(path)
        base = "DOMAIN=prova-srv.it\nSITE_USER=prova-srv\nREPO=git@github.com:m/p.git\nBRANCH=main\nCERT_EMAIL=a@b.it\n"
        good = {"PHP=8.4\n": "laravel", "TYPE=laravel\nPHP=8.4\n": "laravel", "TYPE=static\n": "static",
                "TYPE=static\nPHP=8.4\nWEBROOT=build\n": "static", "TYPE=nextjs\nNODE=22\nPORT=3005\n": "nextjs"}
        for extra, kind in good.items():
            with open(f"{path}/site.env", "w") as f:
                f.write(base + extra)
            self.assertEqual(load_site(self.DOMAIN).type, kind, extra)
        site = load_site(self.DOMAIN)
        self.assertEqual(site.docroot, "/home/prova-srv/prova-srv.it/public")
        for bad in ("", "TYPE=php\n", "TYPE=boh\nPHP=8.4\n", "PHP=8.4\nWEBROOT=dist\n", "TYPE=static\nWEBROOT=../x\n",
                    "TYPE=static\nWEBROOT=.git\n", "TYPE=nextjs\nPORT=3000\n", "TYPE=nextjs\nNODE=22\n",
                    "TYPE=nextjs\nNODE=22\nPORT=80\n", "TYPE=static\nPORT=3000\n"):
            with open(f"{path}/site.env", "w") as f:
                f.write(base + bad)
            with self.assertRaises(SrvError, msg=bad):
                load_site(self.DOMAIN)

    def test_existing_sites_are_laravel(self):
        for domain in list_domains():
            site = load_site(domain)
            self.assertEqual(site.type, "laravel", domain)
            self.assertIn(f"    root /home/{site.user}/{domain}/public;\n", site_files(site)["nginx"])

    def test_new_user_taken(self):
        with self.assertRaises(SrvError):
            sitecmd.new(self.DOMAIN, repo="git@github.com:example/prova.git", user="example")
        self.assertFalse(os.path.exists(os.path.join(PROJECT, "sites", self.DOMAIN)))


class Parser(unittest.TestCase):
    def test_commands(self):
        p = cli._parser()
        a = p.parse_args(["plan", "--all", "--json"])
        self.assertTrue(a.all and a.json)
        a = p.parse_args(["artisan", "example.com", "--", "migrate:status"])
        self.assertEqual(a.args[-1], "migrate:status")
        a = p.parse_args(["env", "unset", "example.com", "MAIL_HOST", "--yes"])
        self.assertTrue(a.yes)
        self.assertEqual(p.parse_args(["cert", "example.com"]).command, "cert")
        a = p.parse_args(["site", "migrate", "x.it", "--from", "x-abc", "--overwrite", "--down"])
        self.assertEqual((a.from_user, a.overwrite, a.down), ("x-abc", True, True))
        a = p.parse_args(["site", "remove", "x.it", "--yes", "--purge"])
        self.assertTrue(a.yes and a.purge)
        self.assertFalse(p.parse_args(["doctor"]).json)
        a = p.parse_args(["db", "import", "x.it", "dump.sql.gz", "--yes"])
        self.assertEqual((a.db_command, a.file, a.yes), ("import", "dump.sql.gz", True))
        self.assertEqual(p.parse_args(["db", "dump", "x.it", "-o", "x.sql.gz"]).output, "x.sql.gz")
        a = p.parse_args(["backup", "restore", "x.it", "--snapshot", "ab12cd34", "--yes"])
        self.assertEqual((a.snapshot, a.yes), ("ab12cd34", True))
        self.assertEqual(p.parse_args(["backup", "restore", "x.it"]).snapshot, "latest")
        self.assertTrue(p.parse_args(["backup", "run", "--all"]).all)
        a = p.parse_args(["env", "push", "x.it", "--yes", "--rm"])
        self.assertTrue(a.yes and a.rm)
        self.assertTrue(p.parse_args(["env", "pull", "x.it", "--force"]).force)
        a = p.parse_args(["dns", "ttl", "x.it", "300", "--yes"])
        self.assertEqual((a.dns_command, a.seconds, a.yes), ("ttl", 300, True))
        a = p.parse_args(["dns", "rm", "x.it", "TXT", "--id", "7"])
        self.assertEqual((a.value, a.record_id), (None, 7))
        a = p.parse_args(["dns", "add", "x.it", "TXT", "v=spf1 -all", "--ttl", "300"])
        self.assertEqual((a.value, a.ttl), ("v=spf1 -all", 300))
        self.assertTrue(p.parse_args(["site", "new", "x.it", "--storage-link"]).storage_link)
        a = p.parse_args(["site", "new", "x.it", "--from-old", "--npm"])
        self.assertTrue(a.from_old and a.npm)
        self.assertEqual(p.parse_args(["monitor", "init"]).monitor_command, "init")
        a = p.parse_args(["php", "remove", "8.0", "--yes"])
        self.assertEqual((a.php_command, a.version, a.yes), ("remove", "8.0", True))
        self.assertEqual(p.parse_args(["node", "update"]).node_command, "update")
        self.assertTrue(p.parse_args(["python", "list", "--json"]).json)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(["php", "update"])
        self.assertTrue(p.parse_args(["monitor", "status", "--json"]).json)


class Redis(unittest.TestCase):
    def test_keys(self):
        data = {"redis_version": "7.0.15", "db0": "keys=12,expires=3,avg_ttl=0", "db1": "keys=5,expires=5,avg_ttl=10"}
        self.assertEqual(redis.keys(data), 17)
        self.assertEqual(redis.keys({"redis_version": "7.0.15"}), 0)

    def test_parser(self):
        a = cli._parser().parse_args(["redis", "list", "--json"])
        self.assertEqual((a.command, a.redis_command, a.json), ("redis", "list", True))


class Runtimes(unittest.TestCase):
    def test_php_packages_same_as_bootstrap(self):
        with open(os.path.join(ENGINE, "bootstrap.sh")) as f:
            found = re.findall(r'"php\$v-([a-z0-9]+)"', f.read())
        self.assertEqual(tuple(dict.fromkeys(found)), runtimes.PHP_EXTENSIONS)  # fpm torna in systemctl restart
        self.assertEqual(runtimes.php_packages("8.3")[0], "php8.3-fpm")

    def test_node_latest(self):
        shasums = ("aaa  node-v22.11.0-darwin-arm64.tar.gz\n"
                   "bbb  node-v22.11.0-linux-x64.tar.gz\n"
                   "ccc  node-v22.11.0-linux-x64.tar.xz\n"
                   "ddd  node-v22.11.0-linux-arm64.tar.xz\n")
        self.assertEqual(runtimes.node_latest("22", shasums, "x64"), ("22.11.0", "node-v22.11.0-linux-x64.tar.xz", "ccc"))
        self.assertEqual(runtimes.node_latest("22", shasums, "arm64")[2], "ddd")
        with self.assertRaises(SrvError):
            runtimes.node_latest("24", shasums, "x64")

    def test_node_installed(self):
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(runtimes, "NODE_DIR", tmp):
            os.makedirs(f"{tmp}/node-v22.11.0-linux-x64/bin")
            os.makedirs(f"{tmp}/node-v20.18.1-linux-x64/bin")
            os.symlink("node-v22.11.0-linux-x64", f"{tmp}/22")
            os.symlink("node-v20.18.1-linux-x64", f"{tmp}/20")
            self.assertEqual(runtimes.node_installed(), {"20": "20.18.1", "22": "22.11.0"})

    def test_python_installed_and_path(self):
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(runtimes, "PYTHON_DIR", tmp):
            for patch in ("3.12.7", "3.12.10", "3.11.9"):
                os.makedirs(f"{tmp}/cpython-{patch}-linux-x86_64-gnu/bin")
                minor = patch.rsplit(".", 1)[0]
                open(f"{tmp}/cpython-{patch}-linux-x86_64-gnu/bin/python{minor}", "w").close()
            os.makedirs(f"{tmp}/cpython-3.13.1+freethreaded-linux-x86_64-gnu/bin")
            self.assertEqual(runtimes.python_installed(), {"3.11": "3.11.9", "3.12": "3.12.10"})
            # senza la cartella della versione minore: la patch più recente
            self.assertEqual(runtimes.python_path("3.12"), f"{tmp}/cpython-3.12.10-linux-x86_64-gnu/bin/python3.12")
            # con la cartella della versione minore (link di uv): quella, che resta dopo gli aggiornamenti
            os.symlink("cpython-3.12.10-linux-x86_64-gnu", f"{tmp}/cpython-3.12-linux-x86_64-gnu")
            self.assertEqual(runtimes.python_path("3.12"), f"{tmp}/cpython-3.12-linux-x86_64-gnu/bin/python3.12")
            self.assertEqual(runtimes.python_installed()["3.12"], "3.12.10")
            self.assertIsNone(runtimes.python_path("3.10"))

    def test_uses_system_node(self):
        site = load_site("example.com")
        self.assertEqual(site.node, "22")
        self.assertEqual(runtimes.uses_system_node(site), [])
        self.assertEqual(runtimes.system_node_users(), [])
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in (("deploy.sh", "# node e npm del sito\nexport PATH=\"$HOME/bin:$PATH\"\nnpm ci --omit=dev\n"),
                               ("supervisor.conf", "command=/home/${SITE_USER}/bin/node app.js\n"),
                               ("cron", "* * * * * u cd /x && node script.js\n")):
                with open(os.path.join(tmp, name), "w") as f:
                    f.write(text)
            old_style = dataclasses.replace(site, node="", dir=tmp)
            self.assertEqual(runtimes.uses_system_node(old_style), ["sites/example.com/deploy.sh", "sites/example.com/cron"])
            with open(os.path.join(tmp, "deploy.sh"), "w") as f:
                f.write("# niente node qui\nphp${PHP} artisan optimize\n")
            os.remove(os.path.join(tmp, "cron"))
            self.assertEqual(runtimes.uses_system_node(old_style), [])

    def test_uv_wrapper(self):
        text = runtimes.UV_WRAPPER.format(python_dir="/opt/python", uv_dir="/opt/uv", name="uv")
        self.assertIn('export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-/opt/python}"', text)
        self.assertIn('exec /opt/uv/uv "$@"', text)

    def test_versions_validated(self):
        for fn, bad in ((runtimes.php_install, "8"), (runtimes.node_install, "v22"), (runtimes.python_install, "3")):
            with self.assertRaises(SrvError):
                fn(bad)


class Monitor(unittest.TestCase):
    T0 = datetime.datetime(2026, 11, 6, 12, 0, tzinfo=datetime.timezone.utc)

    @staticmethod
    def c(scope, name, status, detail="", hint=""):
        return {"scope": scope, "name": name, "status": status, "detail": detail, "hint": hint}

    def at(self, minutes):
        return self.T0 + datetime.timedelta(minutes=minutes)

    def test_which_checks(self):
        self.assertTrue(monitor.is_problem(self.c("x.it", "risposta https", "errore")))
        self.assertTrue(monitor.is_problem(self.c("server", "disco", "avviso", "90% pieno")))
        self.assertTrue(monitor.is_problem(self.c("x.it", "certificato", "avviso", "scade il 2026-11-20 (14 giorni)")))
        self.assertFalse(monitor.is_problem(self.c("x.it", "certificato", "avviso", "autofirmato")))
        self.assertFalse(monitor.is_problem(self.c("server", "riavvio", "avviso")))
        self.assertFalse(monitor.is_problem(self.c("x.it", "configurazione", "avviso")))
        self.assertFalse(monitor.is_problem(self.c("server", "disco", "ok")))

    def test_alert_after_two_runs_then_resolved(self):
        down = [self.c("x.it", "risposta https", "errore", "HTTP 502", "orbit logs x.it laravel")]
        state, msgs = monitor.evaluate(down, {}, self.at(0))
        self.assertEqual(msgs, [])  # un giro solo: può essere un deploy
        state, msgs = monitor.evaluate(down, state, self.at(5))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["priority"], "high")
        self.assertIn("x.it: risposta https", msgs[0]["title"])
        self.assertIn("HTTP 502", msgs[0]["body"])
        self.assertIn("come fare: orbit logs x.it laravel", msgs[0]["body"])
        state, msgs = monitor.evaluate(down, state, self.at(10))
        self.assertEqual(msgs, [])  # già avvisato
        state, msgs = monitor.evaluate([self.c("x.it", "risposta https", "ok")], state, self.at(15))
        self.assertEqual(state, {})
        self.assertIn("risolto", msgs[0]["title"])
        self.assertEqual(msgs[0]["priority"], "low")

    def test_blip_is_silent(self):
        state, _ = monitor.evaluate([self.c("server", "memoria", "avviso", "8% libera")], {}, self.at(0))
        state, msgs = monitor.evaluate([], state, self.at(5))
        self.assertEqual((state, msgs), ({}, []))

    def test_reminder_and_worse(self):
        disk = [self.c("server", "disco", "avviso", "90% pieno")]
        state, _ = monitor.evaluate(disk, {}, self.at(0))
        state, msgs = monitor.evaluate(disk, state, self.at(5))
        self.assertEqual(msgs[0]["priority"], "default")
        state, msgs = monitor.evaluate(disk, state, self.at(60))
        self.assertEqual(msgs, [])
        state, msgs = monitor.evaluate([self.c("server", "disco", "errore", "97% pieno")], state, self.at(65))
        self.assertEqual(msgs[0]["priority"], "high")  # da avviso a errore
        state, msgs = monitor.evaluate([self.c("server", "disco", "errore", "97% pieno")], state, self.at(65 + 24 * 60))
        self.assertIn("ancora aperti", msgs[0]["title"])
        self.assertIn("dal 2026-11-06 12:00", msgs[0]["body"])

    def test_many_problems_in_one_message(self):
        checks = [self.c("a.it", "processi", "errore", "fermi: a-queue"), self.c("b.it", "backup", "avviso", "mai fatto")]
        state, _ = monitor.evaluate(checks, {}, self.at(0))
        _, msgs = monitor.evaluate(checks, state, self.at(5))
        self.assertEqual(len(msgs), 1)
        self.assertIn("2 problemi", msgs[0]["title"])

    def test_send(self):
        seen = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"{}"

        def urlopen(req, timeout):
            seen.update(url=req.full_url, data=req.data, headers=dict(req.header_items()))
            return Resp()

        with unittest.mock.patch("urllib.request.urlopen", urlopen):
            monitor.send("https://ntfy.sh/srv-abc", {"title": "già giù", "body": "perché è giù", "priority": "high", "tags": "warning"})
        self.assertEqual(seen["url"], "https://ntfy.sh/srv-abc")
        self.assertEqual(seen["data"], "perché è giù".encode())
        self.assertEqual(seen["headers"]["Title"], "gi? gi?")
        self.assertEqual(seen["headers"]["Priority"], "high")

    def test_url(self):
        self.assertTrue(monitor.valid_url("https://ntfy.sh/srv-Ab_9"))
        self.assertFalse(monitor.valid_url("http://ntfy.sh/srv"))
        self.assertFalse(monitor.valid_url("https://ntfy.sh/a/b"))
        self.assertFalse(monitor.valid_url("https://ntfy.sh/x y"))


if __name__ == "__main__":
    unittest.main()


STATUS = {"load": [3.5, 1, 1], "cpus": 2, "memory": {"total": 100, "available": 5},
          "swap": {"total": 10, "used": 0}, "disk": {"total": 100, "used": 10},
          "failed_units": ["nginx.service"], "reboot_required": True, "programs": []}


class Dashboard(unittest.TestCase):
    """orbit ui: le parti con la sola libreria standard (dati, editor, avvio)."""

    CHECKS = [{"scope": "x.it", "name": "certificato", "status": "ok", "detail": "", "hint": ""},
              {"scope": "x.it", "name": "https", "status": "errore", "detail": "502", "hint": "orbit logs x.it nginx"},
              {"scope": "x.it", "name": "backup", "status": "avviso", "detail": "", "hint": ""}]
    INFO = {"domain": "x.it", "created": True, "cert": {"type": "letsencrypt", "expires": "2027-01-28", "days": 10},
            "programs": [{"name": "x-ssr", "state": "FATAL"}],
            "code": {"commit": "abc1234", "date": "2026-10-28T15:48:36+01:00", "subject": "fix"},
            "applied": {"commit": "def5678", "at": "2026-10-30T10:41:54+01:00"}}

    @staticmethod
    def text(rows):
        return "\n".join(f"{label} {value}" for label, value, _ in rows)

    def test_worst(self):
        self.assertIsNone(ui.worst(None))
        self.assertIsNone(ui.worst([]))
        self.assertEqual(ui.worst(self.CHECKS[:1]), "ok")
        self.assertEqual(ui.worst(self.CHECKS), "errore")

    def test_site_rows(self):
        rows = ui.site_rows("x.it", self.INFO, load_site("example.com"))
        self.assertIn(("certificato", "Let's Encrypt, scade il 28/01/2027 (10 giorni)", "errore"), rows)
        self.assertIn(("processo", "x-ssr FATAL", "errore"), rows)
        self.assertIn("codice abc1234 del 28/10/2026", self.text(rows))
        self.assertEqual(ui.cert_days(self.INFO), 10)
        self.assertIsNone(ui.cert_days({"cert": {"type": "autofirmato"}}))

    def test_site_rows_versions(self):
        site = dataclasses.replace(load_site("example.com"), node="22", python="3.12")
        self.assertIn("PHP 8.4 · Node 22 · Python 3.12", self.text(ui.site_rows("x.it", None, site)))
        self.assertNotIn("Node", self.text(ui.site_rows("x.it", None, dataclasses.replace(site, node="", python=""))))

    def test_site_rows_without_data(self):
        self.assertIn("in arrivo", self.text(ui.site_rows("x.it", None)))

    def test_runtime_rows(self):
        php = [{"version": "8.3", "sites": ["a.it", "b.it"], "cli": False}, {"version": "8.4", "sites": [], "cli": True}]
        self.assertEqual(ui.runtime_rows("php", php), [("8.3", "8.3", "a.it, b.it"), ("8.4", "8.4 · cli", "nessun sito")])
        node = {"versions": [{"major": "22", "version": "22.11.0", "sites": ["a.it"]}], "system": "22.23.4"}
        self.assertEqual(ui.runtime_rows("node", node),
                         [("22", "22.11.0", "a.it"), ("system", "22.23.4 (NodeSource)", "i siti senza NODE")])
        python = {"uv": "0.9.0", "versions": [{"version": "3.12", "patch": "3.12.10", "sites": [], "venvs": ["/v"]}]}
        self.assertEqual(ui.runtime_rows("python", python), [("3.12", "3.12.10", "nessun sito, 1 ambienti")])
        self.assertEqual(ui.runtime_rows("python", {"uv": None, "versions": []}), [])
        self.assertEqual((ui.human_size(262144), ui.human_size(512)), ("256.0K", "512B"))

    def test_git_changes(self):
        rows = ui.parse_porcelain(" M sites/a.it/cron\n?? sites/b.it/php.conf\nD  docs/x.md\n"
                                  "R  old.txt -> templates/site/cron\n")
        self.assertEqual([(r["status"], r["path"]) for r in rows],
                         [("modificato", "sites/a.it/cron"), ("nuovo", "sites/b.it/php.conf"), ("tolto", "docs/x.md"),
                          ("rinominato", "templates/site/cron")])
        domains = ["a.it", "b.it", "c.it"]
        self.assertEqual(ui.affected_sites([r["path"] for r in rows], domains), ["a.it", "b.it"])
        self.assertEqual(ui.affected_sites(["docs/orbit.md"], domains), [])
        self.assertEqual(ui.affected_sites(["templates/nginx.conf"], domains), domains)
        self.assertEqual(ui.affected_sites(["templates/types/php/nginx-locations.conf"], domains), domains)
        self.assertEqual(ui.affected_sites(["templates/types/php/deploy.sh"], domains), [])
        self.assertEqual(ui.affected_sites(["templates/nginx.conf"], domains), domains)
        self.assertEqual(ui.affected_sites(["sites/nuovo.it/site.env"], domains), [])  # non ancora in elenco
        self.assertTrue(ui.git_log(2))

    def test_prefs_and_system(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, ui.PREFS = ui.PREFS, f"{tmp}/orbit/ui.json"
            try:
                self.assertEqual(ui.prefs(), {})
                ui.save_prefs(theme="nord")
                ui.save_prefs(other=1)
                self.assertEqual(ui.prefs(), {"theme": "nord", "other": 1})
            finally:
                ui.PREFS = saved
        with tempfile.TemporaryDirectory() as tmp:
            saved, ui.CACHE_DIR = ui.CACHE_DIR, f"{tmp}/cache/orbit"
            try:
                self.assertEqual(ui.load_cache("h"), ({}, None))
                when = datetime.datetime(2026, 11, 7, 14, 32)
                ui.save_cache("h", {"sites": [{"domain": "a.it"}], "doctor": None}, when)
                self.assertEqual(ui.load_cache("h"), ({"sites": [{"domain": "a.it"}], "doctor": None}, when))
                self.assertEqual(os.stat(ui.cache_path("h")).st_mode & 0o777, 0o600)
                self.assertEqual(ui.load_cache("altro"), ({}, None))  # un file per server
                with open(ui.cache_path("h"), "w") as f:
                    f.write("{rotto")
                self.assertEqual(ui.load_cache("h"), ({}, None))
            finally:
                ui.CACHE_DIR = saved
        self.assertEqual(ui.human_uptime(784216), "9 giorni, 1 ore")
        self.assertEqual(ui.human_uptime(4000), "1 ore, 6 minuti")
        status = {**STATUS, "system": {"hostname": "h", "os": "Ubuntu 24.04", "kernel": "6.8", "uptime": 90000,
                                       "timezone": "Europe/Rome"}}
        self.assertIn(("nome", "h · fuso Europe/Rome", None), ui.server_rows(status))

    def test_gauges_and_alerts(self):
        gauges = {g["label"]: g for g in ui.gauges(STATUS)}
        self.assertEqual((gauges["CPU"]["pct"], gauges["CPU"]["level"]), (100.0, "errore"))
        self.assertEqual((gauges["MEM"]["text"], gauges["MEM"]["level"]), ("95%", "errore"))
        self.assertEqual(gauges["DSK"]["level"], "ok")
        self.assertEqual(ui.alerts(STATUS), [("servizi fermi: nginx.service", "errore"), ("riavvio richiesto", "avviso")])
        self.assertIn(("avviso", "riavvio richiesto", "avviso"), ui.server_rows(STATUS))

    def test_not_a_terminal(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SrvError):
            ui.run()

    def test_env_row(self):
        self.assertEqual(ui.env_row("x.it", None), (".env", "sul Mac nessuna copia", "dim"))
        self.assertEqual(ui.env_row("x.it", "modificato")[2], "avviso")
        self.assertIn(ui.env_row("x.it", "uguale"), ui.site_rows("x.it", None, load_site("example.com"), "uguale"))

    def test_editor(self):
        self.assertEqual(ui.editor_cmd({"EDITOR": "code"}), ["code", "--wait"])
        self.assertEqual(ui.editor_cmd({"EDITOR": "code -w"}), ["code", "-w"])
        self.assertEqual(ui.editor_cmd({"VISUAL": "vim", "EDITOR": "code"}), ["vim"])
        self.assertIn(ui.editor_cmd({}), (["nano"], ["vi"]))

    def test_env_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, envfile.SITES = envfile.SITES, tmp
            try:
                os.makedirs(f"{tmp}/x.it")
                local, base = envfile.paths("x.it")
                self.assertIsNone(envfile.state("x.it"))
                envfile._write_private(local, b"A=1\n")
                envfile._write_private(base, (ops.env_hash(b"A=1\n") + "\n").encode())
                self.assertEqual(envfile.state("x.it"), "uguale")
                envfile._write_private(local, b"A=2\n")
                self.assertEqual(envfile.state("x.it"), "modificato")
                envfile.remove_local("x.it")
                self.assertFalse(os.path.exists(local) or os.path.exists(base))
            finally:
                envfile.SITES = saved


class Crons(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 6, 16, 30)  # un venerdì

    def test_fields(self):
        self.assertEqual(crons.parse_field("*/15", 0, 59), {0, 15, 30, 45})
        self.assertEqual(crons.parse_field("5/20", 0, 59), {5, 25, 45})
        self.assertEqual(crons.parse_field("1-3,7", 0, 6, crons.DAYS), {0, 1, 2, 3})  # 7 è domenica
        self.assertEqual(crons.parse_field("mon-fri", 0, 6, crons.DAYS), {1, 2, 3, 4, 5})
        self.assertEqual(crons.parse_field("jan,dec", 1, 12, crons.MONTHS), {1, 12})
        with self.assertRaises(ValueError):
            crons.parse_field("61", 0, 59)

    def test_human(self):
        cases = {"* * * * *": "ogni minuto", "*/5 * * * *": "ogni 5 minuti", "30 3 * * *": "ogni giorno alle 3:30",
                 "0 4 * * 1": "il lunedì alle 4:00", "0 9 * * 0": "la domenica alle 9:00",
                 "0 9 * * mon-fri": "dal lunedì al venerdì alle 9:00", "9,39 * * * *": "ogni ora ai minuti 9 e 39",
                 "0 0 1 * *": "il 1 di ogni mese alle 0:00", "@reboot": "all'avvio del server",
                 "5-55/10 * * * *": "5-55/10 * * * *"}
        for expr, text in cases.items():
            self.assertEqual(crons.human(expr), text, expr)

    def test_next_run(self):
        d = datetime.datetime
        self.assertEqual(crons.next_run("* * * * *", self.NOW), d(2026, 11, 6, 16, 31))
        self.assertEqual(crons.next_run("30 3 * * *", self.NOW), d(2026, 11, 7, 3, 30))
        self.assertEqual(crons.next_run("0 4 * * 1", self.NOW), d(2026, 11, 9, 4, 0))
        self.assertEqual(crons.next_run("0 0 1 * *", self.NOW), d(2026, 12, 1, 0, 0))
        self.assertEqual(crons.next_run("0 12 13 * 5", self.NOW), d(2026, 11, 13, 12, 0))  # giorno o venerdì
        self.assertIsNone(crons.next_run("@reboot", self.NOW))

    def test_file_and_entries(self):
        text = ("# commento\nSHELL=/bin/bash\nPATH=/usr/bin:/bin\n"
                "* * * * * prova php artisan schedule:run >> /dev/null 2>&1\n@daily root /usr/bin/true\n")
        env, rows = crons.parse_file(text)
        self.assertEqual(env, {"SHELL": "/bin/bash", "PATH": "/usr/bin:/bin"})
        self.assertEqual([(r["schedule"], r["user"]) for r in rows], [("* * * * *", "prova"), ("@daily", "root")])
        self.assertEqual(rows[0]["command"], "php artisan schedule:run >> /dev/null 2>&1")
        journal = ("2026-11-06T16:30:01+01:00 server CRON[1]: (prova) CMD (php artisan schedule:run >> /dev/null 2>&1)\n"
                   "2026-11-06T16:30:01+01:00 server CRON[2]: (root) CMD (altro)\n")
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("srv-prova", "sistema"):
                with open(f"{tmp}/{name}", "w") as f:
                    f.write(text)
            rows = crons.entries(tmp, self.NOW, journal)
        self.assertEqual([r["id"] for r in rows], ["sistema:1", "sistema:2", "srv-prova:1", "srv-prova:2"])
        self.assertEqual([r["kind"] for r in rows], ["sistema", "sistema", "orbit", "orbit"])
        self.assertEqual(rows[0]["last"], "2026-11-06T16:30:01+01:00")
        self.assertIsNone(rows[1]["last"])

    def test_run_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("nessuno:1", "../etc/passwd:1", "x"):
                with self.assertRaises(SrvError):
                    crons.run(bad, tmp)


class Audit(unittest.TestCase):
    def test_lockfiles(self):
        composer = json.dumps({"packages": [{"name": "laravel/framework", "version": "v11.11.0"},
                                            {"name": "x/dev", "version": "dev-main"}],
                               "packages-dev": [{"name": "phpunit/phpunit", "version": "10.0.0"}]})
        self.assertEqual(audit.composer_packages(composer), [("laravel/framework", "11.11.0")])
        npm = json.dumps({"lockfileVersion": 3, "packages": {
            "": {"name": "app"}, "node_modules/axios": {"version": "1.6.0"},
            "node_modules/vite": {"version": "5.0.0", "dev": True},
            "node_modules/a/node_modules/lodash": {"version": "4.17.15"}}})
        self.assertEqual(audit.npm_packages(npm), [("axios", "1.6.0"), ("lodash", "4.17.15")])
        v1 = json.dumps({"lockfileVersion": 1, "dependencies": {
            "a": {"version": "1.0.0", "dependencies": {"b": {"version": "2.0.0"}}}, "c": {"version": "3.0.0", "dev": True}}})
        self.assertEqual(audit.npm_packages(v1), [("a", "1.0.0"), ("b", "2.0.0")])
        uv = '[[package]]\nname = "app"\nversion = "0.1.0"\nsource = { editable = "." }\n\n' \
             '[[package]]\nname = "django"\nversion = "4.2.0"\nsource = { registry = "https://pypi.org/simple" }\n'
        self.assertEqual(audit.uv_packages(uv), [("django", "4.2.0")])
        self.assertEqual(audit.requirements_packages("Django==4.2.0\nrequests[socks]==2.31.0 ; python_version>'3'\nflask>=2\n"),
                         [("Django", "4.2.0"), ("requests", "2.31.0")])

    def test_osv_details(self):
        vuln = {"database_specific": {"severity": "HIGH"}, "affected": [
            {"package": {"name": "laravel/framework", "ecosystem": "Packagist"},
             "ranges": [{"events": [{"introduced": "0"}, {"fixed": "10.48.29"}, {"introduced": "11.0.0"},
                                    {"fixed": "11.44.1"}, {"introduced": "12.0.0"}, {"fixed": "v12.1.1"}]}]}]}
        self.assertEqual(audit.severity(vuln), "alta")
        self.assertEqual(audit.severity({}), "non indicata")
        self.assertEqual(audit.fixed_versions(vuln, "laravel/framework", "Packagist", "11.11.0"), ["11.44.1"])
        self.assertEqual(audit.fixed_versions(vuln, "laravel/framework", "Packagist", "9.0.0"),
                         ["10.48.29", "11.44.1", "12.1.1"])

    def test_laravel_config(self):
        ids = lambda text: [f["id"] for f in audit.laravel_config(text)]
        self.assertEqual(ids("APP_ENV=production\nAPP_DEBUG=false\nAPP_KEY=base64:abc\n"), [])
        self.assertEqual(ids("APP_ENV=local\nAPP_DEBUG=true\nAPP_KEY=\n"), ["APP_DEBUG", "APP_ENV", "APP_KEY"])
        self.assertNotIn("base64", json.dumps(audit.laravel_config("APP_DEBUG=true\nAPP_KEY=base64:segreto\n")))

    def test_exposed(self):
        self.assertTrue(audit.exposed("/.env", "200", "APP_NAME=x\nAPP_KEY=base64:..."))
        self.assertFalse(audit.exposed("/.env", "200", "<!DOCTYPE html><title>Laravel</title>"))  # rotta catch-all
        self.assertFalse(audit.exposed("/.env", "404", "APP_KEY=x"))
        self.assertTrue(audit.exposed("/.git/HEAD", "200", "ref: refs/heads/main\n"))

    def test_node_runtime_and_check(self):
        self.assertTrue(audit.node_runtime("[program:x-ssr]\ncommand=/home/x/bin/node bootstrap/ssr/ssr.js\n"))
        self.assertFalse(audit.node_runtime("[program:x-queue]\ncommand=php artisan queue:work\n"))
        now = datetime.datetime(2026, 11, 6, 18, 0, tzinfo=datetime.timezone.utc)
        base = {"at": "2026-11-06T04:00:00+00:00", "packages": {"composer.lock": 10}, "error": None}
        crit = {"severity": "critica", "kind": "pacchetto", "package": "a/b", "id": "GHSA-1"}
        self.assertEqual(audit.check({**base, "findings": [crit]}, now)[0], "errore")
        build = {**crit, "scope": "build"}
        status, detail, _ = audit.check({**base, "findings": [build]}, now)
        self.assertEqual((status, detail), ("ok", "10 pacchetti, niente di noto; 1 solo nella build (npm)"))
        self.assertEqual(audit.check({**base, "findings": [{**crit, "severity": "alta"}]}, now)[0], "avviso")
        old = {**base, "at": "2026-11-01T04:00:00+00:00", "findings": []}
        self.assertIn("5 giorni fa", audit.check(old, now)[1])
        self.assertEqual(audit.check(None, now)[0], "avviso")


class Security(unittest.TestCase):
    def test_ufw(self):
        text = ("Status: active\nLogging: on (low)\nDefault: deny (incoming), allow (outgoing), disabled (routed)\n"
                "New profiles: skip\n\nTo                         Action      From\n--                         ------      ----\n"
                "22/tcp (OpenSSH)           ALLOW IN    Anywhere\n80,443/tcp (Nginx Full)    ALLOW IN    Anywhere\n")
        fw = security.parse_ufw(text)
        self.assertTrue(fw["active"])
        self.assertEqual(fw["default"], "deny (incoming), allow (outgoing), disabled (routed)")
        self.assertEqual(fw["rules"][1], {"to": "80,443/tcp (Nginx Full)", "action": "ALLOW IN", "from": "Anywhere"})
        self.assertFalse(security.parse_ufw("Status: inactive\n")["active"])

    def test_fail2ban(self):
        text = ("Status for the jail: sshd\n|- Filter\n|  |- Currently failed:\t3\n|  |- Total failed:\t1234\n"
                "`- Actions\n   |- Currently banned:\t2\n   |- Total banned:\t261\n"
                "   `- Banned IP list:\t1.2.3.4 5.6.7.8\n")
        self.assertEqual(security.parse_fail2ban(text), {"failed_now": 3, "failed_total": 1234, "banned_now": 2,
                                                         "banned_total": 261, "banned": ["1.2.3.4", "5.6.7.8"]})

    def test_sshd_and_keys(self):
        ssh = security.parse_sshd("port 22\npermitrootlogin without-password\npasswordauthentication no\nx11forwarding no\n")
        self.assertEqual(ssh, {"port": "22", "permitrootlogin": "without-password", "passwordauthentication": "no"})
        keys = security.parse_keys("3072 SHA256:abc no comment (RSA)\n256 SHA256:def admin@laptop (ED25519)\n")
        self.assertEqual([(k["type"], k["comment"]) for k in keys], [("RSA", "no comment"), ("ED25519", "admin@laptop")])

    def test_logins(self):
        now = datetime.datetime(2026, 11, 6, 18, 0, tzinfo=datetime.timezone.utc)
        text = ("2026-11-06T10:00:00+00:00 h sshd[1]: Accepted publickey for root from 1.2.3.4 port 5 ssh2: ED25519 x\n"
                "2026-11-06T11:00:00+00:00 h sshd[2]: Invalid user admin from 9.9.9.9 port 6\n"
                "2026-11-04T11:00:00+00:00 h sshd[3]: Invalid user old from 9.9.9.9 port 6\n"
                "2026-11-06T12:00:00+00:00 h sshd-session[4]: Accepted publickey for prova from 5.6.7.8 port 7 ssh2\n")
        logins = security.parse_logins(text, now)
        self.assertEqual([(x["user"], x["ip"]) for x in logins["accepted"]], [("prova", "5.6.7.8"), ("root", "1.2.3.4")])
        self.assertEqual(logins["failed_24h"], 1)

    def test_unban_checks_ip(self):
        with self.assertRaises(SrvError):
            security.unban("1.2.3.4; rm -rf /")


class Services(unittest.TestCase):
    def test_parse_show(self):
        info = services.parse_show("ActiveState=active\nSubState=running\nActiveEnterTimestamp=@1730886000\n"
                                   "MemoryCurrent=[not set]\n")
        self.assertEqual(info["SubState"], "running")
        self.assertIsNotNone(services._since(info["ActiveEnterTimestamp"]))
        self.assertIsNone(services._since(""))
        self.assertIsNone(services._memory(info["MemoryCurrent"]))
        self.assertEqual(services._memory("1024"), 1024)

    def test_only_known_services(self):
        from unittest import mock
        fake = {"nginx": {"description": "", "reload": True, "restart": True, "test": None},
                "ssh": {"description": "", "reload": True, "restart": False, "test": None},
                "cron": {"description": "", "reload": False, "restart": True, "test": None}}
        with mock.patch.object(services, "known", return_value=fake):
            for name, action in (("sshd-qualunque", "restart"), ("ssh", "restart"), ("cron", "reload")):
                with self.assertRaises(SrvError):
                    services.act(name, action)


try:
    import textual  # noqa: F401  # solo nel .venv: .venv/bin/python -m unittest
    HAS_TEXTUAL = True
except ImportError:
    HAS_TEXTUAL = False


class SiteWizard(unittest.TestCase):
    def test_site_new_args(self):
        self.assertEqual(ui.site_new_args("a.it", "laravel", "git@github.com:m/p.git"),
                         ["site", "new", "a.it", "--type", "laravel", "--repo", "git@github.com:m/p.git"])
        self.assertEqual(ui.site_new_args("a.it", "laravel", "r", branch="dev", php="8.3", mysql=True, frontend="ssr"),
                         ["site", "new", "a.it", "--type", "laravel", "--repo", "r", "--branch", "dev", "--php", "8.3",
                          "--db", "mysql", "--ssr"])
        self.assertEqual(ui.site_new_args("a.it", "nextjs", "r", port="3005")[-2:], ["--port", "3005"])
        # le opzioni della procedura sono quelle che site new accetta
        a = cli._parser().parse_args(ui.site_new_args("a.it", "static", "r", frontend="npm", webroot="dist"))
        self.assertEqual((a.kind, a.webroot, a.npm), ("static", "dist", True))
        self.assertEqual([k for k, _ in ui.SITE_TYPES], list(cli.TYPES))


@unittest.skipUnless(HAS_TEXTUAL, "Textual non c'è: .venv/bin/python -m unittest")
class Orbiter(unittest.TestCase):
    def test_frames(self):
        from orbitctl import tui
        width, height = tui.ORBIT_SIZE
        visible = 0
        for step in range(tui.ORBIT_STEPS):
            lines = tui.orbiter(step).plain.split("\n")
            self.assertEqual([len(line) for line in lines], [width] * height)
            self.assertIn("█████", lines[height // 2])  # il pianeta resta al centro
            visible += "✦" in tui.orbiter(step).plain
        self.assertGreater(visible, tui.ORBIT_STEPS * 0.8)  # dietro al pianeta sparisce, ma per poco


@unittest.skipUnless(HAS_TEXTUAL, "Textual non c'è: .venv/bin/python -m unittest")
class DashboardApp(unittest.IsolatedAsyncioTestCase):
    """orbit ui con Textual, senza server: fetch e i comandi sono finti."""

    def setUp(self):
        from unittest import mock
        from orbitctl import tui
        self.tui = tui
        domain = list_domains()[0]
        self.domain = domain
        data = {"status": STATUS,
                "sites": [{**Dashboard.INFO, "domain": domain, "programs": []}],
                "db": [{"name": "prova", "size": 262144, "tables": 9, "site": domain, "user": "prova"}],
                "php": [{"version": "8.4", "sites": [domain], "cli": True}],
                "node": {"versions": [], "system": None}, "python": {"uv": None, "versions": []},
                "service": {"services": [{"name": "nginx", "description": "web server", "active": "active",
                                          "sub": "running", "since": None, "memory": 1024, "reload": True,
                                          "restart": True},
                                         {"name": "ssh", "description": "accesso ssh", "active": "active",
                                          "sub": "running", "since": None, "memory": None, "reload": True,
                                          "restart": False}],
                            "workers": [{"name": "prova-queue", "state": "FATAL", "info": "", "site": domain,
                                         "program": "queue"}]},
                "security": {"firewall": {"active": True, "default": "deny (incoming)", "rules": []},
                             "fail2ban": {"failed_now": 0, "failed_total": 5, "banned_now": 1, "banned_total": 9,
                                          "banned": ["9.9.9.9"]},
                             "ssh": {"passwordauthentication": "no", "port": "22"}, "root_keys": [],
                             "deploy_keys": {}, "logins": {"accepted": [], "failed_24h": 3},
                             "updates": {"pending": 2, "security": 0, "last_auto": None, "reboot_required": True,
                                         "reboot_packages": ["linux-image"]}},
                "backup": {"configured": True, "repository": "s3:x", "schedule": "ogni giorno alle 3:30",
                           "keep": {"daily": 7, "weekly": 4, "monthly": 6}, "sites": {}},
                "monitor": {"configured": True, "cron": True, "every_minutes": 5, "last_run": None,
                            "last_error": None, "problems": []},
                "audit": {domain: {"at": "2026-11-06T04:00:00+00:00", "types": ["laravel"], "packages": {},
                                   "error": None, "findings": [
                    {"kind": "pacchetto", "severity": "critica", "ecosystem": "Packagist", "package": "a/b",
                     "version": "1.0", "id": "GHSA-1", "aliases": [], "summary": "brutto", "fixed": ["1.1"],
                     "url": "https://osv.dev/vulnerability/GHSA-1"},
                    {"kind": "pacchetto", "severity": "critica", "ecosystem": "npm", "package": "c", "version": "1",
                     "id": "GHSA-2", "aliases": [], "summary": "solo build", "fixed": [], "scope": "build"}]}},
                "cron": [{"id": "prova:1", "file": "prova", "kind": "sito", "site": domain, "schedule": "* * * * *",
                          "human": "ogni minuto", "user": "prova", "command": "php artisan schedule:run",
                          "next": None, "last": None}],
                "doctor": [{"scope": domain, "name": "https", "status": "errore", "detail": "502", "hint": "guarda i log"},
                           {"scope": "server", "name": "riavvio", "status": "avviso", "detail": "", "hint": ""}]}
        self.git = []  # le modifiche finte del repository
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(ui, "fetch", lambda args: (data[args[0]], None)),
                        mock.patch.object(ui, "git_changes", lambda: list(self.git)),
                        mock.patch.object(ui, "git_log", lambda n=15: []),
                        mock.patch.object(ui, "PREFS", f"{self.tmp.name}/ui.json"),
                        mock.patch.object(ui, "CACHE_DIR", f"{self.tmp.name}/cache")]
        for p in self.patches:
            p.start()
        self.calls = []

        async def stream(app, args, target="output", stdin=None, local=False):
            self.calls.append(args)
            return 0, ([f"{domain}: 2 modifiche"] if args[0] == "plan" else ["ok"])
        self.patches.append(mock.patch.object(tui.OrbitApp, "stream", stream))
        self.patches[-1].start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    async def wait_data(self, app, pilot):
        for _ in range(50):
            await pilot.pause(0.05)
            if app.doctor is not None:
                return

    async def test_mount_and_marks(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            self.assertEqual(len(app.tree_nodes), len(list_domains()) + 11)  # server e 10 cartelle
            self.assertIn("✖", str(app.tree_nodes[("site", self.domain)].label))
            self.assertIn("▲", str(app.tree_nodes[("server", None)].label))
            self.assertIn("Databases (1)", str(app.tree_nodes[("databases", None)].label))
            self.assertEqual(app.current, self.domain)
            self.assertEqual(app.query_one("#checks").row_count, 1)
            self.assertIn("CPU", self.tui.gauges_text(app.status).plain)

    async def test_local_cache(self):
        app = self.tui.OrbitApp()
        self.assertIsNone(app.cached_at)  # prima volta: niente copia locale
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("services", None))
            for _ in range(20):
                await pilot.pause(0.05)
        # la sessione dopo parte con i dati di questa, anche quelli dei pannelli aperti
        again = self.tui.OrbitApp()
        self.assertIsNotNone(again.cached_at)
        self.assertEqual((again.sites, again.doctor, again.services), (app.sites, app.doctor, app.services))
        self.assertEqual(again.fresh, set())
        self.assertIsNone(again.crons)  # mai aperto: non c'è

    async def test_apply_asks_then_applies(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await pilot.press("a")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, self.tui.Confirm)
            await pilot.press("s")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [["plan", self.domain], ["apply", self.domain]])

    async def test_deploy_cancelled(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await pilot.press("d")
            await pilot.pause(0.2)
            await pilot.press("n")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [])

    async def test_server_needs_a_site(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("server", None))
            await pilot.press("p")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [])


    async def test_list_nodes(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            grid = app.query_one("#grid")
            app.select(("databases", None))
            await pilot.pause(0.1)
            self.assertTrue(grid.display)
            self.assertEqual(grid.row_count, 1)
            app.select(("runtimes", None))
            for _ in range(20):
                await pilot.pause(0.05)
            self.assertEqual(grid.row_count, 3)  # PHP 8.4, Node e Python: nessuna
            app.select(("sites", None))
            await pilot.pause(0.1)
            self.assertEqual(grid.row_count, len(list_domains()))
            await pilot.press("p")  # i tasti dei siti non valgono qui
            await pilot.pause(0.1)
            self.assertEqual(self.calls, [])

    async def test_sites_row_opens_site(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("sites", None))
            await pilot.pause(0.1)
            await pilot.press("enter")  # dall'albero alla tabella
            await pilot.press("enter")  # la prima riga: il primo sito
            await pilot.pause(0.2)
            self.assertEqual(app.node, ("site", app.domains[0]))

    async def test_database_drop_needs_name(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("databases", None))
            await pilot.pause(0.1)
            await pilot.press("enter", "enter")  # tabella, poi la riga di "prova"
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, self.tui.Pick)
            await pilot.press("5")  # elimina
            await pilot.pause(0.2)
            await pilot.press(*"sbagliato", "enter")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [])
            await pilot.press("enter", "5")
            await pilot.pause(0.2)
            await pilot.press(*"prova", "enter")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [["db", "drop", self.domain, "--yes"]])

    async def open_row(self, app, pilot, kind):
        app.select((kind, None))
        for _ in range(20):
            await pilot.pause(0.05)
        await pilot.press("enter", "enter")  # tabella, poi la prima riga
        await pilot.pause(0.2)

    async def test_services(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await self.open_row(app, pilot, "services")
            self.assertIn("▣ Services (3) ✖", str(app.tree_nodes[("services", None)].label))  # il worker è FATAL
            self.assertIsInstance(app.screen, self.tui.Pick)
            await pilot.press("1")  # nginx: reload
            await pilot.pause(0.2)
            await pilot.press("s")
            await pilot.pause(0.3)
            self.assertEqual(self.calls, [["service", "reload", "nginx"]])

    async def test_cron_run(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await self.open_row(app, pilot, "cronjobs")
            await pilot.press("1")  # esegui adesso
            await pilot.pause(0.2)
            await pilot.press("s")
            await pilot.pause(0.3)
            self.assertEqual(self.calls, [["cron", "run", "prova:1"]])

    async def test_commit_from_changes(self):
        path = f"sites/{self.domain}/cron"
        self.git = [{"code": " M", "status": "modificato", "path": path}]
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("changes", None))
            await pilot.pause(0.1)
            self.assertIn("Changes (1)", str(app.tree_nodes[("changes", None)].label))
            await pilot.press("a")  # apply con modifiche non in commit: no
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [])
            await pilot.press("g")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, self.tui.Ask)
            await pilot.press("enter")  # il messaggio proposto
            await pilot.pause(0.2)
            await pilot.press("s")  # conferma il commit
            await pilot.pause(0.3)
            await pilot.press("n")  # niente plan e apply adesso
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [["git", "add", "--", path],
                                          ["git", "commit", "-m", f"config: {self.domain}", "--", path]])
            self.assertIn(self.domain, app.pending)

    async def test_new_site_wizard(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("sites", None))
            await pilot.pause(0.1)

            async def answer(*keys):
                await pilot.press(*keys)
                await pilot.pause(0.15)

            await answer("plus")
            self.assertIsInstance(app.screen, self.tui.Ask)
            await answer(*"prova-ui.it", "enter")
            self.assertIsInstance(app.screen, self.tui.Pick)
            await answer("down", "down", "enter")  # static
            await answer(*"git@github.com:m/p.git", "enter")
            await answer("enter")  # branch: main
            await answer("down", "enter")  # npm ci e npm run build
            await answer(*"dist", "enter")  # WEBROOT
            await answer("s")  # crea sites/prova-ui.it/
            await answer("s")  # commit
            await answer("s")  # site create
            self.assertIsInstance(app.screen, self.tui.Confirm)  # static: il deploy subito
            await answer("n")
            path = "sites/prova-ui.it"
            self.assertEqual(self.calls, [
                ["site", "new", "prova-ui.it", "--type", "static", "--repo", "git@github.com:m/p.git",
                 "--webroot", "dist", "--npm"],
                ["git", "add", "--", path], ["git", "commit", "-m", "feat: prova-ui.it", "--", path],
                ["site", "create", "prova-ui.it"]])

    async def test_new_site_cancelled(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("sites", None))
            await pilot.pause(0.1)
            await pilot.press("plus")
            await pilot.pause(0.15)
            await pilot.press(*self.domain, "enter")  # c'è già
            await pilot.pause(0.15)
            self.assertIs(app.screen, app.screen_stack[0])
            await pilot.press("plus")
            await pilot.pause(0.15)
            await pilot.press(*"altro.it", "enter")
            await pilot.pause(0.15)
            await pilot.press("escape")  # niente tipo: annullato
            await pilot.pause(0.15)
            self.assertIs(app.screen, app.screen_stack[0])
            self.assertEqual(self.calls, [])

    async def test_site_keys_hidden_on_changes(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("changes", None))
            await pilot.pause(0.1)
            await pilot.press("d", "l", "e")  # deploy, log, .env: solo sui siti
            await pilot.pause(0.2)
            self.assertIs(app.screen, app.screen_stack[0])
            self.assertEqual(self.calls, [])

    async def test_security_unban_and_reboot(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("security", None))
            for _ in range(20):
                await pilot.pause(0.05)
            self.assertIn("▲", str(app.tree_nodes[("security", None)].label))  # riavvio richiesto
            grid = app.query_one("#grid")
            keys = [k.value for k in grid.rows]
            grid.focus()
            grid.move_cursor(row=keys.index("ban:9.9.9.9"))
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press("s")
            await pilot.pause(0.3)
            grid.move_cursor(row=keys.index("reboot"))
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press(*"no", "enter")  # niente riavvio senza la parola giusta
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [["security", "unban", "9.9.9.9"]])
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press(*"riavvia", "enter")
            await pilot.pause(0.3)
            self.assertEqual(self.calls[-1], ["reboot", "--yes"])

    async def test_settings_theme_saved(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("settings", None))
            for _ in range(20):
                await pilot.pause(0.05)
            grid = app.query_one("#grid")
            keys = [k.value for k in grid.rows]
            grid.focus()
            grid.move_cursor(row=keys.index("theme:tema"))
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press("1")
            await pilot.pause(0.2)
            chosen = sorted(app.available_themes)[0]
            self.assertEqual(app.theme, chosen)
            self.assertEqual(ui.prefs()["theme"], chosen)

    async def test_audit_node(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await self.open_row(app, pilot, "audit")
            self.assertIn("Audit (1)", str(app.tree_nodes[("audit", None)].label))  # la build non conta
            self.assertEqual(app.query_one("#grid").row_count, 2)
            self.assertIsInstance(app.screen, self.tui.Pick)
            await pilot.press("3")  # controlla di nuovo questo sito
            await pilot.pause(0.3)
            self.assertEqual(self.calls, [["audit", "run", self.domain]])



class Opcache(unittest.TestCase):
    STATUS = {"status": {
        "opcache_enabled": True,
        "memory_usage": {"used_memory": 120 * 2**20, "free_memory": 7 * 2**20, "wasted_memory": 2**20},
        "interned_strings_usage": {"buffer_size": 8 * 2**20, "used_memory": 8 * 2**20 - 8},
        "opcache_statistics": {"num_cached_scripts": 4287, "num_cached_keys": 8260, "max_cached_keys": 16229,
                               "hits": 921, "misses": 79, "oom_restarts": 0, "hash_restarts": 0,
                               "start_time": 1793982901}},
        "directives": {"opcache.validate_timestamps": True, "opcache.revalidate_freq": 2}}

    def test_summary_and_problems(self):
        s = opcache.summary(self.STATUS)
        self.assertEqual((s["hit_rate"], s["scripts"], s["validate_timestamps"]), (92.1, 4287, True))
        self.assertEqual(opcache.problems(s), ["memoria quasi piena", "buffer delle stringhe quasi pieno"])
        self.assertIn("memoria 120/128 MB", opcache.describe(s))
        self.assertIsNone(opcache.summary({"status": False, "directives": None}))
        roomy = opcache.summary({**self.STATUS, "status": {**self.STATUS["status"], "memory_usage": {
            "used_memory": 2**20, "free_memory": 255 * 2**20, "wasted_memory": 0},
            "interned_strings_usage": {"buffer_size": 32 * 2**20, "used_memory": 2**20}}})
        self.assertEqual(opcache.problems(roomy), [])

    def test_pair_lengths(self):
        self.assertEqual(opcache._pair("A", "b")[:2], bytes([1, 1]))
        long = opcache._pair("A", "x" * 200)
        self.assertEqual(long[1:5], (200 | 0x80000000).to_bytes(4, "big"))

    def test_fastcgi_roundtrip(self):
        import socket
        import struct
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/fpm.sock"
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(path)
            server.listen(1)
            got = {}

            def fpm():
                conn, _ = server.accept()
                data = b""
                while not data.endswith(opcache._record(opcache._STDIN)):
                    data += conn.recv(4096)
                got["request"] = data
                body = b"Content-Type: application/json\r\n\r\n" + json.dumps(self.STATUS).encode()
                for i in range(0, len(body), 100):  # a pezzi, con padding
                    part = body[i:i + 100]
                    conn.sendall(struct.pack("!BBHHBx", 1, opcache._STDOUT, 1, len(part), 3) + part + b"\0\0\0")
                conn.sendall(opcache._record(opcache._END, b"\0" * 8))
                conn.close()

            t = threading.Thread(target=fpm)
            t.start()
            out = opcache.fastcgi(path, "/usr/local/lib/orbit/opcache-status.php")
            t.join()
            server.close()
        self.assertEqual(json.loads(out), self.STATUS)
        self.assertIn(b"SCRIPT_FILENAME/usr/local/lib/orbit/opcache-status.php", got["request"])
