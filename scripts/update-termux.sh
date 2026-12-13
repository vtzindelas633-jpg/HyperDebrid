#!/data/data/com.termux/files/usr/bin/bash
# Also runs from git show before this version has been checked out.
set -euo pipefail
umask 077
cd "$(git rev-parse --show-toplevel)"
tag=v2.2.1
previous=$(git rev-parse HEAD)
# Accept the existing PRoot UDP binding fix only on the released base.
local_dht=0
if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
    if [[ $(git diff --name-only HEAD) == hyper/engine.py && ( 0d015f7aec808b94621164713f37a4d168e3e100 == "$previous" || 012d9949aaaabe76c01392cc50f236ce45c6645c == "$previous" ) ]] &&
       git diff --quiet --cached &&
       grep -q '6882' hyper/engine.py &&
       grep -Eq 'SOCK_DGRAM|lan_address' hyper/engine.py &&
       git diff --unified=0 HEAD -- hyper/engine.py | awk '
          /^---|^\+\+\+/ {next}
          /^-/ && !/listen_interfaces|^-from [.]cloud import |^-[[:space:]]*$/ {bad=1}
          /^\+/ && /ip_filter|ssrf_mitigation|enable_dht|enable_lsd|allow_multiple_connections|tracker|subprocess|os[.]system/ {bad=1}
          END {exit bad}'; then
        local_dht=1
    else
        echo 'Alterações locais não reconhecidas. Arquivos mantidos.'
        exit 1
    fi
fi
restore_local() {
    if [[ -f backups/previous-dir ]]; then
        local saved
        saved=$(cat backups/previous-dir)
        if [[ $saved == backups/*-"$1" && -f $saved/engine.py.local ]]; then
            cp -p "$saved/engine.py.local" hyper/engine.py
        fi
    fi
}
if [[ ${1:-update} == rollback ]]; then
    target=$(cat backups/previous)
    git rev-parse --verify "$target^{commit}" >/dev/null
    bash scripts/cloud.sh stop
    git switch --detach "$target"
    restore_local "$target"
    exec bash scripts/termux.sh
fi
git rev-parse -q --verify "$tag^{commit}" >/dev/null || git fetch origin tag "$tag"
git merge-base --is-ancestor HEAD "$tag" || { echo 'Histórico divergente'; exit 1; }
if [[ $previous == "$(git rev-parse "$tag^{commit}")" ]]; then exec bash scripts/cloud.sh start; fi
if [[ -f scripts/cloud.sh ]]; then bash scripts/cloud.sh stop; fi
dir="backups/$(date +%Y%m%d-%H%M%S)-$previous"
mkdir -p "$dir"
if (( local_dht )); then
    cp -p hyper/engine.py "$dir/engine.py.local"
    git diff HEAD -- hyper/engine.py >"$dir/dht.patch"
    echo "Ajuste DHT local salvo. A nova versão já usa IPv4 detectado e porta 6882."
fi
git bundle create "$dir/source.bundle" HEAD
git bundle verify "$dir/source.bundle"
# Cold copy including SQLite WAL, secrets, torrent metadata and configuration.
if [[ -d data ]]; then tar --exclude=data/files --exclude=data/silo/server -cf "$dir/data.tar" data; fi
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
printf '%s\n' "$dir" >backups/previous-dir
echo "Backup privado em $dir. Cache mantido no volume atual."
if (( local_dht )); then
    cmp -s hyper/engine.py "$dir/engine.py.local" || exit 1
    git restore --source=HEAD --worktree -- hyper/engine.py
fi
if ! git switch --detach "$tag"; then
    restore_local "$previous"
    exit 1
fi
if ! bash scripts/cloud.sh start; then
    bash scripts/cloud.sh stop
    git switch --detach "$previous"
    restore_local "$previous"
    echo 'Falha na atualização. Código anterior restaurado.'
    exec bash scripts/termux.sh
fi
