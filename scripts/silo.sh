#!/usr/bin/env bash
# Native supervisor. Only the official, pinned binary is executable.
set -eu
umask 077
cd "${2:-data/silo}"
case "$(uname -m)" in
  aarch64|arm64)
    if [[ -n ${PREFIX:-} && $PREFIX == *com.termux* ]]; then
        target=android-arm64
        digest=293d3d3b22aa0de79926d73a236c00fe79111d5bf277eac56d7b928da60b9f05
    else
        target=linux-arm64
        digest=cfcda19546cf137e85e6557c538bd70a05497ef8145e048d9181141abbaac8d8
    fi ;;
  x86_64)
    target=linux-amd64
    digest=fa8c5be7d0c4d5f6d2669d214735c53102f2b2d411a7646f69293e8ef9dbc45b ;;
  *) exit 1 ;;
esac
valid() { [[ -f $1 && ! -L $1 ]] && echo "$digest  $1" | sha256sum -c - >/dev/null; }
if [[ $1 == install ]]; then
    if ! valid server; then
        tmp=$(mktemp ./incoming.XXXXXXXX)
        trap 'rm -f "$tmp"' EXIT
        curl -qfsSL --proto '=https' --proto-redir '=https' --max-time 35 --max-filesize 40000000 \
            "https://github.com/YouROK/TorrServer/releases/download/Silo.3/TorrServer-$target" -o "$tmp"
        valid "$tmp"
        chmod 700 "$tmp"
        mv "$tmp" server
    fi
    ./server -version | grep -q '^Silo\.3 '
    exit
fi
[[ $1 == serve ]] && valid server || exit 1
[[ -s config.yaml && -f request ]] || exit 1
# Do not claim a port owned by another service.
if curl -q -s --noproxy '*' --max-time 1 http://127.0.0.1:18091/api/system/ping >/dev/null; then exit 1; fi
parent=$PPID
pid=''
finish() {
    rm -f running
    if [[ $pid ]]; then
        kill "$pid" 2>/dev/null || true
        for ((n=0;n<30;n++)); do
            kill -0 "$pid" 2>/dev/null || break
            sleep .1
        done
        kill -KILL "$pid" 2>/dev/null || true
        wait "$pid" || true
    fi
}
trap finish EXIT
trap 'exit 0' TERM INT
GOMAXPROCS=2 GOMEMLIMIT=96MiB ./server -c config.yaml >/dev/null 2>&1 &
pid=$!
echo "$pid" >running
while [[ -f request ]] && kill -0 "$parent" 2>/dev/null && kill -0 "$pid" 2>/dev/null; do
    if [[ -f restart ]]; then rm -f restart; break; fi
    (( $(date +%s) - $(stat -c %Y request) < 45 )) || { rm -f request; break; }
    sleep 1
done
