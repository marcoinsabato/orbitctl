# The dashboard: orbit ui

`orbit ui` opens a "mission control" in your terminal, built with
[Textual](https://textual.textualize.io). It needs the `ui` extra:

```bash
pipx install 'orbitctl[ui]'
orbit ui
```

The dashboard is for people at a terminal. Scripts and agents use the commands
with `--json`.

## Layout

- **Top:** the logo, load, memory and disk as bars, alerts (swap, stopped
  services, reboot required), a load chart (one point per minute), and whether
  the server is reachable.
- **Left, the tree:** the server, and under it **Sites**, **Databases**,
  **Services**, **Cronjobs**, **Backups**, **Runtimes**, **Security**,
  **Audit**, **Changes** and **Settings**.
  - The server and each site show the worst result of `orbit doctor`: `●` ok,
    `▲` warning, `✖` error.
  - A folder shows `▲` or `✖` if something inside it is wrong.
  - Arrows move, space opens and closes.
- **Right, three tabs:** **status**, **output** (the output of the commands,
  while they run) and **log** (a live log; `x` stops it).
  - **Server:** load, memory, disk, alerts, programs, the server's checks;
    system, kernel, uptime, host name and timezone.
  - **Site:** type, user, versions, aliases, repository, local `.env`, the
    certificate with the days left, programs, last commit and last `apply`, and
    the checks with what to do.
  - **Folders:** a table. `enter` from the tree goes into the table, `enter` on
    a row opens its actions, `esc` goes back to the tree. In menus, the numbers
    `1` to `9` pick the option with that number.

At startup, the dashboard immediately shows the data of the last session with
that server. The data is cached on your computer in
`~/.cache/orbit/ui-<host>.json`, readable only by you (`600`). The top shows how
old the data is until fresh data arrives. The file contains the same `--json`
answers as the commands, without any `.env` value.

Refreshing:
- status, sites, `doctor` and databases refresh at once, with `R`, and status
  every minute;
- the other panels refresh when you first open them, then on each refresh.

Commands run as `orbit` does, one at a time, because each one replaces the
project on the server, with the same rules as the CLI. Commands that change
the server ask for confirmation in a dialog.

## Table actions

| Node | `enter` on a row | `+` |
|---|---|---|
| Sites | opens the site | a new site, with questions ([below](#a-new-site-from-the-dashboard)); `+` also works on a site |
| Databases | dump to a local file, new password (also in the `.env`), `mysql` or `psql` console in the terminal, import a dump, drop (you type the database's name) | database and user for a site with `DB=mysql` or `DB=pgsql` that doesn't have them |
| Services | reload or restart (with confirmation), live log or the last 300 lines; for a site's program: restart and log | |
| Cronjobs | run now (with confirmation), the full line. For a site's cron: `sites/<site>/cron` in your editor, then `plan` (commit and apply are still up to you) | |
| Audit | details (with the command to update the package in the site's repository), the page on osv.dev, check the site or all sites again | |
| Security | on a banned IP: unban. On "reboot" (shown when an update needs one): reboot the server, after typing a confirmation | |
| Settings | backups: back up all sites now, check, configure the storage (in the terminal). Monitor: test notification, one run now, configure ntfy (in the terminal). DNS: the zones, the provider's keys (in the terminal). Theme: the dashboard's theme, saved in `~/.config/orbit/ui.json` | |
| Changes | on a file: diff, open in the editor, discard the changes (or delete the new file). On a commit: show it, or undo it with `git revert` (then plan and apply of the sites it touched) | |
| Runtimes | remove the version (it first shows what it removes), update to the latest patch (Node, Python) | install a version |
| Backups | the site's snapshots, back up now, restore the latest snapshot (you type the domain), back up all sites now, integrity check | |

## Keys

The keys below, except those marked "always", work when a site is selected in
the tree. The footer shows only the keys you can use.

| Key | Command |
|---|---|
| `p` | `orbit plan <site>`, in the output tab |
| `a` | `orbit plan <site>`; if there is something to apply, asks and runs `orbit apply <site>` |
| `d` / `c` | `orbit deploy` / `orbit cert`, with confirmation |
| `l` | `orbit logs`: pick the log (nginx, laravel, programs), live or the last 300 lines |
| `r` | `orbit restart`: all programs, one, or PHP |
| `e` | the site's `.env`: edit it in your editor, set one variable (the value in a masked field, passed to `env set` on stdin), `env unset`, `env keys`, `pull`, `push`, remove the local copy |
| `A` | `orbit artisan <site> -- ...` |
| `b` / `n` | `orbit backup list` / `orbit dns show` |
| `o` | opens the site in the browser |
| `f` | one of the site's files (`site.env`, `supervisor.conf`, `cron`, `nginx-extra.conf`, `php.conf`, `deploy.sh`, `nginx.conf`) in your editor, then `plan` |
| `+` | a new site |
| `g` | commit the changes (always) |
| `D` `S` | `orbit doctor`, `orbit status` (always) |
| `M` `W` `C` `B` `V` `U` `G` `,` | go to Databases, Services, Cronjobs, Backups, Runtimes, Audit, Changes, Settings (always) |
| `:` | any `orbit` command, in the terminal |
| `ctrl+p` | the palette: search a command of the selected site, a general command, or a node of the tree |
| `1` `2` `3` | the status, output and log tabs |
| `R` | refresh |
| `?` / `q` | help / quit |

## A new site from the dashboard

`+` on **Sites** does the same as [site.md](site.md), one step at a time, with
`esc` to stop at every question:

1. domain, type (`laravel`, `php`, `static`, `nextjs`), repository, branch;
2. the type's questions:
   - the PHP version (`laravel`, `php`);
   - the database: SQLite or MySQL for Laravel; none or MySQL for `php` and
     `nextjs`;
   - the frontend: nothing, `npm ci` and `npm run build`, or Inertia's SSR for
     Laravel;
   - nginx's root (`php`, `static`);
   - the port of `next start` (`nextjs`; enter for the first free one);
3. `orbit site new` with those answers (confirmation), then the files it wrote,
   in the output tab, to read;
4. the commit of `sites/<domain>/`, by itself (confirmation);
5. `orbit site create <domain>` (confirmation): user, deploy key on GitHub,
   clone, `apply`;
6. for a `static` site, the deploy (confirmation). The other types need the
   `.env` first: `e` on the site, or `: site migrate <domain>`, then `d`.

The site appears in the tree after step 3. If you stop before the commit, the
files stay in Changes: `g` to commit, then `: site create <domain>`.

## Changes: edit, commit, apply

Changes is the project as the dashboard sees it. It shows three things:
- files not committed yet, with the sites they affect. `sites/<site>/` affects
  that site; `templates/`, `keys/` and `server.env` affect all of them;
- sites whose committed configuration isn't applied yet (`doctor`'s
  `configuration` check, plus commits made from the dashboard);
- the latest commits.

To change a worker, a cron or nginx:

1. on the site, `f`: pick the file, edit it in your editor, then `plan`;
2. on Changes, `g`: commit, with the message (suggested: `config: <site>`).
   Choose between all changes and only the ones `apply` needs committed;
3. right after, or with `a`: `plan` for each affected site and, if something
   changes, a confirmation and `apply`.

`p` on Changes runs `plan` for the affected sites without applying. To go back,
press `enter` on a commit and choose undo, which runs `git revert` and then
offers plan and apply. Pushing to your git remote is up to you.

Some actions suspend the dashboard and run in the terminal: the `.env` editor,
`env push` (which asks for confirmation in the terminal) and the free command
of `:`. Press enter to come back.
