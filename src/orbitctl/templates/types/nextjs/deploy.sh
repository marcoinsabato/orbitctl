#!/usr/bin/env bash
# Deploy di ${DOMAIN}. Lo lancia GitHub Actions al push, o orbit deploy.
# Le variabili di site.env (DOMAIN, BRANCH, PORT) le riempie orbit apply.
set -euo pipefail
# node, npm e python della versione del sito (NODE e PYTHON in site.env), messi lì da orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
# la build legge il .env (NEXT_PUBLIC_* finiscono nel bundle): una variabile cambiata vuole un deploy
npm ci
npm run build
# next start tiene in memoria la build vecchia: si ferma il processo sulla porta del sito e
# supervisor lo riaccende con la build nuova (al primo deploy non c'è ancora: lo accende orbit deploy)
fuser -k -TERM ${PORT}/tcp || true

echo "${DOMAIN}: deploy fatto."
