# Local subscription management. Requires the normal sing-box script environment.
is_sub_settings=$is_core_dir/subscription/settings.json
: "${is_caddy_bin:=/usr/local/bin/caddy}"
: "${is_caddy_dir:=/etc/caddy}"
: "${is_caddy_repo:=caddyserver/caddy}"
: "${is_caddyfile:=$is_caddy_dir/Caddyfile}"
: "${is_caddy_conf:=$is_caddy_dir/$author}"
: "${is_http_port:=80}"
: "${is_https_port:=443}"

subscription_python() {
    if [[ $(type -P python3) ]]; then
        python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || {
            echo "本机订阅需要 Python 3.9 或更新版本。" >&2
            return 1
        }
        subscription_run check-ca >/dev/null 2>&1 && return 0
    fi
    echo "安装本地订阅所需的 Python 3 与 CA 根证书..."
    case $cmd in
    *apt-get) apt-get update && apt-get install -y python3 ca-certificates ;;
    *yum) yum install -y python3 ca-certificates ;;
    *zypper) zypper --non-interactive install python3 ca-certificates ;;
    *apk) apk add python3 ca-certificates ;;
    *) return 1 ;;
    esac
    local sub_package_status=$?
    [[ $sub_package_status == 0 ]] || { echo "Python 或 CA 证书依赖安装失败。" >&2; return 1; }
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || {
        echo "本机订阅需要 Python 3.9 或更新版本。" >&2
        return 1
    }
    if [[ $(type -P update-ca-certificates) ]]; then
        update-ca-certificates || { echo "更新系统 CA 根证书失败。" >&2; return 1; }
    elif [[ $(type -P update-ca-trust) ]]; then
        update-ca-trust extract || { echo "更新系统 CA 根证书失败。" >&2; return 1; }
    fi
    subscription_run check-ca
}

subscription_run() {
    local sub_init=systemd
    [[ ! $is_systemd && $is_openrc ]] && sub_init=openrc
    python3 -B "$is_sh_dir/src/subscription.py" \
        --settings "$is_sub_settings" --conf-dir "$is_conf_dir" \
        --output-dir /var/lib/sing-box-sub/public --caddy-dir "$is_caddy_dir" \
        --caddy-binary "$is_caddy_bin" --init-system "$sub_init" "$@"
}

subscription_value() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get(sys.argv[2], ""))' \
        "$is_sub_settings" "$1" 2>/dev/null
}

