# orbit apply

`apply` takes the committed configuration of a site, `sites/<domain>/`, writes
it to the server, and reloads the services it touched:

```bash
orbit plan example.com      # what would change
orbit apply example.com
```

`orbit site create`, `orbit site migrate` and `orbit cert` run it by themselves
at the end.

## Isolation between sites

Every site runs as its own user. `apply` enforces the following on every run,
so that a compromised site can't read the others:

| What | Mode | Who can read |
|---|---|---|
| `/home/<SITE_USER>` | `750`, group `<SITE_USER>` | the site's user and nginx; other sites can't get in |
| `www-data` | added to the group `<SITE_USER>` | nginx reads the web root (the first time, nginx gets a restart instead of a reload) |
| `.env`, `database/*.sqlite` | `600` | the site's user only, not even nginx |

Random suffixes in user names don't protect anything: users and paths can be
read from `/etc/passwd` and from nginx's configuration. What matters is the
file modes.

A file copied by hand, such as an `.env` or a new database, goes to `600` at
the next `orbit apply`.

The site's processes (PHP-FPM, supervisor and cron) see in `/proc` only the
processes of their own user (`ProtectProc=invisible`, set by `bootstrap.sh`).

## What it writes

| From | To | Notes |
|---|---|---|
| `sites/<d>/nginx.conf` if present; otherwise `templates/nginx.conf`, with `templates/types/<TYPE>/nginx-locations.conf` in place of `# [locations]`, and `sites/<d>/nginx-extra.conf` (if present) in place of `# [nginx-extra]` | `/etc/nginx/sites-enabled/<DOMAIN>.conf` | |
| `templates/fpm.conf` + `sites/<d>/php.conf` (optional) | `/etc/php/<PHP>/fpm/pool.d/<SITE_USER>.conf` | `laravel` and `php` only. Socket `/run/php/php<PHP>-fpm-<SITE_USER>.sock`. The lines of `php.conf` come after the template and override it |
| `templates/redis-program.conf` (`REDIS=on`), `templates/types/nextjs/program.conf` (`TYPE=nextjs`), `sites/<d>/supervisor.conf` (optional) | `/etc/supervisor/conf.d/<SITE_USER>.conf` | in this order; with `WORKERS=off`, only the first two. Removed from the project, it is removed from the server |
| `templates/redis.conf` (`REDIS=on`) | `/etc/srv/redis/<SITE_USER>.conf` | owned by root ([redis.md](redis.md)) |
| `templates/logrotate.conf` | `/etc/logrotate.d/srv-<SITE_USER>` | the site's `storage/logs/*.log`: daily (or above 50 MB), 14 compressed copies; logrotate runs as the site's user |
| `sites/<d>/cron` (optional) | `/etc/cron.d/<SITE_USER>` | file names in `cron.d` can't contain dots, hence the user and not the domain. Removed from the project, it is removed from the server |
| `sites/<d>/deploy.sh` | `/opt/deploy/<SITE_USER>.sh` | owned by root, `755`: the site's user can run it but not change it |
| | `/home/<SITE_USER>/bin/php`, `node`, `npm`, `npx`, `python` | links to the site's versions, for the user's shell ([runtimes.md](runtimes.md)) |
| `keys/*.pub` | `/etc/ssh/authorized_keys/<SITE_USER>` | owned by root; every key with `restrict,command=` ([deploy.md](deploy.md)); **replaces** the file |
| certificate | `/etc/nginx/certs/<DOMAIN>/{fullchain,privkey}.pem` | symlinks, see below |

## Template variables

Every file of the site goes through a substitution like `envsubst`, including
`deploy.sh`. orbit replaces **only** its own variables, and leaves everything
else alone:
- orbit's variables: `${DOMAIN}`, `${ALIASES}`, `${SITE_USER}`, `${PHP}`,
  `${NODE}`, `${PYTHON}`, `${BRANCH}`, `${UPLOAD_MAX}`, `${REDIS_MEMORY}`,
  `${PORT}`, `${DOCROOT}`;
- nginx's variables (`$uri`, `$host`...) pass through untouched;
- so do bash's variables in `deploy.sh` (`$HOME`, `${f}`...).

The substitution also applies to comments: a comment in `deploy.sh` that
mentions `${PHP}` becomes `8.4`.

## PHP version

`PHP=` in `site.env` decides everything: the FPM pool and, through
`php${PHP}`, the deploy, the crons and the workers. To move a site to another
version, change that line and run `orbit apply`:

- if the new version isn't installed, `apply` stops before touching anything
  and says to run `orbit php install <version>`;
- the pool in the old version is removed, and that version is reloaded.

Deploy scripts, crons and supervisor don't read the user's `PATH`, which is
why their files always say `php${PHP}` and not `php`. In the user's shell
(`sudo -u <user> -i`), `~/bin/php` points to the site's version, so
`php artisan ...` and `composer ...` work without a version number.

## Certificate

- If `/etc/letsencrypt/live/<DOMAIN>` exists (after `orbit cert`), the links
  point there.
- Otherwise they point to the self-signed `ssl-cert-snakeoil` certificate.
  nginx starts anyway, and you can test the site with `curl -k --resolve`.

## Reloads

Only the services whose files changed get reloaded, after a test:

| Changed | Test | Reload |
|---|---|---|
| nginx file, certificate | `nginx -t` | `systemctl reload nginx` |
| `www-data` added to a group | `nginx -t` | `systemctl restart nginx`, because a new group is visible only after a restart |
| PHP pool | `php-fpm<PHP> -t` | `systemctl reload php<PHP>-fpm` |
| supervisor | | `supervisorctl reread && supervisorctl update`, which restarts only the changed programs |
| Redis configuration | | restart of the site's Redis |
| cron | | nothing: cron rereads `/etc/cron.d` by itself |

If a test fails, `apply` **puts the files back as they were** and reloads
nothing. The error message includes the test's output.

## Removing a site

`apply` only adds and updates. To remove a site, use `orbit site remove`
([site.md](site.md#orbit-site-remove)). `orbit doctor` reports files left
behind by sites that are no longer in `sites/`.
