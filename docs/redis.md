# Redis

Redis for the queues, cache and sessions of Laravel sites. **Every site gets
its own Redis**, just as it gets its own PHP pool. It runs as the site's user,
supervisor starts it, and it listens only on a socket in the site's home
(`~/.redis/redis.sock`), with no TCP port.

## Why one per site

Every user on the server could reach a single shared Redis on
`127.0.0.1:6379`, so one site could read the others' queues and sessions.
Redis ACLs aren't enough: `php artisan cache:clear` runs `FLUSHDB` and would
empty the other sites' caches too. With one Redis per site:

- the socket is `700`, in the site's home. Only that site's PHP-FPM, workers
  and crons (and root) can get in, with no password;
- a `FLUSHDB` touches only that site;
- the memory limit is per site, so one site can't fill the others' memory.

An empty Redis takes a few MB.

## Installing, once per server

```bash
orbit redis install
```

It installs Ubuntu's `redis-server` package, then stops and masks its system
service, the one on `127.0.0.1:6379`. Only the program stays, for the sites'
Redis instances.

It also writes `vm.overcommit_memory = 1` in
`/etc/sysctl.d/90-srv-redis.conf`, as Redis asks at startup. Without it,
background saves to disk can fail.

You can run it again. On a new server, `REDIS=1 bootstrap.sh` does it
([bootstrap.md](bootstrap.md)). The package updates itself with
unattended-upgrades. A Redis that is already running uses the new version at
its next restart (`orbit restart <site> redis`).

The PHP extension (`php<version>-redis`, phpredis) is among the packages of
every PHP version.

## Turning it on for a site

In `sites/<domain>/site.env`:

```
REDIS=on
REDIS_MEMORY=128mb      # optional, default 128mb
```

Then commit and `orbit apply <domain>`. `apply` writes:

| File | What |
|---|---|
| `/etc/srv/redis/<user>.conf` | the configuration, from `templates/redis.conf`. It belongs to root, so the site can't change its own memory limit |
| `/home/<user>/.redis/` | data and socket, `700` |
| `/etc/supervisor/conf.d/<user>.conf` | the program `<user>-redis`, first, before the workers. It is there even with `WORKERS=off`, because the site needs its cache and sessions even without workers |

If `/etc/srv/redis/<user>.conf` changes, `apply` restarts the site's Redis.
When `REDIS=on` is removed from `site.env`, `apply` stops the program and
removes the configuration. The data in `~/.redis` stays.

## Laravel's .env

The socket isn't a secret, but the `.env` changes only through
`orbit env set` (`<user>` is `SITE_USER`):

```bash
echo phpredis                       | orbit env set <domain> REDIS_CLIENT
echo /home/<user>/.redis/redis.sock | orbit env set <domain> REDIS_HOST
echo 0                              | orbit env set <domain> REDIS_PORT
echo redis | orbit env set <domain> CACHE_STORE      # CACHE_DRIVER up to Laravel 10
echo redis | orbit env set <domain> SESSION_DRIVER
```

With `REDIS_PORT=0`, phpredis uses the socket. Then run
`orbit artisan <domain> -- config:cache` or a deploy. `orbit artisan <domain> --
about` shows the drivers.

Cache and sessions move without preparation: cached values are lost, and
logged-in users log in again.

### Queues

Queues need more care:

1. **`retry_after` longer than the worker's `--timeout`.** In the `redis`
   connection of `config/queue.php` the default is 90 seconds
   (`REDIS_QUEUE_RETRY_AFTER`). A longer job would be handed to another worker
   while the first one is still working, and it would run twice. This applies
   to every Redis connection the workers use.
2. **`block_for`:** with `5`, the worker waits for jobs inside Redis, instead of
   polling the queue every `--sleep` seconds.
3. **Jobs already queued in the database stay there.** Change
   `QUEUE_CONNECTION` (and `queue:work redis` in `supervisor.conf`) when the
   `jobs` table is empty. Alternatively, keep a worker on the `database`
   connection for a while, until it drains.

With `maxmemory-policy volatile-lru`, at the memory limit Redis evicts only
keys with an expiry (cache, sessions). Jobs don't expire, so they aren't lost.
If memory really runs out, Redis refuses new writes and Laravel throws errors.
In that case, raise `REDIS_MEMORY`.

Data goes to disk every second (`appendonly yes`), so a restart loses at most
the last second. The nightly backup ([backup.md](backup.md)) doesn't copy
`~/.redis`: queues and cache aren't preserved.

## Commands and checks

| Command | What it does |
|---|---|
| `orbit redis list [--json]` | the sites' Redis: running, memory used, keys |
| `orbit redis install` | the package, with the system service off |
| `orbit logs <domain> redis` | the site's Redis log (`~/redis.log`) |
| `orbit restart <domain> redis` | restarts the site's Redis. `orbit restart <domain>` without a name restarts only the workers |

`orbit doctor` checks that the system Redis is masked. For each site with
`REDIS=on`, it checks that the PHP extension is there and that Redis answers on
the socket. `orbit monitor` alerts if the `<user>-redis` program stops, as it
does for workers.
