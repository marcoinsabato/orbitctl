# Monitoring and alerts

Every 5 minutes, from cron, `orbit monitor` runs the same checks as
`orbit doctor`. It sends a notification to your phone with
[ntfy](https://ntfy.sh) when something breaks, and again when it is fixed.

| Command | What it does |
|---|---|
| `orbit monitor init` | from your computer, **only you**: asks for the ntfy address (or creates one), sends a test notification, installs the cron |
| `orbit monitor status [--json]` | last run, sending error if any, open problems |
| `orbit monitor test` | sends a test notification |
| `orbit monitor run` | one run now: checks, alerts, state. This is what the cron runs |

## Setting it up

1. Install the ntfy app on your phone (iOS or Android).
2. From your computer, run `orbit monitor init` and press enter when it asks for
   the address. orbit creates a random topic, for example `srv-Xq3...`, and
   prints it.
3. In the app: **+**, server `ntfy.sh`, the printed topic. Then press enter in
   the terminal, and the test notification arrives.

The topic acts as a password: whoever knows it can read the alerts. Alerts
contain the names of sites and programs and error messages, not the sites'
data. That's why the topic never goes into the project or on a command line.
`init` asks for it without echo and writes it on the server in
`/etc/srv/monitor.env` (root, `600`). Keep it in your password manager.

You can also give the address of your own ntfy server:
`https://<server>/<topic>`. To change the topic, run `orbit monitor init` again.

## When an alert arrives

`orbit monitor run` takes the checks of `orbit doctor`
([commands.md](commands.md#orbit-doctor)) and counts as a problem:

- every **error**:
  - a stopped service;
  - `nginx -t` or `php-fpm -t` failing;
  - a site that doesn't answer, or answers 500;
  - a stopped supervisor program;
  - an unreachable database;
  - a certificate that expires in less than 7 days;
  - a failed last backup;
  - certbot's timer stopped;
  - a critical security problem from the audit;
- these **warnings**:
  - disk above 85%;
  - free memory below 10%;
  - a certificate that expires in less than 20 days, which means automatic
    renewal isn't working;
  - a backup older than 30 hours, or never done;
  - certbot's last renewal failed.

The other warnings don't send notifications; `orbit doctor` shows them.
Examples are a configuration that differs from the committed one, a reboot
required, or the self-signed certificate of a site that hasn't moved yet.

| What | Notification |
|---|---|
| a problem shows up in **two runs in a row** (10 minutes) | one notification with the problem and `how to fix`; high priority for an error. A problem that lasts one run only (a deploy, a memory peak) sends nothing |
| several new problems in the same run | a single notification with the list |
| a warning becomes an error | again |
| the problem is still there after 24 hours | a reminder, then one a day |
| the problem is gone | "resolved", low priority |

The state (open problems, last run) is in `/var/lib/srv/monitor.json`. The log,
`/var/log/srv-monitor.log`, has a line for every notification sent, and the
errors.

If ntfy doesn't answer, the problems stay as they were and the next run tries
again. If the checks themselves break (a bug in orbit), an `orbit monitor`
alert arrives.

## What it doesn't cover

If the server goes down or loses its network, `orbit monitor` can't send
anything. That needs a check from outside: a heartbeat to a service like
healthchecks.io, or an uptime service on the sites' home pages.

`orbit doctor` shows the monitor among the server's checks. It gives a warning
in three cases:
- the monitor isn't configured;
- the last run is more than 15 minutes old, which means the cron isn't running;
- the last send to ntfy failed.
