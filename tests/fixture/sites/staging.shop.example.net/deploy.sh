#!/usr/bin/env bash
# Deploy di ${DOMAIN}. Lo lancia GitHub Actions al push, o srv deploy.
# Le variabili di site.env (DOMAIN, BRANCH, PHP) le riempie srv apply.
set -euo pipefail
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
# public/storage -> storage/app/public, i file caricati; se c'è già non lo tocca
php${PHP} artisan storage:link
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# i worker finiscono il job in corso e supervisor li riavvia con il codice nuovo
php${PHP} artisan queue:restart

echo "${DOMAIN}: deploy fatto."
