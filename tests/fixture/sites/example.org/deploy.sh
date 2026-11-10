#!/usr/bin/env bash
# Deploy of ${DOMAIN}. GitHub Actions runs it on push, or orbit deploy.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH, PHP).
set -euo pipefail
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
touch database/database.sqlite
# public/storage -> storage/app/public, the uploaded files; left alone if already there
php${PHP} artisan storage:link
php${PHP} artisan migrate --force
php${PHP} artisan optimize

echo "${DOMAIN}: deploy done."
