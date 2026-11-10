#!/usr/bin/env bash
# Deploy of example.com. GitHub Actions runs it on push, or by hand as the site's user.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH, PHP).
set -euo pipefail
# node, npm and python of the site's version (NODE and PYTHON in site.env), put there by orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
# Inertia's SSR (bootstrap/ssr/app.js) imports react at runtime: it needs the production dependencies
npm ci --omit=dev
touch database/database.sqlite
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# supervisor restarts the SSR with the new bundle
php${PHP} artisan inertia:stop-ssr || true

echo "${DOMAIN}: deploy done."
