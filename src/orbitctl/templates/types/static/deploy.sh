#!/usr/bin/env bash
# Deploy di ${DOMAIN}. Lo lancia GitHub Actions al push, o orbit deploy.
# Le variabili di site.env (DOMAIN, BRANCH) le riempie orbit apply.
set -euo pipefail
# node, npm e python della versione del sito (NODE e PYTHON in site.env), messi lì da orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
# [npm]
# la build va nella cartella di WEBROOT in site.env (per esempio dist)
npm ci
npm run build
# [/npm]

echo "${DOMAIN}: deploy fatto."
