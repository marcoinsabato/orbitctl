#!/usr/bin/env bash
# Deploy di ${DOMAIN}. Lo lancia GitHub Actions al push, o orbit deploy.
# Le variabili di site.env (DOMAIN, BRANCH, PHP) le riempie orbit apply.
set -euo pipefail
# node, npm e python della versione del sito (NODE e PYTHON in site.env), messi lì da orbit apply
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
# OPcache tiene in memoria i file PHP: dopo il pull li rilegge da solo (validate_timestamps)

echo "${DOMAIN}: deploy fatto."
