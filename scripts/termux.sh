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
echo 'Configuração dos indexadores em data/android.env'
termux-wake-lock || true
trap 'termux-wake-unlock || true' EXIT
proot-distro login hypercloud --isolated --bind "$PWD:/srv" --work-dir /srv -- /bin/bash /srv/scripts/android-guest.sh
