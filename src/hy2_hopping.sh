# Hy2 IPv4 NAT management. UFW allow/deny rules are deliberately operator-owned.
is_hy2_hopping_state=$is_core_dir/hy2-hopping/state.json

hy2_hopping_run() {
    python3 "$is_sh_dir/src/hy2_hopping.py" --conf-dir "$is_conf_dir" \
        --state-file "$is_hy2_hopping_state" "$@"
}

hy2_hopping_auto_setup() {
    hy2_hopping_run setup "$1" || {
        echo "Hy2 节点配置已保留；跳跃未启用，请配置好 UFW 后运行 sb hy2-hop setup。" >&2
        return 0
    }
}

hy2_hopping_sync_existing() {
    [[ -f $is_hy2_hopping_state ]] || return 0
    hy2_hopping_run sync >/dev/null || {
        echo "Hy2 NAT 同步失败，请运行 sb hy2-hop setup 检查；节点配置未修改。" >&2
        return 1
    }
}

hy2_port_reserved() {
    if (( $# == 2 )); then
        local start end
        while read -r start end; do
            [[ $start ]] && (( $1 >= start && $1 <= end )) && return 0
        done <<< "$2"
        return 1
    fi
    hy2_hopping_run reserved "$1" >/dev/null 2>&1
    local result=$?
    if [[ $result -gt 1 ]]; then
        echo "Hy2 跳跃状态无效，请先运行 sb hy2-hop status 检查。" >&2
        return 0
    fi
    return "$result"
}

hy2_hopping_uri_params() {
    [[ -f $is_hy2_hopping_state ]] || return 0
    hy2_hopping_run uri "$1" --server "$2" --listen-port "$3" 2>/dev/null
}

hy2_hopping() {
    [[ $EUID == 0 ]] || { echo "请使用 root 管理 Hy2 端口跳跃。" >&2; return 1; }
    local action=${1:-status}
    case $action in
    setup | disable | sync)
        hy2_hopping_run "$action" "${@:2}" || return 1
        if [[ -f $is_sub_settings ]]; then
            subscription_run refresh || return 1
        fi
        ;;
    status) hy2_hopping_run status ;;
    *) echo "用法: sb hy2-hop [setup [节点文件名] [--size 3000]|status|disable [节点文件名]|sync]" >&2; return 1 ;;
    esac
}
