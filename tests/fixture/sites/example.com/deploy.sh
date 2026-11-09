#!/usr/bin/env bash
# Deploy di example.com. Lo lancia GitHub Actions al push, o a mano come utente del sito.
# Le variabili di site.env (DOMAIN, BRANCH, PHP) le riempie srv apply.
set -euo pipefail
# node, npm e python della versione del sito (NODE e PYTHON in site.env), messi lì da srv apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
# l'SSR di Inertia (bootstrap/ssr/app.js) importa react a runtime: servono le dipendenze di produzione
npm ci --omit=dev
touch database/database.sqlite
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# supervisor riavvia l'SSR con il bundle nuovo
php${PHP} artisan inertia:stop-ssr || true

echo "${DOMAIN}: deploy fatto."
