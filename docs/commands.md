# Commands

Run `orbit` from anywhere inside the project on your computer, or directly on
the server as root. `orbit --help` lists every command. How a command reaches
the server is in [architecture.md](architecture.md#how-it-runs).

Commands that read accept `--json`: scripts and agents should use it.

## Commands that read

| Command | What it shows |
|---|---|
| `orbit status [--json]` | load, memory, swap, disk, stopped services, reboot required, programs under supervisor |
| `orbit doctor [--json]` | the checks of the server and of each site: `ok`, `warning` or `error`, with what to do ([below](#orbit-doctor)) |
| `orbit sites [--json]` | each site: type, PHP, user, certificate and expiry, programs, last code commit, last `apply` |
| `orbit plan <site>\|--all [--json]` | what `apply` would change: new files (`+`), changed (`~`, with the diff), to remove (`-`), modes, groups |
| `orbit logs <site>` | the list of the site's logs, with their paths |
| `orbit logs <site> <kind> [-n 100] [-f]` | the last lines of a log; `-f` follows it. Kinds: `nginx`, `laravel`, and the supervisor programs (`queue`, `ssr`, `next`, `redis`...) |
| `orbit env keys <site> [--json]` | the names of the `.env` variables, **without values** |
| `orbit db list [--json]` | the MySQL and PostgreSQL databases: engine, size, tables, site ([db.md](db.md)) |
| `orbit backup list <site> [--json]` | the site's backup snapshots ([backup.md](backup.md)) |
| `orbit backup status [--json]` | repository, schedule and retention, without keys or passwords |
| `orbit php\|node\|python list [--json]` | installed versions and the sites using them ([runtimes.md](runtimes.md)) |
| `orbit redis list [--json]` | the sites' Redis: running, memory, keys ([redis.md](redis.md)) |
| `orbit postgres list [--json]` | PostgreSQL: version, state, databases with size and owner ([postgres.md](postgres.md)) |
| `orbit monitor status [--json]` | the monitor's last run and open problems ([monitor.md](monitor.md)) |
| `orbit audit show [site] [--json]` | the last security check of the sites ([below](#orbit-audit)), without running it again |
| `orbit audit run <site>\|--all` | the security check now; stores the result on the server |
| `orbit security show [--json]` | firewall rules, fail2ban and banned IPs, effective ssh settings (`sshd -T`), root's keys (type, fingerprint and comment only), deploy keys, logins and failed attempts in the last 24 hours, pending updates, reboot required |
| `orbit service list [--json]` | the server's services (nginx, PHP-FPM, MySQL, PostgreSQL, supervisor, cron, fail2ban, ssh, updates): state, since when, memory; and the sites' programs under supervisor |
| `orbit service logs <name> [-n 100] [-f]` | the journal of a service from the list |
| `orbit cron list [--json]` | the crons in `/etc/cron.d`: the sites', orbit's (`srv-*`) and the system's, with a readable schedule, next run and last run (from cron's journal). The id is `file:line` |
| `orbit dns show <site> [--json]` | the site's DNS records at the provider, and what DNS answers ([dns.md](dns.md)) |
| `orbit dns list [zone\|name] [--json]` | the account's zones, or the records of a zone with id and ttl |
| `orbit old sites [--json]` | the sites on the old server: user, PHP, database, programs, crons ([site.md](site.md#migrating-from-an-old-server)) |
| `orbit old show <site> [--json]` | one site of the old server in detail |

## Commands that change things

| Command | What it does |
|---|---|
| `orbit apply <site>\|--all` | applies the committed configuration of `sites/<site>/` and the templates; reloads only the services it touched ([apply.md](apply.md)) |
| `orbit deploy <site>` | runs the site's deploy (`/opt/deploy/<user>.sh`), as GitHub Actions does. For a `nextjs` site it then starts `next start` if it wasn't running |
| `orbit deploy --repo <name> [--branch B] [--first SITE...] [--check PATH]` | one release to every site whose `REPO` is `<name>` (whole URL, `owner/name` or just the name) on branch `B` (default `main`): the `--first` sites in that order, then the others by name. After each deploy `GET https://<site><PATH>` (default `/`, no redirects followed) must answer below 400. Stops at the first deploy or check that fails and says which sites run the new release, which one failed and which still run the previous one. Runs from your computer |
| `orbit cert <site>` | Let's Encrypt certificate for the domain and its aliases, after the DNS points here ([cert.md](cert.md)) |
| `orbit restart <site>` | restarts the site's programs under supervisor, except Redis |
| `orbit restart <site> <program>` | only that one (`ssr`, `next`, `redis`...) |
| `orbit restart <site> php` | reloads the site's PHP-FPM (`laravel` and `php` sites) |
| `orbit env set <site> KEY` | sets a `.env` variable. The value is asked without echo, or read from stdin: `printf '%s' "$VALUE" \| orbit env set <site> KEY` |
| `orbit env unset <site> KEY --yes` | removes a variable |
| `orbit env copy <site> <new> [--except KEY...]` | copies `<site>`'s `.env` as the first `.env` of `<new>`, entirely on the server: no value reaches your computer or the output, which lists names only. The keys after `--except` keep their line with an empty value (the new site's own: `APP_KEY`, `APP_URL`, `DB_*`...), then `orbit db create <new>` fills `DB_*` and `orbit artisan <new> -- key:generate --force` the key. Refuses if `<new>` already has a `.env` |
| `orbit env pull <site> [--force]` | downloads the `.env` to `sites/<site>/.env` (`600`, ignored by git and never shipped). Refuses to overwrite local changes not yet pushed, unless `--force` |
| `orbit env push <site> [--yes] [--rm]` | shows the variables added, removed and changed (names only), asks, and writes the `.env` on the server. Refuses if the server's `.env` changed after the `pull`, or if Laravel can't parse the new one. Without a `pull` (no `.env.pulled`) it writes the site's first `.env`, only if the server has none: a new site that is not migrated. `--rm` removes the local copy |
| `orbit artisan <site> -- <command>` | `php artisan` as the site's user, with the site's PHP version: `orbit artisan example.com -- migrate:status`. `laravel` sites only |
| `orbit site new <site> [--type T] [--from-old]` | writes `sites/<site>/` in the project, without touching any server ([site.md](site.md#orbit-site-new)) |
| `orbit site create <site>` | user, key, deploy key on GitHub (with `gh`), clone, `apply` |
| `orbit site migrate <site> [--overwrite] [--down]` | `.env`, databases and `storage/app` from the old server |
| `orbit site remove <site> [--purge] --yes` | removes the site from the server; without `--yes` it shows what it would remove |
| `orbit db create\|password\|drop <site>` | the site's database (MySQL or PostgreSQL, from `DB`) and user; `password` and `drop` need `--yes` ([db.md](db.md)) |
| `orbit db dump <site> -o <file>` | a compressed dump into a local file |
| `orbit db import <site> <file> --yes` | replaces the data with a dump, after a backup |
| `orbit db shell <site>` | the `mysql` or `psql` client with the site's user |
| `orbit backup init\|run\|restore\|check` | restic backups: configuration, backup now, restore (`--yes`), integrity check ([backup.md](backup.md)) |
| `orbit php\|node\|python install <version>` | one more version: PHP from apt, Node in `/opt/node`, Python with uv in `/opt/python` ([runtimes.md](runtimes.md)) |
| `orbit php\|node\|python remove <version> [--yes]` | removes it if no site uses it; without `--yes` shows what it would remove |
| `orbit php repository` | PHP from `packages.sury.org`, in the automatic updates, in place of the old Launchpad PPA ([runtimes.md](runtimes.md#the-php-repository)) |
| `orbit node\|python update` | to the latest patch release (a cron does it every Monday) |
| `orbit redis install` | the `redis-server` package, with the system Redis turned off: each site with `REDIS=on` gets its own ([redis.md](redis.md)) |
| `orbit postgres install` | the `postgresql` package, only on localhost, with `templates/postgres.conf` ([postgres.md](postgres.md)) |
| `orbit monitor init\|test\|run` | alerts with ntfy: configuration (in your terminal), test notification, one run now ([monitor.md](monitor.md)) |
| `orbit dns init\|ttl\|switch` | from your computer: the provider's API keys, the ttl of a site's records, the `A` records from the old server to this one ([dns.md](dns.md)) |
| `orbit dns add\|set\|rm <name> <type> [value]` | one record of a zone: new, changed, removed; with confirmation |
| `orbit service reload\|restart <name>` | a service from `service list`. nginx and PHP-FPM go through `nginx -t` and `php-fpm -t` first: if the test fails, nothing is touched. ssh only `reload`: a failed `restart` would lock you out |
| `orbit cron run <id>` | runs a cron's command now, as its user, with its home and the variables of its file |
| `orbit audit cron` | the security check every night at 4:00 (`/etc/cron.d/srv-audit`); `bootstrap.sh` sets it up |
| `orbit security unban <ip>` | unbans an IP blocked by fail2ban (your own, after too many attempts) |
| `orbit reboot --yes` | reboots the server in 5 seconds; the sites are down for a minute or two |

After `env set` and `env push`, the site sees the new value only after:
- Laravel: `orbit artisan <site> -- optimize`, because the configuration is
  cached;
- Next.js: `orbit restart <site> next`. The `NEXT_PUBLIC_*` variables are
  compiled into the build, so they need `orbit deploy <site>`.

The commands print this hint, and the dashboard offers the right one for the
site's type.

`env pull`, `env push`, `backup init`, `monitor init` and `dns init` move
secrets between your terminal and the server. Run them yourself, not through an
agent ([agents.md](agents.md)).

## orbit doctor

Checks without changing anything:

| Where | What |
|---|---|
| server | services running, `nginx -t` and `php-fpm -t`, fail2ban's `sshd` jail, ufw with 22/80/443, ssh with keys only, `ProtectProc`, automatic updates, reboot required, disk, memory, swap, timezone (`TIMEZONE` in `server.env`, if set), certbot's timer and last renewal, backups configured, monitor running, PHP, Node and Python versions no site uses, failed Node and Python updates, MySQL only on 127.0.0.1 (if installed), PostgreSQL only on localhost (if installed), `orbit` installed |
| server | orphan configuration: nginx files, pools, supervisor, cron or deploy files, and users of the `sites` group, belonging to sites no longer in `sites/` |
| each site | user created, configuration equal to the committed one (empty `plan`), certificate and expiry, supervisor programs running, ssh keys read from root's file, HTTPS response (on the server itself, without DNS), `.env` present, with `DB=mysql` or `DB=pgsql` the database present and the `.env` credentials working (and PHP's `pgsql` extension), last backup successful and less than 30 hours old, the security audit |

An **error** means something doesn't work now: a stopped service, a site
answering 500, a certificate that expires in less than 7 days. A **warning** is
something to fix calmly. `doctor` exits with 1 if at least one check is an
error, so you can use it in a script. `orbit monitor` runs it every 5 minutes
and sends the alerts to your phone ([monitor.md](monitor.md)).

## orbit audit

The security checks of each site, chosen by the kind of project found in the
site's folder (Laravel, PHP, Node, Python):

| What | How |
|---|---|
| packages | the production versions from the lockfiles (`composer.lock`, `package-lock.json`, `uv.lock`, `requirements.txt`), without development dependencies, checked against [OSV](https://osv.dev), which includes the GitHub Security Advisories: known vulnerabilities, severity, the version that fixes them |
| configuration (Laravel) | `APP_DEBUG` on (critical: error pages show code and variables), `APP_ENV` not `production`, empty `APP_KEY`. The `.env` values never leave the server |
| exposure | `/.env`, `/.git/HEAD`, `/.git/config`, `/composer.lock` and `/storage/logs/laravel.log` must not be readable from the web (critical). orbit only checks whether the response is the real file, and doesn't keep it |

Some sites run Node only to build their assets during the deploy, with no
supervisor program running node (no SSR). Their npm vulnerabilities are shown,
marked "build only", but they don't count for `doctor` or the alerts.

The result is stored in `/var/lib/srv/audit.json`, and a cron runs the checks
again every night at 4:00 (log in `/var/log/srv-audit.log`). `doctor` reads the
result in each site's `security` check:
- **error** if there is at least one critical problem, which also means a
  notification from the monitor;
- **warning** for the other problems, or if the last check is more than 3 days
  old.

The server needs to reach `api.osv.dev`.

The fix belongs in the site's repository, not on the server: `composer update
<package>` (or `npm update`, `uv lock --upgrade-package`), commit, deploy. If
the fixed version is in a later major release, the site needs a framework
upgrade.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done (for `plan`: also when there are changes, which are in the output) |
| 1 | error: the message on stderr says what went wrong, and `how to fix:` says what to do. For `doctor`: at least one check is an error |
| 2 | incomplete command: the help is shown |
| other | `deploy` and `artisan` return the exit code of the command they ran |

## Tests

In a checkout of this repository:

```bash
python3 -m unittest                  # the standard library tests; the dashboard's are skipped
.venv/bin/python -m unittest         # with Textual installed: all of them
```

The tests need no server. They check:
- how `site.env` is read;
- that the templates give the same result as `envsubst`;
- the generated files of each fixture site;
- restricted keys, `.env` values and command arguments.

On a real server, `orbit plan --all` is the final check: after a change to
orbit's code, it must show only the differences you meant.
