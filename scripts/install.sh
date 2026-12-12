#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
docker compose version >/dev/null
if [ ! -e .env ]; then cp .env.example .env; fi
docker compose config -q
docker compose up -d --build --wait --wait-timeout 180
echo 'Serviços iniciados. Para obter a chave gerada localmente, use docker compose exec hyperdebrid cat /data/ADMIN_KEY'
