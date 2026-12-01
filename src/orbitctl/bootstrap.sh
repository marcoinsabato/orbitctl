#!/usr/bin/env bash
# Prepares a freshly created Ubuntu 24.04. Run it as root; running it again does no harm.
#   PHP_VERSIONS="8.3 8.4" ./bootstrap.sh
#   MYSQL=1 ./bootstrap.sh            also MySQL 8, for the sites with DB=mysql
#   REDIS=1 ./bootstrap.sh            also Redis, for the sites with REDIS=on (or later: orbit redis install)
#   POSTGRES=1 ./bootstrap.sh         also PostgreSQL, only on localhost (or later: orbit postgres install)
#   TIMEZONE=Europe/Rome ./bootstrap.sh   the timezone of crons and logs (or TIMEZONE in server.env)
set -euo pipefail

PHP_VERSIONS="${PHP_VERSIONS:-8.4}"
MYSQL="${MYSQL:-0}"
REDIS="${REDIS:-0}"
POSTGRES="${POSTGRES:-0}"
NODE_MAJOR=22   # orbit node install, in /opt/node (docs/runtimes.md)
SWAP_SIZE=2G

export DEBIAN_FRONTEND=noninteractive
# cron and log times in the server's timezone: TIMEZONE, from the environment or server.env (default: unchanged)
project="$(cd "$(dirname "$0")/.." && pwd)"
TIMEZONE="${TIMEZONE:-$(sed -n 's/^TIMEZONE=//p' "$project/server.env" 2>/dev/null | tr -d '"' | tail -n 1 || true)}"
if [ -n "$TIMEZONE" ]; then timedatectl set-timezone "$TIMEZONE"; fi

# orbit: here the commands run locally instead of being forwarded over ssh, and orbit is in the PATH.
# This script is in the package (/root/server/orbitctl), the orbit launcher in the folder above.
touch /etc/srv-server
ln -sfn "$project/orbit" /usr/local/bin/orbit
# PHP's repository, packages.sury.org with its key, and PHP in the automatic updates. Before any apt-get update:
# it removes the old Launchpad PPA (ppa:ondrej/php), being retired, on which apt-get update fails
orbit php repository

apt-get update
apt-get -y upgrade
apt-get -y install ca-certificates curl git unzip gettext-base \
  nginx supervisor sqlite3 ssl-cert certbot ufw fail2ban unattended-upgrades restic psmisc

# PHP: one or more versions from Ondrej Sury's repository (set up above). After the first run:
# orbit php install <version>, with the same packages (PHP_EXTENSIONS in orbitctl/runtimes.py: keep the two lists equal)
for v in $PHP_VERSIONS; do
  apt-get -y install "php$v-fpm" "php$v-cli" "php$v-sqlite3" "php$v-mysql" "php$v-mbstring" \
    "php$v-xml" "php$v-curl" "php$v-zip" "php$v-intl" "php$v-bcmath" "php$v-gd" "php$v-opcache" \
    "php$v-redis" "php$v-pgsql"
  # the generic pool stays (php-fpm does not start without a pool) but keeps no processes running;
  # restart only the first time: running the script again does not stop the sites
  www="/etc/php/$v/fpm/pool.d/www.conf"
  if grep -q '^pm = dynamic' "$www"; then
    sed -i 's/^pm = dynamic/pm = ondemand/' "$www"
    systemctl restart "php$v-fpm"
  fi
done

# Ubuntu's MySQL 8, only on 127.0.0.1; root logs in with auth_socket, no password (docs/db.md)
if [ "$MYSQL" = 1 ] || command -v mysqld >/dev/null; then
  apt-get -y install mysql-server
  if ! cmp -s "$(dirname "$0")/templates/mysql.cnf" /etc/mysql/mysql.conf.d/90-srv.cnf; then
    install -m 644 "$(dirname "$0")/templates/mysql.cnf" /etc/mysql/mysql.conf.d/90-srv.cnf
    systemctl restart mysql
  fi
  install -d -m 700 /etc/srv/mysql
fi

if ! command -v composer >/dev/null; then
  curl -sS https://getcomposer.org/installer | php -- --install-dir=/usr/local/bin --filename=composer
fi

# The sites' processes (PHP-FPM, supervisor, cron) see in /proc only those of their own user.
# Per service and not with hidepid in fstab, which breaks polkit and logind on Ubuntu.
# shellcheck disable=SC2086 # one argument per version
for unit in $(printf 'php%s-fpm ' $PHP_VERSIONS) supervisor cron; do
  dropin="/etc/systemd/system/$unit.service.d/10-protect-proc.conf"
  [ -f "$dropin" ] && continue
  mkdir -p "$(dirname "$dropin")"
  printf '[Service]\nProtectProc=invisible\n' > "$dropin"
  systemctl daemon-reload
  systemctl restart "$unit"
done

# nginx: no default site; a request for an unknown domain is closed
rm -f /etc/nginx/sites-enabled/default
install -m 644 "$(dirname "$0")/templates/catch-all.conf" /etc/nginx/sites-enabled/000-catch-all.conf
mkdir -p /var/www/letsencrypt
nginx -t && systemctl reload nginx

# SSH with keys only
cat > /etc/ssh/sshd_config.d/10-hardening.conf <<'EOF'
PasswordAuthentication no
PermitRootLogin prohibit-password
EOF
# The sites' users: orbit apply writes their keys in a root-owned file, not in ~/.ssh which the user could change
groupadd -f sites
install -d -m 755 /etc/ssh/authorized_keys
cat > /etc/ssh/sshd_config.d/90-sites.conf <<'EOF'
Match Group sites
    AuthorizedKeysFile /etc/ssh/authorized_keys/%u
Match all
EOF
sshd -t && systemctl reload ssh

ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable

systemctl enable --now fail2ban
dpkg-reconfigure -f noninteractive unattended-upgrades
# by default only Ubuntu's packages: PHP (packages.sury.org) updates by itself too, through
# /etc/apt/apt.conf.d/51unattended-upgrades-sites, written by orbit php repository above.
# Node and Python do not come from apt: orbit node|python update updates them, from orbit's cron

if ! swapon --show | grep -q /swapfile; then
  fallocate -l "$SWAP_SIZE" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# PHP: orbit's settings (OPcache, 90-orbit.ini); the packages are already there, so only those
for v in $PHP_VERSIONS; do
  orbit php install "$v"
done

# Node for the sites with NODE in site.env, in /opt/node; if already there, only checks it is the latest patch
orbit node install "$NODE_MAJOR"

# Redis: the program for the sites' Redis; the system service stays off (docs/redis.md)
if [ "$REDIS" = 1 ] || command -v redis-server >/dev/null; then
  orbit redis install
fi

# PostgreSQL: Ubuntu's package, only on localhost, with templates/postgres.conf (docs/postgres.md)
if [ "$POSTGRES" = 1 ] || [ -d /etc/postgresql ]; then
  orbit postgres install
fi

# the sites' security checks every night at 4:00 (orbit audit)
orbit audit cron

echo "Server ready. For each site, from your computer: orbit site create <domain>"
