# Security

## Reporting a vulnerability

Please report vulnerabilities privately, through GitHub: on this repository,
**Security → Report a vulnerability**. Don't open a public issue.

Include what you found, how to reproduce it, and what an attacker could do with
it. You will get an answer within a week. Fixes go into the latest release;
older releases are not patched.

## Threat model

orbit configures a server that hosts several websites, on behalf of one
operator. This section says what orbit protects, from whom, and where its
protection ends. Read it before you trust orbit with something that matters.

### What is protected

| Asset | Where it lives |
|---|---|
| root on the server | the operator's SSH key |
| each site's code, data and `.env` | `/home/<user>/` on the server, readable only by the site's user (and nginx for the web root) |
| MySQL credentials | `/etc/srv/mysql/<user>.cnf` (root, `600`) and the site's `.env` |
| backup keys and the restic password | `/etc/srv/backup.env` (root, `600`); the password also in the operator's password manager |
| ntfy topic | `/etc/srv/monitor.env` (root, `600`) |
| DNS API keys | `~/.config/srv/<provider>.env` (`600`) on the operator's computer only |
| deploy keys | the read-only key of each site on the server (`~/.ssh/id_ed25519` of the site's user); the GitHub Actions key in the sites' repositories' secrets |

### Actors and trust

**The operator's computer is fully trusted.** It holds root's SSH key, and
orbit ships its own code from there to the server on every command. Whoever
controls that computer controls the server. orbit adds no protection here.

**The project repository is trusted input, equivalent to root.** Whatever is
committed under `sites/`, `templates/` and `keys/` ends up in root-owned
configuration: nginx, supervisor, cron, PHP-FPM, `authorized_keys`. orbit
doesn't restrict what those files do. For example, a `supervisor.conf` can say
`user=root`, and a `cron` line can name root as its user. Anyone who can commit
to the project, and get the operator to apply it, is root on the server.
Review the output of `orbit plan` before every `apply`: that is the security
boundary. `apply` refuses uncommitted changes, so what is applied is always a
commit you can audit.

**Each site is untrusted with respect to the others.** orbit assumes that any
site can be compromised, for example through a vulnerable dependency, and tries
to keep the damage inside that site:

- one Linux user per site; homes are `750`, `.env` and SQLite databases are
  `600`;
- a PHP-FPM pool per site, running as the site's user, on a socket that only
  nginx can open;
- `ProtectProc=invisible` for PHP-FPM, supervisor and cron, so a site's
  processes can't see the others' in `/proc`;
- a Redis per site, on a socket in the site's home with mode `700`;
- a MySQL user per site, with privileges on its own database only;
- the deploy script and the SSH `authorized_keys` of each site are owned by
  root and live outside the home. A compromised site can't change its deploy
  steps or add itself an SSH key.

**GitHub Actions can start deploys, nothing more.** The `DEPLOY_KEY` is
installed with `restrict,command="/opt/deploy/<user>.sh"`: no shell, no port
forwarding, no agent forwarding, no file access. A stolen deploy key lets an
attacker run the deploy, that is a `git pull` of code that is already on
GitHub. The same key is accepted for every site.

**Write access to a site's repository means code execution as that site's
user.** That is true of any automatic deploy. The isolation above keeps it to
that site.

**The server reads site repositories with read-only deploy keys, one per
repository.**

**LLM agents are treated as untrusted with secrets, not as untrusted with
the server.** orbit's interface keeps `.env` values, database contents and API
keys away from an agent: `env keys` shows names only, `env set` reads values
from stdin, and the commands that move secrets are meant for the operator.
[docs/agents.md](docs/agents.md) has rules and Claude Code permissions that
enforce this. These are guard rails, not a sandbox: an agent running in the
operator's shell has the operator's access.

### Network exposure

- Open ports: 22 (SSH, keys only, fail2ban), 80 (Let's Encrypt and redirects
  to HTTPS) and 443.
- nginx closes connections for unknown host names: 444 on HTTP, a refused
  handshake on HTTPS.
- MySQL listens on `127.0.0.1` only; Redis has no TCP port.
- orbit itself has no daemon and listens on nothing. It runs only when the
  operator starts it, or from root's cron for backups, monitoring, audits and
  runtime updates.

Outgoing connections from the server:
- the sites' git hosts;
- Ubuntu's package mirrors and `packages.sury.org` (PHP);
- nodejs.org, astral.sh (uv) and getcomposer.org;
- Let's Encrypt;
- `api.osv.dev` for the audit;
- the ntfy server for alerts;
- the backup storage.

### Supply chain

- The CLI has no Python dependencies outside the standard library. The
  optional dashboard uses Textual, only on the operator's computer.
- The code that runs on the server is the code on the operator's computer,
  shipped over SSH on each command. The server never downloads orbit from
  PyPI or GitHub.
- System software comes from Ubuntu and from Ondřej Surý's PHP repository
  (`packages.sury.org`), through apt with signed repositories. The
  repository's key arrives once over HTTPS, as a package from the same site.
- Node binaries are checked against nodejs.org's `SHASUMS256.txt`, downloaded
  over HTTPS from the same site. That detects corruption, but not a compromise
  of nodejs.org.
- uv comes from its official installer, and Composer from its official
  installer, both over HTTPS, without a separate signature check.

### Out of scope

- A compromised operator computer, or a malicious commit that the operator
  applies (see above).
- Kernel and hardware vulnerabilities shared by all the sites.
- Denial of service, including one site using all the CPU, disk or memory.
  PHP-FPM pools, Redis memory and swap have limits; CPU and disk don't.
- Sites that need stronger isolation than Unix users, such as hostile tenants
  with a shell. Use separate servers or containers for those.

### Known limitations

- Ports on `127.0.0.1` are reachable by every user on the server, for example
  a Next.js site's `next start`. A site that must not be reachable by the
  others shouldn't rely on a loopback port.
- `/tmp` is shared between sites.
- Every site's user can make outgoing network connections.
- The GitHub Actions deploy key is one key for every site.

If you find a way across one of the boundaries this document claims, that is a
vulnerability: please report it.
