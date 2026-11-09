#!/usr/bin/env bash
# Prepara un Ubuntu 24.04 appena creato. Si lancia come root; rilanciarlo non fa danni.
#   PHP_VERSIONS="8.3 8.4" ./bootstrap.sh
#   MYSQL=1 ./bootstrap.sh            anche MySQL 8, per i siti con DB=mysql
#   REDIS=1 ./bootstrap.sh            anche Redis, per i siti con REDIS=on (o dopo: orbit redis install)
set -euo pipefail

PHP_VERSIONS="${PHP_VERSIONS:-8.4}"
MYSQL="${MYSQL:-0}"
REDIS="${REDIS:-0}"
NODE_MAJOR=22   # orbit node install, in /opt/node (docs/runtimes.md)
SWAP_SIZE=2G

export DEBIAN_FRONTEND=noninteractive
# orari di cron e dei log in ora italiana
timedatectl set-timezone Europe/Rome
apt-get update
apt-get -y upgrade
apt-get -y install software-properties-common ca-certificates curl git unzip gettext-base \
  nginx supervisor sqlite3 ssl-cert certbot ufw fail2ban unattended-upgrades restic psmisc

# PHP: una o piu' versioni dal repository di Ondrej Sury. Dopo il primo avvio: orbit php install <versione>,
# con gli stessi pacchetti (PHP_EXTENSIONS in orbitctl/runtimes.py: le due liste vanno tenute uguali)
add-apt-repository -y ppa:ondrej/php
apt-get update
for v in $PHP_VERSIONS; do
  apt-get -y install "php$v-fpm" "php$v-cli" "php$v-sqlite3" "php$v-mysql" "php$v-mbstring" \
    "php$v-xml" "php$v-curl" "php$v-zip" "php$v-intl" "php$v-bcmath" "php$v-gd" "php$v-opcache" \
    "php$v-redis"
  # il pool generico resta (php-fpm non parte senza pool) ma non tiene processi accesi;
  # restart solo la prima volta: rilanciando lo script i siti non si fermano
  www="/etc/php/$v/fpm/pool.d/www.conf"
  if grep -q '^pm = dynamic' "$www"; then
    sed -i 's/^pm = dynamic/pm = ondemand/' "$www"
    systemctl restart "php$v-fpm"
  fi
done

# MySQL 8 di Ubuntu, solo su 127.0.0.1; root entra con auth_socket, senza password (docs/db.md)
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

# I processi dei siti (PHP-FPM, supervisor, cron) vedono in /proc solo quelli del proprio utente.
# Per servizio e non con hidepid in fstab, che su Ubuntu rompe polkit e logind.
for unit in $(printf 'php%s-fpm ' $PHP_VERSIONS) supervisor cron; do
  dropin="/etc/systemd/system/$unit.service.d/10-protect-proc.conf"
  [ -f "$dropin" ] && continue
  mkdir -p "$(dirname "$dropin")"
  printf '[Service]\nProtectProc=invisible\n' > "$dropin"
  systemctl daemon-reload
  systemctl restart "$unit"
done

# nginx: niente sito di esempio; una richiesta per un dominio sconosciuto viene chiusa
rm -f /etc/nginx/sites-enabled/default
install -m 644 "$(dirname "$0")/templates/catch-all.conf" /etc/nginx/sites-enabled/000-catch-all.conf
mkdir -p /var/www/letsencrypt
nginx -t && systemctl reload nginx

# SSH solo con chiave
cat > /etc/ssh/sshd_config.d/10-hardening.conf <<'EOF'
PasswordAuthentication no
PermitRootLogin prohibit-password
EOF
# Utenti dei siti: le chiavi le scrive orbit apply in un file di root, non in ~/.ssh che l'utente puo' cambiare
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
# di default solo i pacchetti di Ubuntu: anche PHP (ppa ondrej) va aggiornato da solo.
# Node e Python non vengono da apt: li aggiorna orbit node|python update, dal cron di orbit
cat > /etc/apt/apt.conf.d/51unattended-upgrades-sites <<'EOF'
Unattended-Upgrade::Origins-Pattern {
    "origin=LP-PPA-ondrej-php";
};
EOF

if ! swapon --show | grep -q /swapfile; then
  fallocate -l "$SWAP_SIZE" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# orbit: qui i comandi girano sul posto invece di essere inoltrati via ssh, e orbit è nel PATH.
# Lo script sta nel pacchetto (/root/server/orbitctl), il lanciatore orbit nella cartella sopra.
touch /etc/srv-server
project="$(cd "$(dirname "$0")/.." && pwd)"
ln -sfn "$project/orbit" /usr/local/bin/orbit
# il vecchio nome, per i cron scritti da backup, monitor e runtimes
ln -sfn "$project/srv" /usr/local/bin/srv

# PHP: le impostazioni di orbit (OPcache, 90-orbit.ini); i pacchetti ci sono già, quindi solo quelle
for v in $PHP_VERSIONS; do
  orbit php install "$v"
done

# Node per i siti con NODE in site.env, in /opt/node; se c'è già, controlla solo che sia l'ultima patch
orbit node install "$NODE_MAJOR"

# Redis: il programma per i Redis dei siti; il servizio di sistema resta spento (docs/redis.md)
if [ "$REDIS" = 1 ] || command -v redis-server >/dev/null; then
  orbit redis install
fi

# i controlli di sicurezza dei siti ogni notte alle 4:00 (orbit audit, docs/orbit.md)
orbit audit cron

echo "Server pronto. Per ogni sito, dal Mac: orbit site create <dominio>"
