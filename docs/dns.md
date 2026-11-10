# DNS: orbit dns

`orbit dns` reads and changes DNS records through your DNS provider's API.
There are two groups of commands:

- **for a site** (`show`, `ttl`, `switch`): domain and aliases from `site.env`,
  to move the site to the new server;
- **for any zone** of the account (`list`, `add`, `set`, `rm`): every record
  type, also for domains that aren't sites (MX, verification TXT, SPF...).

These commands run **on your computer**. The API keys stay there and never go to
the server.

## Providers

| `DNS_PROVIDER` | Provider |
|---|---|
| `ovh` | [OVHcloud](https://www.ovhcloud.com) |

Choose the provider with `DNS_PROVIDER` in `server.env`. Without it, orbit uses
the only provider whose keys are on your computer.

orbit talks to the provider through a small interface, `Provider` in
`src/orbitctl/dns.py`: list zones, read records, create, update, delete, commit.
Adding a provider means writing one class; see
[CONTRIBUTING.md](../CONTRIBUTING.md).

A domain that isn't on the provider's account can't be changed by orbit.
`orbit dns` says so, and you change its records by hand.

## Commands

```bash
orbit dns init [provider]               # the API keys, once
orbit dns show example.com              # records at the provider and what DNS answers
orbit dns ttl example.com 300           # optional, a few hours before the switch
orbit dns switch example.com            # from the old server to the new one, with confirmation
orbit cert example.com
```

| Command | What it does |
|---|---|
| `dns init [provider]` | asks for the provider's keys without echo, tests them, and saves them in `~/.config/srv/<provider>.env` (`600`) |
| `dns show <site> [--json]` | for the domain and the aliases: the `A`, `AAAA` and `CNAME` records with their ttl, what the provider's nameserver answers (updated immediately), and what a public resolver answers (the first of `1.1.1.1`, `8.8.8.8` and `9.9.9.9` that responds, with its cache) |
| `dns ttl <site> <seconds> [--yes]` | changes the ttl of the site's records, from 60 to 86400 seconds |
| `dns switch <site> [--from <ip>] [--yes]` | changes the `A` records that point to the old server (`--from`, or `OLD_HOST`) to the new server's address (`HOST`). Then it commits the zone and waits up to 2 minutes for the provider's nameserver to answer with the new address |

## The records of a zone

```bash
orbit dns list                                 # the account's zones
orbit dns list example.com                     # every record in the zone, with ids
orbit dns list www.example.com                 # only those of one name
orbit dns add blog.example.com A 203.0.113.10 [--ttl 300]
orbit dns add example.com TXT "google-site-verification=..."
orbit dns set www.example.com A 203.0.113.10 [--ttl 300] [--id ID]
orbit dns rm ftp.example.com CNAME [value] [--id ID]
```

- **Names** are written in full: `www.example.com`, or `example.com` for the
  domain itself. orbit finds the zone.
- **Confirmation:** `add`, `set` and `rm` show what they will do and ask for
  confirmation; `--yes` skips the question. After the change they commit the
  zone.
- **`add`** doesn't create duplicates: if the same record exists, it does
  nothing.
- **`set`** changes the value and ttl of an existing record. If there are
  several records with the same name and type (two `TXT`s, for example), it
  lists them and asks for `--id`.
- **`rm`** removes a single record. With several records of the same name and
  type, it needs the value, or `--id`.
- **Value checks:**
  - `A` and `AAAA` values must be valid IPv4 and IPv6 addresses;
  - orbit adds the trailing dot to `CNAME`, `NS` and `DNAME` values. Some
    providers read a value without the dot as relative to the zone, and turn
    `example.com` into `example.com.example.com.`;
  - `TXT` values don't need quotes: `"v=..."` and `v=...` are the same value.
- **TTL:** `--ttl 0` uses the zone's default.

## What switch doesn't do

`switch` touches nothing else. It reports these cases and leaves them as they
are:

- a name that isn't on the provider's account;
- an `A` record that points to an address that is neither the old nor the new
  server;
- an `AAAA` record. If the new server doesn't use IPv6, Let's Encrypt tries IPv6
  first and `orbit cert` fails, so remove the record at the provider. With
  `orbit dns rm`, or by hand.

A `CNAME` (for example `www` pointing to the domain) follows its `A` record and
doesn't need to change.

## Moving a site to the new server

1. Optional, a few hours before: `orbit dns ttl <site> 300`. With a default ttl
   of 3600 seconds, a resolver with a cache can answer with the old address for
   up to an hour after the switch. With 300, for 5 minutes.
2. If the site has data that changes: `orbit site migrate <site> --overwrite
   --down` ([site.md](site.md#migrating-from-an-old-server)).
3. `orbit dns switch <site>`.
4. `orbit cert <site>`. Ask for the certificate only once the DNS of every name
   points to the new server. `orbit cert` checks it by itself.
5. A few days later: `orbit dns ttl <site> 3600`.

During the switch, anyone who still has the old address cached reaches the old
server. It keeps answering until you remove the site from it.

## OVH

### Keys

1. Open this address. It asks only for permissions on DNS zones:

   ```
   https://eu.api.ovh.com/createToken/?GET=/domain/zone&GET=/domain/zone/*&PUT=/domain/zone/*&POST=/domain/zone/*&DELETE=/domain/zone/*
   ```

   Only `orbit dns rm` needs `DELETE`. Keys created without it work for
   everything else. For `rm`, create them again with it, then run
   `orbit dns init` again.

   Log in with the OVH account that owns the domains. For the validity, choose
   "Unlimited", or an expiry date, after which you run `orbit dns init` again.
   You can restrict the permissions to one zone, for example
   `/domain/zone/example.com/*`.
2. OVH shows three values: application key, application secret and consumer
   key.
3. Run `orbit dns init ovh`, and paste the three values when asked.

The keys never go into the project, nor into a `.env` in the project. To revoke
them, open OVH's control panel, under "API" → "My applications". Alternatively,
use `https://eu.api.ovh.com/console/` (`DELETE /me/api/application/{id}`).

After a change, orbit refreshes the zone (`POST /domain/zone/<zone>/refresh`),
so OVH's nameservers serve the new records right away.
