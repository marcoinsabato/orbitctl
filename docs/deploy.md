# Deploys

## Two flows

There are two repositories, and two separate flows:

- **the orbit project**: how the server is configured. It changes rarely, and
  a person applies it, as root.
- **the site's repository**: the site's code. It changes on every push, and it
  goes live by itself, as the site's user.

```
  your computer                GitHub                             the server
  ─────────────                ──────                             ──────────

  FLOW 1: the server's configuration (by hand, as root)

  orbit project
  (sites/, templates/, keys/)
       │  orbit apply <domain>: ships the project (tar over ssh)
       └───────────────────────────────────────────────────────▶ /root/server
                                                                  orbit --local apply <domain>
                                                                    ├─ nginx, PHP pool, supervisor, cron
                                                                    ├─ /opt/deploy/<user>.sh
                                                                    └─ /etc/ssh/authorized_keys/<user>

  FLOW 2: the site's code (automatic, as the site's user)

  site repo ── push main ─▶ site repo
                               │
                               ▼
                          GitHub Actions
                               │  ssh <user>@server                      key 2: DEPLOY_KEY
                               └────────────────────────────────▶ sshd: the key has command=
                                                                  only /opt/deploy/<user>.sh runs
                                                                    │
                           site repo ◀──── git pull ────────────────┤    key 1: deploy key,
                                                                    │    read-only
                                                                    ├─ composer install, npm ci
                                                                    ├─ php artisan migrate, optimize
                                                                    └─ site updated
```

The two keys:

| | Who gets in where | Private key | Public key |
|---|---|---|---|
| key 1, deploy key | the server reads the site's repository | `~/.ssh/id_ed25519` of the site's user, one per site | GitHub, in the site's repository (Deploy keys, read-only) |
| key 2, `DEPLOY_KEY` | GitHub Actions starts the deploy on the server | the `DEPLOY_KEY` secret of the sites' repositories | `keys/` in the project, then `/etc/ssh/authorized_keys/<user>` |

Flow 1 never starts by itself: a person always applies a change to the server,
with `orbit apply`. Flow 2 uses the script that flow 1 put in `/opt/deploy/`,
so a push to the site can't change the deploy steps.

## Running a deploy by hand

```bash
orbit deploy example.com
```

## The site's deploy.sh

It lives in `sites/<domain>/deploy.sh`. `orbit apply` installs it as
`/opt/deploy/<SITE_USER>.sh`, owned by root. The site's user can run it but not
change it. Because it lives in `/opt`, the user can't delete and replace it
either, as they could in their home. It is an ordinary script with the site's
steps; for a Laravel site with Inertia SSR:

1. `git pull --ff-only` (it stops if someone changed the files on the server)
2. `composer install --no-dev --optimize-autoloader`
3. `npm ci --omit=dev`, because Inertia's SSR imports its dependencies at
   runtime
4. `php artisan migrate --force`
5. `php artisan optimize`
6. `php artisan inertia:stop-ssr`: supervisor restarts it with the new bundle

The deploy runs as the site's user, so it can't touch nginx, PHP-FPM or
supervisor. To restart a program under supervisor, stop it from the
application, as `inertia:stop-ssr` does. For queue workers, use
`php artisan queue:restart`.

When you write one:

- `orbit apply` passes it through the template substitution
  ([apply.md](apply.md#template-variables)). Write `cd ~/${DOMAIN}`,
  `git pull origin ${BRANCH}`, `php${PHP} artisan ...` and
  `php${PHP} /usr/local/bin/composer ...`, and the values come from `site.env`.
  With several PHP versions installed, plain `php` would be the system's
  default, not the site's.
- Put `set -euo pipefail` at the top. At the first error the deploy stops, and
  GitHub Actions marks it as failed.

## Who can start a deploy: keys/

`orbit apply` writes the public keys in `keys/*.pub` into
`/etc/ssh/authorized_keys/<SITE_USER>` for every site, each one prefixed with:

```
restrict,command="/opt/deploy/<SITE_USER>.sh" ssh-ed25519 AAAA... github-actions
```

- `command=`: whatever command the client asks for, the server runs only the
  site's deploy.
- `restrict`: no terminal, no port forwarding (which would give access to
  MySQL on 127.0.0.1), no agent forwarding.

Someone who steals the private key can only start deploys, that is a
`git pull` of code that is already on GitHub. They can't open a shell or read
files.

The file is owned by root and lives outside the home. The sites' users are in
the `sites` group, and for them sshd reads only
`/etc/ssh/authorized_keys/<user>` (set up by `bootstrap.sh`). So a compromised
site can't add a key to `~/.ssh/authorized_keys` to get in over SSH.

With an empty `keys/`, GitHub Actions can't get in, and `orbit apply` warns
about it.

Create the key pair once, on your computer:

```bash
ssh-keygen -t ed25519 -N "" -C github-actions -f ~/.ssh/my-server-deploy
cp ~/.ssh/my-server-deploy.pub keys/github-actions.pub    # this one goes into the commit
```

The private key never goes into the project. It goes only into the
`DEPLOY_KEY` secret of the sites' repositories.

To work on the server as a site's user, log in as root and use
`sudo -u <user> -i`, not this key.

## The GitHub Actions workflow

Copy `templates/github-deploy.yml` into the site's repository as
`.github/workflows/deploy.yml`. Then, in the site's repository, go to Settings →
Secrets and variables → Actions:

| Kind | Name | Value |
|---|---|---|
| secret | `DEPLOY_KEY` | the private key of `keys/` |
| variable | `DEPLOY_HOST` | the server's IP |
| variable | `DEPLOY_USER` | the site's `SITE_USER` |
| variable | `DEPLOY_KNOWN_HOSTS` | the server's host key (command below) |

From the command line, in the site's folder:

```bash
gh secret set DEPLOY_KEY < ~/.ssh/my-server-deploy
gh variable set DEPLOY_HOST --body "203.0.113.10"
gh variable set DEPLOY_USER --body "example"
gh variable set DEPLOY_KNOWN_HOSTS --body "$(ssh root@203.0.113.10 'echo "203.0.113.10 $(cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"')"
```

On a push to `main`, the workflow connects with `ssh <DEPLOY_USER>@<DEPLOY_HOST>`,
without a command, and the server runs the site's deploy.
- **Host key:** before connecting, the workflow checks that the server's key is
  the one in `DEPLOY_KNOWN_HOSTS` (`StrictHostKeyChecking=yes`). Another
  machine with the same IP is rejected.
- **One deploy at a time:** with `concurrency: deploy`, two quick pushes don't
  run two deploys at once.
- **Manual runs:** the Actions tab can start the workflow without a push (Run
  workflow).

If the server is rebuilt, its host key changes. The deploy then fails with
`Host key verification failed` until you update `DEPLOY_KNOWN_HOSTS`.

Set this up after the first manual deploy has worked. You don't need to wait
for the DNS switch, because the workflow uses the IP.

## What is left

Anyone with write access to a site's repository can push code, and the deploy
puts it online. That is true of any automatic deploy. Thanks to the isolation
between sites ([apply.md](apply.md#isolation-between-sites)), the damage stays
within that site.
