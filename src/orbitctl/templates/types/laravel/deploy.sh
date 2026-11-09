#!/usr/bin/env bash
# Deploy of ${DOMAIN}. GitHub Actions runs it on push, or orbit deploy.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH, PHP).
set -euo pipefail
# node, npm and python of the site's version (NODE and PYTHON in site.env), put there by orbit apply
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
# public/storage -> storage/app/public, the uploaded files; left alone if already there
php${PHP} artisan storage:link
# [/storage]
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# [queue]
# the workers finish the current job and supervisor restarts them with the new code
php${PHP} artisan queue:restart
# [/queue]
# [ssr]
# supervisor restarts the SSR with the new bundle
php${PHP} artisan inertia:stop-ssr || true
# [/ssr]

echo "${DOMAIN}: deploy fatto."
