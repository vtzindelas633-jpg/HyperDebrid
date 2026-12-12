#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
git diff --quiet && git diff --cached --quiet || { echo "Há alterações locais. Atualização cancelada."; exit 1; }
./scripts/backup.sh
git pull --ff-only
docker compose pull --ignore-buildable
./scripts/install.sh
