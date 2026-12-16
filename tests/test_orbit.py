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

from orbitctl import audit, backup, cli, crons, db, dns, envfile, monitor, old, old_inspect, opcache, ops, postgres, redis, release, remote, resources, runtimes, security, services, ui  # noqa: E402
from orbitctl import site as sitecmd  # noqa: E402
from orbitctl.config import ENGINE, PROJECT, Site, SrvError, list_domains, load_site, parse_env  # noqa: E402
from orbitctl.render import render  # noqa: E402
from orbitctl.resources import Absent, authorized_keys, site_files  # noqa: E402

VARS = ("DOMAIN", "ALIASES", "SITE_USER", "PHP", "BRANCH", "UPLOAD_MAX", "DOCROOT", "PORT", "TYPE_NAME")


class ParseEnv(unittest.TestCase):
    def test_values(self):
        env = parse_env('A=1\n# comment\n\nB="two words"\nexport C=\'x\'\nD=value # note\nE=\n', "t")
        self.assertEqual(env, {"A": "1", "B": "two words", "C": "x", "D": "value", "E": ""})

    def test_invalid_line(self):
        with self.assertRaises(SrvError):
            parse_env("not valid\n", "t")


class Render(unittest.TestCase):
    def test_only_known_variables(self):
        text = "server_name ${DOMAIN} $DOMAIN; return 301 https://${DOMAIN}$request_uri; ${HOME} $DOMAINX"
        out = render(text, {"DOMAIN": "a.test"})
        self.assertEqual(out, "server_name a.test a.test; return 301 https://a.test$request_uri; ${HOME} $DOMAINX")

    @unittest.skipUnless(shutil.which("envsubst"), "envsubst not installed")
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
            deep = os.path.join(tmp, "sites", "a.test")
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
            f.write("# mine\n")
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
        for line in authorized_keys("test").splitlines():
            self.assertTrue(line.startswith('restrict,command="/opt/deploy/test.sh" ssh-'), line)

    def test_unknown_site(self):
        with self.assertRaises(SrvError):
            load_site("missing.test")


class EnvValue(unittest.TestCase):
    def test_format(self):
        self.assertEqual(ops.format_env_value("abc-123_./:@"), "abc-123_./:@")
        self.assertEqual(ops.format_env_value("two words"), "'two words'")
        self.assertEqual(ops.format_env_value("p$ss#1"), "'p$ss#1'")
        self.assertEqual(ops.format_env_value(""), "")
        with self.assertRaises(SrvError):
            ops.format_env_value("it's")


class EnvFile(unittest.TestCase):
    def test_diff_names_only(self):
        old_env = "APP_NAME=x\nMAIL_HOST=a\nOLD=1\n"
        diff = ops.env_diff(old_env, "APP_NAME=x\nMAIL_HOST=b\nNEW=2\n")
        self.assertEqual((diff["added"], diff["removed"], diff["changed"], diff["other"]),
                         (["NEW"], ["OLD"], ["MAIL_HOST"], False))
        self.assertTrue(ops.env_diff(old_env, "# note\n" + old_env)["other"])
        self.assertFalse(any(ops.env_diff(old_env, old_env).values()))

    def test_archive_fingerprint(self):
        data, fingerprint = remote._archive()
        self.assertEqual(remote._archive()[1], fingerprint)  # same files, same fingerprint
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
            remote.ship(server)  # already there: nothing shipped
            run.assert_not_called()
        with unittest.mock.patch.object(remote, "_archive", return_value=(data, fingerprint)), \
                unittest.mock.patch.object(remote, "remote_fingerprint", return_value="other"), \
                unittest.mock.patch.object(remote.subprocess, "run", return_value=unittest.mock.Mock(returncode=0)) as run:
            remote.ship(server)
            self.assertEqual(run.call_args.kwargs["input"][:2], b"\x1f\x8b")  # the gzip archive

    def test_not_shipped_nor_committed(self):
        self.assertFalse(remote.shipped("sites/example.com/.env"))
        self.assertFalse(remote.shipped("sites/example.com/.env.pulled"))
        self.assertTrue(remote.shipped("sites/example.com/site.env"))
        for path in envfile.paths("example.com"):
            self.assertTrue(envfile._ignored(path), path)

    def test_first_env_of_a_new_site(self):
        site = load_site("example.com")
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(Site, "app", new_callable=unittest.mock.PropertyMock, return_value=tmp), \
                unittest.mock.patch.object(ops, "_write_env") as write:
            diff = ops.env_write(site, b"APP_KEY=x\nAPP_URL=https://example.com\n", None, check=True)
            self.assertEqual(diff["added"], ["APP_KEY", "APP_URL"])
            write.assert_not_called()  # --check writes nothing
            ops.env_write(site, b"APP_KEY=x\n", None, check=False)
            self.assertEqual(write.call_args.args[1], f"{tmp}/.env")
            with open(f"{tmp}/.env", "w") as f:
                f.write("APP_KEY=old\n")
            with self.assertRaises(SrvError):  # never over a .env the server already has
                ops.env_write(site, b"APP_KEY=x\n", None, check=True)
        with unittest.mock.patch.object(Site, "app", new_callable=unittest.mock.PropertyMock, return_value="/nowhere/x"):
            with self.assertRaises(SrvError):  # the site is not created yet
                ops.env_write(site, b"APP_KEY=x\n", None, check=True)

    def test_env_copy_to_a_new_site(self):
        source, target = load_site("example.com"), load_site("example.org")
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b, \
                unittest.mock.patch.object(Site, "app", new=property(lambda s: {"example.com": a, "example.org": b}[s.domain])), \
                unittest.mock.patch.object(ops, "_write_env", side_effect=lambda site, path, lines: open(path, "w").write("".join(lines))):
            with open(f"{a}/.env", "w") as f:
                f.write("APP_KEY=base64:secret\nAPP_URL=https://example.com\n# shared\nSDI_TOKEN=tok\nDB_PASSWORD=pw")
            done = ops.env_copy(source, target, ["APP_KEY", "APP_URL", "DB_PASSWORD", "OPENROUTER_KEY"])
            self.assertEqual(done, {"copied": ["SDI_TOKEN"], "emptied": ["APP_KEY", "APP_URL", "DB_PASSWORD"],
                                    "absent": ["OPENROUTER_KEY"]})
            with open(f"{b}/.env") as f:
                self.assertEqual(f.read(), "APP_KEY=\nAPP_URL=\n# shared\nSDI_TOKEN=tok\nDB_PASSWORD=\n")
            with self.assertRaises(SrvError):  # never over a .env the target already has
                ops.env_copy(source, target, [])
            with self.assertRaises(SrvError):
                ops.env_copy(source, source, [])
            os.remove(f"{b}/.env")
            with open(f"{a}/.env", "w") as f:
                f.write('APP_KEY="multi\nline"\n')
            with self.assertRaises(SrvError):  # emptying half a value would break the .env
                ops.env_copy(source, target, ["APP_KEY"])

    def test_push_without_a_pull_asks_for_the_first_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, envfile.SITES = envfile.SITES, tmp
            try:
                os.makedirs(f"{tmp}/x.test")
                local, _ = envfile.paths("x.test")
                envfile._write_private(local, b"A=1\n")
                with unittest.mock.patch.object(envfile, "load_server", return_value={}), \
                        unittest.mock.patch.object(envfile.remote, "ship"), \
                        unittest.mock.patch.object(envfile.remote, "capture",
                                                   return_value=json.dumps({"added": [], "removed": [], "changed": [], "other": False})) as capture:
                    envfile.push("x.test", yes=True, remove=False)
                self.assertEqual(capture.call_args.args[1], ["env", "write", "x.test", "--new", "--check"])
            finally:
                envfile.SITES = saved

    def test_pull_keeps_local_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, envfile.SITES = envfile.SITES, tmp
            try:
                os.makedirs(f"{tmp}/x.test")
                local, base = envfile.paths("x.test")
                envfile._write_private(local, b"A=1\n")
                envfile._write_private(base, (ops.env_hash(b"A=1\n") + "\n").encode())
                self.assertFalse(envfile.modified("x.test"))
                self.assertEqual(os.stat(local).st_mode & 0o777, 0o600)
                envfile._write_private(local, b"A=2\n")
                self.assertTrue(envfile.modified("x.test"))
                with self.assertRaises(SrvError):
                    envfile.pull("x.test", force=False)
            finally:
                envfile.SITES = saved


class SiteUser(unittest.TestCase):
    """A removed site's private group survives userdel (www-data is in it): create must not trip on it."""

    def _useradd(self, group_left: bool) -> list[str]:
        site = load_site("example.com")
        with unittest.mock.patch.object(ops.pwd, "getpwnam", side_effect=KeyError), \
                unittest.mock.patch.object(ops, "_group_exists", return_value=group_left), \
                unittest.mock.patch.object(ops, "read", return_value="ssh-ed25519 AAAA"), \
                unittest.mock.patch.object(ops, "_run") as run:
            ops.site_prepare(site)
        return run.call_args_list[0].args[0]

    def test_a_leftover_group_is_reused(self):
        self.assertIn("--gid", self._useradd(group_left=True))
        self.assertNotIn("--gid", self._useradd(group_left=False))


class EnvHint(unittest.TestCase):
    def test_laravel_with_workers_asks_for_a_restart_too(self):
        site = load_site("example.com")
        with unittest.mock.patch.object(Site, "file", side_effect=lambda name: "x" if name == "supervisor.conf" else None):
            self.assertIn("orbit restart example.com", site.env_hint())
        with unittest.mock.patch.object(Site, "file", return_value=None):
            self.assertNotIn("orbit restart", site.env_hint())


