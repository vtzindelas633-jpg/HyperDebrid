#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p data
running() {
    [[ -s data/host.pid ]] && kill -0 "$(cat data/host.pid)" 2>/dev/null
}
ready_cloud() {
    local stamp now
    [[ -s data/recovery.json && -s data/ready ]] || return 1
    read -r stamp <data/ready || return 1
    [[ $stamp =~ ^[0-9]{1,12}$ ]] || return 1
    now=$(date +%s)
    (( now >= stamp && now - stamp < 45 ))
}
stop_cloud() {
    if running; then
        touch data/stop
        for ((i=0;i<45;i++)); do
            running || return 0
            sleep 1
        done
        echo 'Sem confirmação de parada. Verifique a sessão do Termux.'
        return 1
    fi
}
start_cloud() {
    local pid
    if running; then
        pid=$(cat data/host.pid)
    else
        rm -f data/recovery.json data/ready
        nohup bash scripts/termux.sh </dev/null >data/host.log 2>&1 &
        pid=$!
    fi
    for ((i=0;i<150;i++)); do
        kill -0 "$pid" 2>/dev/null || break
        if ready_cloud; then
            echo 'HyperCloud online'
            return 0
        fi
        sleep 1
    done
    echo 'Saúde não confirmada. Verifique data/host.log.'
    return 1
}
case ${1:-status} in
    start) start_cloud ;;
    stop) stop_cloud ;;
    restart) stop_cloud; start_cloud ;;
    status)
        if running; then cat data/recovery.json 2>/dev/null || echo 'Inicializando'; echo
        else echo 'HyperCloud parado'; fi ;;
    update) exec bash scripts/update-termux.sh ;;
    rollback) exec bash scripts/update-termux.sh rollback ;;
    *) echo 'Use start, stop, restart, status, update ou rollback'; exit 2 ;;
esac
