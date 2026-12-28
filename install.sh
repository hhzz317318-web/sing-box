#!/bin/bash

author=233boy
# github=https://github.com/233boy/sing-box

# bash fonts colors
red='\e[31m'
yellow='\e[33m'
gray='\e[90m'
green='\e[92m'
blue='\e[94m'
magenta='\e[95m'
cyan='\e[96m'
none='\e[0m'
_red() { echo -e ${red}$@${none}; }
_blue() { echo -e ${blue}$@${none}; }
_cyan() { echo -e ${cyan}$@${none}; }
_green() { echo -e ${green}$@${none}; }
_yellow() { echo -e ${yellow}$@${none}; }
_magenta() { echo -e ${magenta}$@${none}; }
_red_bg() { echo -e "\e[41m$@${none}"; }

is_err=$(_red_bg 错误!)
is_warn=$(_red_bg 警告!)

err() {
    echo -e "\n$is_err $@\n" && exit 1
}

warn() {
    echo -e "\n$is_warn $@\n"
}

# root
[[ $EUID != 0 ]] && err "当前非 ${yellow}ROOT用户.${none}"

# apt-get, yum, zypper or apk
cmd=$(type -P apt-get || type -P yum || type -P zypper || type -P apk)
[[ ! $cmd ]] && err "此脚本仅支持 ${yellow}(Ubuntu or Debian or CentOS or SUSE or Alpine)${none}."

# systemd or openrc
is_systemd=$(type -P systemctl)
is_openrc=$(type -P rc-service)
[[ ! $is_systemd && ! $is_openrc ]] && {
    err "此系统缺少 ${yellow}(systemctl 或 rc-service)${none}, 请安装 systemd 或确认 OpenRC 已启用."
}

# x64
case $(uname -m) in
amd64 | x86_64)
    is_arch=amd64
    ;;
*aarch64* | *armv8*)
    is_arch=arm64
    ;;
*)
    err "此脚本仅支持 64 位系统..."
    ;;
esac

is_core=sing-box
is_core_name=sing-box
is_core_dir=/etc/$is_core
is_core_bin=$is_core_dir/bin/$is_core
is_core_repo=SagerNet/$is_core
is_conf_dir=$is_core_dir/conf
is_log_dir=/var/log/$is_core
is_sh_bin=/usr/local/bin/$is_core
is_sh_dir=$is_core_dir/sh
is_sh_repo=hhzz317318-web/sing-box
script_version=v1.30
release_pubkey=RWTjKMmaXnXh/Kbb96MatezEbUJGaE2N4q/6N1YVigGgaEy6Gj6YHuBu
verifier_sha256=fe368e332bbcf0e25296378071ead0180bc88671d862bca210a5601852f60ce7
is_pkg="wget tar bash python3 ca-certificates openssl"
subscription_auto=1
# Alpine: gcompat provides glibc compatibility for prebuilt binaries
[[ $cmd =~ apk ]] && is_pkg="$is_pkg gcompat jq"
is_config_json=$is_core_dir/config.json
tmp_var_lists=(
    tmpcore
    tmpsh
    tmpjq
    is_core_ok
    is_jq_ok
    is_pkg_ok
)

# tmp dir
tmpdir=$(mktemp -d) || err "无法创建临时目录"

# set up var
for i in ${tmp_var_lists[*]}; do
    export $i=$tmpdir/$i
done

# load bash script.
load() {
    . $is_sh_dir/src/$1
}

# Verify HTTPS certificates when downloading executable code.
_wget() {
    [[ $proxy ]] && export https_proxy=$proxy
    wget "$@"
}

# print a mesage
msg() {
    case $1 in
    warn)
        local color=$yellow
        ;;
    err)
        local color=$red
        ;;
    ok)
        local color=$green
        ;;
    esac

    echo -e "${color}$(date +'%T')${none}) ${2}"
}

