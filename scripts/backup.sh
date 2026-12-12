#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
target="${BACKUP_DIR:-backups}/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$target"
if [ -f .env ]; then cp .env "$target/production.env"; fi
git rev-parse HEAD > "$target/revision"
docker compose stop hyperdebrid
trap 'docker compose start hyperdebrid' EXIT
docker compose run -T --rm --no-deps --entrypoint tar hyperdebrid -C /data -czf - . > "$target/volume.tar.gz.part"
tar -tzf "$target/volume.tar.gz.part" >/dev/null
mv "$target/volume.tar.gz.part" "$target/volume.tar.gz"
echo "Backup concluído em $target"
