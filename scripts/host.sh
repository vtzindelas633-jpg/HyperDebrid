# Termux side of HyperRecovery. Never source android.env, account.conf or DNS tokens.
setting() { sed -n "s/^$1=//p" data/android.env | tail -1; }
acme_home=${ACME_HOME:-"$HOME/.acme.sh"}
domain=$(setting PUBLIC_URL | sed -nE 's,^https://([a-z0-9-]+\.duckdns\.org)(:3000)?/?$,\1,p')
jackett=${HYPER_JACKETT:-"$HOME/.local/bin/hyper-jackett"}
if [[ ! -x $jackett && -x "$HOME/Jackett/jackett" ]]; then jackett="$HOME/Jackett/jackett"; fi

prepare_host() {
    if [[ -n $domain && ! -e data/DUCKDNS_TOKEN && -r "$acme_home/account.conf" ]]; then
        local token
        token=$(sed -nE "s/^(SAVED_)?DuckDNS_Token=['\"]?([A-Za-z0-9_-]{16,128})['\"]?$/\2/p" "$acme_home/account.conf" | tail -1)
        if [[ -n $token ]]; then printf '%s' "$token" >data/DUCKDNS_TOKEN; fi
    fi
    rm -f data/host-jackett data/restart-jackett
    if [[ -x $jackett && -z $(setting JACKETT_EXEC) ]]; then touch data/host-jackett; fi
}

renew_certificate() {
    local dir conf cert key
    local -a flags=()
    [[ -n $domain && -x $acme_home/acme.sh ]] || return 1
    dir="$acme_home/$domain"
    if [[ -f ${dir}_ecc/$domain.conf ]]; then dir=${dir}_ecc; flags+=(--ecc); fi
    conf="$dir/$domain.conf"
    grep -Eq "^Le_Webroot=['\"]?dns_duckdns['\"]?$" "$conf" || return 1
    cert=$(setting TLS_CERT)
    key=$(setting TLS_KEY)
    [[ $cert =~ ^/srv/data/[a-zA-Z0-9_./-]+$ && $key =~ ^/srv/data/[a-zA-Z0-9_./-]+$ && $cert$key != *..* ]] || return 1
    cert=${cert#/srv/}
    key=${key#/srv/}
    [[ $cert != "$key" && -f $cert && -f $key ]] || return 1
    # Respect acme.sh's saved CA, DNS-01, renewal schedule and deploy hooks.
    local rc=0
    "$acme_home/acme.sh" --home "$acme_home" --renew -d "$domain" "${flags[@]}" || rc=$?
    [[ $rc == 0 || $rc == 2 ]] || return 1
    openssl x509 -in "$dir/fullchain.cer" -checkend 2592000 -noout || return 1
    openssl x509 -in "$dir/fullchain.cer" -checkhost "$domain" -noout | grep -q 'does match' || return 1
    openssl x509 -in "$dir/fullchain.cer" -pubkey -noout >data/acme.pub || return 1
    openssl pkey -in "$dir/$domain.key" -pubout | cmp -s data/acme.pub - || return 1
    if ! cmp -s "$dir/fullchain.cer" "$cert" || ! cmp -s "$dir/$domain.key" "$key"; then
        cp "$key" "$key.previous" && cp "$cert" "$cert.previous" || return 1
        cp "$dir/fullchain.cer" "$cert.new" && cp "$dir/$domain.key" "$key.new" || return 1
        chmod 600 "$key.new" || return 1
        mv "$key.new" "$key" || return 1
        mv "$cert.new" "$cert" || { mv "$key.previous" "$key"; return 1; }
    fi
}

host_loop() {
    local child='' renewal='' silo='' starts=0 next=0
    trap 'if [[ $silo ]]; then kill "$silo" 2>/dev/null || true; wait "$silo" || true; fi; if [[ $child ]]; then kill "$child" 2>/dev/null || true; fi; exit 0' TERM INT
    while kill -0 "$$" 2>/dev/null; do
        if [[ -f data/restart-jackett && -f data/host-jackett ]]; then
            rm -f data/restart-jackett
            if [[ $child ]] && kill -0 "$child" 2>/dev/null; then
                kill "$child" 2>/dev/null || true
                wait "$child" || true
            fi
            DOTNET_gcServer=0 DOTNET_PROCESSOR_COUNT=2 DOTNET_GCConserveMemory=7 "$jackett" --NoRestart --NoUpdates >/dev/null 2>&1 &
            child=$!
        fi
        if [[ -f data/renew ]] && ! kill -0 "${renewal:-absent}" 2>/dev/null; then
            rm -f data/renew
            (
              if renew_certificate >/dev/null 2>&1; then echo 'Par validado'; else echo 'Pendente • confira acme.sh e DNS-01'; fi >data/renew.status
            ) &
            renewal=$!
        fi
        if [[ -f data/silo/request && -x data/silo/server && $SECONDS -ge $next ]] && ! kill -0 "${silo:-absent}" 2>/dev/null; then
            if (( starts>=4 )); then
                next=$((SECONDS+90))
                starts=0
            else
                bash scripts/silo.sh serve &
                silo=$!
                starts=$((starts+1))
                next=$((SECONDS+2))
            fi
        elif [[ ! -f data/silo/request ]]; then
            starts=0
        fi
        if [[ -f data/silo/request ]]; then sleep 1; else sleep 3; fi
    done
    if [[ $child ]]; then kill "$child" 2>/dev/null || true; fi
}
