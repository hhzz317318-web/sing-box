# Script releases lock the default binaries for both supported Linux platforms.
core_release=v1.14.11
caddy_release=v2.11.9
jq_release=jq-1.8.2

# Unknown versions (explicit or discovered by sb update) must have a matching
# GitHub asset digest. A missing, duplicate or unrelated asset is never trusted.
asset_digest() {
    local repo=$1 tag=$2 asset=$3
    case "$repo/$tag/$asset" in
    SagerNet/sing-box/v1.14.11/sing-box-1.14.11-linux-amd64.tar.gz) echo 4ee312005becc6cdb9315508f42238d2908eac62cde895d2000aa278ec7feeec ;;
    SagerNet/sing-box/v1.14.11/sing-box-1.14.11-linux-arm64.tar.gz) echo ec4d676f4f92b6f75065eb9b8e5ea9a3f4181d0624ba1517b5bebd4409bf4182 ;;
    caddyserver/caddy/v2.11.9/caddy_2.11.9_linux_amd64.tar.gz) echo 5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb ;;
    caddyserver/caddy/v2.11.9/caddy_2.11.9_linux_arm64.tar.gz) echo 5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165 ;;
    jqlang/jq/jq-1.8.2/jq-linux-amd64) echo b1c22172dd303f3be49e935aa56aa48a8b7a46e0bc838b4997d3bb451495870f ;;
    jqlang/jq/jq-1.8.2/jq-linux-arm64) echo 8b85c817833814ddca00a144c33705546355afccf0cf39b188f3cdb48b852309 ;;
    *)
        (
            set -o pipefail
            _wget --timeout=30 -qO- "https://api.github.com/repos/$repo/releases/tags/$tag" |
                python3 -I -c '
import json, re, sys
try:
    release = json.load(sys.stdin)
    if release["tag_name"] != sys.argv[1] or release["draft"]:
        sys.exit(1)
    asset, = [a for a in release["assets"] if a["name"] == sys.argv[2]]
    value = re.fullmatch("sha256:([0-9a-f]{64})", asset["digest"])
    if not value:
        sys.exit(1)
    print(value[1])
except (KeyError, TypeError, ValueError):
    sys.exit(1)
' "$tag" "$asset"
        ) ;;
    esac
}

verify_asset() {
    local expected actual
    expected=$(asset_digest "$1" "$2" "$3") || {
        warn "无法取得 $3 的官方 SHA256，已停止操作。请检查网络、API 限额或版本。"
        return 1
    }
    actual=$(sha256sum "$4") || return 1
    [[ $expected =~ ^[0-9a-f]{64}$ && ${actual%% *} == "$expected" ]] || {
        warn "$3 SHA256 校验失败，未执行下载内容。"
        return 1
    }
}

get_latest_version() {
    local name url
    case $1 in
    core) name=$is_core_name; url="https://api.github.com/repos/${is_core_repo}/releases/latest" ;;
    sh) name="$is_core_name 脚本"; url="https://api.github.com/repos/$is_sh_repo/releases/latest" ;;
    caddy) name=Caddy; url="https://api.github.com/repos/$is_caddy_repo/releases/latest" ;;
    *) return 1 ;;
    esac
    latest_ver=$(_wget --timeout=30 -qO- "$url" | python3 -I -c '
import json, sys
try:
    release = json.load(sys.stdin)
    if not release["draft"]:
        print(release["tag_name"])
except (ValueError, KeyError, TypeError):
    sys.exit(1)
') || latest_ver=
    [[ $latest_ver ]] || { warn "获取 $name 最新版本失败"; return 1; }
}

download_file() {
    _wget --timeout=30 -t 3 -c "$link" -O "$tmpfile" || {
        warn "下载 $name 失败，未替换现有文件"
        return 1
    }
}

