#!/data/data/com.termux/files/usr/bin/bash
set -eu
cd "$(dirname "$0")/.."
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo 'Há alterações locais em arquivos versionados. Atualização cancelada.'
    exit 1
fi
git fetch origin tag v1.1.1
git merge --ff-only v1.1.1
exec bash scripts/termux.sh
