#!/usr/bin/env bash
# Deploy of ${DOMAIN}. GitHub Actions runs it on push, or orbit deploy.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH, PHP).
set -euo pipefail
# node, npm and python of the site's version (NODE and PYTHON in site.env), put there by orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
if [ -f composer.json ]; then
    php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
fi
# [npm]
npm ci
npm run build
# [/npm]
# OPcache keeps the PHP files in memory: after the pull it rereads them by itself (validate_timestamps)

echo "${DOMAIN}: deploy fatto."
