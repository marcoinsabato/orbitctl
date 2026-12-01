# Getting started

This guide goes from an empty server to a Laravel site that deploys itself on
every push to GitHub. The other site types follow the same steps; the
differences are in [site-config.md](site-config.md#site-types).

The examples use `203.0.113.10` for the server and `example.com` for the site.

## 1. The server

Create a server with Ubuntu 24.04, at any provider:

- add your SSH key when you create it. `bootstrap.sh` turns off password logins,
  so if you can only log in with a password, you will be locked out;
- open TCP ports 22, 80 and 443 in the provider's firewall, if it has one.
  The server's own firewall (ufw) is set up by `bootstrap.sh`.

Check that `ssh root@203.0.113.10` works without a password.

## 2. orbit on your computer

```bash
pipx install 'orbitctl[ui]'      # or just orbitctl, without the dashboard
orbit --help
```

## 3. The project

The project is a git repository with the configuration of one server. It
contains no secrets, so you can push it to a private repository on GitHub as a
backup, and to work on it with other people.

```bash
mkdir my-server && cd my-server && git init
```

`server.env` says where the server is:

```bash
# The server. orbit connects with ssh as SSH_USER.
HOST=203.0.113.10
SSH_USER=root
# Timezone of the server, for crons and logs (bootstrap.sh sets it, doctor checks it)
TIMEZONE=Europe/Berlin
```

| Variable | Use |
|---|---|
| `HOST` | the server's address |
| `SSH_USER` | the user orbit connects as; default `root`. orbit needs root on the server |
| `TIMEZONE` | optional. `bootstrap.sh` sets it, and `orbit doctor` checks it |
| `DNS_PROVIDER` | optional: `ovh`. The provider of `orbit dns` ([dns.md](dns.md)) |
| `OLD_HOST`, `OLD_SSH_USER` | optional: an old server to migrate sites from ([site.md](site.md#migrating-from-an-old-server)) |

orbit finds the project in the `ORBIT_PROJECT` environment variable. Without
it, orbit looks for a `server.env` in the current directory, then in each parent
directory. So you can run `orbit` from anywhere inside the project.

```bash
git add server.env && git commit -m "chore: my server"
```

## 4. Prepare the server

The first command sends orbit to the server, into `/root/server`. Then the
command itself fails, because the server isn't ready yet:

```bash
orbit status
```

`bootstrap.sh` installs and configures everything the sites need: nginx,
PHP-FPM, supervisor, certbot, the firewall, fail2ban, automatic updates, swap
and Node. You run it once, as root, and it takes a few minutes:

```bash
ssh root@203.0.113.10 'PHP_VERSIONS="8.4" /root/server/orbitctl/bootstrap.sh'
```

Add `MYSQL=1` for sites with a MySQL database, and `REDIS=1` for sites with
Redis. You can also install them later. The details, and what happens when you
run the script again, are in [bootstrap.md](bootstrap.md).

Keep your SSH session open, and check in a second terminal that you can still
log in. Then:

```bash
orbit doctor
```

Every check should be `ok`. You will see warnings about backups and monitoring
until you set them up (step 8).

## 5. The deploy key for GitHub Actions

GitHub Actions starts the deploy of a site over SSH. It uses one key pair for
all your sites:
- the public key goes in the project's `keys/` folder;
- the private key goes in a secret of each site's repository.

The key can run only the site's deploy script: no shell and no file access
([deploy.md](deploy.md#who-can-start-a-deploy-keys)).

```bash
ssh-keygen -t ed25519 -N "" -C github-actions -f ~/.ssh/my-server-deploy
mkdir -p keys && cp ~/.ssh/my-server-deploy.pub keys/github-actions.pub
git add keys && git commit -m "chore: deploy key for GitHub Actions"
```

The private key (`~/.ssh/my-server-deploy`) never goes into the project.

## 6. The first site

```bash
orbit site new example.com --repo git@github.com:you/example.git --cert-email you@example.com
```

This writes `sites/example.com/` in the project and doesn't touch the server:

- `site.env`: domain, aliases, Linux user, PHP version, repository, branch;
- `deploy.sh`: the deploy steps, a starting point to read and adapt.

The options of `site new` add queue workers, SSR, a MySQL database, a build
step and more ([site.md](site.md#orbit-site-new)). Read the files, change what
you need, then commit and create the site:

```bash
git add sites/example.com && git commit -m "feat: example.com"
orbit site create example.com
```

`site create` does the following:
- creates the site's user and an SSH key for it;
- adds that key to the GitHub repository as a read-only deploy key (with `gh`;
  without `gh`, it prints the key for you to add by hand);
- clones the repository into `/home/example/example.com` and runs
  `orbit apply`.

The site needs a `.env`. You can set one variable at a time; orbit asks for the
value and doesn't echo it:

```bash
orbit env set example.com APP_KEY
orbit env set example.com APP_URL
orbit env keys example.com            # the names that are there
```

Alternatively, `orbit env pull example.com` downloads the file as
`sites/example.com/.env` (outside git). You edit it locally and send it back
with `orbit env push example.com --rm`.

To create the database and write its credentials into the `.env`, run
`orbit db create example.com` (with `DB=mysql` or `DB=pgsql` in `site.env`). A Laravel site
without it uses SQLite.

Then deploy:

```bash
orbit deploy example.com
curl -k --resolve example.com:443:203.0.113.10 https://example.com/
```

Until the site has a real certificate, nginx serves a self-signed one, hence
`-k`.

## 7. DNS and certificate

Point `example.com` and `www.example.com` to `203.0.113.10` at your DNS
provider. If it's OVH, orbit can do it ([dns.md](dns.md)). Then:

```bash
orbit cert example.com
```

`orbit cert` first checks that every name points to this server, so it fails
fast instead of using up Let's Encrypt's rate limit. Renewals are automatic.

## 8. Backups and alerts

These two commands run in your terminal, because they ask for secrets. Don't
let an agent run them:

```bash
orbit backup init s3:https://s3.example.com/my-bucket/server   # restic on S3-compatible storage
orbit backup run --all
orbit monitor init       # alerts on your phone with ntfy
```

See [backup.md](backup.md) and [monitor.md](monitor.md). After this,
`orbit doctor` should be all `ok`.

## 9. Deploy on push

`templates/github-deploy.yml` is a GitHub Actions workflow. Copy it from this
repository into the site's repository as `.github/workflows/deploy.yml`. Then,
from the site's repository:

```bash
gh secret set DEPLOY_KEY < ~/.ssh/my-server-deploy
gh variable set DEPLOY_HOST --body 203.0.113.10
gh variable set DEPLOY_USER --body example          # SITE_USER in site.env
gh variable set DEPLOY_KNOWN_HOSTS --body "$(ssh-keyscan -t ed25519 203.0.113.10 2>/dev/null)"
```

From now on, every push to `main` deploys the site. Check the server's host key
that `ssh-keyscan` prints against the one on the server (`ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`). [deploy.md](deploy.md) explains how the
two keys work.

## Next

- Change a site: edit a file in `sites/example.com/`, then `orbit plan
  example.com`, commit and `orbit apply example.com`. The files are described
  in [site-config.md](site-config.md).
- Look around: `orbit ui` ([ui.md](ui.md)), `orbit sites`, `orbit logs
  example.com`.
- Let an agent help: [agents.md](agents.md).
