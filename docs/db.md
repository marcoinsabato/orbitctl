# Databases: MySQL and PostgreSQL

A site gets a database on the server, with a user of its own, through `DB` in
`site.env`:

| `DB` | Database | Installed with |
|---|---|---|
| `mysql` | MySQL 8 | `MYSQL=1 bootstrap.sh` ([below](#installing-mysql)) |
| `pgsql` | PostgreSQL 16, or the version in `POSTGRES_VERSION` | `orbit postgres install` ([postgres.md](postgres.md)) |
| nothing | SQLite, in the site's `database/database.sqlite` | |

The `orbit db` commands are the same for both. orbit picks MySQL or PostgreSQL
from the site's `DB`.

## Installing MySQL

Once per server, on the server:

```bash
MYSQL=1 /root/server/orbitctl/bootstrap.sh
```

It installs Ubuntu's `mysql-server` (MySQL 8.0), with `templates/mysql.cnf` in
`/etc/mysql/mysql.conf.d/90-srv.cnf`:

| Setting | Value | Why |
|---|---|---|
| `bind-address` | `127.0.0.1` | the sites connect from the server itself; it isn't visible from outside |
| `mysqlx` | `0` | the second protocol (port 33060) isn't needed |
| `innodb_buffer_pool_size` | `512M` | for a server with 4 GB shared with PHP-FPM and Node; change it in the project's `templates/mysql.cnf` |
| `max_connections` | `50` | the PHP pools are small (`ondemand`, at most 5 processes per site) |
| `performance_schema` | `OFF` | about 200 MB less RAM |

Running `bootstrap.sh` again updates the configuration if `mysql.cnf` changed.
Once MySQL is installed, `MYSQL=1` isn't needed any more. `root` logs into
MySQL with `auth_socket`, without a password. orbit runs as root and logs in
that way.

PostgreSQL is installed with `orbit postgres install`: see
[postgres.md](postgres.md).

## Credentials

For each site, `orbit db create` creates two things:
- the database `DB_NAME` (default: the site's user, with `_` instead of `-`);
- a user named after the site's user (`SITE_USER`), with a random password.
  In MySQL that is `SITE_USER@127.0.0.1`; in PostgreSQL a role with `LOGIN`,
  which owns the database.

The password:

- lives in a root-owned file (mode `600`): `/etc/srv/mysql/<user>.cnf` for
  MySQL, `/etc/srv/postgres/<user>.pgpass` for PostgreSQL;
- goes from there into the site's `.env`: `DB_CONNECTION` (`mysql` or
  `pgsql`), `DB_HOST=127.0.0.1`, `DB_PORT` (`3306` or `5432`), `DB_DATABASE`,
  `DB_USERNAME`, `DB_PASSWORD`;
- never passes through the terminal, nor through a process's command line.
  Nobody needs to know it. To get into the database there is `orbit db shell`.

If the `.env` doesn't exist yet, for a site that was just created, the
credentials stay in root's file. Later, `orbit site migrate` writes them, or
`orbit db create` run again once the `.env` exists.

### Isolation between sites

- MySQL: the site's user has privileges only on its own database.
- PostgreSQL: the database belongs to the site's role, and `CONNECT` is
  revoked from `PUBLIC`. Another site's role can't even connect to it.

## Commands

| Command | What it does |
|---|---|
| `orbit db list [--json]` | the databases on the server, MySQL and PostgreSQL: engine, size, tables, site |
| `orbit db create <site>` | database and user, if missing; then the credentials in the `.env`. You can run it again |
| `orbit db dump <site> -o <file>.sql.gz` | a compressed dump into a local file, readable only by you (`600`). It never goes to the terminal |
| `orbit db import <site> <file> --yes` | empties the database and loads a `.sql` or `.sql.gz` dump into it, after a backup if the database had tables |
| `orbit db shell <site>` | the `mysql` or `psql` client, with the site's user |
| `orbit db password <site> --yes` | a new password: in the database, in root's file and in the `.env` |
| `orbit db drop <site> --yes` | a backup dump in `/root/backups/`, then removes the database, the user and the credentials |

After `create` or `password` changed the `.env`, Laravel sees the new value only
after `orbit artisan <site> -- optimize`.

The site stays up during a dump:
- MySQL: `mysqldump --single-transaction`;
- PostgreSQL: `pg_dump`, always consistent. The dump has no owners and no
  grants (`--no-owner --no-privileges`), so it loads into any site's
  database.

`import` into PostgreSQL runs as the site's role, so the tables belong to the
site. A dump made elsewhere must not contain `OWNER TO` or `GRANT` for other
roles: make it with `pg_dump --no-owner --no-privileges`. `import` and `drop`
close the site's open connections to the database first.

Delete the backups in `/root/backups/` by hand when you no longer need them.

A dump and `db shell` show the site's data. Keep them away from agents
([agents.md](agents.md)).

## Moving a site from MySQL to PostgreSQL

orbit doesn't convert data between the two. For a Laravel site whose data you
can rebuild with migrations:

1. while `site.env` still says `DB=mysql`: `orbit db drop <site> --yes`. It
   keeps a dump in `/root/backups/`. Once `DB` changes, orbit no longer manages
   the old MySQL database;
2. `DB=pgsql` in `site.env`, commit, `orbit db create <site>`: the `.env`
   now points to PostgreSQL;
3. `orbit artisan <site> -- optimize`, then `-- migrate`.

With data to keep, convert the MySQL dump with a tool such as `pgloader`
first, then `orbit db import`.

## Checks

`orbit doctor` checks that MySQL is running and listens only on `127.0.0.1`,
and that PostgreSQL listens only on localhost. For each site with `DB`, it
checks that:
- the database exists;
- the credentials in the `.env` actually work;
- with `DB=pgsql`, the site's PHP has the `pgsql` extension.

Migrating a MySQL site from an old server is in
[site.md](site.md#mysql).