subscription_fingerprint() (
    set -o pipefail
    local sub_file
    for sub_file in "$is_conf_dir"/*.json "$is_caddy_conf"/*.conf "$is_core_dir/bin/tls.cer"; do
        [[ -f $sub_file ]] || continue
        sha256sum -- "$sub_file" || return 1
    done | sha256sum
)

subscription_watch_begin() {
    is_sub_watch_active=
    [[ -f $is_sub_settings || -f ${is_hy2_hopping_state:-/nonexistent} ]] || return 0
    # These commands cannot change node connection parameters. In particular,
    # viewing URLs/status and manually refreshing must not trigger a second write.
    case $1 in
    backups | hy2-hop | sub | subscription | i | info | s | status | v | ver | version | h | help | --help | ip | url | qr | debug | log | bbr | dns | start | stop | r | restart | t | test | get-port | u | up | update | U | update.sh | bin | pbk | check | completion | format | generate | geoip | geosite | merge | rule-set | run | tools)
        return 0 ;;
    esac
    is_sub_before=$(subscription_fingerprint) || {
        echo "无法记录节点变更；操作后请运行 sb sub refresh。" >&2
        return 0
    }
    is_sub_watch_pid=$BASHPID
    is_sub_watch_active=1
}

subscription_auto_refresh() {
    [[ $is_sub_watch_active == 1 && $BASHPID == "$is_sub_watch_pid" && $(type -P python3) ]] || return 0
    local sub_after
    sub_after=$(subscription_fingerprint) || {
        echo "无法检查节点变更，请运行 sb sub refresh。" >&2
        return 0
    }
    [[ $sub_after != "$is_sub_before" ]] || return 0
    if declare -F hy2_hopping_sync_existing >/dev/null; then
        hy2_hopping_sync_existing || return 0
    fi
    [[ -f $is_sub_settings && -f $is_sh_dir/src/subscription.py ]] || return 0
    if ! subscription_run refresh >/dev/null; then
        echo "订阅刷新失败，请运行 sb sub refresh 检查。" >&2
    fi
    return 0
}

subscription_detect_ip() {
    local sub_family sub_lookup sub_response sub_candidate
    for sub_family in -4 -6; do
        for sub_lookup in https://one.one.one.one/cdn-cgi/trace https://api64.ipify.org; do
            sub_response=$(wget "$sub_family" --timeout=8 --tries=1 -qO- "$sub_lookup") || continue
            if [[ $sub_lookup == *cdn-cgi/trace ]]; then
                sub_candidate=$(sed -n 's/^ip=//p' <<<"$sub_response")
            else
                sub_candidate=$sub_response
            fi
            if subscription_run validate-input --server "$sub_candidate" >/dev/null 2>&1; then
                echo "$sub_candidate"
                return 0
            fi
        done
    done
    echo "自动识别公网 IP 失败，请运行 sb sub setup 公网IP 显式指定。" >&2
    return 1
}

subscription_setup() {
    echo "检查 Python 与系统 CA 根证书..."
    subscription_python || { echo "订阅依赖检查失败。" >&2; return 1; }
    echo "订阅依赖检查通过。"
    [[ $# -le 2 ]] || { echo "用法: sb sub setup [公网IP] [HTTPS端口]，不再需要域名。" >&2; return 1; }
    local sub_server=$1 sub_port=${2:-$is_https_port} sub_reader=root
    [[ $sub_server ]] || echo "正在自动识别公网 IP..."
    [[ $sub_server ]] || sub_server=$(subscription_detect_ip) || return 1
    subscription_run validate-input --server "$sub_server" --https-port "$sub_port" || return 1

    echo "订阅会使用 TCP $sub_port 提供 HTTPS 下载，证书验证可能需要 TCP $is_http_port。请自行核对防火墙与安全组。" >&2
    if [[ ! $is_caddy ]]; then
        if [[ -e $is_caddy_bin || -d $is_caddy_dir ]]; then
            echo "检测到其他 Caddy 安装，请先确认其服务配置；本脚本不会覆盖现有配置。" >&2
            return 1
        fi
        is_used_port=
        if is_port_used "$sub_port" | grep -q . || is_port_used "$is_http_port" | grep -q .; then
            echo "所需端口已占用，请先确认现有 Web 服务或使用其他 HTTPS 端口。" >&2
            return 1
        fi
        get install-caddy || return 1
        [[ -x $is_caddy_bin ]] || { echo "未找到可执行的 Caddy，请检查下载与安装结果。" >&2; return 1; }
        load caddy.sh
        caddy_config new
    fi
    subscription_run check-caddy || return 1
    if [[ $is_systemd ]]; then
        sub_reader=$(systemctl show caddy --property=User --value)
        sub_reader=${sub_reader:-root}
    elif [[ -f /etc/init.d/caddy ]]; then
        sub_reader=$(python3 -c 'import re,sys; m=re.search(r"(?m)^command_user=([^\n]+)", open(sys.argv[1]).read()); print(m[1].strip(chr(34)+chr(39)).split(":")[0] if m else "root")' /etc/init.d/caddy)
        sub_reader=${sub_reader:-root}
    fi
    echo "使用公网 IP $sub_server 启用 HTTPS 订阅；Caddy 重启时，现有连接可能短暂中断。"
    echo "首次申请证书最多等待 180 秒，后续由 Caddy 自动续期。"
    subscription_run setup --server "$sub_server" --https-port "$sub_port" --reader-user "$sub_reader"
}

subscription() {
    [[ $EUID == 0 ]] || { echo "请使用 root 管理订阅。" >&2; return 1; }
    local sub_action=$1
    if [[ ! $sub_action ]]; then
        echo "1) 开启或配置本机订阅"
        echo "2) 查看订阅链接"
        echo "3) 手动刷新与兼容性报告"
        echo "4) 重置访问令牌（旧链接立即失效）"
        echo "5) 关闭订阅"
        echo "6) 查看状态"
        echo "7) 检查证书、订阅节点与 Hy2 跳跃状态"
        read -r -p "请选择 [1-7]: " sub_action
    fi
    case $sub_action in
    1 | setup) subscription_setup "${@:2}" ;;
    2 | urls) subscription_run urls ;;
    3 | refresh) subscription_run refresh ;;
    4 | reset-token) subscription_run reset-token ;;
    5 | disable) subscription_run disable ;;
    6 | status) subscription_run status ;;
    7 | health) subscription_run health ;;
    *) echo "用法: sb sub [setup|urls|refresh|reset-token|disable|status|health]" >&2; return 1 ;;
    esac
}
