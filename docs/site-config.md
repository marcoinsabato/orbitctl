# Site configuration

Each site has a folder `sites/<domain>/` in the project. The folder's name is
the site's main domain, and it is the argument of every command.

## site.env

```bash
DOMAIN=example.com
TYPE=laravel
ALIASES="www.example.com"
SITE_USER=example
PHP=8.4
REPO=git@github.com:example/example.git
BRANCH=main
CERT_EMAIL=admin@example.com
```

| Variable | Use | Notes |
|---|---|---|
| `DOMAIN` | the main domain. It names the site's folder in the home, the nginx file and the certificate | equal to the folder name in `sites/` |
| `TYPE` | site type: `laravel`, `php`, `static`, `nextjs` ([below](#site-types)) | optional, default `laravel` |
| `ALIASES` | other names, separated by spaces, redirected (301) to the main domain | can be empty (`ALIASES=""`) |
| `SITE_USER` | the site's Linux user. It also names the pool, the supervisor file and the cron file | no dots; one per site |
| `PHP` | the site's PHP-FPM version | required for `laravel` and `php`. It must be installed: `orbit php install <version>` ([runtimes.md](runtimes.md)). In a `static` or `nextjs` site it is optional, and it only adds `~/bin/php`, without a pool |
| `NODE` | the site's Node major version (`22`). `apply` adds `~/bin/node`, `npm`, `npx` | optional (required for `nextjs`). Install it with `orbit node install` |
| `PYTHON` | the site's Python version (`3.12`), for `uv` and `~/bin/python` | optional. Install it with `orbit python install` |
| `REPO` | the repository's SSH address | not HTTPS: deploy keys work only over SSH |
| `BRANCH` | the branch `orbit site create` clones and `deploy.sh` pulls | write `${BRANCH}` in `deploy.sh` |
| `CERT_EMAIL` | email for Let's Encrypt (expiry notices) | |
| `DB` | `mysql` for a MySQL database, `pgsql` for PostgreSQL ([db.md](db.md)). Without it, a Laravel site uses SQLite | optional |
| `DB_NAME` | the database name | optional, default: the user with `_` instead of `-` |
| `DB_LOCALE` | `pgsql` only: the database's ICU collation (`de`, `en-US`), fixed when `orbit db create` creates it ([postgres.md](postgres.md#collation)) | optional. Without it, the cluster's default |
| `WEBROOT` | `php` and `static` only: nginx's root, relative to the site's folder (`public`, `dist`) | optional. Default: the site's folder |
| `PORT` | `nextjs` only: the port of `next start`, on `127.0.0.1`. One per site | required for `nextjs`; `site new` picks the first free one from 3000 |
| `WORKERS` | `off`: `apply` doesn't install the programs of `supervisor.conf` and the site's `cron` (or removes them); `orbit doctor` reports it | optional, default `on`. Useful during a migration ([site.md](site.md#sites-with-workers-and-crons)) |
| `REDIS` | `on`: a Redis for the site, on the socket `~/.redis/redis.sock` ([redis.md](redis.md)) | optional, default `off`. First: `orbit redis install` |
| `REDIS_MEMORY` | the memory limit of the site's Redis (`maxmemory`) | optional, default `128mb`; `mb` or `gb` |
| `MIGRATE_PATHS` | more data for `orbit site migrate`, outside `storage/app`; `!` excludes ([site.md](site.md#more-data-migrate_paths)) | optional; paths relative to the site's folder |
| `UPLOAD_MAX` | the maximum request size: nginx (`client_max_body_size`) and PHP (`upload_max_filesize`, `post_max_size`) | optional, default `64M` |

`site.env` looks like a shell file, but orbit parses it without running it.
Put values with spaces in quotes. No secrets here: passwords live in the site's
`.env`, on the server.

## Site types

`TYPE` chooses the nginx template, the starting `deploy.sh`, and what `apply`
installs. Without `TYPE`, the site is `laravel`.

| Type | nginx root | PHP-FPM | Programs | `deploy.sh` from `site new` |
|---|---|---|---|---|
| `laravel` | `public/` | the site's pool | those in `supervisor.conf` (workers, SSR) | composer, `migrate`, `optimize`, plus the chosen parts ([site.md](site.md#orbit-site-new)) |
| `php` | `WEBROOT`, or the site's folder | the site's pool | those in `supervisor.conf` | `git pull`, composer if there is a `composer.json`; with `--npm` also `npm ci` and `npm run build` |
| `static` | `WEBROOT`, or the site's folder | no | those in `supervisor.conf` | `git pull`; with `--npm` also `npm ci` and `npm run build` |
| `nextjs` | (everything goes to Next.js) | no | `${SITE_USER}-next`: `next start` on `127.0.0.1:${PORT}`, running even with `WORKERS=off` | `npm ci`, `npm run build`, then stops `next start`, and supervisor starts it again with the new build |

- **php:**
  - `location /` tries the file, then `index.php` (front controller).
  - With the root in the site's folder, `vendor/`, `node_modules/` and the
    composer and npm files can't be read from the web.
  - Hidden files (`.env`, `.git`) are blocked for every type.
- **static:**
  - `/page` also finds `page.html`.
  - The 404 page is `/404.html`, if it exists.
  - For a site with a build step (Astro, Vite...), set `WEBROOT=dist`, or
    wherever the build ends up.
- **nextjs:**
  - nginx passes every request to `next start`, which reads the site's `.env`
    when it starts.
  - A changed variable needs `orbit restart <site> next`. The `NEXT_PUBLIC_*`
    variables are compiled into the build, so they need `orbit deploy <site>`.
  - The log is `orbit logs <site> next`.
  - The first `orbit deploy` starts the program, which had no build before.
  - During `npm ci` and `npm run build` the old version keeps running on the
    same files, so a page can fail for a few seconds.
- **Laravel only:**
  - `orbit artisan`, `orbit site migrate --down`, and `orbit doctor`'s `.env`
    check.
  - Backups and `site migrate` copy `.env`, databases and `storage/app` when
    they exist, for every type.

## The site's files

| File | Required | What it does |
|---|---|---|
| `site.env` | yes | see above |
| `deploy.sh` | yes | the deploy steps ([deploy.md](deploy.md)) |
| `supervisor.conf` | no | programs that always run: SSR, queue workers |
| `cron` | no | lines in `/etc/cron.d` format, with the user |
| `php.conf` | no | the site's PHP settings, appended to the pool |
| `nginx-extra.conf` | no | lines added to the HTTPS server block of the nginx template ([below](#the-sites-nginx)) |
| `nginx.conf` | no | replaces the nginx template for this site |

All these files can use the following variables ([apply.md](apply.md#template-variables)):
- `${DOMAIN}`, `${ALIASES}`, `${SITE_USER}`, `${BRANCH}`;
- `${PHP}`, `${NODE}`, `${PYTHON}`;
- `${UPLOAD_MAX}`, `${REDIS_MEMORY}`, `${PORT}`;
- `${DOCROOT}`: nginx's root, as a full path.

To run PHP, always write `php${PHP}`, never plain `php`. With several versions
installed, `php` is the system default, not the site's version.

To run Node:
- in `supervisor.conf` and `cron`, write the full path
  `/home/${SITE_USER}/bin/node`;
- in `deploy.sh`, plain `node` or `npm` work after
  `export PATH="$HOME/bin:$PATH"` ([runtimes.md](runtimes.md)).

### Example: PHP settings

`sites/<domain>/php.conf`, in PHP-FPM pool format:

```ini
php_admin_value[memory_limit] = 256M
php_admin_value[max_execution_time] = 120
request_terminate_timeout = 120
pm.max_children = 10
```

They apply only to this site, and only to web requests. `artisan` commands,
crons and workers use the CLI's `php.ini`. There, pass a value with `-d`, for
example `php${PHP} -d memory_limit=512M artisan ...`.

For uploads, `UPLOAD_MAX` in `site.env` is enough: it sets nginx and PHP
together.

### Example: Laravel's scheduler

`sites/<domain>/cron`:

```
* * * * * ${SITE_USER} cd /home/${SITE_USER}/${DOMAIN} && php${PHP} artisan schedule:run >> /dev/null 2>&1
```

`/etc/cron.d` needs the user after the five time fields, and the file must end
with a newline.

### Example: a queue worker

`sites/<domain>/supervisor.conf`:

```ini
[program:${SITE_USER}-queue]
command=php${PHP} /home/${SITE_USER}/${DOMAIN}/artisan queue:work --sleep=3 --tries=3 --max-time=3600
directory=/home/${SITE_USER}/${DOMAIN}
user=${SITE_USER}
numprocs=1
process_name=%(program_name)s_%(process_num)02d
autostart=true
autorestart=true
stopwaitsecs=3600
redirect_stderr=true
stdout_logfile=/home/${SITE_USER}/queue.log
stdout_logfile_maxbytes=5MB
```

Every `[program:...]` must start with `${SITE_USER}-`, because supervisor's
names are shared by all the sites.

## Templates

| File | What it contains |
|---|---|
| `nginx.conf` | the part shared by every type. Port 80 serves only Let's Encrypt and redirects to HTTPS. On 443: aliases redirected to the main domain, root `${DOCROOT}`, hidden files blocked, no access log, gzip also for CSS, JS, JSON, SVG and fonts (Ubuntu's nginx compresses only HTML). The type's locations replace `# [locations]` |
| `types/<type>/nginx-locations.conf` | the type's locations. `laravel`: front controller, PHP on the pool's socket, `/build/` (Vite, hashed names) with `expires max`. `php`, `static`, `nextjs`: [above](#site-types) |
| `types/<type>/deploy.sh` | the starting `deploy.sh` of `orbit site new --type <type>` |
| `types/nextjs/program.conf` | the supervisor program of `next start` |
| `fpm.conf` | an `ondemand` pool: at most 5 processes, stopped after 120 s without requests, requests stopped after 60 s, uploads up to `UPLOAD_MAX` |
| `redis.conf`, `redis-program.conf` | the Redis of a site with `REDIS=on`: socket only, in the home, memory limit, data on disk every second; its supervisor program, before the workers ([redis.md](redis.md)) |
| `logrotate.conf` | rotation of the site's `storage/logs/*.log` |
| `catch-all.conf` | unknown domains: on HTTP the connection is closed (444), on HTTPS the handshake is refused |
| `mysql.cnf` | MySQL's settings ([db.md](db.md)) |
| `github-deploy.yml` | the deploy workflow, to copy into the site's repository ([deploy.md](deploy.md)) |
| `site/site.env` | the starting `site.env` of `orbit site new` |

The templates live in the package (`src/orbitctl/templates/`). To change one
for your server, copy it to the same path in the project's `templates/` folder:
orbit uses the project's file instead. `orbit plan --all` shows what the change
does to every site.

## The site's nginx

To add something to the template, use `sites/<domain>/nginx-extra.conf`. Its
content goes in the HTTPS `server` block, in place of the template's
`# [nginx-extra]` line, before `location /`:

```nginx
# sites/staging.example.com/nginx-extra.conf
add_header X-Robots-Tag "noindex, nofollow" always;
fastcgi_read_timeout 300s;
location /old-page { return 301 https://${DOMAIN}/new-page; }
```

- **What goes here:** headers, redirects, FastCGI timeouts and buffers, basic
  auth, more `location` blocks.
- **Shared template:** the rest of the template stays shared, so its updates
  reach this site too.
- **Variables:** the same as in the other files (`${DOMAIN}`,
  `${SITE_USER}`...).
- **Checks:** `orbit plan` shows the final nginx file. `orbit apply` tests it
  with `nginx -t` before reloading nginx, and if the test fails, it puts
  everything back.
- **FastCGI buffers:** with `fastcgi_buffer_size` or
  `fastcgi_busy_buffers_size` you also need `fastcgi_buffers 32 32k;`.
  Otherwise the `server` block uses the default buffers (8 × 4k), and `nginx -t`
  rejects the configuration. `site new --from-old` adds it by itself.
- **`location` order:** a regex `location ~ ...` in `nginx-extra.conf` comes
  before the template's PHP location, so it wins.

If no type covers a site, it uses its own `sites/<domain>/nginx.conf`. Examples
are a root outside the site's folder, or WordPress rules. Start from the final
file that `orbit plan` shows. If the site also has `nginx-extra.conf`, its
`nginx.conf` must contain the `# [nginx-extra]` line; without it, orbit stops
with an error and applies nothing.

Directives that go outside the `server` block, like `fastcgi_cache_path` for a
FastCGI cache, don't have a file of their own yet. Put them in the site's
`nginx.conf`.

## Adding a site

`orbit site new <domain> [--type <type>]` creates the folder from
`templates/site/` and `templates/types/<type>/`. With `--from-old`, it takes
the values, workers and crons from the old server. The rest of the procedure is
in [site.md](site.md).
