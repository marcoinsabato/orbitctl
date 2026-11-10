# Certificates: orbit cert

`orbit cert` asks Let's Encrypt for a site's certificate and connects it to
nginx. Run it **only after** the DNS of the domain and of all its aliases points
to the server:

```bash
orbit cert example.com
```

## What it does

1. It checks that every name (`DOMAIN` and `ALIASES` in `site.env`) points
   only to this server, over IPv4 and IPv6. If a name points elsewhere, it
   stops before calling certbot and says which name points to which address.
2. It runs `certbot certonly --webroot`, with one certificate for the domain
   and all its aliases. The certificate is named after the domain
   (`--cert-name`) and uses the email in `CERT_EMAIL`.
3. It runs `orbit apply` for the site. That moves the links from the
   self-signed certificate to `/etc/letsencrypt/live/<DOMAIN>/`, and reloads
   nginx.

The DNS check includes AAAA records. If a name has an AAAA record that points
elsewhere, Let's Encrypt tries it first and the request fails.

## How the validation works

Let's Encrypt asks for
`http://<name>/.well-known/acme-challenge/<token>`. The port 80 block of
`templates/nginx.conf` serves that folder from `/var/www/letsencrypt`, before
the redirect to HTTPS. nginx doesn't need to stop.

If even one name doesn't point to the server yet, the whole request fails. In
that case, wait for the DNS to propagate (`dig +short <name>`), or remove the
alias from `site.env`.

## Renewals

certbot's timer does them by itself (`systemctl list-timers certbot.timer`),
with the same web root. After every renewal, the deploy hook reloads nginx.
The links in `/etc/nginx/certs/` already point to the `live/` folder, so
`orbit apply` isn't needed. `orbit sites` shows the expiry date, and
`orbit doctor` warns when renewals stop working.

To test the renewal without doing it, on the server:

```bash
certbot renew --dry-run
```

## Adding an alias later

1. Add the alias to `ALIASES` in `site.env` and commit.
2. Point its DNS to the server.
3. Run `orbit cert <domain>` again: certbot issues the certificate again, with
   the extra name.
