#!/usr/bin/env bash
# Isolated native Android compatibility probe; never modifies the live service.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ "$(uname -m)" == aarch64 && "${PREFIX:-}" == *com.termux* ]] || {
    echo "Execute no Termux Android ARM64."; exit 1;
}
for tool in curl sha256sum openssl mktemp timeout; do
    command -v "$tool" >/dev/null || { echo "Dependência ausente: $tool"; exit 1; }
done
version=MatriX.152
digest=168045641261c30cef6ce035ad0d14cda74b143f242f844a0733b04680401522
root=data/matrix-probe
mkdir -p "$root"
chmod 700 "$root"
binary="$root/TorrServer-android-arm64"
valid() { [[ -f "$1" && ! -L "$1" ]] && printf '%s  %s\n' "$digest" "$1" | sha256sum -c - >/dev/null; }
tmp=$(mktemp -d "$root/run.XXXXXXXX")
pid=''
finish() {
    if [[ -n "$pid" ]]; then
        kill "$pid" 2>/dev/null || true
        for ((i=0;i<20;i++)); do
            kill -0 "$pid" 2>/dev/null || break
            sleep .1
        done
        kill -KILL "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    rm -rf -- "$tmp"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if ! valid "$binary"; then
    curl -qfsSL --proto '=https' --proto-redir '=https' --max-time 180 --max-filesize 75000000 \
        "https://github.com/YouROK/TorrServer/releases/download/$version/TorrServer-android-arm64" \
        -o "$tmp/binary"
    valid "$tmp/binary" || { echo "SHA-256 divergente"; exit 1; }
    chmod 700 "$tmp/binary"
    mv -f "$tmp/binary" "$binary"
fi
chmod 700 "$binary"
timeout 5 "$binary" --version
port=18092
base="http://127.0.0.1:$port"
if curl -q -s --noproxy '*' --max-time 1 "$base/echo" >/dev/null; then
    echo "Porta de teste ocupada; nenhum processo foi alterado."; exit 1
fi
mkdir "$tmp/config"
password=$(openssl rand -hex 24)
printf '{"probe":"%s"}\n' "$password" >"$tmp/config/accs.db"
printf 'user = "probe:%s"\n' "$password" >"$tmp/curl.conf"
unset password
call() { curl -q --config "$tmp/curl.conf" --noproxy '*' -fsS --max-time 2 "$@"; }
start=$(date +%s%3N)
GOMAXPROCS=2 GOMEMLIMIT=96MiB "$binary" --ip 127.0.0.1 --port "$port" \
    --path "$tmp/config" --httpauth --torrentaddr 127.0.0.1:16883 >"$tmp/server.log" 2>&1 &
pid=$!
ready=0
for ((i=0;i<100;i++)); do
    kill -0 "$pid" 2>/dev/null || break
    if call "$base/echo" >"$tmp/echo" 2>/dev/null; then ready=1; break; fi
    sleep .1
done
if (( ! ready )); then
    echo "MatriX não iniciou ou não respondeu à API."
    exit 1
fi
end=$(date +%s%3N)
# An empty list is the only data operation: no magnet, tracker or media is submitted.
list=$(call -H 'Content-Type: application/json' -d '{"action":"list"}' "$base/torrents")
[[ $(printf '%s' "$list" | tr -d '[:space:]') == '[]' ]] || { echo "Resposta inesperada da API"; exit 1; }
printf 'MatriX: API OK\nInicialização nativa: %s ms\n' "$((end-start))"
awk '/^VmRSS:/ {print "RAM RSS: " $2 " kB"}' "/proc/$pid/status" 2>/dev/null || true
echo "Nenhum vídeo testado; HyperDebrid e manifesto inalterados."
