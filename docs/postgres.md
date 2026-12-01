# PostgreSQL

orbit can install PostgreSQL on the server, next to or instead of MySQL. It
listens only on localhost: the sites connect from the server itself, and it
isn't visible from outside.

orbit installs and checks PostgreSQL. It doesn't create databases and users
for each site yet, as `orbit db` does for MySQL: create them by hand (see
[below](#a-database-for-a-site)).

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

As root on the server, with the site's user (`SITE_USER`) as the name:

```bash
runuser -u postgres -- createuser --pwprompt <user>
runuser -u postgres -- createdb --owner <user> <user>
```

Then the site's `.env`, through `orbit env set` so the password never lands in
a file you commit:

```bash
echo pgsql     | orbit env set <domain> DB_CONNECTION
echo 127.0.0.1 | orbit env set <domain> DB_HOST
echo 5432      | orbit env set <domain> DB_PORT
echo <user>    | orbit env set <domain> DB_DATABASE
echo <user>    | orbit env set <domain> DB_USERNAME
orbit env set <domain> DB_PASSWORD      # asked without echo
orbit artisan <domain> -- optimize
```

The nightly backup ([backup.md](backup.md)) doesn't dump PostgreSQL databases
yet.

## Commands and checks

| Command | What it does |
|---|---|
| `orbit postgres list [--json]` | version, state, and the databases: size and owner |
| `orbit postgres install` | the package with orbit's settings |
| `orbit service restart\|reload postgresql@16-main` | restarts or reloads the cluster (`orbit service list` shows its name) |
| `orbit service logs postgresql@16-main` | its journal: starts and stops. The server's own log is `/var/log/postgresql/postgresql-16-main.log` |

`orbit doctor` checks that PostgreSQL answers and listens only on localhost.
