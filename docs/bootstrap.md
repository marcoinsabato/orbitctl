# Server setup: bootstrap.sh

`bootstrap.sh` prepares a freshly created Ubuntu 24.04. Run it once per server,
as root:

```bash
PHP_VERSIONS="8.3 8.4" /root/server/orbitctl/bootstrap.sh
```

The script is part of the `orbitctl` package. The first orbit command you run
from your computer copies it to the server. For example `orbit status`, which
then fails because the server isn't ready yet.

## Before running it

- **Log in as root with an SSH key.** The script turns off password logins. If
  you can only log in with a password, after ssh reloads you are locked out.
  Most providers let you choose a key when you create the server.
- The provider's firewall, if any, must let TCP 22, 80 and 443 through.
- The package must be on the server (`/root/server/orbitctl/`), because the
  script reads its templates from there.

## What it does, in order

| Step | Detail | Files on the server |
|---|---|---|
| Timezone | `TIMEZONE`, from the environment or from `server.env`; unchanged if not set | |
| orbit | marks the server, links the launcher | `/etc/srv-server`, `/usr/local/bin/orbit` |
| PHP repository | `orbit php repository`: `packages.sury.org` with its key, PHP in the automatic updates, the old Launchpad PPA removed. Before any `apt-get update`, which fails on the PPA ([runtimes.md](runtimes.md#the-php-repository)) | `/etc/apt/sources.list.d/php.sources`, `/etc/apt/apt.conf.d/51unattended-upgrades-sites` |
| Base packages | `apt upgrade`, then nginx, supervisor, sqlite3, ssl-cert, certbot, ufw, fail2ban, unattended-upgrades, restic, git, curl, unzip, gettext-base | |
| PHP | for each version in `PHP_VERSIONS`: fpm, cli, sqlite3, mysql, mbstring, xml, curl, zip, intl, bcmath, gd, opcache, redis, pgsql | `/etc/php/<v>/` |
| Generic pool | each version's `www` pool switches to `pm = ondemand`. It stays, because php-fpm doesn't start without a pool, but it keeps no processes running | `/etc/php/<v>/fpm/pool.d/www.conf` |
| MySQL | with `MYSQL=1`, or if already installed ([db.md](db.md)) | `/etc/mysql/mysql.conf.d/90-srv.cnf` |
| Composer | only if missing | `/usr/local/bin/composer` |
| `/proc` per service | `ProtectProc=invisible` for PHP-FPM, supervisor and cron, so a site's processes see in `ps` only their own user's. It is set per service, not with `hidepid` in fstab, which breaks polkit and logind on Ubuntu. The service restarts only when the file is created | `/etc/systemd/system/<service>.service.d/10-protect-proc.conf` |
| nginx | removes the default site, installs the catch-all (it closes requests for unknown domains), creates the web root for Let's Encrypt | `/etc/nginx/sites-enabled/000-catch-all.conf`, `/var/www/letsencrypt` |
| SSH | no passwords; root with a key only | `/etc/ssh/sshd_config.d/10-hardening.conf` |
| The sites' SSH | the `sites` group: for its users, sshd reads the keys from a root-owned file, not from `~/.ssh`, which the user could change | `/etc/ssh/sshd_config.d/90-sites.conf`, `/etc/ssh/authorized_keys/` |
| ufw | opens OpenSSH and Nginx Full (80, 443), then enables it | |
| fail2ban | enabled with Ubuntu's configuration (`sshd` jail) | |
| Updates | `unattended-upgrades` on: Ubuntu's security updates, and PHP's (`packages.sury.org`, see above). Node and Python don't come from apt: `orbit node\|python update` updates them, on Mondays. No automatic reboot | |
| Swap | a 2 GB file, only if `/swapfile` isn't already active | `/swapfile`, `/etc/fstab` |
| Runtimes | `orbit php install` for each version (OPcache settings), `orbit node install $NODE_MAJOR`: the official nodejs.org binaries, and the cron that updates them ([runtimes.md](runtimes.md)). No system Node in `/usr/bin` | `/opt/node/<major>`, `/etc/cron.d/srv-runtimes` |
| Redis | with `REDIS=1`: `orbit redis install` ([redis.md](redis.md)) | |
| PostgreSQL | with `POSTGRES=1`, or if already installed: `orbit postgres install` ([postgres.md](postgres.md)) | `/etc/postgresql/<v>/main/conf.d/90-srv.conf` |
| Audit | `orbit audit cron`: the sites' security checks every night | `/etc/cron.d/srv-audit` |

## Parameters

| Name | Where | Default | Notes |
|---|---|---|---|
| `PHP_VERSIONS` | environment | `8.4` | versions separated by spaces |
| `MYSQL` | environment | `0` | `1` installs MySQL 8 ([db.md](db.md)); once installed, it is kept up to date |
| `REDIS` | environment | `0` | `1` runs `orbit redis install` ([redis.md](redis.md)) |
| `POSTGRES` | environment | `0` | `1` runs `orbit postgres install` ([postgres.md](postgres.md)); once installed, it is kept up to date |
| `TIMEZONE` | environment or `server.env` | unchanged | for example `Europe/Berlin` |
| `NODE_MAJOR` | top of the script | `22` | the Node version installed in `/opt/node`; others with `orbit node install` |
| `SWAP_SIZE` | top of the script | `2G` | |

## Running it again

You can run it again whenever you want. What happens to each part:

- **Adding a PHP version:** run it again with the full list, for example
  `PHP_VERSIONS="8.3 8.4"`. Alternatively, run `orbit php install <version>`:
  same packages, without upgrading everything ([runtimes.md](runtimes.md)).
  Versions you don't list are **not** removed.
- Every run also does `apt upgrade`.
- Composer isn't updated if it is already there.
- Node `NODE_MAJOR` is brought to the latest patch release. Another
  `NODE_MAJOR` is added next to the old one, which stays until
  `orbit node remove`.
- Swap, ufw rules and SSH files stay as they are.
- The sites' services aren't restarted if nothing changes:
  - PHP-FPM restarts only on the first run;
  - MySQL restarts only if `templates/mysql.cnf` changed;
  - PostgreSQL restarts only if `templates/postgres.conf` changed;
  - nginx and ssh get a reload, so open connections stay.

  `apt upgrade` can restart them if an update of PHP, nginx or MySQL arrives:
  run it when traffic is low.
- MySQL: data and users stay; once installed, `MYSQL=1` is no longer needed.

## Checks after the first run

From your computer, `orbit doctor` does almost all of these checks. By hand:

```bash
ssh root@203.0.113.10             # from another window, before closing the open one
systemctl status nginx php8.4-fpm supervisor fail2ban
fail2ban-client status sshd
ufw status
swapon --show
# PHP must be among the packages unattended-upgrades updates
apt-cache policy | grep sury        # the repository's origin must be o=deb.sury.org
unattended-upgrade --dry-run --debug 2>&1 | grep -i -e 'allowed origins' -e sury
```
