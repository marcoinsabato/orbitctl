# PHP, Node and Python versions

Each site picks its versions in `site.env`: `PHP=8.4`, `NODE=22`,
`PYTHON=3.12`. Several versions live on the server side by side. orbit
installs, removes and updates them, without manual ssh.

| Command | What it does |
|---|---|
| `orbit php\|node\|python list [--json]` | installed versions and the sites using them |
| `orbit php install 8.3` | one more PHP version, with the same packages and settings as `bootstrap.sh` |
| `orbit node install 22` | the latest Node 22, in `/opt/node/22` |
| `orbit python install 3.12` | the latest Python 3.12, with uv, in `/opt/python`. The first time it also installs uv |
| `orbit php\|node\|python remove <version>` | shows what it would remove; with `--yes` it removes it |
| `orbit node update` | each Node to the latest patch of its major version |
| `orbit python update` | uv to its latest version and each Python to the latest patch |

`remove` refuses if a site still uses that version in `site.env`, or if a site's
`.venv` uses that Python. Change the site first (`site.env`, commit,
`orbit apply`), then remove the version.

`orbit doctor` warns about versions that no site uses any more.

## PHP

PHP comes from Ondřej Surý's repository, `packages.sury.org`, as in
`bootstrap.sh` ([below](#the-php-repository)), with these packages: fpm, cli, sqlite3, mysql, mbstring, xml, curl, zip, intl, bcmath,
gd, opcache, redis, pgsql. `install` also does the following:
- it sets the generic `www` pool to `ondemand`, so no process runs;
- it sets `ProtectProc=invisible` for PHP-FPM;
- it writes the OPcache settings;
- then it restarts PHP-FPM. Requests in progress at that moment are cut off,
  and the restart takes less than a second.

You can run it again: it fixes what is missing, and restarts only if it changed
something.

### OPcache

OPcache keeps compiled PHP files in memory. There is one memory pool per
version: all the sites with the same `PHP=` share it. `orbit php install`
writes `/etc/php/<version>/fpm/conf.d/90-orbit.ini`:

| Setting | Ubuntu | orbit |
|---|---|---|
| `opcache.memory_consumption` | 128 MB | 256 MB |
| `opcache.interned_strings_buffer` | 8 MB | 32 MB |
| `opcache.max_accelerated_files` | 10000 | 32531 |

Ubuntu's values fill up with a handful of Laravel sites on the same version.
Then new files stop being cached. Memory is used only when needed, so a version
with few sites doesn't take the full 256 MB. `opcache.validate_timestamps`
stays on (a check every 2 seconds): after a deploy, PHP sees the new files
without a restart.

`orbit php list` shows each version's memory, files, strings and hit rate.

OPcache can be read only from inside PHP-FPM. orbit sends a small script to the
version's `www` pool, on its socket, over FastCGI. The script is
`/usr/local/lib/orbit/opcache-status.php`, outside the sites' folders.
`orbit doctor` warns (`opcache <version>`) when memory, files or strings are
above 90%, or when OPcache was emptied for lack of space.

PHP updates itself with `unattended-upgrades`. `remove` runs `apt-get purge` on
every `php<version>-*` package and removes `/etc/php/<version>`.

### The PHP repository

`orbit php repository` sets up `packages.sury.org`:
- its key, from the `debsuryorg-archive-keyring` package, in
  `/usr/share/keyrings/`. The package then keeps the key up to date from the
  repository itself;
- the source, `/etc/apt/sources.list.d/php.sources`;
- `origin=deb.sury.org` in `/etc/apt/apt.conf.d/51unattended-upgrades-sites`,
  so PHP updates itself.

`bootstrap.sh` and `orbit php install` run it. You can run it again: it changes
only what is missing.

Servers prepared before December 2026 use Ondřej's Launchpad PPA
(`ppa:ondrej/php`), which is being retired. Its `Label` changed to
`PPA for PHP (deprecated)`, so `apt-get update` fails, and with it
`orbit php|redis|postgres install`. Accepting the new label isn't enough:
when the PPA closes, PHP stops receiving updates without any warning.
`orbit php repository` moves the server. It removes the PPA's source and
replaces `origin=LP-PPA-ondrej-php` in the automatic updates. It doesn't
upgrade or restart anything. The packages are the same, rebuilt with new
versions (`+debsuryorg`), so the next run of `unattended-upgrades` upgrades
PHP and restarts PHP-FPM. To do it yourself when traffic is low:
`apt-get upgrade` on the server. `orbit doctor` warns (`updates`) while a
server still uses the PPA.

In the site's files, always write `php${PHP}`, never plain `php`
([site-config.md](site-config.md#the-sites-files)).

## Node

orbit installs the official nodejs.org binaries, verified against the sha256 in
`SHASUMS256.txt`, into `/opt/node/node-v22.x.y-linux-x64/`. `/opt/node/22` is a
link to the current version. An update downloads the new version next to the
old one, then moves the link. Whoever starts `node` at that moment always finds
a complete version.

With `NODE=22` in `site.env`, `apply` puts `~/bin/node`, `~/bin/npm` and
`~/bin/npx` in the site's home, as links to `/opt/node/22/bin/`. To use them:

- in `deploy.sh`, put `export PATH="$HOME/bin:$PATH"` at the top (the
  templates have it). Then `npm ci` and `npm run build` work as usual;
- in `supervisor.conf`, use the full path:
  `command=/home/${SITE_USER}/bin/node ...`, because supervisor doesn't use the
  user's `PATH`.

`orbit site new` writes `NODE=22` for sites with `--npm` or `--ssr`.

### A system Node from NodeSource

A server set up by hand may have a single Node in `/usr/bin/node`, from
NodeSource. To remove it:

```bash
orbit node remove system        # what it would remove, or which sites still use it
orbit node remove system --yes  # apt purge nodejs, NodeSource's repository and key, its automatic-updates line
```

It refuses if a site without `NODE` in `site.env` runs `node`, `npm` or `npx`
in `deploy.sh`, `supervisor.conf` or `cron`. `orbit doctor` reports a system
Node that nobody uses.

## Python

orbit manages Python with [uv](https://docs.astral.sh/uv/):

- uv lives in `/opt/uv`, installed with the official installer
  (`UV_UNMANAGED_INSTALL`: it doesn't touch shell profiles and doesn't update
  itself);
- `/usr/local/bin/uv` and `uvx` are two-line shell scripts. They run the real
  ones with `UV_PYTHON_INSTALL_DIR=/opt/python`, so deploys, workers, crons and
  PHP calling `uv` all find the same Pythons;
- `/etc/uv/uv.toml` tells uv to use only the Pythons in `/opt/python`
  (`python-preference = "only-managed"`) and to never download one by itself
  (`python-downloads = "manual"`). A site can't install a different Python,
  because `/opt/python` belongs to root.

For each minor version, uv keeps a folder that points to the latest patch
(`cpython-3.12-linux-x86_64-gnu`). The `.venv` environments created by
`uv sync` point there, so `orbit python update` (which runs
`uv python upgrade`) moves them to the new patch without rebuilding them. Old
patches stay on disk.

With `PYTHON=3.12` in `site.env`, `apply` adds `~/bin/python` and
`~/bin/python3`. Usually `uv` is all you need. In `deploy.sh`:

```bash
uv sync --frozen --no-dev
```

The version comes from the project's `.python-version` or `requires-python`.
`PYTHON=` tells orbit which version the site uses, so that orbit doesn't remove
it, and gives the site's shell a `python`.

Ubuntu's own Python (`/usr/bin/python3`, 3.12) stays: orbit itself uses it.

## Updates

| What | How |
|---|---|
| PHP | `unattended-upgrades`, every day, within the same version (8.4.x) |
| Node | `orbit node update`, from the cron `/etc/cron.d/srv-runtimes`, Mondays at 4:00 |
| uv and Python | `orbit python update`, from the same cron, Mondays at 4:15 |

The first `orbit node install` or `orbit python install` writes the cron. The
log is `/var/log/srv-runtimes.log`. If an update fails, `orbit doctor` shows it.

A program that is already running, such as an SSR under supervisor, keeps the
old version until it restarts: run `orbit restart <site>`, or wait for the next
deploy. Moving between major versions (Node 22 to 24, Python 3.12 to 3.13) is
never automatic. You install the new one, change `site.env`, and deploy.
