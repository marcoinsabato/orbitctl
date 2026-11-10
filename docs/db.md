# MySQL

Sites with `DB=mysql` in `site.env` get a MySQL 8 database on the server, with
a user of their own. The others use SQLite, in the site's
`database/database.sqlite`.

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

## Credentials

For each site, `orbit db create` creates two things:
- the database `DB_NAME` (default: the site's user, with `_` instead of `-`);
- the MySQL user `SITE_USER@127.0.0.1`, with a random password.

The password:

- lives in a root-owned file, `/etc/srv/mysql/<user>.cnf` (mode `600`);
- goes from there into the site's `.env`: `DB_CONNECTION=mysql`,
  `DB_HOST=127.0.0.1`, `DB_PORT=3306`, `DB_DATABASE`, `DB_USERNAME`,
  `DB_PASSWORD`;
- never passes through the terminal, and nobody needs to know it. To get into
  the database there is `orbit db shell`.

If the `.env` doesn't exist yet, for a site that was just created, the
credentials stay in root's file. Later, `orbit site migrate` writes them, or
`orbit db create` run again once the `.env` exists.

## Commands

| Command | What it does |
|---|---|
| `orbit db list [--json]` | the databases on the server: size, tables, site |
| `orbit db create <site>` | database and user, if missing; then the credentials in the `.env`. You can run it again |
| `orbit db dump <site> -o <file>.sql.gz` | a compressed dump into a local file, readable only by you (`600`). It never goes to the terminal |
| `orbit db import <site> <file> --yes` | empties the database and loads a `.sql` or `.sql.gz` dump into it, after a backup if the database had tables |
| `orbit db shell <site>` | the `mysql` client, with the site's user |
| `orbit db password <site> --yes` | a new password: in MySQL, in root's file and in the `.env` |
| `orbit db drop <site> --yes` | a backup dump in `/root/backups/`, then removes the database, the user and the credentials |

After `create` or `password` changed the `.env`, Laravel sees the new value only
after `orbit artisan <site> -- optimize`.

Dumps use `--single-transaction`, so the site stays up and the dump is
consistent. Delete the backups in `/root/backups/` by hand when you no longer
need them.

A dump and `db shell` show the site's data. Keep them away from agents
([agents.md](agents.md)).

## Checks

`orbit doctor` checks that MySQL is running and listens only on `127.0.0.1`.
For each site with `DB=mysql`, it checks that the database exists and that the
credentials in the `.env` actually work.

Migrating a MySQL site from an old server is in
[site.md](site.md#mysql).
