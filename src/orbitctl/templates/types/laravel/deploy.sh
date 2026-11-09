#!/usr/bin/env bash
# Deploy di ${DOMAIN}. Lo lancia GitHub Actions al push, o orbit deploy.
# Le variabili di site.env (DOMAIN, BRANCH, PHP) le riempie orbit apply.
set -euo pipefail
# node, npm e python della versione del sito (NODE e PYTHON in site.env), messi lì da orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
# [npm]
npm ci
# [/npm]
# [build]
npm run build
# [/build]
# [ssr]
npm run build:ssr
# [/ssr]
# [sqlite]
touch database/database.sqlite
# [/sqlite]
# [storage]
# public/storage -> storage/app/public, i file caricati; se c'è già non lo tocca
php${PHP} artisan storage:link
# [/storage]
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# [queue]
# i worker finiscono il job in corso e supervisor li riavvia con il codice nuovo
php${PHP} artisan queue:restart
# [/queue]
# [ssr]
# supervisor riavvia l'SSR con il bundle nuovo
php${PHP} artisan inertia:stop-ssr || true
# [/ssr]

echo "${DOMAIN}: deploy fatto."
