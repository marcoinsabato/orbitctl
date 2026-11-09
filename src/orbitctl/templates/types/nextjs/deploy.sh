#!/usr/bin/env bash
# Deploy of ${DOMAIN}. GitHub Actions runs it on push, or orbit deploy.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH, PORT).
set -euo pipefail
# node, npm and python of the site's version (NODE and PYTHON in site.env), put there by orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
# the build reads the .env (NEXT_PUBLIC_* end up in the bundle): a changed variable needs a deploy
npm ci
npm run build
# next start keeps the old build in memory: the process on the site's port is stopped and
# supervisor starts it again with the new build (on the first deploy it is not running yet: orbit deploy starts it)
fuser -k -TERM ${PORT}/tcp || true

echo "${DOMAIN}: deploy fatto."