class Release(unittest.TestCase):
    """orbit deploy --repo: the sites of one repository, in order, stopping at the first failure."""

    def test_repo_matches_url_owner_name_or_name(self):
        for repo in ("git@github.com:me/typofly.git", "https://github.com/me/typofly.git", "ssh://git@host/me/typofly"):
            for wanted in ("typofly", "me/typofly", "me/typofly.git", repo):
                self.assertTrue(release.repo_matches(repo, wanted), (repo, wanted))
        self.assertFalse(release.repo_matches("git@github.com:me/typofly-site.git", "typofly"))
        self.assertFalse(release.repo_matches("git@github.com:other/typofly.git", "me/typofly"))

    def test_sites_of_a_repo_and_branch(self):
        self.assertEqual(release.sites("shop", "main", []), ["shop.example.net"])
        self.assertEqual(release.sites("example/shop", "staging", []), ["staging.shop.example.net"])
        with self.assertRaises(SrvError):
            release.sites("nothing", "main", [])
        with self.assertRaises(SrvError):  # --first must be one of them
            release.sites("shop", "main", ["example.com"])

    def test_first_sites_lead(self):
        fake = {d: unittest.mock.Mock(repo="git@github.com:me/app.git", branch="main") for d in ("a.test", "b.test", "c.test")}
        with unittest.mock.patch.object(release, "list_domains", return_value=sorted(fake)), \
                unittest.mock.patch.object(release, "load_site", side_effect=fake.__getitem__):
            self.assertEqual(release.sites("app", "main", ["c.test"]), ["c.test", "a.test", "b.test"])

    def test_stops_at_the_first_failure(self):
        domains = ["gs.test", "a.test", "b.test"]
        deployed = []

        def deploy(domain):
            deployed.append(domain)
            return 0

        done = release.run(domains, "/login", deploy, status=lambda url: 200)
        self.assertEqual(done, {"updated": domains, "failed": None, "reason": None, "not_reached": []})

        deployed.clear()
        done = release.run(domains, "/login", lambda d: deploy(d) if d != "a.test" else 1, status=lambda url: 200)
        self.assertEqual((done["updated"], done["failed"], done["not_reached"]), (["gs.test"], "a.test", ["b.test"]))
        self.assertEqual(deployed, ["gs.test"])  # b.test never deployed

        done = release.run(domains, "/login", deploy, status=lambda url: 500 if url.startswith("https://gs.test") else 200)
        self.assertEqual((done["updated"], done["failed"], done["not_reached"]), ([], "gs.test", ["a.test", "b.test"]))
        self.assertIn("/login answered 500", done["reason"])
        done = release.run(["gs.test"], "/", deploy, status=lambda url: "timed out")
        self.assertEqual(done["failed"], "gs.test")

    def test_site_or_repo_not_both(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["deploy"]), 1)
            self.assertEqual(cli.main(["deploy", "example.com", "--repo", "blog"]), 1)


class FakeOvh:
    """The OVH API in memory: zones, records, and the calls received."""

    def __init__(self):
        self.calls = []
        self.records = {1: {"id": 1, "zone": "x.test", "subDomain": "", "fieldType": "A", "target": "1.1.1.1", "ttl": 0},
                        2: {"id": 2, "zone": "x.test", "subDomain": "www", "fieldType": "CNAME", "target": "x.test.", "ttl": 0},
                        3: {"id": 3, "zone": "x.test", "subDomain": "", "fieldType": "MX", "target": "mx.ovh.net.", "ttl": 0}}

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        method = "GET" if isinstance(req, str) else req.get_method()
        path = url.split("/1.0", 1)[1]
        self.calls.append((method, path, None if isinstance(req, str) or req.data is None else json.loads(req.data)))
        if path == "/auth/time":
            body = str(int(time.time()))
        elif path == "/domain/zone":
            body = json.dumps(["x.test", "other.test"])
        elif method == "GET" and path.split("?")[0] == "/domain/zone/x.test/record":
            q = urllib.parse.parse_qs(path.partition("?")[2], keep_blank_values=True)
            body = json.dumps([i for i, r in self.records.items()
                               if r["subDomain"] == q.get("subDomain", [r["subDomain"]])[0]
                               and r["fieldType"] == q.get("fieldType", [r["fieldType"]])[0]])
        elif path.startswith("/domain/zone/x.test/record/"):
            body = json.dumps(self.records[int(path.rsplit("/", 1)[1])])
        elif method == "POST" and path == "/domain/zone/x.test/record":
            rid = max(self.records) + 1
            self.records[rid] = {"id": rid, "zone": "x.test", "ttl": 0, **self.calls[-1][2]}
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
        site = dataclasses.replace(site, domain="x.test", aliases="www.x.test shop.y.test")
        recs = dns.records(dns.OvhProvider(self.KEYS, urlopen=fake), site)
        self.assertEqual([(r["name"], r.get("type")) for r in recs],
                         [("x.test", "A"), ("www.x.test", "CNAME"), ("shop.y.test", None)])
        changes, problems = dns.plan(recs, "1.1.1.1", "2.2.2.2")
        self.assertEqual([r["id"] for r in changes], [1])
        self.assertEqual(len(problems), 1)
        self.assertIn("shop.y.test", problems[0])
        recs.append({"name": "x.test", "zone": "x.test", "id": 9, "type": "AAAA", "target": "::1", "ttl": 0})
        self.assertTrue(any("AAAA" in p for p in dns.plan(recs, "1.1.1.1", "2.2.2.2")[1]))

    def test_apply_puts_and_refreshes(self):
        fake = FakeOvh()
        provider = dns.OvhProvider(self.KEYS, urlopen=fake)
        dns._apply(provider, [{"zone": "x.test", "id": 1}], lambda r: {"target": "2.2.2.2"})
        self.assertIn(("PUT", "/domain/zone/x.test/record/1", {"target": "2.2.2.2"}), fake.calls)
        self.assertEqual(fake.calls[-1][:2], ("POST", "/domain/zone/x.test/refresh"))

    def test_provider_name(self):
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(dns, "CONFIG_DIR", tmp):
            with unittest.mock.patch.object(dns, "load_server", return_value={"HOST": "h"}):
                with self.assertRaises(SrvError):
                    dns.provider_name()  # no DNS_PROVIDER, no keys
                self.assertFalse(dns.configured())
                open(dns.config_path("ovh"), "w").close()
                self.assertEqual(dns.provider_name(), "ovh")  # the only one with keys
                self.assertTrue(dns.configured())
            with unittest.mock.patch.object(dns, "load_server", return_value={"HOST": "h", "DNS_PROVIDER": "nope"}):
                with self.assertRaises(SrvError):
                    dns.provider_name()


