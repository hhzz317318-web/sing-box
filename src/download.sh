get_latest_version() {
    local name url
    case $1 in
    core) name=$is_core_name; url="https://api.github.com/repos/${is_core_repo}/releases/latest" ;;
    sh) name="$is_core_name 脚本"; url="https://api.github.com/repos/$is_sh_repo/releases/latest" ;;
    caddy) name=Caddy; url="https://api.github.com/repos/$is_caddy_repo/releases/latest" ;;
    *) return 1 ;;
    esac
    latest_ver=$(_wget --timeout=30 -qO- "$url" | grep tag_name | grep -E -o 'v([0-9.]+)')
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
    if ! download_file || ! download_validate_archive; then
        warn "$name 下载包无效，现有程序与节点配置未修改"
        rm -rf -- "$tmpdir"
        return 1
    fi
    if [[ $kind == sh ]]; then
        local expected actual
        expected=$(_wget --timeout=30 -qO- "$link.sha256" | awk '{print $1}')
        actual=$(sha256sum "$tmpfile" | awk '{print $1}')
        if [[ ! $expected =~ ^[a-fA-F0-9]{64}$ || $expected != "$actual" ]]; then
            warn "脚本更新包 SHA256 校验失败，未更新脚本"
            rm -rf -- "$tmpdir"
            return 1
        fi
        while IFS= read -r member; do
            member=${member#./}
            case $member in install.sh | sing-box.sh | src | src/ | src/* | LICENSE | README.md | docs | docs/ | docs/*) ;;
            *) warn "脚本包含非预期路径"; rm -rf -- "$tmpdir"; return 1 ;;
            esac
        done <"$tmpdir/archive.list"
    fi
    mkdir -p "$tmpdir/extracted" || { rm -rf -- "$tmpdir"; return 1; }
    if [[ $kind == core ]]; then
        tar xzf "$tmpfile" --strip-components 1 -C "$tmpdir/extracted"
    else
        tar xzf "$tmpfile" -C "$tmpdir/extracted"
    fi
    if [[ $? != 0 ]]; then
        warn "$name 解压失败，未替换现有文件"
        rm -rf -- "$tmpdir"
        return 1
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
        for script in install.sh sing-box.sh src/init.sh src/core.sh src/subscription.sh src/subscription.py; do
            [[ -f $tmpdir/extracted/$script ]] || {
                warn "脚本包缺少必要文件"; rm -rf -- "$tmpdir"; return 1;
            }
        done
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
