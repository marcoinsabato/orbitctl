# Architecture

How orbit is built, and why. The commands are in [commands.md](commands.md).

## Principles

1. **The repository is the truth.** What a site looks like lives in
   `sites/<domain>/` and in the templates. Nobody changes the server by hand:
   you change a file, commit, and run `orbit apply`. A change made over ssh
   disappears at the next `apply`.
2. **Look before you touch.** `orbit plan` shows what would change, as a diff,
   without changing anything. `orbit apply` does exactly what `plan` shows.
3. **Secrets don't pass through the CLI.** orbit shows only the names of a
   site's `.env` variables. A new value arrives on stdin and never appears on
   screen, so an agent can manage the `.env` without seeing it. The one
   exception is `env pull`: it brings the `.env` to your computer so that you
   can edit it, outside git and only for the person running the command.
4. **Made for agents, comfortable for people.**
   - Commands ask nothing, except for a secret or the confirmation of a few
     changes (`dns`, `env push`). Those take `--yes`.
   - Commands that read have `--json`.
   - Exit codes have a meaning, and errors say what to do.
   - Destructive operations require `--yes`.
5. **Nothing to install, nothing listening.** orbit is Python 3 with only the
   standard library, which Ubuntu already has. There is no daemon and no panel:
   orbit runs only when you start it.

## How it runs

There is one program, `orbit`, and it runs in two places:

```
  your computer (or an agent on it)               the server
  ─────────────────────────────────               ──────────

  orbit plan example.com
    │ 1. packs project + orbitctl (tar)
    │    and sends it over ssh ──────────────────▶ /root/server   (replaced as a whole)
    │ 2. runs itself on the server ──────────────▶ orbit --local plan example.com
    │                                                reads the real state and compares
    ◀──────────────────────── output (text or JSON) ─┘
```

- **On your computer**, orbit doesn't touch anything. It ships the project and
  forwards the command.
- **On the server**, orbit reads and changes the system. This happens with
  `--local`, or whenever `/etc/srv-server` exists. You can also use orbit
  directly on the server: `bootstrap.sh` links it as `/usr/local/bin/orbit`.

What gets shipped:
- **Commands that read, and `plan`**, ship the working tree as it is, so you can
  see the plan of a change before you commit it.
- **`apply`, `cert`, `site create` and `site migrate`** refuse to start while
  there are uncommitted changes in the project, or in orbit itself when it runs
  from a git checkout. What gets applied always matches a precise commit, and
  orbit records that commit on the server in `/var/lib/srv/applied.json`.

`/root/server` is replaced as a whole on every upload. Before uploading, orbit
asks for the fingerprint of what is already there (`/root/server/.srv-hash`, a
sha256 of names, modes and contents). If it matches, nothing is sent. A short
question on the ssh connection that is already open costs about 0.1 seconds,
and the whole package (about 200 KB) about 0.4. orbit keeps one ssh connection
open between commands (`ControlMaster`).

The server doesn't need access to the project's git repository: no deploy key
for it, and no file ownership problems.

## Desired state

For each site, orbit computes a list of **resources**, each with the state it
must have:

| Kind | Example |
|---|---|
| file (content, mode, owner) | `/etc/nginx/sites-enabled/<domain>.conf` |
| symlink | `/etc/nginx/certs/<domain>/fullchain.pem` |
| directory | `/home/<user>/bin` |
| absent file | the pool in the old PHP version |
| mode of an existing file | `.env` at `600` |
| group membership | `www-data` in the site's group |

- `plan` compares every resource with the server and shows the differences.
- `apply` fixes only the ones that differ. Then it reloads only the services it
  touched: nginx, the right version of PHP-FPM, supervisor.

If a test fails (`nginx -t`, `php-fpm -t`), `apply` **puts the files back as they
were** before reloading anything, so a configuration error never leaves the
server broken. The details are in [apply.md](apply.md).

## The project

```
my-server/              the project: one server
  server.env            the server's address (HOST, SSH_USER), TIMEZONE, DNS_PROVIDER, POSTGRES_VERSION, OLD_HOST
  sites/<domain>/       one folder per site: site.env, deploy.sh, optional files
  keys/                 public keys allowed to start deploys (GitHub Actions)
  templates/            optional: files that replace orbit's templates for this project
  AGENTS.md             optional: rules for LLM agents (docs/agents.md)
```

