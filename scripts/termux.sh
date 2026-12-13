#!/data/data/com.termux/files/usr/bin/bash
set -eu
cd "$(dirname "$0")/.."
umask 077
[ "$(uname -m)" = aarch64 ] && [ "$(dpkg --print-architecture)" = aarch64 ] || { echo 'Requer Termux ARM64 de 64 bits.'; exit 1; }
[ "$(id -u)" != 0 ] || { echo 'Execute no Termux sem root.'; exit 1; }
image=g0ldyy/comet@sha256:3dcb2b1802bcc45ea9c1f1206088985baa88a8321ab3cb3408976356bfa8bbb3
if ! command -v proot-distro >/dev/null; then
    pkg update -y
    pkg install -y proot-distro
fi
if ! proot-distro login hypercloud -- /bin/true >/dev/null 2>&1; then
    proot-distro install "$image" --name hypercloud
fi
mkdir -p data/torrents
if [ ! -f data/android.env ]; then
    grep -E '^(SCRAPE_|JACKETT_|PROWLARR_)' .env.example >data/android.env
fi
# Serialize stale PID cleanup and creation, including simultaneous starts.
exec 9>data/host.lock
if command -v flock >/dev/null; then flock -n 9 || exit 1; fi
if [[ -f data/host.pid ]]; then
    old=$(cat data/host.pid)
    if [[ $old =~ ^[0-9]+$ ]] && kill -0 "$old" 2>/dev/null; then exit 1; fi
    rm -f data/host.pid
fi
(set -C; echo $$ >data/host.pid) || exit 1
trap 'rm -f data/host.pid' EXIT
exec 9>&-
rm -f data/stop data/ready data/recovery.json
source scripts/host.sh
prepare_host
mkdir -p data/silo
rm -f data/silo/request data/silo/restart data/silo/running data/silo/verified
if bash scripts/silo.sh install; then
    touch data/silo/verified
else
    echo 'Silo.3 indisponível. O libtorrent continua ativo.'
fi
host_loop &
helper=$!
echo 'Configuração dos indexadores em data/android.env'
termux-wake-lock || true
cleanup_host() {
    kill "$helper" 2>/dev/null || true
    wait "$helper" || true
    rm -f data/host.pid
    termux-wake-unlock || true
}
trap cleanup_host EXIT
proot-distro login hypercloud --isolated --bind "$PWD:/srv" --work-dir /srv -- /bin/bash /srv/scripts/android-guest.sh