# show help msg
show_help() {
    echo -e "Usage: $0 [-f xxx | -l | -p xxx | -v xxx | -h]"
    echo -e "  -f, --core-file <path>          自定义 $is_core_name 文件路径, e.g., -f /root/$is_core-linux-amd64.tar.gz"
    echo -e "  -l, --local-install             使用当前目录的签名发布包、签名和校验文件"
    echo -e "  -p, --proxy <addr>              使用代理下载, e.g., -p http://127.0.0.1:2333"
    echo -e "  -v, --core-version <ver>        指定带官方 SHA256 的 $is_core_name 版本，例如 -v v1.14.11"
    echo -e "  --subscription                  启用公网 IP HTTPS 订阅（默认启用，自动识别 IP）"
    echo -e "  --no-subscription               不新建或重配订阅，升级时仍核对并刷新已启用的订阅"
    echo -e "  --subscription-address <ip>    手动指定公网 IP，默认自动获取"
    echo -e "  --upgrade-script               迁移已有脚本到本仓库，保留节点、密钥与服务配置"
    echo -e "  -h, --help                      显示此帮助界面\n"

    exit 0
}

# install dependent pkg
install_pkg() {
    cmd_not_found=
    for i in $*; do
        [[ ! $(type -P $i) ]] && cmd_not_found="$cmd_not_found,$i"
    done
    if [[ $cmd_not_found ]]; then
        pkg=$(echo $cmd_not_found | sed 's/,/ /g')
        msg warn "安装依赖包 >${pkg}"
        if [[ $cmd =~ apk ]]; then
            apk update &>/dev/null
            apk add $pkg &>/dev/null
        else
            $cmd install -y $pkg &>/dev/null
            if [[ $? != 0 ]]; then
                [[ $cmd =~ yum ]] && yum install epel-release -y &>/dev/null
                if [[ $cmd =~ zypper ]]; then
                    $cmd --non-interactive refresh &>/dev/null
                else
                    $cmd update -y &>/dev/null
                fi
                $cmd install -y $pkg &>/dev/null
            fi
        fi
        [[ $? == 0 ]] && >$is_pkg_ok
    else
        >$is_pkg_ok
    fi
}

