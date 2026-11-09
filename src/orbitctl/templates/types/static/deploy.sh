#!/usr/bin/env bash
# Deploy of ${DOMAIN}. GitHub Actions runs it on push, or orbit deploy.
# orbit apply fills in the site.env variables (DOMAIN, BRANCH).
set -euo pipefail
# node, npm and python of the site's version (NODE and PYTHON in site.env), put there by orbit apply
export PATH="$HOME/bin:$PATH"
cd ~/${DOMAIN}

git pull --ff-only origin ${BRANCH}
# [npm]
# the build goes to the WEBROOT folder of site.env (for example dist)
npm ci
npm run build
# [/npm]

echo "${DOMAIN}: deploy fatto."
