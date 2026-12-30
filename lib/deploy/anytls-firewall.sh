#!/usr/bin/env bash
# Limit changes to the selected TCP port. Never enable a firewall or change SSH.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/../common.sh"
. "$here/firewall.sh"
export LC_ALL=C
action=$1
port=$2
[[ "$port" =~ ^[0-9]+$ ]] || die "端口无效"
record="/opt/vps-toolkit-anytls/firewall-$port"
label="vt-anytls-$port"
rule=(-p tcp --dport "$port" -m comment --comment "$label" -j ACCEPT)

if [ "$action" = open ]; then
    detect_firewall
    case "$FIREWALL" in
        ufw)
            # UFW updates comments on duplicate rules. Leave existing allows untouched.
            added="$(ufw show added)"
            if ! grep -Eq "^ufw allow ($port/tcp|.*port $port( |$))" <<<"$added"; then
                ufw allow "$port/tcp" comment "$label"
                echo ufw >"$record"
            fi ;;
        firewalld)
            for scope in runtime permanent; do
                flags=()
                if [ "$scope" = permanent ]; then flags+=(--permanent); fi
                if ! firewall-cmd "${flags[@]}" --query-port="$port/tcp" >/dev/null; then
                    firewall-cmd "${flags[@]}" --add-port="$port/tcp"
                    echo "$scope" >>"$record"
                fi
            done ;;
        iptables)
            for cmd in iptables ip6tables; do
                command -v "$cmd" >/dev/null || continue
                if ! "$cmd" -C INPUT "${rule[@]}" 2>/dev/null; then
                    "$cmd" -I INPUT "${rule[@]}"
                    echo "$cmd" >>"$record"
                fi
            done
            fw_finish ;;
        *) warn "未检测到活动防火墙，请核对 TCP $port 的放行情况。" ;;
    esac
elif [ "$action" = close ] && [ -s "$record" ]; then
    while read -r backend; do
        case "$backend" in
            ufw)
                added="$(ufw show added)"
                if grep -F "ufw allow $port/tcp comment " <<<"$added" | grep -Fwq "$label"; then
                    ufw --force delete allow "$port/tcp"
                fi ;;
            permanent|runtime)
                flags=()
                if [ "$backend" = permanent ]; then flags+=(--permanent); fi
                firewall-cmd --state >/dev/null
                if firewall-cmd "${flags[@]}" --query-port="$port/tcp" >/dev/null; then
                    firewall-cmd "${flags[@]}" --remove-port="$port/tcp"
                fi ;;
            iptables|ip6tables)
                "$backend" -S INPUT >/dev/null
                if "$backend" -C INPUT "${rule[@]}" 2>/dev/null; then
                    "$backend" -D INPUT "${rule[@]}"
                fi
                FIREWALL=iptables ;;
        esac
    done <"$record"
    if [ "$FIREWALL" = iptables ]; then fw_finish; fi
    rm -f -- "$record"
fi