download_validate_archive() {
    local member
    tar tzf "$tmpfile" >"$tmpdir/archive.list" || return 1
    tar tvzf "$tmpfile" >"$tmpdir/archive.details" || return 1
    grep -Eq '^[lh]' "$tmpdir/archive.details" && return 1
    while IFS= read -r member; do
        case $member in /* | ../* | */../* | */..) return 1 ;; esac
    done <"$tmpdir/archive.list"
}

download_restore() {
    [[ $is_download_target ]] || return 1
    if [[ $is_download_backup ]]; then
        if [[ $is_download_kind == sh ]]; then
            local failed_dir="$is_download_target.failed-$RANDOM"
            mv -- "$is_download_target" "$failed_dir" || return 1
            if ! mv -- "$is_download_backup" "$is_download_target"; then
                mv -- "$failed_dir" "$is_download_target"
                return 1
            fi
            rm -rf -- "$failed_dir"
        else
            mv -f -- "$is_download_backup" "$is_download_target" || return 1
        fi
    else
        rm -f -- "$is_download_target" || return 1
    fi
    is_download_backup=
}

update_restart_service() {
    local service=$is_core
    [[ $1 == caddy ]] && service=caddy
    if [[ $is_systemd ]]; then
        systemctl restart "$service" || return 1
        sleep 1
        systemctl is-active --quiet "$service"
    elif [[ $is_openrc ]]; then
        rc-service "$service" restart || return 1
        sleep 1
        rc-service "$service" status
    else
        return 1
    fi
}

