# LLM agents

orbit is designed so that a coding agent with a terminal can help run a server:
it reads freely, changes things with your confirmation, and never sees a
secret. The agent uses the CLI directly, so no MCP server is needed.

What makes this work:

- **`--json`** on every command that reads, and exit codes with a meaning
  ([commands.md](commands.md#exit-codes)).
- **`plan` before `apply`**: the agent shows you the diff, you confirm.
- **`.env` values never reach the agent.** `orbit env keys` shows names only.
  `orbit env set` reads the value from stdin, and you are the one who types it.
- **Destructive commands need `--yes`**, and several of them show what they
  would do when run without it (`site remove`, `php remove`...).
- **Errors say what to do** (`how to fix: ...`), so the agent doesn't have to
  guess.

## Rules for the agent

Put the rules in `AGENTS.md` at the root of your project. Most agents read it
(Claude Code reads `CLAUDE.md`, which can contain just `@AGENTS.md`). A starting
point:

```markdown
# Rules for agents

This repository describes a server, managed with orbit (orbitctl).

1. Change the server only with `orbit`. No ssh to edit files or services by
   hand: such a change disappears at the next `orbit apply`. If orbit can't do
   something, say so.
2. `plan` first, then `apply`. Show the output of `orbit plan <site>` and ask
   for confirmation before `orbit apply <site>`. `apply` only runs with the
   changes committed.
3. One site at a time. `--all` only when asked.
4. Never read secrets. Don't open, print or copy a site's `.env` (on the server,
   or `sites/<site>/.env` locally), nor files with passwords or private keys.
   For variables: `orbit env keys <site>` (names only) and
   `orbit env set <site> KEY`, with the value typed by the user. Laravel logs
   can contain personal data: read only the lines you need. For the same reason,
   don't use `orbit db shell` and don't open dumps from `orbit db dump`.
5. No secrets in the repository: no `.env`, passwords, tokens or private keys.
   Public keys go in `keys/`.
6. Destructive operations only when explicitly asked: `env unset`,
   `site remove` (first without `--yes`, to show what it removes),
   `site migrate --overwrite`, `db import`, `db drop`, `backup restore`,
   `dns rm`, `reboot`, deleting data.
7. Only the user runs the commands that move secrets through the terminal:
   `backup init`, `dns init`, `monitor init`, `env pull`, `env push`.

The usual path for a change to a site (workers, crons, PHP version, nginx):

1. Edit `sites/<domain>/`.
2. `orbit plan <domain>`: show the diff.
3. Commit, with confirmation.
4. `orbit apply <domain>`, with confirmation.
5. Check: `orbit doctor`, `orbit logs <domain> <kind>`.
```

## Permissions for Claude Code

You can let Claude Code run the read-only commands without asking. Commands
that change things then always ask, and the ones that move secrets are denied.
Put this in `.claude/settings.json` in your project. Write it yourself: an
agent shouldn't edit its own permissions.

```json
{
  "permissions": {
    "allow": [
      "Bash(orbit status:*)",
      "Bash(orbit doctor:*)",
      "Bash(orbit sites:*)",
      "Bash(orbit plan:*)",
      "Bash(orbit logs:*)",
      "Bash(orbit env keys:*)",
      "Bash(orbit old:*)",
      "Bash(orbit db list:*)",
      "Bash(orbit backup list:*)",
      "Bash(orbit backup status:*)",
      "Bash(orbit monitor status:*)",
      "Bash(orbit audit show:*)",
      "Bash(orbit security show:*)",
      "Bash(orbit service list:*)",
      "Bash(orbit cron list:*)",
      "Bash(orbit php list:*)",
      "Bash(orbit node list:*)",
      "Bash(orbit python list:*)",
      "Bash(orbit redis list:*)",
      "Bash(orbit dns show:*)",
      "Bash(orbit dns list:*)"
    ],
    "ask": [
      "Bash(orbit apply:*)",
      "Bash(orbit deploy:*)",
      "Bash(orbit cert:*)",
      "Bash(orbit restart:*)",
      "Bash(orbit artisan:*)",
      "Bash(orbit env set:*)",
      "Bash(orbit env unset:*)",
      "Bash(orbit site:*)",
      "Bash(orbit db create:*)",
      "Bash(orbit db import:*)",
      "Bash(orbit db password:*)",
      "Bash(orbit db drop:*)",
      "Bash(orbit backup run:*)",
      "Bash(orbit backup restore:*)",
      "Bash(orbit backup check:*)",
      "Bash(orbit monitor test:*)",
      "Bash(orbit monitor run:*)",
      "Bash(orbit audit run:*)",
      "Bash(orbit audit cron:*)",
      "Bash(orbit security unban:*)",
      "Bash(orbit service reload:*)",
      "Bash(orbit service restart:*)",
      "Bash(orbit cron run:*)",
      "Bash(orbit php install:*)",
      "Bash(orbit php remove:*)",
      "Bash(orbit node install:*)",
      "Bash(orbit node remove:*)",
      "Bash(orbit node update:*)",
      "Bash(orbit python install:*)",
      "Bash(orbit python remove:*)",
      "Bash(orbit python update:*)",
      "Bash(orbit redis install:*)",
      "Bash(orbit dns ttl:*)",
      "Bash(orbit dns switch:*)",
      "Bash(orbit dns add:*)",
      "Bash(orbit dns set:*)",
      "Bash(orbit dns rm:*)",
      "Bash(orbit reboot:*)",
      "Bash(ssh:*)"
    ],
    "deny": [
      "Bash(orbit env pull:*)",
      "Bash(orbit env push:*)",
      "Bash(orbit backup init:*)",
      "Bash(orbit dns init:*)",
      "Bash(orbit monitor init:*)",
      "Bash(orbit db shell:*)",
      "Bash(orbit db dump:*)",
      "Read(**/.env)",
      "Read(**/.env.*)"
    ]
  }
}
```

Claude Code checks `deny`, then `ask`, then `allow`, and the first rule that
matches wins. That is why the lists don't overlap: a broad `Bash(orbit db:*)`
in `ask` would also catch `orbit db list`. A command in none of the lists asks
by default.

These permissions reduce mistakes; they aren't a sandbox. An agent with a shell
on your computer has the same access as you, including your SSH keys. The
threat model is in [SECURITY.md](../SECURITY.md).
