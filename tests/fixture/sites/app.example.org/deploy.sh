#!/usr/bin/env bash
# Deploy of ${DOMAIN}. GitHub Actions runs it on push, or orbit deploy.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH, PHP).
set -euo pipefail
# node, npm and python of the site's version (NODE and PYTHON in site.env), put there by orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
php${PHP} /usr/local/bin/composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader
# the Python pipeline: pipeline/.venv/bin/px, run by the jobs (config/services.php)
(cd pipeline && uv sync --frozen --no-dev --python ${PYTHON})
php${PHP} artisan migrate --force
php${PHP} artisan optimize
# the workers finish the current job and supervisor restarts them with the new code
php${PHP} artisan queue:restart

echo "${DOMAIN}: deploy done."
