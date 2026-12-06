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
        return 0
    fi
    echo "安装本地订阅所需的 Python 3..."
    case $cmd in
    *apt-get) apt-get update && apt-get install -y python3 ;;
    *yum) yum install -y python3 ;;
    *zypper) zypper --non-interactive install python3 ;;
    *apk) apk add python3 ;;
    *) return 1 ;;
    esac
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'
}

subscription_run() {
    local sub_init=systemd
    [[ ! $is_systemd && $is_openrc ]] && sub_init=openrc
    python3 "$is_sh_dir/src/subscription.py" \
        --settings "$is_sub_settings" --conf-dir "$is_conf_dir" \
        --output-dir /var/lib/sing-box-sub/public --caddy-dir "$is_caddy_dir" \
        --caddy-binary "$is_caddy_bin" --init-system "$sub_init" "$@"
}

subscription_value() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get(sys.argv[2], ""))' \
        "$is_sub_settings" "$1" 2>/dev/null
}

subscription_auto_refresh() {
    [[ -f $is_sub_settings && -f $is_sh_dir/src/subscription.py && $(type -P python3) ]] || return 0
    if ! subscription_run refresh >/dev/null; then
        echo "订阅刷新失败，请运行 sb sub refresh 检查。" >&2
    fi
    return 0
}

subscription_setup() {
    subscription_python || { echo "Python 3 安装失败。" >&2; return 1; }
    local sub_domain=$1 sub_server=$2 sub_port=${3:-$is_https_port} sub_reader=root
    if [[ ! $sub_domain ]]; then
        echo "请准备一个独立订阅域名，解析到本台 VPS，并开放 HTTPS 与证书验证所用端口。"
        read -r -p "订阅域名（例如 sub.example.com）: " sub_domain
    fi
    [[ $sub_domain ]] || { echo "缺少域名。用法: sb sub setup 域名 [节点公网IP或域名] [HTTPS端口]" >&2; return 1; }
    if [[ ! $sub_server && -f $is_sub_settings ]]; then
        sub_server=$(subscription_value server)
    fi
    if [[ ! $sub_server ]]; then
        get_ip
        sub_server=$ip
    fi
    [[ $sub_server ]] || { echo "无法获取公网地址，请显式填写节点地址。" >&2; return 1; }
    subscription_run validate-input --domain "$sub_domain" --server "$sub_server" --https-port "$sub_port" || return 1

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
        get install-caddy
        [[ -x $is_caddy_bin ]] || return 1
        load caddy.sh
        caddy_config new
    fi
    if [[ $is_systemd ]]; then
        sub_reader=$(systemctl show caddy --property=User --value)
        sub_reader=${sub_reader:-root}
    elif [[ -f /etc/init.d/caddy ]]; then
        sub_reader=$(python3 -c 'import re,sys; m=re.search(r"(?m)^command_user=([^\n]+)", open(sys.argv[1]).read()); print(m[1].strip(chr(34)+chr(39)).split(":")[0] if m else "root")' /etc/init.d/caddy)
        sub_reader=${sub_reader:-root}
    fi
    echo "检查 Caddy 配置并启用订阅；Caddy 重启时，使用它的连接可能短暂中断。"
    subscription_run setup --domain "$sub_domain" --server "$sub_server" --https-port "$sub_port" --reader-user "$sub_reader"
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
        read -r -p "请选择 [1-6]: " sub_action
    fi
    case $sub_action in
    1 | setup) subscription_setup "${@:2}" ;;
    2 | urls) subscription_run urls ;;
    3 | refresh) subscription_run refresh ;;
    4 | reset-token) subscription_run reset-token ;;
    5 | disable) subscription_run disable ;;
    6 | status) subscription_run status ;;
    *) echo "用法: sb sub [setup|urls|refresh|reset-token|disable|status]" >&2; return 1 ;;
    esac
}
