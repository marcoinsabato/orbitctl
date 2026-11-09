#!/usr/bin/env bash
# Deploy di ${DOMAIN}. Lo lancia GitHub Actions al push, o orbit deploy.
# Le variabili di site.env (DOMAIN, BRANCH, PHP) le riempie orbit apply.
set -euo pipefail
# node, npm e python della versione del sito (NODE e PYTHON in site.env), messi lì da orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
# la pipeline Python: pipeline/.venv/bin/px, lanciato dai job (config/services.php)
(cd pipeline && uv sync --frozen --no-dev --python ${PYTHON})
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# i worker finiscono il job in corso e supervisor li riavvia con il codice nuovo
php${PHP} artisan queue:restart

echo "${DOMAIN}: deploy fatto."