orbit finds the project in the `ORBIT_PROJECT` environment variable. Without
it, orbit looks for a `server.env` in the current directory, then in each
parent directory.

A file in the project's `templates/` replaces the template with the same path
in orbit: `templates/nginx.conf`, `templates/types/laravel/deploy.sh`, and so
on. Copy the original from the package and change it. Every site that uses the
template gets the change at its next `apply`.

## The package

```
src/orbitctl/
  cli.py                commands and arguments
  config.py             reads site.env and server.env (without running them), finds the project
  render.py             templates: ${VAR} like envsubst
  resources.py          the desired state of a site, plan and apply
  remote.py             shipping and forwarding over ssh
  ops.py                status, sites, logs, env, deploy, cert, restart, artisan, site create
  site.py               site new, create, migrate and remove, from your computer
  envfile.py            env pull and push: the .env as a local file
  dns.py                DNS providers (Provider), OVH's signed API, show, switch, records
  doctor.py             the checks of orbit doctor
  monitor.py            doctor every 5 minutes, alerts with ntfy
  audit.py              the sites' security checks: OSV, Laravel configuration, exposed files
  security.py           firewall, fail2ban, ssh, logins, updates
  db.py                 the sites' databases: MySQL here, PostgreSQL handed to postgres.py
  backup.py             restic: init, run, list, restore, check
  redis.py              one Redis per site
  postgres.py           PostgreSQL: install, settings, the sites' databases (DB=pgsql)
  runtimes.py           PHP (apt), Node (/opt/node) and Python (uv, /opt/python) versions
  opcache.py            OPcache status, read through PHP-FPM over FastCGI
  services.py, crons.py the server's services and crons
  old.py                the old server, from your computer: inventory, converting workers and crons
  old_inspect.py        runs on the old server: inventory as JSON
  old_export.py         runs on the old server: a site's data as a tar
  ui.py, tui.py         orbit ui (Textual, optional)
  templates/            templates of the generated files
  bootstrap.sh          prepares an empty server (bash, once)
tests/                  unittest, without a server, on a fake project (tests/fixture)
```

On the server, `/root/server/` contains the project files (`sites/`,
`templates/`, `keys/`, `server.env`), the package in `orbitctl/`, and the
launchers `orbit` and `srv`.

## On the server

| Path | What |
|---|---|
| `/root/server/` | the shipped project and package |
| `/etc/srv-server` | marks the machine as an orbit server: commands run locally |
| `/usr/local/bin/orbit` | the launcher, for root's shell and orbit's crons |
| `/etc/srv/` | secrets that never leave the server: backup keys, ntfy topic, MySQL and PostgreSQL credentials, Redis configurations |
| `/var/lib/srv/` | state: applied commits, monitor state, audit results |
| `/opt/deploy/<user>.sh` | each site's deploy script, owned by root |
| `/etc/ssh/authorized_keys/<user>` | each site's deploy keys, owned by root |
| `/etc/cron.d/srv-*` | orbit's own crons: backups, monitor, audit, runtime updates |

The `srv` names are historical: orbit used to be called `srv`. Renaming the
paths would mean moving data for no benefit.

## Why Python with only the standard library

| Alternative | Why not |
|---|---|
| bash | fine for five commands; plan, diff, JSON and tests become fragile |
| PHP | it would depend on a PHP version on the server, which is exactly what changes from site to site |
| Ansible | plan and diff come for free, but it is slow and verbose, and doesn't help with logs, `.env` and `artisan` |
| Python with libraries | needs an environment to install and keep up to date on the server |

The code must run on Python 3.12, the version that ships with Ubuntu 24.04, and
on Python 3.11 or later on your computer. The only exception is Textual, used by
the optional dashboard (`orbitctl[ui]`) on your computer. Only `tui.py` imports
it.

## LLM agents

orbit is designed so that a coding agent with a terminal can run a server
safely: read freely, change with confirmation, never see a secret. An MCP
server isn't needed, because the agent uses the CLI directly. See
[agents.md](agents.md).
