#!/data/data/com.termux/files/usr/bin/bash
# Also runs from git show before this version has been checked out.
set -euo pipefail
umask 077
cd "$(git rev-parse --show-toplevel)"
tag=v2.0.0
previous=$(git rev-parse HEAD)
[[ -z $(git status --porcelain --untracked-files=no) ]] || { echo 'Guarde as alterações locais antes de atualizar.'; exit 1; }
if [[ ${1:-update} == rollback ]]; then
    target=$(cat backups/previous)
    git rev-parse --verify "$target^{commit}" >/dev/null
    bash scripts/cloud.sh stop
    git switch --detach "$target"
    exec bash scripts/termux.sh
fi
git rev-parse -q --verify "$tag^{commit}" >/dev/null || git fetch origin tag "$tag"
git merge-base --is-ancestor HEAD "$tag" || { echo 'Histórico divergente'; exit 1; }
if [[ $previous == "$(git rev-parse "$tag^{commit}")" ]]; then exec bash scripts/cloud.sh start; fi
if [[ -f scripts/cloud.sh ]]; then bash scripts/cloud.sh stop; fi
dir="backups/$(date +%Y%m%d-%H%M%S)-$previous"
mkdir -p "$dir"
git bundle create "$dir/source.bundle" HEAD
git bundle verify "$dir/source.bundle"
# Cold copy including SQLite WAL, secrets, torrent metadata and configuration.
if [[ -d data ]]; then tar --exclude=data/files -cf "$dir/data.tar" data; fi
if [[ -f .env ]]; then cp -p .env "$dir/"; fi
for folder in "$HOME/.acme.sh" "$HOME/.config/Jackett"; do
    if [[ -d $folder ]]; then cp -a "$folder" "$dir/"; fi
done
if command -v proot-distro >/dev/null; then
    proot-distro login hypercloud --isolated --bind "$PWD/$dir:/snapshot" -- /usr/local/bin/python -c '
import shutil
from pathlib import Path
for name in ("data", ".env", ".config/Jackett"):
    p = Path("/app") / name
    if p.is_dir():
        shutil.copytree(p,Path("/snapshot")/("guest-"+p.name),symlinks=True)
    elif p.is_file():
        shutil.copy2(p,Path("/snapshot")/("guest-"+p.name))
'
fi
printf '%s\n' "$previous" >backups/previous
echo "Backup privado em $dir. Cache mantido no volume atual."
git switch --detach "$tag"
if ! bash scripts/cloud.sh start; then
    bash scripts/cloud.sh stop
    git switch --detach "$previous"
    echo 'Falha na atualização. Código anterior restaurado.'
    exec bash scripts/termux.sh
fi
