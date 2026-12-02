# Backups

Every night at 3:30, `orbit backup run --all` saves each site's data with
[restic](https://restic.net) to S3-compatible object storage: AWS S3,
DigitalOcean Spaces, Backblaze B2, Hetzner Object Storage, MinIO and so on.

Your provider's server snapshots, if you have them, are a different thing: they
capture the whole server, and you restore them all at once. orbit's backups can
be restored one site at a time.

## What is in a backup

One snapshot per site, tagged `site:<domain>`:

| What | How |
|---|---|
| `.env` | a copy |
| SQLite databases | a consistent copy made with SQLite's backup, not the file while the site is writing to it |
| MySQL database | `mysqldump --single-transaction`, compressed |
| PostgreSQL database | `pg_dump --no-owner --no-privileges`, compressed |
| `storage/app` | the files uploaded by users |

The code isn't in the backup: it is on GitHub, and `orbit site create` brings
it back.

restic encrypts everything on the server before sending it, and sends only the
blocks that changed. After the first backup, each night takes little space.

The retention is 7 daily, 4 weekly and 6 monthly snapshots per site.
`restic forget` removes older ones after each backup, and `restic prune` frees
the space once per run.

## Setting it up, once

1. Create a private bucket at your storage provider.
2. Create an access key with access to that bucket only, if the provider allows
   it. You need the access key ID and the secret key.
3. Choose a password for the restic repository, at least 16 characters long,
   and **save it in your password manager**. Without the password the backups
   can't be read, not even with the storage keys. If the server is lost, the
   password is what you need.
4. From your computer, in a terminal (it asks for the keys without echo):

   ```bash
   orbit backup init s3:https://s3.example.com/my-bucket/server
   orbit backup run --all          # the first backup, now
   ```

The repository is restic's S3 URL, for example
`s3:https://fra1.digitaloceanspaces.com/<bucket>/<path>` or
`s3:s3.amazonaws.com/<bucket>/<path>`.

`init` does the following:
- installs restic if it is missing;
- writes the credentials in `/etc/srv/backup.env` (root only);
- creates the repository if it doesn't exist;
- installs the cron `/etc/cron.d/srv-backup`.

Running it again with new keys replaces them.

## Commands

| Command | What it does |
|---|---|
| `orbit backup init <repository>` | configures the storage and the nightly cron |
| `orbit backup run <site>\|--all` | a backup now; an error on one site doesn't stop the others |
| `orbit backup list <site> [--json]` | the site's snapshots |
| `orbit backup status [--json]` | repository, schedule and retention, without keys or passwords |
| `orbit backup restore <site> [--snapshot ID] --yes` | puts back `.env`, databases and `storage/app` from the snapshot (default: the latest) |
| `orbit backup check` | checks the repository's integrity |

`restore` first backs up the site as it is now, so even a wrong restore can be
undone. The snapshot to restore is chosen before that backup (so "latest" is
never the backup just made), and that backup forgets nothing: with
`--keep-daily`, forgetting would drop a snapshot from the same day, the one
being restored included. Then it puts the files back, loads the MySQL or PostgreSQL dump into the database,
and runs `orbit apply`. Files in `storage/app` created after the snapshot stay.

## Checks

`orbit doctor` gives a warning if backups aren't configured, or if a site's last
backup is more than 30 hours old. It gives an error if the last backup failed.
The log of the nightly cron is `/var/log/srv-backup.log`, on the server.

## Restoring onto a new server

If the server is lost:

1. Run `bootstrap.sh` on the new server ([getting-started.md](getting-started.md#4-prepare-the-server)).
2. Run `orbit backup init` with the same repository and the same password.
3. For each site, run `orbit site create <domain>`, then
   `orbit backup restore <domain> --yes`.