download() {
    local kind=$1 version=${2:-} tmpdir tmpfile link name candidate target parent backup member script
    is_download_target=
    is_download_backup=
    is_download_kind=$kind
    if [[ ! $version ]]; then
        get_latest_version "$kind" || return 1
        version=$latest_ver
    fi
    [[ $version =~ ^v[0-9]+(\.[0-9]+){1,2}([.-][A-Za-z0-9.-]+)?$ ]] || {
        warn "版本号无效"; return 1;
    }
    tmpdir=$(mktemp -d) || return 1
    case $kind in
    core)
        name=$is_core_name
        target=$is_core_bin
        link="https://github.com/${is_core_repo}/releases/download/${version}/${is_core}-${version:1}-linux-${is_arch}.tar.gz"
        ;;
    sh)
        name="$is_core_name 脚本"
        target=$is_sh_dir
        link="https://github.com/${is_sh_repo}/releases/download/${version}/code.tar.gz"
        ;;
    caddy)
        name=Caddy
        target=$is_caddy_bin
        link="https://github.com/${is_caddy_repo}/releases/download/${version}/caddy_${version:1}_linux_${is_arch}.tar.gz"
        ;;
    *) rm -rf -- "$tmpdir"; return 1 ;;
    esac
    tmpfile=$tmpdir/package.tar.gz
    if ! download_file; then
        rm -rf -- "$tmpdir"
        return 1
    fi
    if [[ $kind == sh ]]; then
        local expected actual verifier
        verifier=${BASH_SOURCE[0]%/*}/release.py
        expected=$(_wget --timeout=30 -qO- "$link.sha256") || expected=
        actual=$(sha256sum "$tmpfile") || actual=
        if [[ ! $expected =~ ^([a-fA-F0-9]{64})[[:blank:]]+\*?code\.tar\.gz$ || ${actual%% *} != "${BASH_REMATCH[1],,}" ]]; then
            warn "脚本更新包 SHA256 校验失败，未更新脚本"
            rm -rf -- "$tmpdir"; return 1
        fi
        if ! verify_asset "$is_sh_repo" "$version" code.tar.gz "$tmpfile"; then
            rm -rf -- "$tmpdir"; return 1
        fi
        python3 -I "$verifier" "$tmpfile" "$version" "$tmpdir/extracted" || {
            rm -rf -- "$tmpdir"; return 1;
        }
    else
        local repository=$is_core_repo
        [[ $kind == caddy ]] && repository=$is_caddy_repo
        if ! verify_asset "$repository" "$version" "${link##*/}" "$tmpfile" || ! download_validate_archive; then
            warn "$name 下载包无效，现有程序与节点配置未修改"
            rm -rf -- "$tmpdir"; return 1
        fi
        mkdir -p "$tmpdir/extracted" || { rm -rf -- "$tmpdir"; return 1; }
        local -a extract_args=()
        [[ $kind == core ]] && extract_args=(--strip-components 1)
        tar xzf "$tmpfile" "${extract_args[@]}" -C "$tmpdir/extracted" || {
            warn "$name 解压失败，未替换现有文件"
            rm -rf -- "$tmpdir"; return 1
        }
    fi
    case $kind in
    core | caddy)
        candidate=$tmpdir/extracted/$([[ $kind == core ]] && echo "$is_core" || echo caddy)
        if [[ ! -f $candidate ]] || ! chmod 755 "$candidate" || ! "$candidate" version >/dev/null; then
            warn "$name 程序验证失败，未替换现有文件"
            rm -rf -- "$tmpdir"
            return 1
        fi
        if [[ $kind == core && -f $is_config_json ]]; then
            "$candidate" check -c "$is_config_json" -C "$is_conf_dir" || {
                warn "新内核不兼容现有配置，保留旧内核与节点"
                rm -rf -- "$tmpdir"; return 1;
            }
        elif [[ $kind == caddy && -f $is_caddyfile ]]; then
            "$candidate" validate --config "$is_caddyfile" --adapter caddyfile || {
                warn "新 Caddy 未通过现有配置检查，保留旧程序"
                rm -rf -- "$tmpdir"; return 1;
            }
        fi
        ;;
    sh)
        for script in "$tmpdir/extracted"/*.sh "$tmpdir/extracted"/src/*.sh; do
            bash -n "$script" || { rm -rf -- "$tmpdir"; return 1; }
        done
        candidate=$tmpdir/extracted
        ;;
    esac
    parent=$(dirname "$target")
    [[ ! -L $target ]] && mkdir -p "$parent" || {
        warn "目标路径无效，未更新"; rm -rf -- "$tmpdir"; return 1;
    }
    # Stage beside the destination; existing node configuration is never copied
    # over or rewritten, and live programs are replaced with atomic renames.
    local replacement
    if [[ $kind == sh ]]; then
        replacement=$(mktemp -d "$parent/.sh-new.XXXXXXXX") || { rm -rf -- "$tmpdir"; return 1; }
        if { [[ -d $target ]] && ! cp -a "$target/." "$replacement/"; } || ! cp -a "$candidate/." "$replacement/" || ! chmod +x "$replacement/sing-box.sh"; then
            rm -rf -- "$replacement" "$tmpdir"; return 1
        fi
        if [[ -d $target ]]; then
            backup=$(mktemp -d "$parent/.sh-previous.XXXXXXXX") || { rm -rf -- "$replacement" "$tmpdir"; return 1; }
            rmdir "$backup" && mv -- "$target" "$backup" || { rm -rf -- "$replacement" "$tmpdir"; return 1; }
        fi
    else
        replacement=$(mktemp "$parent/.program-new.XXXXXXXX") || { rm -rf -- "$tmpdir"; return 1; }
        if ! cp -p -- "$candidate" "$replacement"; then
            rm -f -- "$replacement"; rm -rf -- "$tmpdir"; return 1
        fi
        if [[ -f $target ]]; then
            backup=$(mktemp "$parent/.program-previous.XXXXXXXX") || { rm -f -- "$replacement"; rm -rf -- "$tmpdir"; return 1; }
            if ! cp -p -- "$target" "$backup"; then
                rm -f -- "$backup" "$replacement"; rm -rf -- "$tmpdir"; return 1
            fi
        fi
    fi
    if ! mv -f -- "$replacement" "$target"; then
        [[ $kind != sh || ! $backup ]] || mv -- "$backup" "$target"
        rm -rf -- "$replacement" "$tmpdir"
        return 1
    fi
    is_download_target=$target
    is_download_backup=$backup
    rm -rf -- "$tmpdir"
    return 0
}