# The fixed installer digest authenticates this key. Never load a key from the download.
stage_scripts() {
    local stage="$tmpdir/staged" link checker="$tmpdir/checker.py" actual metadata="$tmpdir/release.json"
    local script_file suffix
    mkdir -p "$stage" || return 1
    link="https://github.com/$is_sh_repo/releases/download/$script_version/code.tar.gz"
    for suffix in '' .minisig .sha256; do
        if [[ $local_install ]]; then
            cp -- "$PWD/code.tar.gz$suffix" "$tmpsh$suffix" || return 1
        else
            _wget --timeout=30 -t 3 -q "$link$suffix" -O "$tmpsh$suffix" || return 1
        fi
    done
    # No tar parser, Python from the archive, or live installation before authentication.
    verify_signed_archive "$tmpsh" "$tmpdir" "$local_install" || {
        msg err "脚本包 Minisign 验签失败，未解压"; return 1;
    }
    if [[ $local_install ]]; then
        metadata=--offline
    else
        _wget --timeout=30 -q "https://api.github.com/repos/$is_sh_repo/releases/tags/$script_version" -O "$metadata" || {
            msg err "无法确认 GitHub 不可变发布状态"; return 1;
        }
    fi
    tar -xOzf "$tmpsh" src/release.py >"$checker" || return 1
    actual=$(sha256sum "$checker") || return 1
    [[ ${actual%% *} == "$verifier_sha256" ]] || return 1
    python3 -I -B "$checker" "$tmpsh" "$script_version" "$stage" "$metadata" "$release_pubkey" || return 1
    for script_file in src/release.py src/upgrade.py src/download.sh src/init.sh src/core.sh src/subscription.py src/config_json.py src/hy2_hopping.py sing-box.sh; do
        [[ -f $stage/$script_file ]] || return 1
    done
    for script_file in "$stage"/*.sh "$stage"/src/*.sh; do
        bash -n "$script_file" || return 1
    done
}

# Shared bootstrap in install.sh and src/download.sh. Use only a system
# verifier or a pinned upstream binary in the private, temporary directory.
verify_signed_archive() {
    local file=$1 work=$2 offline=$3 tool arch sum
    [[ $release_pubkey =~ ^RW[A-Za-z0-9+/]{54}$ && -s $file.minisig ]] || return 1
    tool=$(type -P minisign) || {
        [[ ! $offline ]] || { warn "本地安装需要预装 minisign"; return 1; }
        case $is_arch in
            amd64) arch=x86_64 ;;
            arm64) arch=aarch64 ;;
            *) return 1 ;;
        esac
        _wget --timeout=30 -q https://github.com/jedisct1/minisign/releases/download/2.0.1/minisign-2.0.1-linux.tar.gz -O "$work/minisign.tar.gz" || return 1
        sum=$(sha256sum "$work/minisign.tar.gz") || return 1
        [[ ${sum%% *} == a6e6f0eb5affcd13b730fcd04acc0537c9260ef03eee0b510af2c35255c4273d ]] || return 1
        tool="$work/minisign"
        tar -xOzf "$work/minisign.tar.gz" "minisign-linux/$arch/minisign" >"$tool" && chmod 700 "$tool" || return 1
    }
    "$tool" -V -q -P "$release_pubkey" -m "$file" -x "$file.minisig"
}

# Use only the already verified release for the binary pins and URL versions.
install_binary() (
    source "$tmpdir/staged/src/download.sh" || exit 1
    local repo tag asset tmpfile destination
    case $1 in
    core)
        repo=$is_core_repo
        tag=${is_core_ver:-$core_release}
        [[ $tag =~ ^v[0-9]+(\.[0-9]+){1,2}([.-][A-Za-z0-9.-]+)?$ ]] || exit 1
        asset="sing-box-${tag:1}-linux-$is_arch.tar.gz"
        tmpfile=$tmpcore
        destination=$is_core_ok
        ;;
    jq)
        repo=jqlang/jq
        tag=$jq_release
        asset="jq-linux-$is_arch"
        tmpfile=$tmpjq
        destination=$is_jq_ok
        ;;
    *) exit 1 ;;
    esac
    msg warn "下载 $asset"
    _wget --timeout=45 -t 3 -q "https://github.com/$repo/releases/download/$tag/$asset" -O "$tmpfile" || exit 1
    verify_asset "$repo" "$tag" "$asset" "$tmpfile" || exit 1
    if [[ $1 == core ]]; then
        download_validate_archive || exit 1
    fi
    mv -f -- "$tmpfile" "$destination"
)

# get server ip
get_ip() {
    export "$(_wget -4 -qO- https://one.one.one.one/cdn-cgi/trace | grep ip=)" &>/dev/null
    [[ -z $ip ]] && export "$(_wget -6 -qO- https://one.one.one.one/cdn-cgi/trace | grep ip=)" &>/dev/null
}


# parameters check
pass_args() {
    while [[ $# -gt 0 ]]; do
        case $1 in
        -f | --core-file)
            [[ -z $2 ]] && {
                err "($1) 缺少必需参数, 正确使用示例: [$1 /root/$is_core-linux-amd64.tar.gz]"
            } || [[ ! -f $2 ]] && {
                err "($2) 不是一个常规的文件."
            }
            is_core_file=$2
            shift 2
            ;;
        -l | --local-install)
            [[ ! -f ${PWD}/src/core.sh || ! -f ${PWD}/$is_core.sh ]] && {
                err "当前目录 (${PWD}) 非完整的脚本目录."
            }
            local_install=1
            shift 1
            ;;
        -p | --proxy)
            [[ -z $2 ]] && {
                err "($1) 缺少必需参数, 正确使用示例: [$1 http://127.0.0.1:2333 or -p socks5://127.0.0.1:2333]"
            }
            proxy=$2
            shift 2
            ;;
        -v | --core-version)
            [[ -z $2 ]] && {
                err "($1) 缺少必需参数, 正确使用示例: [$1 v1.14.11]"
            }
            is_core_ver=v${2#v}
            [[ $is_core_ver =~ ^v[0-9]+(\.[0-9]+){1,2}([.-][A-Za-z0-9.-]+)?$ ]] || err "内核版本号无效"
            shift 2
            ;;
        -h | --help)
            show_help
            ;;
        --subscription-domain)
            err "新版订阅无需域名，请移除 --subscription-domain；默认自动识别公网 IP 并启用 HTTPS 订阅"
            ;;
        --subscription)
            subscription_auto=1
            shift
            ;;
        --no-subscription)
            subscription_auto=0
            shift
            ;;
        --subscription-address)
            [[ $2 ]] || err "--subscription-address 缺少节点地址"
            subscription_address=$2
            shift 2
            ;;
        --upgrade-script)
            upgrade_script=1
            shift
            ;;
        *)
            echo -e "\n${is_err} ($@) 为未知参数...\n"
            show_help
            ;;
        esac
    done
    [[ $is_core_ver && $is_core_file ]] && {
        err "无法同时自定义 ${is_core_name} 版本和 ${is_core_name} 文件."
    }
}

# exit and remove tmpdir
exit_and_del_tmpdir() {
    rm -rf -- "$tmpdir"
    [[ ! $1 ]] && {
        msg err "哦豁.."
        msg err "安装过程出现错误..."
        echo -e "反馈问题) https://github.com/${is_sh_repo}/issues"
        echo
        exit 1
    }
    exit 0
}

# main
main() {

    local local_install=
    [[ $# -gt 0 ]] && pass_args "$@"
    [[ $release_pubkey =~ ^RW[A-Za-z0-9+/]{54}$ ]] || { msg err "此构建未配置发布公钥，已停止"; exit_and_del_tmpdir; }
    if [[ $upgrade_script ]]; then
        [[ -d $is_sh_dir && -d $is_conf_dir && -f $is_core_bin ]] || err "未找到可迁移的现有安装"
        [[ $is_core_file || $is_core_ver ]] && err "脚本迁移不能与内核选项同时使用"
        install_pkg wget tar bash python3 ca-certificates openssl
        [[ -f $is_pkg_ok ]] || exit_and_del_tmpdir
        stage_scripts || { msg err "脚本下载或校验失败，现有安装未修改"; exit_and_del_tmpdir; }
        script_backup=$(python3 -I -B "$tmpdir/staged/src/release.py" switch "$tmpdir/staged" "$is_sh_dir") || exit_and_del_tmpdir
        msg ok "脚本升级及健康检查完成，旧脚本备份 $script_backup"
        # Never run setup on an existing installation's active or disabled subscription.
        if [[ $subscription_auto == 1 && ! -e $is_core_dir/subscription/settings.json ]]; then
            "$is_sh_bin" sub setup ${subscription_address:+"$subscription_address"} || {
                warn "脚本迁移完成，现有节点已保留，但 HTTPS 订阅未启用，请使用 sb sub setup 重试"
                exit_and_del_tmpdir
            }
        elif [[ $subscription_address ]]; then
            warn "已保留原订阅地址。如需主动改址，请单独运行 sb sub setup。"
        fi
        exit_and_del_tmpdir ok
    fi

    # check old version
    [[ -f $is_sh_bin && -d $is_core_dir/bin && -d $is_sh_dir && -d $is_conf_dir ]] && {
        err "检测到脚本已安装, 如需重装请使用${green} ${is_core} reinstall ${none}命令."
    }

    # show welcome msg
    clear
    echo
    echo "........... $is_core_name script by $author .........."
    echo

    # start installing...
    msg warn "开始安装..."
    [[ $is_core_ver ]] && msg warn "${is_core_name} 版本: ${yellow}$is_core_ver${none}"
    [[ $proxy ]] && msg warn "使用代理: ${yellow}$proxy${none}"
    if [[ $is_systemd ]]; then
        timedatectl set-ntp true &>/dev/null || is_ntp_on=1
    fi

    # Install dependencies before using the CA store, archive verifier and Python.
    if [[ $cmd =~ apk ]]; then
        apk update &>/dev/null && apk add $is_pkg &>/dev/null && >"$is_pkg_ok"
    else
        install_pkg $is_pkg
    fi
    [[ -f $is_pkg_ok ]] || { msg err "安装依赖包失败"; exit_and_del_tmpdir; }
    stage_scripts || { msg err "脚本下载或校验失败，未安装"; exit_and_del_tmpdir; }
    if [[ $is_core_file ]]; then
        cp -f -- "$is_core_file" "$is_core_ok" || exit_and_del_tmpdir
    else
        install_binary core &
    fi
    if ! type -P jq >/dev/null; then
        jq_not_found=1
        install_binary jq &
    fi
    get_ip
    wait
    if [[ ! -f $is_core_ok || ( $jq_not_found && ! -f $is_jq_ok ) ]]; then
        msg err "下载或校验失败，未安装任何下载的程序"
        exit_and_del_tmpdir
    fi

    # test $is_core_file
    if [[ $is_core_file ]]; then
        ( source "$tmpdir/staged/src/download.sh" && tmpfile=$is_core_ok && download_validate_archive ) || exit_and_del_tmpdir
        mkdir -p "$tmpdir/testzip"
        tar zxf $is_core_ok --strip-components 1 -C $tmpdir/testzip &>/dev/null
        [[ $? != 0 ]] && {
            msg err "${is_core_name} 文件无法通过测试."
            exit_and_del_tmpdir
        }
        [[ ! -f $tmpdir/testzip/$is_core ]] && {
            msg err "${is_core_name} 文件无法通过测试."
            exit_and_del_tmpdir
        }
    fi

    # get server ip.
    [[ ! $ip ]] && {
        msg err "获取服务器 IP 失败."
        exit_and_del_tmpdir
    }

    # create sh dir...
    mkdir -p "$is_sh_dir" || exit_and_del_tmpdir

    cp -a "$tmpdir/staged/." "$is_sh_dir/" || exit_and_del_tmpdir

    # create core bin dir
    mkdir -p "$is_core_dir/bin" || exit_and_del_tmpdir
    # copy core file or unzip core zip file
    if [[ $is_core_file ]]; then
        cp -a "$tmpdir/testzip/." "$is_core_dir/bin/" || exit_and_del_tmpdir
    else
        tar zxf "$is_core_ok" --strip-components 1 -C "$is_core_dir/bin" || exit_and_del_tmpdir
    fi

    # add alias
    echo "alias sb=$is_sh_bin" >>/root/.bashrc
    echo "alias $is_core=$is_sh_bin" >>/root/.bashrc

    # core command
    ln -sf $is_sh_dir/$is_core.sh $is_sh_bin
    ln -sf $is_sh_dir/$is_core.sh ${is_sh_bin/$is_core/sb}

    # jq
    if [[ $jq_not_found ]]; then
        mv -f -- "$is_jq_ok" /usr/bin/jq || exit_and_del_tmpdir
    fi

    # chmod
    chmod +x $is_core_bin $is_sh_bin /usr/bin/jq ${is_sh_bin/$is_core/sb}

    # create log dir
    mkdir -p $is_log_dir

    # show a tips msg
    msg ok "生成配置文件..."

    # create service
    load systemd.sh
    is_new_install=1
    install_service $is_core &>/dev/null

    # create condf dir
    mkdir -p $is_conf_dir

    load core.sh
    load hy2_hopping.sh
    # create a config
    add hy2
    # wait for background tasks (e.g., OpenRC service start)
    wait
    load subscription.sh
    if [[ $subscription_auto == 1 ]]; then
        subscription_setup ${subscription_address:+"$subscription_address"} || {
            warn "节点安装完成，但 HTTPS 订阅未启用。请使用 sb sub setup 重试。"
            exit_and_del_tmpdir
        }
    else
        echo "本机聚合订阅已集成。运行 sb sub setup 配置四类客户端的订阅链接。"
    fi
    # remove tmp dir and exit.
    exit_and_del_tmpdir ok
}

# start.
main "$@"