class OvhCrud(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOvh()
        self.addCleanup(setattr, dns, "_provider", dns._provider)
        dns._provider = lambda: dns.OvhProvider(OvhDns.KEYS, urlopen=self.fake)

    def test_value(self):
        self.assertEqual(dns.value("cname", "x.test"), ("CNAME", "x.test."))
        self.assertEqual(dns.value("TXT", "v=spf1 -all"), ("TXT", "v=spf1 -all"))
        for ftype, target in (("A", "::1"), ("AAAA", "198.51.100.4"), ("A", "x.test"), ("BOH", "x")):
            with self.assertRaises(SrvError):
                dns.value(ftype, target)

    def test_list_add_set_rm(self):
        self.assertEqual([r["type"] for r in dns.zone_list("x.test")], ["A", "MX", "CNAME"])
        with contextlib.redirect_stdout(io.StringIO()):
            dns.add("blog.x.test", "cname", "x.test", None, yes=True)
            self.assertEqual(self.fake.records[4]["target"], "x.test.")
            dns.add("blog.x.test", "CNAME", "x.test.", None, yes=True)  # already there: nothing
            self.assertEqual(len(self.fake.records), 4)
            dns.set_record("x.test", "A", "2.2.2.2", 300, None, yes=True)
            self.assertIn(("PUT", "/domain/zone/x.test/record/1", {"target": "2.2.2.2", "ttl": 300}), self.fake.calls)
            dns.rm("www.x.test", "CNAME", None, None, yes=True)
        self.assertIn(("DELETE", "/domain/zone/x.test/record/2", None), self.fake.calls)
        self.assertEqual(self.fake.calls[-1][:2], ("POST", "/domain/zone/x.test/refresh"))
        with self.assertRaises(SrvError):
            dns.set_record("new.x.test", "A", "2.2.2.2", None, None, yes=True)

    def test_rm_ambiguous(self):
        self.fake.records[5] = {"id": 5, "zone": "x.test", "subDomain": "", "fieldType": "TXT", "target": "a", "ttl": 0}
        self.fake.records[6] = {"id": 6, "zone": "x.test", "subDomain": "", "fieldType": "TXT", "target": '"b"', "ttl": 0}
        with self.assertRaises(SrvError):
            dns.rm("x.test", "TXT", None, None, yes=True)
        with contextlib.redirect_stdout(io.StringIO()):
            dns.rm("x.test", "TXT", "b", None, yes=True)
        self.assertIn(("DELETE", "/domain/zone/x.test/record/6", None), self.fake.calls)


class Dns(unittest.TestCase):
    def test_mismatches(self):
        records = {"a.test": ["203.0.113.10"], "www.a.test": ["198.51.100.7"],
                   "v6.a.test": ["203.0.113.10", "2a01::1"], "ok6.a.test": ["203.0.113.10", "2a01::2"]}

        def resolve(name, port):
            if name not in records:
                raise ops.socket.gaierror(name)
            return [(None, None, None, "", (ip, 0)) for ip in records[name]]

        wrong = ops.dns_mismatches(["a.test", "www.a.test", "v6.a.test", "ok6.a.test", "new.a.test"],
                                   {"203.0.113.10", "2a01::2"}, resolve)
        self.assertEqual(wrong, {"www.a.test": ["198.51.100.7"], "v6.a.test": ["203.0.113.10", "2a01::1"], "new.a.test": []})


OLD_STAGING = {
    "domain": "staging.example.test", "user": "staging-kjhue", "app": "/home/staging-kjhue/staging.example.test",
    "php": "8.4", "programs": [
        {"name": "worker-1", "numprocs": 1, "command": '/usr/bin/php /home/staging-kjhue/staging.example.test/artisan '
                                                       'queue:work database --queue="default"'},
        {"name": "worker-2", "numprocs": 2, "command": "/usr/bin/php8.4 /home/staging-kjhue/staging.example.test/artisan "
                                                       "queue:work --queue=mail,sdi"},
        {"name": "worker-3", "numprocs": 1, "command": "node /home/staging-kjhue/staging.example.test/bootstrap/ssr/app.js"},
    ],
    "cron": ["* * * * * staging-kjhue cd /home/staging-kjhue/staging.example.test && php8.4 artisan schedule:run "
             ">> /home/staging-kjhue/cron.log 2>&1"],
}


class Old(unittest.TestCase):
    def test_clean_repo(self):
        self.assertEqual(old_inspect.clean_repo("https://gho_segreto@github.com/example/site.git"),
                         "git@github.com:example/site.git")
        self.assertEqual(old_inspect.clean_repo("https://user:password@github.com/example/site"),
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
            args = old.export_command({"app": app}, False, None, ("pipeline/.env", "pipeline/data", "missing"),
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
        conf = ("server {\n    root /home/ploi/x.test/public;\n    include /etc/nginx/ploi/x.test/server/*;\n"
                "    fastcgi_pass unix:/run/php/php8.3-fpm-ploi.sock;\n    fastcgi_read_timeout 300s;\n"
                "    add_header X-Robots-Tag \"noindex\" always;\n    location /api { return 404; }\n}\n")
        extra = old_inspect.nginx_extra(conf, "x.test", "ploi", "8.3")
        self.assertEqual(extra, ["fastcgi_read_timeout 300s;", 'add_header X-Robots-Tag "noindex" always;',
                                 "location /api { return 404; }"])
        text, notes = old.nginx_extra_conf({"nginx_extra": extra, "nginx_includes": ["/etc/nginx/ploi/x.test/server/c"]})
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
                self.assertEqual(r.check(), ["to remove"])
                r.apply()
            self.assertEqual(os.listdir(tmp), [])
            for r, snap in reversed(snaps):
                r.restore(snap)
            self.assertEqual(os.readlink(f"{certs}/fullchain.pem"), "/etc/ssl/a.pem")
            with open(f"{tmp}/pool.conf") as f:
                self.assertEqual(f.read(), "[pool]\n")


class SiteNew(unittest.TestCase):
    DOMAIN = "test-srv.test"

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
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", ssr=True)
        self.assertEqual(r["files"], ["deploy.sh", "site.env", "supervisor.conf"])
        site = load_site(self.DOMAIN)
        self.assertEqual((site.user, site.php, site.aliases), ("test-srv", "8.4", "www.test-srv.test"))
        files = site_files(site)
        self.assertIn("npm run build:ssr", files["deploy"])
        self.assertNotIn("npm run build\n", files["deploy"])
        self.assertIn("touch database/database.sqlite", files["deploy"])
        self.assertNotIn("storage:link", files["deploy"])
        self.assertIn("[program:test-srv-ssr]", files["supervisor"])
        self.assertIn("command=/home/test-srv/bin/node /home/test-srv/test-srv.test/bootstrap/ssr/app.js", files["supervisor"])
        self.assertEqual(site.node, sitecmd.DEFAULT_NODE)
        self.assertIn('export PATH="$HOME/bin:$PATH"', files["deploy"])
        with self.assertRaises(SrvError):
            sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git")

    def test_node_python_values(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git")
        path = os.path.join(load_site(self.DOMAIN).dir, "site.env")
        self.assertEqual(load_site(self.DOMAIN).node, "")  # without npm or SSR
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
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git")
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
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", ssr=True)
        site = load_site(self.DOMAIN)
        self.assertIsNotNone(site_files(site)["supervisor"])
        with open(os.path.join(site.dir, "site.env"), "a") as f:
            f.write("WORKERS=off\n")
        site = load_site(self.DOMAIN)
        self.assertFalse(site.workers)
        self.assertIsNone(site_files(site)["supervisor"])
        with open(os.path.join(site.dir, "site.env"), "a") as f:
            f.write("WORKERS=maybe\n")
        with self.assertRaises(SrvError):
            load_site(self.DOMAIN)

    def test_migrate_paths(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git")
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
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", ssr=True)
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
        self.assertEqual(site.redis_socket, "/home/test-srv/.redis/redis.sock")
        self.assertIn("port 0\n", files["redis"])
        self.assertIn("unixsocket /home/test-srv/.redis/redis.sock\n", files["redis"])
        self.assertIn("maxmemory 128mb\n", files["redis"])
        self.assertIn("maxmemory-policy volatile-lru\n", files["redis"])
        self.assertNotIn("${", files["redis"])
        # Redis at the top, before the workers, and the workers stay
        sup = files["supervisor"]
        self.assertLess(sup.index("[program:test-srv-redis]"), sup.index("[program:test-srv-ssr]"))
        self.assertIn("command=/usr/bin/redis-server /etc/srv/redis/test-srv.conf\nuser=test-srv\n",
                      sup.replace("directory=/home/test-srv/.redis\n", ""))
        # WORKERS=off turns off the workers, not Redis
        with open(path, "w") as f:
            f.write(base + "REDIS=on\nREDIS_MEMORY=1gb\nWORKERS=off\n")
        files = site_files(load_site(self.DOMAIN))
        self.assertIn("[program:test-srv-redis]", files["supervisor"])
        self.assertNotIn("-ssr]", files["supervisor"])
        self.assertIn("maxmemory 1gb\n", files["redis"])
        for bad in ("REDIS=1", "REDIS=yes", "REDIS=on\nREDIS_MEMORY=128", "REDIS=on\nREDIS_MEMORY=0mb"):
            with open(path, "w") as f:
                f.write(base + bad + "\n")
            with self.assertRaises(SrvError, msg=bad):
                load_site(self.DOMAIN)

    def test_new_storage_link(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", storage_link=True)
        self.assertIn("php8.4 artisan storage:link\n", site_files(load_site(self.DOMAIN))["deploy"])

    def test_new_mysql(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", db="mysql")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.db, site.db_name), ("mysql", "test_srv"))
        self.assertNotIn("database.sqlite", site_files(site)["deploy"])
        env = db.env_values(site, "secret")
        self.assertEqual((env["DB_DATABASE"], env["DB_USERNAME"], env["DB_HOST"]), ("test_srv", "test-srv", "127.0.0.1"))

    def test_db_pgsql(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", db="pgsql")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.db, site.db_name, site.db_label), ("pgsql", "test_srv", "PostgreSQL"))
        self.assertNotIn("database.sqlite", site_files(site)["deploy"])
        self.assertIs(db._pg(site), postgres)
        env = postgres.env_values(site, "secret")
        self.assertEqual((env["DB_CONNECTION"], env["DB_PORT"], env["DB_DATABASE"], env["DB_USERNAME"]),
                         ("pgsql", "5432", "test_srv", "test-srv"))
        self.assertEqual(postgres.pgpass_line(site, "pw"), "127.0.0.1:5432:test_srv:test-srv:pw\n")
        self.assertEqual(postgres.ident("test-srv"), '"test-srv"')
        self.assertEqual(postgres.ident('a"b'), '"a""b"')
        self.assertEqual(postgres.create_database_sql(site),
                         'create database "test_srv" owner "test-srv" encoding \'UTF8\' template template0')
        with self.assertRaises(SrvError):
            sitecmd.new("other.test", repo="git@github.com:example/test.git", db="postgres")

    def test_db_config(self):
        path = os.path.join(PROJECT, "sites", self.DOMAIN)
        os.makedirs(path)
        base = "DOMAIN=test-srv.test\nSITE_USER=test-srv\nPHP=8.4\nREPO=git@github.com:m/p.git\nBRANCH=main\nCERT_EMAIL=a@b.test\n"
        for extra, expected in (("", ("", "")), ("DB=mysql\n", ("mysql", "test_srv")),
                                ("DB=mysql\nDB_NAME=vecchio_nome\n", ("mysql", "vecchio_nome")),
                                ("DB=pgsql\n", ("pgsql", "test_srv"))):
            with open(f"{path}/site.env", "w") as f:
                f.write(base + extra)
            site = load_site(self.DOMAIN)
            self.assertEqual((site.db, site.db_name), expected)
        with open(f"{path}/site.env", "w") as f:
            f.write(base + "DB=pgsql\nDB_LOCALE=de\n")
        site = load_site(self.DOMAIN)
        self.assertEqual(site.db_locale, "de")
        self.assertTrue(postgres.create_database_sql(site).endswith(" template template0 locale_provider icu icu_locale 'de'"))
        for bad in ("DB=postgres\n", "DB=mysql\nDB_NAME=with-dash\n", "DB=pgsql\nDB_NAME=Upper\n",
                    "DB=mysql\nDB_LOCALE=de\n", "DB_LOCALE=de\n", "DB=pgsql\nDB_LOCALE=de';drop\n"):
            with open(f"{path}/site.env", "w") as f:
                f.write(base + bad)
            with self.assertRaises(SrvError):
                load_site(self.DOMAIN)

    def test_type_static(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", kind="static")
        self.assertEqual(r["files"], ["deploy.sh", "site.env"])
        with open(os.path.join(PROJECT, "sites", self.DOMAIN, "site.env")) as f:
            env = f.read()
        self.assertIn("TYPE=static\n", env)
        self.assertNotIn("PHP", env)
        site = load_site(self.DOMAIN)
        self.assertEqual((site.type, site.php, site.uses_php), ("static", "", False))
        files = site_files(site)
        self.assertIsNone(files["pool"])
        self.assertIn("# static site.", files["nginx"])
        self.assertIn("    root /home/test-srv/test-srv.test;\n", files["nginx"])
        self.assertIn("try_files $uri $uri/ $uri.html =404;", files["nginx"])
        self.assertNotIn("fastcgi", files["nginx"])
        self.assertNotIn("[locations]", files["nginx"])
        self.assertNotIn("${", files["nginx"].split("\n", 1)[1])
        self.assertNotIn("composer", files["deploy"])
        self.assertNotIn("npm ci", files["deploy"])
        self.assertEqual(site.env_reload(), None)

    def test_type_static_npm_webroot(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", kind="static", npm=True, webroot="dist/")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.webroot, site.node), ("dist", sitecmd.DEFAULT_NODE))
        files = site_files(site)
        self.assertIn("    root /home/test-srv/test-srv.test/dist;\n", files["nginx"])
        self.assertIn("npm ci\nnpm run build\n", files["deploy"])
        self.assertEqual(r["notes"], [])

    def test_type_php(self):
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", kind="php", php="8.3", db="mysql")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.type, site.php, site.db), ("php", "8.3", "mysql"))
        files = site_files(site)
        self.assertIn("[test-srv]", files["pool"])
        self.assertIn("    root /home/test-srv/test-srv.test;\n", files["nginx"])
        self.assertIn("fastcgi_pass unix:/run/php/php8.3-fpm-test-srv.sock;", files["nginx"])
        # with the root in the site folder vendor/ cannot be read; the rule goes before \.php$
        self.assertLess(files["nginx"].index("^/(vendor|node_modules)/"), files["nginx"].index("location ~ \\.php$"))
        self.assertIn("if [ -f composer.json ]; then\n    php8.3 /usr/local/bin/composer install", files["deploy"])
        self.assertNotIn("artisan", files["deploy"])
        self.assertNotIn("database.sqlite", files["deploy"])

    def test_type_nextjs(self):
        r = sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", kind="nextjs")
        site = load_site(self.DOMAIN)
        self.assertEqual((site.type, site.php, site.port, site.node), ("nextjs", "", "3000", sitecmd.DEFAULT_NODE))
        self.assertEqual(r["values"]["PHP"], "")
        files = site_files(site)
        self.assertIsNone(files["pool"])
        self.assertIn("proxy_pass http://127.0.0.1:3000;", files["nginx"])
        self.assertNotIn("fastcgi", files["nginx"])
        self.assertIn("[program:test-srv-next]", files["supervisor"])
        self.assertIn("next/dist/bin/next start -H 127.0.0.1 -p 3000\n", files["supervisor"])
        self.assertIn("npm run build\n", files["deploy"])
        self.assertIn("fuser -k -TERM 3000/tcp || true\n", files["deploy"])
        self.assertEqual(site.env_reload()[1], ["restart", self.DOMAIN, "next"])
        # the program is the site: on even with WORKERS=off
        with open(os.path.join(site.dir, "site.env"), "a") as f:
            f.write("WORKERS=off\n")
        self.assertIn("[program:test-srv-next]", site_files(load_site(self.DOMAIN))["supervisor"])

    def test_type_nextjs_ports(self):
        other = "test-srv-two.test"
        self.addCleanup(shutil.rmtree, os.path.join(PROJECT, "sites", other), True)
        sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", kind="nextjs")
        sitecmd.new(other, repo="git@github.com:example/test.git", kind="nextjs")
        self.assertEqual(load_site(other).port, "3001")
        self.assertEqual(sitecmd.free_port(), "3002")
        path = os.path.join(PROJECT, "sites", other, "site.env")
        with open(path) as f:
            text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("PORT=3001", "PORT=3000"))
        self.assertEqual(resources.port_taken(load_site(other)), self.DOMAIN)
        with self.assertRaises(SrvError):
            sitecmd.new("test-srv-three.test", repo="git@github.com:example/test.git", kind="nextjs", port="3000")
        self.assertFalse(os.path.exists(os.path.join(PROJECT, "sites", "test-srv-three.test")))

    def test_type_options(self):
        repo = "git@github.com:example/test.git"
        for kind, extra in (("static", {"php": "8.4"}), ("static", {"db": "mysql"}), ("php", {"ssr": True}),
                            ("nextjs", {"storage_link": True}), ("laravel", {"webroot": "dist"}),
                            ("php", {"port": "3000"}), ("wordpress", {})):
            with self.assertRaises(SrvError, msg=(kind, extra)):
                sitecmd.new(self.DOMAIN, repo=repo, kind=kind, **extra)
            self.assertFalse(os.path.exists(os.path.join(PROJECT, "sites", self.DOMAIN)))

    def test_type_config(self):
        path = os.path.join(PROJECT, "sites", self.DOMAIN)
        os.makedirs(path)
        base = "DOMAIN=test-srv.test\nSITE_USER=test-srv\nREPO=git@github.com:m/p.git\nBRANCH=main\nCERT_EMAIL=a@b.test\n"
        good = {"PHP=8.4\n": "laravel", "TYPE=laravel\nPHP=8.4\n": "laravel", "TYPE=static\n": "static",
                "TYPE=static\nPHP=8.4\nWEBROOT=build\n": "static", "TYPE=nextjs\nNODE=22\nPORT=3005\n": "nextjs"}
        for extra, kind in good.items():
            with open(f"{path}/site.env", "w") as f:
                f.write(base + extra)
            self.assertEqual(load_site(self.DOMAIN).type, kind, extra)
        site = load_site(self.DOMAIN)
        self.assertEqual(site.docroot, "/home/test-srv/test-srv.test/public")
        for bad in ("", "TYPE=php\n", "TYPE=wat\nPHP=8.4\n", "PHP=8.4\nWEBROOT=dist\n", "TYPE=static\nWEBROOT=../x\n",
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
            sitecmd.new(self.DOMAIN, repo="git@github.com:example/test.git", user="example")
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
        a = p.parse_args(["site", "migrate", "x.test", "--from", "x-abc", "--overwrite", "--down"])
        self.assertEqual((a.from_user, a.overwrite, a.down), ("x-abc", True, True))
        a = p.parse_args(["site", "remove", "x.test", "--yes", "--purge"])
        self.assertTrue(a.yes and a.purge)
        self.assertFalse(p.parse_args(["doctor"]).json)
        a = p.parse_args(["db", "import", "x.test", "dump.sql.gz", "--yes"])
        self.assertEqual((a.db_command, a.file, a.yes), ("import", "dump.sql.gz", True))
        self.assertEqual(p.parse_args(["db", "dump", "x.test", "-o", "x.sql.gz"]).output, "x.sql.gz")
        a = p.parse_args(["backup", "restore", "x.test", "--snapshot", "ab12cd34", "--yes"])
        self.assertEqual((a.snapshot, a.yes), ("ab12cd34", True))
        self.assertEqual(p.parse_args(["backup", "restore", "x.test"]).snapshot, "latest")
        self.assertTrue(p.parse_args(["backup", "run", "--all"]).all)
        a = p.parse_args(["env", "push", "x.test", "--yes", "--rm"])
        self.assertTrue(a.yes and a.rm)
        self.assertTrue(p.parse_args(["env", "pull", "x.test", "--force"]).force)
        a = p.parse_args(["dns", "ttl", "x.test", "300", "--yes"])
        self.assertEqual((a.dns_command, a.seconds, a.yes), ("ttl", 300, True))
        a = p.parse_args(["dns", "rm", "x.test", "TXT", "--id", "7"])
        self.assertEqual((a.value, a.record_id), (None, "7"))
        a = p.parse_args(["dns", "add", "x.test", "TXT", "v=spf1 -all", "--ttl", "300"])
        self.assertEqual((a.value, a.ttl), ("v=spf1 -all", 300))
        self.assertTrue(p.parse_args(["site", "new", "x.test", "--storage-link"]).storage_link)
        a = p.parse_args(["site", "new", "x.test", "--from-old", "--npm"])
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


class BackupRestore(unittest.TestCase):
    def test_restore_target(self):
        site = Site(domain="example.com", aliases="", user="example", php="8.4", repo="", branch="main",
                    cert_email="", upload_max="64M", dir="")
        known = [{"id": "aaaa1111", "time": "2026-12-01T03:30:00", "paths": []},
                 {"id": "bbbb2222", "time": "2026-12-02T16:20:00", "paths": []}]
        # fixed before the backup of now, which would otherwise become "latest"
        self.assertEqual(backup.restore_target(site, "latest", known), "bbbb2222")
        self.assertEqual(backup.restore_target(site, "aaaa1111", known), "aaaa1111")
        with self.assertRaises(SrvError):
            backup.restore_target(site, "cccc3333", known)
        with self.assertRaises(SrvError):
            backup.restore_target(site, "latest", [])


class Postgres(unittest.TestCase):
    def test_version(self):
        self.assertEqual(postgres.parse_version("psql (PostgreSQL) 16.4 (Ubuntu 16.4-0ubuntu0.24.04.2)\n"), "16.4")
        self.assertIsNone(postgres.parse_version(""))
        self.assertIsNone(postgres.parse_version("mysql  Ver 8.0.39"))

    def test_wanted_version(self):
        self.assertEqual(postgres.wanted_version({}), "")
        self.assertEqual(postgres.wanted_version({"POSTGRES_VERSION": "17"}), "17")
        for bad in ("16.4", "9", "13", "17 ", "latest"):
            with self.assertRaises(SrvError, msg=bad):
                postgres.wanted_version({"POSTGRES_VERSION": bad})

    def test_pgdg_repository(self):
        sources = postgres.pgdg_sources("noble")
        self.assertIn("URIs: https://apt.postgresql.org/pub/repos/apt\n", sources)
        self.assertIn("Suites: noble-pgdg\n", sources)
        self.assertIn(f"Signed-By: {postgres.PGDG_KEY}\n", sources)
        self.assertEqual(postgres.with_origin(None), 'Unattended-Upgrade::Origins-Pattern {\n    "origin=apt.postgresql.org";\n};\n')
        sury = 'Unattended-Upgrade::Origins-Pattern {\n    "origin=deb.sury.org";\n};\n'
        both = postgres.with_origin(sury)
        self.assertIn('"origin=deb.sury.org";', both)
        self.assertIn('"origin=apt.postgresql.org";', both)
        self.assertEqual(postgres.with_origin(both), both)

    def test_local_only(self):
        for ok in ("localhost", "127.0.0.1", "127.0.0.1, ::1", "localhost,::1"):
            self.assertTrue(postgres.local_only(ok), ok)
        for bad in ("*", "0.0.0.0", "localhost,203.0.113.10", ""):
            self.assertFalse(postgres.local_only(bad), bad)

    def test_template(self):
        with open(os.path.join(ENGINE, "templates", "postgres.conf")) as f:
            conf = f.read()
        self.assertIn("listen_addresses = 'localhost'\n", conf)

    def test_parser(self):
        a = cli._parser().parse_args(["postgres", "list", "--json"])
        self.assertEqual((a.command, a.postgres_command, a.json), ("postgres", "list", True))
        self.assertEqual(cli._parser().parse_args(["postgres", "install"]).postgres_command, "install")


class Runtimes(unittest.TestCase):
    def test_php_packages_same_as_bootstrap(self):
        with open(os.path.join(ENGINE, "bootstrap.sh")) as f:
            found = re.findall(r'"php\$v-([a-z0-9]+)"', f.read())
        self.assertEqual(tuple(dict.fromkeys(found)), runtimes.PHP_EXTENSIONS)  # fpm comes back in systemctl restart
        self.assertEqual(runtimes.php_packages("8.3")[0], "php8.3-fpm")

    def test_php_repository(self):
        sources = runtimes.sury_sources("noble")
        self.assertIn("URIs: https://packages.sury.org/php/\nSuites: noble\n", sources)
        self.assertIn(f"Signed-By: {runtimes.SURY_KEYRING}\n", sources)
        with open(os.path.join(ENGINE, "bootstrap.sh")) as f:
            boot = f.read()
        self.assertNotIn("add-apt-repository", boot)
        # the repository before the first apt-get update, which fails on the retired PPA
        self.assertLess(boot.index("\norbit php repository\n"), boot.index("\napt-get update\n"))

    def test_unattended_sites(self):
        fresh = runtimes.unattended_sites(None)
        self.assertEqual(fresh, 'Unattended-Upgrade::Origins-Pattern {\n    "origin=deb.sury.org";\n};\n')
        old = ('Unattended-Upgrade::Origins-Pattern {\n    "origin=LP-PPA-ondrej-php";\n'
               '    "origin=. ,suite=nodistro,label=. nodesource";\n};\n')
        moved = runtimes.unattended_sites(old)
        self.assertNotIn("ondrej", moved)
        self.assertIn('"origin=deb.sury.org";', moved)
        self.assertIn("nodesource", moved)  # the other lines stay
        self.assertEqual(runtimes.unattended_sites(moved), moved)
        self.assertEqual(runtimes.unattended_sites(fresh), fresh)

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
            # without the minor version's folder: the latest patch
            self.assertEqual(runtimes.python_path("3.12"), f"{tmp}/cpython-3.12.10-linux-x86_64-gnu/bin/python3.12")
            # with the minor version's folder (a uv link): that one, which survives the updates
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
            for name, text in (("deploy.sh", "# the site's node and npm\nexport PATH=\"$HOME/bin:$PATH\"\nnpm ci --omit=dev\n"),
                               ("supervisor.conf", "command=/home/${SITE_USER}/bin/node app.js\n"),
                               ("cron", "* * * * * u cd /x && node script.js\n")):
                with open(os.path.join(tmp, name), "w") as f:
                    f.write(text)
            old_style = dataclasses.replace(site, node="", dir=tmp)
            self.assertEqual(runtimes.uses_system_node(old_style), ["sites/example.com/deploy.sh", "sites/example.com/cron"])
            with open(os.path.join(tmp, "deploy.sh"), "w") as f:
                f.write("# no node here\nphp${PHP} artisan optimize\n")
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
        self.assertTrue(monitor.is_problem(self.c("x.test", "https response", "error")))
        self.assertTrue(monitor.is_problem(self.c("server", "disk", "warning", "90% pieno")))
        self.assertTrue(monitor.is_problem(self.c("x.test", "certificate", "warning", "expires on 2026-11-20 (14 days)")))
        self.assertFalse(monitor.is_problem(self.c("x.test", "certificate", "warning", "self-signed")))
        self.assertFalse(monitor.is_problem(self.c("server", "reboot", "warning")))
        self.assertFalse(monitor.is_problem(self.c("x.test", "configuration", "warning")))
        self.assertFalse(monitor.is_problem(self.c("server", "disk", "ok")))

    def test_alert_after_two_runs_then_resolved(self):
        down = [self.c("x.test", "https response", "error", "HTTP 502", "orbit logs x.test laravel")]
        state, msgs = monitor.evaluate(down, {}, self.at(0))
        self.assertEqual(msgs, [])  # a single run: it may be a deploy
        state, msgs = monitor.evaluate(down, state, self.at(5))
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["priority"], "high")
        self.assertIn("x.test: https response", msgs[0]["title"])
        self.assertIn("HTTP 502", msgs[0]["body"])
        self.assertIn("how to fix: orbit logs x.test laravel", msgs[0]["body"])
        state, msgs = monitor.evaluate(down, state, self.at(10))
        self.assertEqual(msgs, [])  # already alerted
        state, msgs = monitor.evaluate([self.c("x.test", "https response", "ok")], state, self.at(15))
        self.assertEqual(state, {})
        self.assertIn("resolved", msgs[0]["title"])
        self.assertEqual(msgs[0]["priority"], "low")

    def test_blip_is_silent(self):
        state, _ = monitor.evaluate([self.c("server", "memory", "warning", "8% libera")], {}, self.at(0))
        state, msgs = monitor.evaluate([], state, self.at(5))
        self.assertEqual((state, msgs), ({}, []))

    def test_reminder_and_worse(self):
        disk = [self.c("server", "disk", "warning", "90% pieno")]
        state, _ = monitor.evaluate(disk, {}, self.at(0))
        state, msgs = monitor.evaluate(disk, state, self.at(5))
        self.assertEqual(msgs[0]["priority"], "default")
        state, msgs = monitor.evaluate(disk, state, self.at(60))
        self.assertEqual(msgs, [])
        state, msgs = monitor.evaluate([self.c("server", "disk", "error", "97% pieno")], state, self.at(65))
        self.assertEqual(msgs[0]["priority"], "high")  # from warning to error
        state, msgs = monitor.evaluate([self.c("server", "disk", "error", "97% pieno")], state, self.at(65 + 24 * 60))
        self.assertIn("still open", msgs[0]["title"])
        self.assertIn("since 2026-11-06 12:00", msgs[0]["body"])

    def test_many_problems_in_one_message(self):
        checks = [self.c("a.test", "programs", "error", "stopped: a-queue"), self.c("b.test", "backup", "warning", "never done")]
        state, _ = monitor.evaluate(checks, {}, self.at(0))
        _, msgs = monitor.evaluate(checks, state, self.at(5))
        self.assertEqual(len(msgs), 1)
        self.assertIn("2 problems", msgs[0]["title"])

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
            monitor.send("https://ntfy.sh/srv-abc", {"title": "déjà down", "body": "because it is down", "priority": "high", "tags": "warning"})
        self.assertEqual(seen["url"], "https://ntfy.sh/srv-abc")
        self.assertEqual(seen["data"], "because it is down".encode())
        self.assertEqual(seen["headers"]["Title"], "d?j? down")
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
    """orbit ui: the parts with only the standard library (data, editor, startup)."""

    CHECKS = [{"scope": "x.test", "name": "certificate", "status": "ok", "detail": "", "hint": ""},
              {"scope": "x.test", "name": "https", "status": "error", "detail": "502", "hint": "orbit logs x.test nginx"},
              {"scope": "x.test", "name": "backup", "status": "warning", "detail": "", "hint": ""}]
    INFO = {"domain": "x.test", "created": True, "cert": {"type": "letsencrypt", "expires": "2027-01-28", "days": 10},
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
        self.assertEqual(ui.worst(self.CHECKS), "error")

    def test_site_rows(self):
        rows = ui.site_rows("x.test", self.INFO, load_site("example.com"))
        self.assertIn(("certificate", "Let's Encrypt, expires on 28/01/2027 (10 days)", "error"), rows)
        self.assertIn(("program", "x-ssr FATAL", "error"), rows)
        self.assertIn("code abc1234 of 28/10/2026", self.text(rows))
        self.assertEqual(ui.cert_days(self.INFO), 10)
        self.assertIsNone(ui.cert_days({"cert": {"type": "self-signed"}}))

    def test_site_rows_versions(self):
        site = dataclasses.replace(load_site("example.com"), node="22", python="3.12")
        self.assertIn("PHP 8.4 · Node 22 · Python 3.12", self.text(ui.site_rows("x.test", None, site)))
        self.assertNotIn("Node", self.text(ui.site_rows("x.test", None, dataclasses.replace(site, node="", python=""))))

    def test_site_rows_without_data(self):
        self.assertIn("on its way", self.text(ui.site_rows("x.test", None)))

    def test_runtime_rows(self):
        php = [{"version": "8.3", "sites": ["a.test", "b.test"], "cli": False}, {"version": "8.4", "sites": [], "cli": True}]
        self.assertEqual(ui.runtime_rows("php", php), [("8.3", "8.3", "a.test, b.test"), ("8.4", "8.4 · cli", "no site")])
        node = {"versions": [{"major": "22", "version": "22.11.0", "sites": ["a.test"]}], "system": "22.23.4"}
        self.assertEqual(ui.runtime_rows("node", node),
                         [("22", "22.11.0", "a.test"), ("system", "22.23.4 (NodeSource)", "the sites without NODE")])
        python = {"uv": "0.9.0", "versions": [{"version": "3.12", "patch": "3.12.10", "sites": [], "venvs": ["/v"]}]}
        self.assertEqual(ui.runtime_rows("python", python), [("3.12", "3.12.10", "no site, 1 environments")])
        self.assertEqual(ui.runtime_rows("python", {"uv": None, "versions": []}), [])
        self.assertEqual((ui.human_size(262144), ui.human_size(512)), ("256.0K", "512B"))

    def test_git_changes(self):
        rows = ui.parse_porcelain(" M sites/a.test/cron\n?? sites/b.test/php.conf\nD  docs/x.md\n"
                                  "R  old.txt -> templates/site/cron\n")
        self.assertEqual([(r["status"], r["path"]) for r in rows],
                         [("modified", "sites/a.test/cron"), ("new", "sites/b.test/php.conf"), ("removed", "docs/x.md"),
                          ("renamed", "templates/site/cron")])
        domains = ["a.test", "b.test", "c.test"]
        self.assertEqual(ui.affected_sites([r["path"] for r in rows], domains), ["a.test", "b.test"])
        self.assertEqual(ui.affected_sites(["docs/orbit.md"], domains), [])
        self.assertEqual(ui.affected_sites(["templates/nginx.conf"], domains), domains)
        self.assertEqual(ui.affected_sites(["templates/types/php/nginx-locations.conf"], domains), domains)
        self.assertEqual(ui.affected_sites(["templates/types/php/deploy.sh"], domains), [])
        self.assertEqual(ui.affected_sites(["templates/nginx.conf"], domains), domains)
        self.assertEqual(ui.affected_sites(["sites/new.test/site.env"], domains), [])  # not listed yet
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
                ui.save_cache("h", {"sites": [{"domain": "a.test"}], "doctor": None}, when)
                self.assertEqual(ui.load_cache("h"), ({"sites": [{"domain": "a.test"}], "doctor": None}, when))
                self.assertEqual(os.stat(ui.cache_path("h")).st_mode & 0o777, 0o600)
                self.assertEqual(ui.load_cache("other"), ({}, None))  # one file per server
                with open(ui.cache_path("h"), "w") as f:
                    f.write("{broken")
                self.assertEqual(ui.load_cache("h"), ({}, None))
            finally:
                ui.CACHE_DIR = saved
        self.assertEqual(ui.human_uptime(784216), "9 days, 1 hours")
        self.assertEqual(ui.human_uptime(4000), "1 hours, 6 minutes")
        status = {**STATUS, "system": {"hostname": "h", "os": "Ubuntu 24.04", "kernel": "6.8", "uptime": 90000,
                                       "timezone": "Europe/Rome"}}
        self.assertIn(("name", "h · timezone Europe/Rome", None), ui.server_rows(status))

    def test_gauges_and_alerts(self):
        gauges = {g["label"]: g for g in ui.gauges(STATUS)}
        self.assertEqual((gauges["CPU"]["pct"], gauges["CPU"]["level"]), (100.0, "error"))
        self.assertEqual((gauges["MEM"]["text"], gauges["MEM"]["level"]), ("95%", "error"))
        self.assertEqual(gauges["DSK"]["level"], "ok")
        self.assertEqual(ui.alerts(STATUS), [("stopped services: nginx.service", "error"), ("reboot required", "warning")])
        self.assertIn(("warning", "reboot required", "warning"), ui.server_rows(STATUS))

    def test_not_a_terminal(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SrvError):
            ui.run()

    def test_env_row(self):
        self.assertEqual(ui.env_row("x.test", None), (".env", "no local copy", "dim"))
        self.assertEqual(ui.env_row("x.test", "modified")[2], "warning")
        self.assertIn(ui.env_row("x.test", "same"), ui.site_rows("x.test", None, load_site("example.com"), "same"))

    def test_editor(self):
        self.assertEqual(ui.editor_cmd({"EDITOR": "code"}), ["code", "--wait"])
        self.assertEqual(ui.editor_cmd({"EDITOR": "code -w"}), ["code", "-w"])
        self.assertEqual(ui.editor_cmd({"VISUAL": "vim", "EDITOR": "code"}), ["vim"])
        self.assertIn(ui.editor_cmd({}), (["nano"], ["vi"]))

    def test_env_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved, envfile.SITES = envfile.SITES, tmp
            try:
                os.makedirs(f"{tmp}/x.test")
                local, base = envfile.paths("x.test")
                self.assertIsNone(envfile.state("x.test"))
                envfile._write_private(local, b"A=1\n")
                envfile._write_private(base, (ops.env_hash(b"A=1\n") + "\n").encode())
                self.assertEqual(envfile.state("x.test"), "same")
                envfile._write_private(local, b"A=2\n")
                self.assertEqual(envfile.state("x.test"), "modified")
                envfile.remove_local("x.test")
                self.assertFalse(os.path.exists(local) or os.path.exists(base))
            finally:
                envfile.SITES = saved


class Crons(unittest.TestCase):
    NOW = datetime.datetime(2026, 11, 6, 16, 30)  # a Friday

    def test_fields(self):
        self.assertEqual(crons.parse_field("*/15", 0, 59), {0, 15, 30, 45})
        self.assertEqual(crons.parse_field("5/20", 0, 59), {5, 25, 45})
        self.assertEqual(crons.parse_field("1-3,7", 0, 6, crons.DAYS), {0, 1, 2, 3})  # 7 is Sunday
        self.assertEqual(crons.parse_field("mon-fri", 0, 6, crons.DAYS), {1, 2, 3, 4, 5})
        self.assertEqual(crons.parse_field("jan,dec", 1, 12, crons.MONTHS), {1, 12})
        with self.assertRaises(ValueError):
            crons.parse_field("61", 0, 59)

    def test_human(self):
        cases = {"* * * * *": "every minute", "*/5 * * * *": "every 5 minutes", "30 3 * * *": "every day at 3:30",
                 "0 4 * * 1": "on Monday at 4:00", "0 9 * * 0": "on Sunday at 9:00",
                 "0 9 * * mon-fri": "Monday to Friday at 9:00", "9,39 * * * *": "every hour at minutes 9 and 39",
                 "0 0 1 * *": "on day 1 of every month at 0:00", "@reboot": "at server startup",
                 "5-55/10 * * * *": "5-55/10 * * * *"}
        for expr, text in cases.items():
            self.assertEqual(crons.human(expr), text, expr)

    def test_next_run(self):
        d = datetime.datetime
        self.assertEqual(crons.next_run("* * * * *", self.NOW), d(2026, 11, 6, 16, 31))
        self.assertEqual(crons.next_run("30 3 * * *", self.NOW), d(2026, 11, 7, 3, 30))
        self.assertEqual(crons.next_run("0 4 * * 1", self.NOW), d(2026, 11, 9, 4, 0))
        self.assertEqual(crons.next_run("0 0 1 * *", self.NOW), d(2026, 12, 1, 0, 0))
        self.assertEqual(crons.next_run("0 12 13 * 5", self.NOW), d(2026, 11, 13, 12, 0))  # day or Friday
        self.assertIsNone(crons.next_run("@reboot", self.NOW))

    def test_file_and_entries(self):
        text = ("# comment\nSHELL=/bin/bash\nPATH=/usr/bin:/bin\n"
                "* * * * * demo php artisan schedule:run >> /dev/null 2>&1\n@daily root /usr/bin/true\n")
        env, rows = crons.parse_file(text)
        self.assertEqual(env, {"SHELL": "/bin/bash", "PATH": "/usr/bin:/bin"})
        self.assertEqual([(r["schedule"], r["user"]) for r in rows], [("* * * * *", "demo"), ("@daily", "root")])
        self.assertEqual(rows[0]["command"], "php artisan schedule:run >> /dev/null 2>&1")
        journal = ("2026-11-06T16:30:01+01:00 server CRON[1]: (demo) CMD (php artisan schedule:run >> /dev/null 2>&1)\n"
                   "2026-11-06T16:30:01+01:00 server CRON[2]: (root) CMD (other)\n")
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("jobs", "srv-demo"):
                with open(f"{tmp}/{name}", "w") as f:
                    f.write(text)
            rows = crons.entries(tmp, self.NOW, journal)
        self.assertEqual([r["id"] for r in rows], ["jobs:1", "jobs:2", "srv-demo:1", "srv-demo:2"])
        self.assertEqual([r["kind"] for r in rows], ["system", "system", "orbit", "orbit"])
        self.assertEqual(rows[0]["last"], "2026-11-06T16:30:01+01:00")
        self.assertIsNone(rows[1]["last"])

    def test_run_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("nobody:1", "../etc/passwd:1", "x"):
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
        self.assertEqual(audit.severity(vuln), "high")
        self.assertEqual(audit.severity({}), "unspecified")
        self.assertEqual(audit.fixed_versions(vuln, "laravel/framework", "Packagist", "11.11.0"), ["11.44.1"])
        self.assertEqual(audit.fixed_versions(vuln, "laravel/framework", "Packagist", "9.0.0"),
                         ["10.48.29", "11.44.1", "12.1.1"])

    def test_laravel_config(self):
        ids = lambda text: [f["id"] for f in audit.laravel_config(text)]
        self.assertEqual(ids("APP_ENV=production\nAPP_DEBUG=false\nAPP_KEY=base64:abc\n"), [])
        self.assertEqual(ids("APP_ENV=local\nAPP_DEBUG=true\nAPP_KEY=\n"), ["APP_DEBUG", "APP_ENV", "APP_KEY"])
        self.assertNotIn("base64", json.dumps(audit.laravel_config("APP_DEBUG=true\nAPP_KEY=base64:secret\n")))

    def test_exposed(self):
        self.assertTrue(audit.exposed("/.env", "200", "APP_NAME=x\nAPP_KEY=base64:..."))
        self.assertFalse(audit.exposed("/.env", "200", "<!DOCTYPE html><title>Laravel</title>"))  # catch-all route
        self.assertFalse(audit.exposed("/.env", "404", "APP_KEY=x"))
        self.assertTrue(audit.exposed("/.git/HEAD", "200", "ref: refs/heads/main\n"))

    def test_node_runtime_and_check(self):
        self.assertTrue(audit.node_runtime("[program:x-ssr]\ncommand=/home/x/bin/node bootstrap/ssr/ssr.js\n"))
        self.assertFalse(audit.node_runtime("[program:x-queue]\ncommand=php artisan queue:work\n"))
        now = datetime.datetime(2026, 11, 6, 18, 0, tzinfo=datetime.timezone.utc)
        base = {"at": "2026-11-06T04:00:00+00:00", "packages": {"composer.lock": 10}, "error": None}
        crit = {"severity": "critical", "kind": "package", "package": "a/b", "id": "GHSA-1"}
        self.assertEqual(audit.check({**base, "findings": [crit]}, now)[0], "error")
        build = {**crit, "scope": "build"}
        status, detail, _ = audit.check({**base, "findings": [build]}, now)
        self.assertEqual((status, detail), ("ok", "10 packages, nothing known; 1 only in the build (npm)"))
        self.assertEqual(audit.check({**base, "findings": [{**crit, "severity": "high"}]}, now)[0], "warning")
        old = {**base, "at": "2026-11-01T04:00:00+00:00", "findings": []}
        self.assertIn("5 days ago", audit.check(old, now)[1])
        self.assertEqual(audit.check(None, now)[0], "warning")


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
                "   `- Banned IP list:\t198.51.100.4 198.51.100.8\n")
        self.assertEqual(security.parse_fail2ban(text), {"failed_now": 3, "failed_total": 1234, "banned_now": 2,
                                                         "banned_total": 261, "banned": ["198.51.100.4", "198.51.100.8"]})

    def test_sshd_and_keys(self):
        ssh = security.parse_sshd("port 22\npermitrootlogin without-password\npasswordauthentication no\nx11forwarding no\n")
        self.assertEqual(ssh, {"port": "22", "permitrootlogin": "without-password", "passwordauthentication": "no"})
        keys = security.parse_keys("3072 SHA256:abc no comment (RSA)\n256 SHA256:def admin@laptop (ED25519)\n")
        self.assertEqual([(k["type"], k["comment"]) for k in keys], [("RSA", "no comment"), ("ED25519", "admin@laptop")])

    def test_logins(self):
        now = datetime.datetime(2026, 11, 6, 18, 0, tzinfo=datetime.timezone.utc)
        text = ("2026-11-06T10:00:00+00:00 h sshd[1]: Accepted publickey for root from 198.51.100.4 port 5 ssh2: ED25519 x\n"
                "2026-11-06T11:00:00+00:00 h sshd[2]: Invalid user admin from 9.9.9.9 port 6\n"
                "2026-11-04T11:00:00+00:00 h sshd[3]: Invalid user old from 9.9.9.9 port 6\n"
                "2026-11-06T12:00:00+00:00 h sshd-session[4]: Accepted publickey for demo from 198.51.100.8 port 7 ssh2\n")
        logins = security.parse_logins(text, now)
        self.assertEqual([(x["user"], x["ip"]) for x in logins["accepted"]], [("demo", "198.51.100.8"), ("root", "198.51.100.4")])
        self.assertEqual(logins["failed_24h"], 1)

    def test_unban_checks_ip(self):
        with self.assertRaises(SrvError):
            security.unban("198.51.100.4; rm -rf /")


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
    import textual  # noqa: F401  # only with Textual installed (orbitctl[ui])
    HAS_TEXTUAL = True
except ImportError:
    HAS_TEXTUAL = False


class SiteWizard(unittest.TestCase):
    def test_site_new_args(self):
        self.assertEqual(ui.site_new_args("a.test", "laravel", "git@github.com:m/p.git"),
                         ["site", "new", "a.test", "--type", "laravel", "--repo", "git@github.com:m/p.git"])
        self.assertEqual(ui.site_new_args("a.test", "laravel", "r", branch="dev", php="8.3", db="mysql", frontend="ssr"),
                         ["site", "new", "a.test", "--type", "laravel", "--repo", "r", "--branch", "dev", "--php", "8.3",
                          "--db", "mysql", "--ssr"])
        self.assertEqual(ui.site_new_args("a.test", "nextjs", "r", port="3005")[-2:], ["--port", "3005"])
        # the guided setup's options are the ones site new accepts
        a = cli._parser().parse_args(ui.site_new_args("a.test", "static", "r", frontend="npm", webroot="dist"))
        self.assertEqual((a.kind, a.webroot, a.npm), ("static", "dist", True))
        self.assertEqual([k for k, _ in ui.SITE_TYPES], list(cli.TYPES))


@unittest.skipUnless(HAS_TEXTUAL, "Textual is not installed: pip install 'orbitctl[ui]'")
class Orbiter(unittest.TestCase):
    def test_frames(self):
        from orbitctl import tui
        width, height = tui.ORBIT_SIZE
        visible = 0
        for step in range(tui.ORBIT_STEPS):
            lines = tui.orbiter(step).plain.split("\n")
            self.assertEqual([len(line) for line in lines], [width] * height)
            self.assertIn("█████", lines[height // 2])  # the planet stays in the middle
            visible += "✦" in tui.orbiter(step).plain
        self.assertGreater(visible, tui.ORBIT_STEPS * 0.8)  # behind the planet it disappears, but briefly


@unittest.skipUnless(HAS_TEXTUAL, "Textual is not installed: pip install 'orbitctl[ui]'")
class DashboardApp(unittest.IsolatedAsyncioTestCase):
    """orbit ui with Textual, without a server: fetch and the commands are fake."""

    def setUp(self):
        from unittest import mock
        from orbitctl import tui
        self.tui = tui
        domain = list_domains()[0]
        self.domain = domain
        data = {"status": STATUS,
                "sites": [{**Dashboard.INFO, "domain": domain, "programs": []}],
                "db": [{"name": "demo", "size": 262144, "tables": 9, "site": domain, "user": "demo"}],
                "php": [{"version": "8.4", "sites": [domain], "cli": True}],
                "node": {"versions": [], "system": None}, "python": {"uv": None, "versions": []},
                "service": {"services": [{"name": "nginx", "description": "web server", "active": "active",
                                          "sub": "running", "since": None, "memory": 1024, "reload": True,
                                          "restart": True},
                                         {"name": "ssh", "description": "ssh access", "active": "active",
                                          "sub": "running", "since": None, "memory": None, "reload": True,
                                          "restart": False}],
                            "workers": [{"name": "demo-queue", "state": "FATAL", "info": "", "site": domain,
                                         "program": "queue"}]},
                "security": {"firewall": {"active": True, "default": "deny (incoming)", "rules": []},
                             "fail2ban": {"failed_now": 0, "failed_total": 5, "banned_now": 1, "banned_total": 9,
                                          "banned": ["9.9.9.9"]},
                             "ssh": {"passwordauthentication": "no", "port": "22"}, "root_keys": [],
                             "deploy_keys": {}, "logins": {"accepted": [], "failed_24h": 3},
                             "updates": {"pending": 2, "security": 0, "last_auto": None, "reboot_required": True,
                                         "reboot_packages": ["linux-image"]}},
                "backup": {"configured": True, "repository": "s3:x", "schedule": "every day at 3:30",
                           "keep": {"daily": 7, "weekly": 4, "monthly": 6}, "sites": {}},
                "monitor": {"configured": True, "cron": True, "every_minutes": 5, "last_run": None,
                            "last_error": None, "problems": []},
                "audit": {domain: {"at": "2026-11-06T04:00:00+00:00", "types": ["laravel"], "packages": {},
                                   "error": None, "findings": [
                    {"kind": "package", "severity": "critical", "ecosystem": "Packagist", "package": "a/b",
                     "version": "1.0", "id": "GHSA-1", "aliases": [], "summary": "bad", "fixed": ["1.1"],
                     "url": "https://osv.dev/vulnerability/GHSA-1"},
                    {"kind": "package", "severity": "critical", "ecosystem": "npm", "package": "c", "version": "1",
                     "id": "GHSA-2", "aliases": [], "summary": "build only", "fixed": [], "scope": "build"}]}},
                "cron": [{"id": "demo:1", "file": "demo", "kind": "site", "site": domain, "schedule": "* * * * *",
                          "human": "every minute", "user": "demo", "command": "php artisan schedule:run",
                          "next": None, "last": None}],
                "doctor": [{"scope": domain, "name": "https", "status": "error", "detail": "502", "hint": "look at the logs"},
                           {"scope": "server", "name": "reboot", "status": "warning", "detail": "", "hint": ""}]}
        self.git = []  # the repository's fake changes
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
            return 0, ([f"{domain}: 2 changes"] if args[0] == "plan" else ["ok"])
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
            self.assertEqual(len(app.tree_nodes), len(list_domains()) + 11)  # server and 10 folders
            self.assertIn("✖", str(app.tree_nodes[("site", self.domain)].label))
            self.assertIn("▲", str(app.tree_nodes[("server", None)].label))
            self.assertIn("Databases (1)", str(app.tree_nodes[("databases", None)].label))
            self.assertEqual(app.current, self.domain)
            self.assertEqual(app.query_one("#checks").row_count, 1)
            self.assertIn("CPU", self.tui.gauges_text(app.status).plain)

    async def test_local_cache(self):
        app = self.tui.OrbitApp()
        self.assertIsNone(app.cached_at)  # first time: no local copy
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("services", None))
            for _ in range(20):
                await pilot.pause(0.05)
        # the next session starts with this one's data, including the open panels'
        again = self.tui.OrbitApp()
        self.assertIsNotNone(again.cached_at)
        self.assertEqual((again.sites, again.doctor, again.services), (app.sites, app.doctor, app.services))
        self.assertEqual(again.fresh, set())
        self.assertIsNone(again.crons)  # never opened: not there

    async def test_apply_asks_then_applies(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await pilot.press("a")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, self.tui.Confirm)
            await pilot.press("y")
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
            self.assertEqual(grid.row_count, 3)  # PHP 8.4, Node and Python: none
            app.select(("sites", None))
            await pilot.pause(0.1)
            self.assertEqual(grid.row_count, len(list_domains()))
            await pilot.press("p")  # the site keys do not apply here
            await pilot.pause(0.1)
            self.assertEqual(self.calls, [])

    async def test_sites_row_opens_site(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("sites", None))
            await pilot.pause(0.1)
            await pilot.press("enter")  # from the tree to the table
            await pilot.press("enter")  # the first row: the first site
            await pilot.pause(0.2)
            self.assertEqual(app.node, ("site", app.domains[0]))

    async def test_database_drop_needs_name(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("databases", None))
            await pilot.pause(0.1)
            await pilot.press("enter", "enter")  # table, then the row of "demo"
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, self.tui.Pick)
            await pilot.press("5")  # delete
            await pilot.pause(0.2)
            await pilot.press(*"wrong", "enter")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [])
            await pilot.press("enter", "5")
            await pilot.pause(0.2)
            await pilot.press(*"demo", "enter")
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [["db", "drop", self.domain, "--yes"]])

    async def until(self, pilot, condition, timeout=5.0):
        """Waits for the condition instead of a fixed pause: the tests also run on slow CI machines."""
        for _ in range(int(timeout / 0.05)):
            if condition():
                return True
            await pilot.pause(0.05)
        return bool(condition())

    async def open_row(self, app, pilot, kind):
        app.select((kind, None))
        for _ in range(20):
            await pilot.pause(0.05)
        await pilot.press("enter", "enter")  # table, then the first row
        await pilot.pause(0.2)

    async def test_services(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await self.open_row(app, pilot, "services")
            self.assertIn("▣ Services (3) ✖", str(app.tree_nodes[("services", None)].label))  # the worker is FATAL
            self.assertIsInstance(app.screen, self.tui.Pick)
            await pilot.press("1")  # nginx: reload
            await pilot.pause(0.2)
            await pilot.press("y")
            await pilot.pause(0.3)
            self.assertEqual(self.calls, [["service", "reload", "nginx"]])

    async def test_cron_run(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            await self.open_row(app, pilot, "cronjobs")
            await pilot.press("1")  # run now
            self.assertTrue(await self.until(pilot, lambda: isinstance(app.screen, self.tui.Confirm)))
            await pilot.press("y")
            self.assertTrue(await self.until(pilot, lambda: self.calls))
            self.assertEqual(self.calls, [["cron", "run", "demo:1"]])

    async def test_commit_from_changes(self):
        path = f"sites/{self.domain}/cron"
        self.git = [{"code": " M", "status": "modified", "path": path}]
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("changes", None))
            await pilot.pause(0.1)
            self.assertIn("Changes (1)", str(app.tree_nodes[("changes", None)].label))
            await pilot.press("a")  # apply with uncommitted changes: no
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [])
            await pilot.press("g")
            await pilot.pause(0.2)
            self.assertIsInstance(app.screen, self.tui.Ask)
            await pilot.press("enter")  # the suggested message
            await pilot.pause(0.2)
            await pilot.press("y")  # confirm the commit
            await pilot.pause(0.3)
            await pilot.press("n")  # no plan and apply now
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
            await answer(*"test-ui.test", "enter")
            self.assertIsInstance(app.screen, self.tui.Pick)
            await answer("down", "down", "enter")  # static
            await answer(*"git@github.com:m/p.git", "enter")
            await answer("enter")  # branch: main
            await answer("down", "enter")  # npm ci and npm run build
            await answer(*"dist", "enter")  # WEBROOT
            await answer("y")  # creates sites/test-ui.test/
            await answer("y")  # commit
            await answer("y")  # site create
            self.assertIsInstance(app.screen, self.tui.Confirm)  # static: the deploy right away
            await answer("n")
            path = "sites/test-ui.test"
            self.assertEqual(self.calls, [
                ["site", "new", "test-ui.test", "--type", "static", "--repo", "git@github.com:m/p.git",
                 "--webroot", "dist", "--npm"],
                ["git", "add", "--", path], ["git", "commit", "-m", "feat: test-ui.test", "--", path],
                ["site", "create", "test-ui.test"]])

    async def test_new_site_cancelled(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("sites", None))
            await pilot.pause(0.1)
            await pilot.press("plus")
            await pilot.pause(0.15)
            await pilot.press(*self.domain, "enter")  # already there
            await pilot.pause(0.15)
            self.assertIs(app.screen, app.screen_stack[0])
            await pilot.press("plus")
            await pilot.pause(0.15)
            await pilot.press(*"other.test", "enter")
            await pilot.pause(0.15)
            await pilot.press("escape")  # no type: cancelled
            await pilot.pause(0.15)
            self.assertIs(app.screen, app.screen_stack[0])
            self.assertEqual(self.calls, [])

    async def test_site_keys_hidden_on_changes(self):
        app = self.tui.OrbitApp()
        async with app.run_test(size=(160, 45)) as pilot:
            await self.wait_data(app, pilot)
            app.select(("changes", None))
            await pilot.pause(0.1)
            await pilot.press("d", "l", "e")  # deploy, logs, .env: only on sites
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
            self.assertIn("▲", str(app.tree_nodes[("security", None)].label))  # reboot required
            grid = app.query_one("#grid")
            keys = [k.value for k in grid.rows]
            grid.focus()
            grid.move_cursor(row=keys.index("ban:9.9.9.9"))
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press("y")
            await pilot.pause(0.3)
            grid.move_cursor(row=keys.index("reboot"))
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press(*"no", "enter")  # no reboot without the right word
            await pilot.pause(0.2)
            self.assertEqual(self.calls, [["security", "unban", "9.9.9.9"]])
            await pilot.press("enter")
            await pilot.pause(0.2)
            await pilot.press(*"reboot", "enter")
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
            grid.move_cursor(row=keys.index("theme:theme"))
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
            self.assertIn("Audit (1)", str(app.tree_nodes[("audit", None)].label))  # the build does not count
            self.assertEqual(app.query_one("#grid").row_count, 2)
            self.assertIsInstance(app.screen, self.tui.Pick)
            await pilot.press("3")  # check this site again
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
        self.assertEqual(opcache.problems(s), ["memory almost full", "string buffer almost full"])
        self.assertIn("memory 120/128 MB", opcache.describe(s))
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
                for i in range(0, len(body), 100):  # in pieces, with padding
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
