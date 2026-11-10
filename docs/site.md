# Sites: new, create, migrate, remove

| Command | What it does | What it touches |
|---|---|---|
| `orbit site new <domain> [--type <type>]` | creates `sites/<domain>/` from the templates | only the project |
| `orbit site create <domain>` | user, key, deploy key on GitHub, clone, `apply` | the server and GitHub |
| `orbit site migrate <domain>` | `.env`, databases and `storage/app` from the old server | the server (and the old one, with `--down`) |
| `orbit site remove <domain> --yes` | removes the site from the server ([below](#orbit-site-remove)) | the server and, with `--purge`, GitHub |

A new site, from scratch:

```bash
orbit site new example.com --repo git@github.com:you/example.git
# read the files, adapt deploy.sh, then:
git add sites/example.com && git commit -m "feat: example.com"
orbit site create example.com
orbit env set example.com APP_KEY        # and the other variables, or env pull / env push
orbit deploy example.com
curl -k --resolve example.com:443:203.0.113.10 https://example.com/
# point the DNS here, then:
orbit cert example.com
```

## orbit site new

```bash
orbit site new <domain> [--type laravel|php|static|nextjs] [--from-old] [--user U] [--php 8.4]
                        [--repo git@github.com:...] [--branch main] [--aliases "www.<domain>"]
                        [--npm] [--ssr] [--cert-email ...] [--db mysql] [--storage-link]
                        [--webroot dist] [--port 3000]
```

It writes `site.env` and `deploy.sh`, plus `supervisor.conf` and `cron` when
needed. It doesn't touch any server, and it stops if `sites/<domain>/` already
exists.

`--type` chooses the site type (default `laravel`). The differences between
types are in [site-config.md](site-config.md#site-types). Options that don't
apply to the type are an error:

| Type | Extra options | What it writes in `site.env` |
|---|---|---|
| `laravel` | all of the above, except `--webroot` and `--port` | `TYPE=laravel`, `PHP` |
| `php` | `--php`, `--db mysql`, `--npm`, `--webroot` | `TYPE=php`, `PHP`, `WEBROOT` if given |
| `static` | `--npm`, `--webroot` | `TYPE=static`, no `PHP`; with `--npm` also `NODE` |
| `nextjs` | `--db mysql`, `--port` | `TYPE=nextjs`, `NODE=22`, `PORT` (the first free one from 3000) |

```bash
orbit site new example.com --type static --npm --webroot dist --repo git@github.com:you/example.git
orbit site new app.example.com --type nextjs --repo git@github.com:you/app.git
```

The rest is the same for every type: commit, `orbit site create`,
`orbit deploy`. A `static` site has no `.env`.

Defaults:

| Value | Default |
|---|---|
| `SITE_USER` | the domain without its extension, dots turned into dashes: `staging.example.com` becomes `staging-example` |
| `PHP` | `8.4` |
| `ALIASES` | `www.<domain>` for a second-level domain, nothing for a subdomain |
| `BRANCH` | `main` |
| `CERT_EMAIL` | the one of the first site in `sites/` |

`deploy.sh` comes from `templates/types/<type>/deploy.sh`, keeping or removing
the parts between `# [name]` and `# [/name]`. For `php` and `static` there is
only `npm` (`npm ci` and `npm run build`, with `--npm`). For `laravel`:

| Part | When |
|---|---|
| `npm` (`npm ci`) | `--npm` or `--ssr` |
| `build` (`npm run build`) | `--npm` without `--ssr` |
| `ssr` (`npm run build:ssr`, `inertia:stop-ssr`) | `--ssr`, or if the old site has SSR |
| `sqlite` (`touch database/database.sqlite`) | the site uses SQLite, or neither `--from-old` nor `--db mysql` |
| `queue` (`queue:restart`) | there are queue workers |
| `storage` (`artisan storage:link`) | `--storage-link`, or if `public/storage` is a link on the old site |

It is a starting point: read it and fix it by hand, for example when the assets
are already in the repository and `npm` isn't needed. The warnings at the end
say what to look at: a site with MySQL, a `package.json` without `--npm`, a
cron that runs `queue:work` instead of a worker.

## orbit site create

```bash
orbit site create <domain>
```

Like `apply`, it refuses uncommitted changes. Then:

1. on the server, it creates the user `SITE_USER` and its key
   `~/.ssh/id_ed25519`, and adds GitHub's host key to `known_hosts`;
2. on your computer, with `gh`, it checks whether the key is among the
   repository's deploy keys. If it is missing, it adds it **read-only**, with
   the title `srv <ip> <user>`;
3. on the server, it clones `REPO` (branch `BRANCH`) into
   `/home/<SITE_USER>/<DOMAIN>` and runs `apply`;
4. with `DB=mysql`, it creates the database and the user (`orbit db create`,
   [db.md](db.md)).

You can run it again: the user, key, deploy key and clone that already exist
stay as they are.

Without `gh`, or for a repository that isn't on GitHub, it stops and prints the
key. Add it by hand, **without** write access (on GitHub: Settings → Deploy
keys), then run the command again. GitHub doesn't accept the same key on two
repositories, so every site has its own key.

For a few minutes after a deploy key is added, GitHub can answer
`Permission denied (publickey)` to a `git pull`, because the new key hasn't
reached all its servers yet. If `orbit deploy` fails like that right after
`site create`, wait a couple of minutes and try again.

## orbit site remove

```bash
orbit site remove <domain>                 # shows what it would remove, touches nothing
orbit site remove <domain> --yes           # removes the site
orbit site remove <domain> --purge --yes   # also the user and the home, after a backup
```

It removes everything `apply` wrote outside the home:

- the supervisor programs (they are stopped);
- the file in `/etc/cron.d` and the log rotation;
- nginx and the certificate links;
- the PHP pools, in every version;
- the deploy script and the deploy keys, so GitHub Actions can't get in any
  more;
- the Let's Encrypt certificate (`certbot delete`);
- with `--purge` and `DB=mysql`, also the MySQL database and user, after a
  dump in `/root/backups/`.

Like `apply`, after removing the files it runs `nginx -t` and `php-fpm -t`. If a
test fails, it puts everything back.

Without `--purge`, the user and the home stay, with code, `.env` and data:
running `orbit apply` again brings the site back.

With `--purge`, it first backs up the home to
`/root/backups/<domain>-<date>.tar.gz` (readable only by root), then removes the
user and the home. From your computer, it also removes the site's deploy key
from GitHub, if `orbit site create` added it. Delete the backups in
`/root/backups` by hand when you no longer need them; `orbit doctor` shows the
disk space.

Afterwards, two things are left to do:
- remove `sites/<domain>/` from the project, if the site isn't coming back;
- move or delete the DNS records. A domain that still points to the server gets
  the catch-all's answer: the connection is closed.

## Migrating from an old server

orbit can read an old server managed by Ploi and copy a site from it. Set the
old server in `server.env`:

```bash
OLD_HOST=203.0.113.20
OLD_SSH_USER=root
```

Look at the old server first, read-only:

| Command | What it shows |
|---|---|
| `orbit old sites [--json]` | every site: user, PHP, database, programs, crons |
| `orbit old show <domain> [--json]` | one site in detail: folder, aliases, repository and branch, data size, the commands of its programs and crons |

`old` reads only some values from the old sites' `.env`: the names of the
drivers and of the database, never credentials. It also strips tokens and
passwords from git remotes. In `orbit old sites`, "custom nginx" means nginx
lines that Ploi's template doesn't have.

The whole procedure:

```bash
orbit old show example.com               # what is on the old server
orbit site new example.com --from-old    # sites/example.com/ with those values
# read the files, fix deploy.sh, then:
git add sites/example.com && git commit -m "feat: example.com"
orbit site create example.com            # user, deploy key, clone, apply
orbit site migrate example.com           # data from the old server
orbit deploy example.com
curl -k --resolve example.com:443:203.0.113.10 https://example.com/
# the DNS switch; right before it, the last copy of the data:
orbit site migrate example.com --overwrite --down
orbit dns switch example.com             # with a DNS provider (dns.md); otherwise by hand
orbit cert example.com
```

### What --from-old converts

With `--from-old`, the values come from the old server (PHP, aliases,
repository, branch). In addition:

- supervisor programs become `supervisor.conf`, named `${SITE_USER}-queue`,
  `${SITE_USER}-queue-<queue>` and `${SITE_USER}-ssr`;
- the user's cron lines become `cron`, without Ploi's log;
- in the commands, the old user's folder becomes `/home/${SITE_USER}/${DOMAIN}`,
  and `php`, `/usr/bin/php` or `php8.x` become `php${PHP}`;
- nginx lines that Ploi's template doesn't have (`orbit old show` lists them as
  `nginx`) become `nginx-extra.conf`, when they are simple directives like
  `add_header` or `fastcgi_read_timeout`. Everything else becomes a note to fix
  by hand ([site-config.md](site-config.md#the-sites-nginx)): `location`
  blocks, `include`s of files in `/etc/nginx/ploi/<domain>/`, a root that isn't
  `public/`.

Options given on the command line win over the old server's values.

### Sites with workers and crons

Queue workers and the scheduler must not run on both servers at the same time.
With the same `.env` and a copy of the database, they would run the same jobs
twice: emails, invoices, calls to external services. So if the old site has
programs or crons, `orbit site new --from-old` writes `WORKERS=off` in
`site.env`. `apply` installs everything else, but not `supervisor.conf` or
`cron`, and `orbit doctor` reminds you.

At the switch:

```bash
orbit site migrate <domain> --overwrite --down   # the old site in maintenance mode: its workers and scheduler stop
# remove WORKERS=off from sites/<domain>/site.env, commit
orbit apply <domain>                             # workers and crons start here
orbit dns switch <domain>
orbit cert <domain>
```

With the old site in maintenance mode (`artisan down`), Laravel doesn't start
jobs (`queue:work` waits) or scheduled commands, unless they use
`evenInMaintenanceMode()`. Check the site's code.

## orbit site migrate

```bash
orbit site migrate <domain> [--from <old-user>] [--overwrite] [--down]
```

It copies from the old server to the site's folder on the new one:

- `.env`;
- each `database/*.sqlite`, as a consistent copy made with SQLite's backup,
  not the file while the site is writing to it;
- with `DB=mysql`, the MySQL database ([below](#mysql));
- `storage/app`, without symlinks;
- the paths in `MIGRATE_PATHS` in `site.env`, if any ([below](#more-data-migrate_paths)).

The data streams from the old server to the new one through your computer,
without touching the disk or the screen. On the new server it is written as the
site's user, with `.env` and databases at `600`. Then `apply` runs.

| Option | What it does |
|---|---|
| `--from` | the site's user on the old server, if it isn't the one found in its nginx file |
| `--overwrite` | replaces `.env` and databases that are already there; without it, `migrate` stops |
| `--down` | `laravel` sites only: `artisan down` on the old site before copying, so no write gets lost. Use it only for the last copy, right before the DNS switch: the old site stays in maintenance mode (`artisan up` brings it back) |

At the end, `migrate` lists, **by name only**, the `.env` variables that still
contain the old user's home. Fix them with `orbit env set <domain> KEY`.

### MySQL

`migrate` dumps the database on the old server, as root. It dumps the database
named in `DB_DATABASE` of the old `.env`. Then it loads the dump into the new
database, streaming through your computer without writing it to disk.

The copied `.env` still has the old database's credentials, and `migrate`
replaces them with the new ones. If the new database already has tables,
`migrate` stops; with `--overwrite` it replaces them, after a backup.

### More data: MIGRATE_PATHS

Data that isn't in `storage/app` goes in a list in `site.env`, relative to the
site's folder. An example is the data of a pipeline outside Laravel. `!`
excludes a part:

```
MIGRATE_PATHS="pipeline/data !pipeline/data/cache"
```

- A path can be a file or a folder. A path missing on the old server is
  skipped.
- Absolute paths, `..`, `.git`, `.env`, `database`, `vendor` and
  `node_modules` are not allowed. `migrate` already copies `.env` and the
  databases, and the rest comes from the repository or the deploy.
- Files named `.env*` or that are databases (`.db`, `.sqlite`, `.duckdb`, with
  `-wal` and `-shm`) arrive at `600`, the others at `644`.
- Without `--overwrite`, `migrate` stops if a file listed by name is already
  there. Folders don't stop it, because they may come from the clone with a
  `.gitkeep`.

You can copy a big cache once, while the site is still up. Then leave it out of
the last copy with `--down`, by adding a `!` and committing. That way the site
stays in maintenance mode for less time.

## The first site on a new server

The site's `PHP` version must be installed. Either put it in `PHP_VERSIONS` of
`bootstrap.sh` ([bootstrap.md](bootstrap.md)), or install it later with
`orbit php install <version>`. The same goes for `NODE` and `PYTHON`:
`orbit node install`, `orbit python install` ([runtimes.md](runtimes.md)).
`orbit site new` writes `NODE=22` for sites with `--npm`, `--ssr`, or a program
that runs `node`.
