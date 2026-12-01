# PostgreSQL

orbit can install PostgreSQL on the server, next to or instead of MySQL. It
listens only on localhost: the sites connect from the server itself, and it
isn't visible from outside.

Sites with `DB=pgsql` in `site.env` get a database and a role of their own,
with the same `orbit db` commands as MySQL ([db.md](db.md)).

## Installing, once per server

```bash
orbit postgres install
```

It installs Ubuntu's `postgresql` package (PostgreSQL 16 on Ubuntu 24.04),
then writes `templates/postgres.conf` into the main cluster's configuration,
`/etc/postgresql/<version>/main/conf.d/90-srv.conf`:

| Setting | Value | Why |
|---|---|---|
| `listen_addresses` | `localhost` | the sites connect from the server itself; it isn't visible from outside |
| `max_connections` | `50` | the PHP pools are small (`ondemand`, at most 5 processes per site) |
| `shared_buffers` | `256MB` | for a server with 4 GB shared with PHP-FPM, Node and maybe MySQL |
| `effective_cache_size` | `1GB` | how much of the OS cache the planner can count on |

To change a value, copy the template into the project's `templates/postgres.conf`,
edit it, commit, and run `orbit postgres install` again. PostgreSQL restarts
only if the file changed.

You can run it again. On a new server, `POSTGRES=1 bootstrap.sh` does it
([bootstrap.md](bootstrap.md)). Once PostgreSQL is installed, `bootstrap.sh`
runs `orbit postgres install` by itself. The package updates itself with
unattended-upgrades.

The PHP extension (`php<version>-pgsql`) is among the packages of every PHP
version. On a server prepared before it was added, `orbit php install
<version>` adds it; `orbit postgres install` says which versions miss it.

## Access

Ubuntu's defaults stay as they are (`pg_hba.conf`):
- the OS user `postgres` logs in through the local socket with `peer`
  authentication, without a password. orbit, as root, runs `psql` as that
  user;
- other users connect to `127.0.0.1` with a password (`scram-sha-256`).

## A database for a site

In `sites/<domain>/site.env`:

```
DB=pgsql
DB_NAME=example     # optional, default: the site's user with _ instead of -
```

Commit, then:

```bash
orbit db create <domain>              # role, database, credentials in the .env
orbit artisan <domain> -- optimize
orbit artisan <domain> -- migrate
```

The site's PHP needs the `pgsql` extension: `orbit php install <version>`
adds it on a server prepared before it was among the packages. Credentials,
dumps, imports and isolation between sites are in [db.md](db.md). The nightly
backup ([backup.md](backup.md)) includes the dump.

## Commands and checks

| Command | What it does |
|---|---|
| `orbit postgres list [--json]` | version, state, and the databases: size and owner |
| `orbit db create\|dump\|import\|shell\|password\|drop <site>` | a site's database, as for MySQL ([db.md](db.md)) |
| `orbit postgres install` | the package with orbit's settings |
| `orbit service restart\|reload postgresql@16-main` | restarts or reloads the cluster (`orbit service list` shows its name) |
| `orbit service logs postgresql@16-main` | its journal: starts and stops. The server's own log is `/var/log/postgresql/postgresql-16-main.log` |

`orbit doctor` checks that PostgreSQL answers and listens only on localhost.
For each site with `DB=pgsql`: the PHP extension, the database, and the
credentials in the `.env`.
