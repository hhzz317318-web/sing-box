"""Health gate for a management-script upgrade. No service or firewall writes."""
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import hy2_hopping
import release
import subscription as sub


class GateError(Exception):
    pass


def log(message):
    # The shell captures stdout solely for the script backup path.
    print(message, file=sys.stderr, flush=True)


def layout(target):
    root = target.parent
    return SimpleNamespace(root=root, target=target, conf_dir=root / "conf",
                           settings=root / "subscription/settings.json",
                           output_dir=Path("/var/lib/sing-box-sub/public"),
                           caddy_dir=root.parent / "caddy", ufw_dir=root.parent / "ufw",
                           caddy_binary=Path("/usr/local/bin/caddy"),
                           init_system="systemd" if shutil.which("systemctl") else "openrc")


@contextlib.contextmanager
def upgrade_locks(args):
    """Serialize upgrades and exclude subscription and hopping writers."""
    import fcntl
    with contextlib.ExitStack() as stack:
        for path in (args.root / ".upgrade.lock", args.settings.parent / ".lock",
                     args.root / "hy2-hopping/.lock"):
            if path.parent.is_symlink():
                raise GateError("管理目录不能是符号链接")
            path.parent.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise GateError("已有升级、订阅或 Hy2 操作正在运行，请稍后重试") from None
        yield


def inbound_endpoints(args):
    """Extract actual transport sockets, not logical proxy networks or NAT ranges."""
    expected = set()
    paths = sorted(args.conf_dir.glob("*.json"))
    if (args.root / "config.json").exists():
        paths.append(args.root / "config.json")
    for path in paths:
        for node in sub.read_json(path).get("inbounds", []):
            if "listen_port" not in node:
                continue
            port = sub.port_number(node["listen_port"])
            address = str(ipaddress.ip_address(node.get("listen", "::")))
            protocol = node.get("type")
            if protocol in ("hysteria", "hysteria2", "tuic") or node.get("transport", {}).get("type") == "quic":
                networks = ("udp",)
            elif protocol in ("shadowsocks", "direct"):
                networks = node.get("network") or ("tcp", "udp")
                if isinstance(networks, str):
                    networks = (networks,)
            else:
                networks = ("tcp",)
            for network in networks:
                expected.add((network, address, port))
    return expected


def owns_binary(pid, binary):
    exe = pid / "exe"
    if exe.samefile(binary):
        return True
    # On Alpine, gcompat can make /proc/PID/exe point to the musl loader.
    # Require a live executable mapping of the installed file, not an argv match.
    if not Path(os.readlink(exe)).name.startswith("ld-"):
        return False
    info = binary.stat()
    device = (os.major(info.st_dev), os.minor(info.st_dev))
    for row in (pid / "maps").read_text(errors="replace").splitlines():
        _, perms, _, dev, inode, *_ = row.split()
        if "x" in perms and int(inode) == info.st_ino and tuple(int(v, 16) for v in dev.split(":")) == device:
            return True
    return False


def core_listeners(binary, proc=Path("/proc")):
    """Only count sockets held by the installed sing-box binary."""
    sockets = set()
    for pid in proc.glob("[0-9]*"):
        try:
            if not owns_binary(pid, binary):
                continue
            for fd in (pid / "fd").iterdir():
                try:
                    link = os.readlink(fd)
                except FileNotFoundError:
                    continue
                if link.startswith("socket:["):
                    sockets.add(link[8:-1])
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    result = set()
    for table in ("tcp", "tcp6", "udp", "udp6"):
        path = proc / "net" / table
        if not path.exists():
            continue
        for row in path.read_text().splitlines()[1:]:
            fields = row.split()
            if fields[9] not in sockets or fields[3] != ("0A" if table.startswith("tcp") else "07"):
                continue
            host, port = fields[1].split(":")
            raw = b"".join(int(host[i:i+8], 16).to_bytes(4, sys.byteorder) for i in range(0, len(host), 8))
            address = ipaddress.ip_address(raw)
            result.add((table[:3], str(getattr(address, "ipv4_mapped", None) or address), int(port, 16)))
    return result


def check_inbounds(args):
    if not sub.service_active(args.init_system, "sing-box"):
        raise GateError("sing-box 服务未运行或无法确认状态")
    expected = inbound_endpoints(args)
    live = core_listeners(args.root / "bin/sing-box")
    matched = set()
    for network, host, port in expected:
        # Go may implement an IPv4 wildcard using a dual-stack IPv6 socket.
        endpoints = {(network, host, port)}
        if host == "0.0.0.0":
            endpoints.add((network, "::", port))
        if not endpoints & live:
            raise GateError(f"sing-box 缺少 {network.upper()} 入站监听，端口 {port}")
        matched.update(endpoints & live)
    return matched


def protected_files(args):
    """Only these inputs are backed up. Never rewrite administrator-owned rules."""
    paths = {"config.json": args.root / "config.json", "subscription/settings.json": args.settings,
             "hy2-hopping/state.json": args.root / "hy2-hopping/state.json",
             "bin/tls.cer": args.root / "bin/tls.cer", "bin/tls.key": args.root / "bin/tls.key",
             "caddy/Caddyfile": args.caddy_dir / "Caddyfile",
             "caddy/sites/sing-box-subscription.conf": args.caddy_dir / "sites/sing-box-subscription.conf"}
    paths.update({"conf/" + p.name: p for p in args.conf_dir.glob("*.json")})
    paths.update({"caddy/233boy/" + p.name: p for p in (args.caddy_dir / "233boy").glob("*.conf")})
    paths.update({"ufw/" + p.name: p for p in args.ufw_dir.glob("*.rules")})
    paths["ufw/ufw.conf"] = args.ufw_dir / "ufw.conf"
    return paths


def publication_files(args):
    return {"subscription/report.json": args.settings.parent / "report.json",
            **{"public/" + name: args.output_dir / name for name in sub.FILES}}


def snapshot(paths, backup=None):
    result = {}
    for name, path in paths.items():
        if path.is_symlink():
            raise GateError("受保护的文件不能是符号链接")
        if not path.exists():
            continue
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise GateError("受保护的文件类型异常")
        digest = hashlib.sha256(path.read_bytes()).digest()
        result[name] = (digest, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
        if backup:
            dest = backup / name
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            dest.chmod(0o600)
            if hashlib.sha256(dest.read_bytes()).digest() != digest:
                raise GateError("备份内容与原文件不一致")
    return result


def firewall_status():
    if not shutil.which("ufw"):
        return None
    try:
        status = hy2_hopping.UfwBackend().run(["ufw", "status"]).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise GateError("无法读取 UFW 放行清单，未操作防火墙") from None
    if not status.startswith(("Status: active", "Status: inactive")):
        raise GateError("无法识别 UFW 状态，未操作防火墙")
    return hashlib.sha256(status.encode()).digest()


def render_installed(args, settings):
    # Old versions may lack a health command, and may serialize URIs differently.
    # Isolate their imports from the new installer. Never pass credentials in argv.
    worker = """
import json,sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import subscription as sub
args = SimpleNamespace(settings=Path(sys.argv[2]), conf_dir=Path(sys.argv[3]),
                       caddy_dir=Path(sys.argv[4]), output_dir=Path(sys.argv[5]))
print(json.dumps(sub.render(args, sub.load_settings(args))))
"""
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-c", worker, args.target / "src",
                                 args.settings, args.conf_dir, args.caddy_dir, args.output_dir],
                                capture_output=True, timeout=45, check=True)
        outputs, report = json.loads(result.stdout)
        if (set(outputs) != set(sub.FILES) or set(report["clients"]) != set(sub.CLIENTS)
                or not all(isinstance(outputs[name], str) and outputs[name].strip() for name in sub.FILES)
                or not all(isinstance(c, int) and c > 0 for c in report["clients"].values())):
            raise GateError("四类订阅不完整或存在空订阅")
        return outputs, report
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        raise GateError("当前脚本无法生成完整订阅，请检查节点和证书") from None


def compare_inputs(args, inputs):
    current = snapshot(protected_files(args))
    if current != inputs:
        changed = {key for key in current.keys() | inputs.keys() if current.get(key) != inputs.get(key)}
        if any(name.startswith("ufw/") for name in changed):
            raise GateError("UFW 规则文件发生变化，请人工核对，未覆盖防火墙")
        raise GateError("节点、证书、订阅设置、Caddy 或 Hy2 配置发生变化")


def inspect(args, settings, inputs, previous=None):
    compare_inputs(args, inputs)
    firewall = firewall_status()
    if previous is not None and previous[0] != firewall:
        raise GateError("UFW 运行状态或放行清单发生变化，未覆盖防火墙")
    listeners = check_inbounds(args)
    if previous is not None and previous[1] != listeners:
        raise GateError("升级前后的入站监听不同")
    log(f"sing-box 入站核对通过，共 {len(listeners)} 个 TCP/UDP 监听。")
    counts = {}
    if settings.get("enabled"):
        def renderer(options, config):
            outputs, report = render_installed(options, config)
            counts.update(report["clients"])
            return outputs, report

        with contextlib.redirect_stdout(sys.stderr):
            if sub.health(args, settings, upgrade=True, renderer=renderer):
                raise GateError("sb sub health 关键检查未通过")
        if previous is not None and any(counts[k] < v for k, v in previous[2].items()):
            raise GateError("订阅可导入节点数减少")
    else:
        if any((args.caddy_dir / "233boy").glob("*.conf")) and not sub.service_active(args.init_system):
            raise GateError("节点使用的 Caddy 服务未运行")
        hy2_hopping.check_runtime(args.conf_dir)
        log("订阅未开启，跳过刷新和 HTTPS 检查。已核对 Hy2 状态。")
    compare_inputs(args, inputs)
    return firewall, listeners, counts


def checked(args, settings, inputs, previous=None):
    # A retry only repeats read-only checks, never a switch, refresh or rollback.
    for attempt in range(2):
        try:
            return inspect(args, settings, inputs, previous)
        except (GateError, sub.SubscriptionError, hy2_hopping.HoppingError, OSError, subprocess.SubprocessError) as error:
            reason = str(error) if isinstance(error, GateError) else "配置、服务或 Hy2 运行状态异常"
            if attempt:
                raise GateError(reason) from None
            log(reason + "，2 秒后复查一次。")
            time.sleep(2)


def upgrade(source, args):
    if (args.target.is_symlink() or not args.target.is_dir() or not args.conf_dir.is_dir()
            or (args.target / "src").is_symlink()
            or any(p.is_symlink() for p in (args.target / "src").glob("*.py"))):
        raise GateError("现有安装目录无效")
    with upgrade_locks(args):
        log("升级预检，核对现有服务、入站、订阅和防火墙。")
        inputs = snapshot(protected_files(args))
        settings = sub.load_settings(args) if args.settings.exists() else {}
        if args.settings.exists() and not isinstance(settings.get("enabled"), bool):
            raise GateError("订阅启用状态无效")
        enabled = settings.get("enabled", False)
        if enabled and args.output_dir.is_symlink():
            dest = args.output_dir.resolve()
            if dest.parent != args.output_dir.parent.resolve() or not dest.name.startswith(".sub-generation-"):
                raise GateError("订阅目录指向非受管位置")
        baseline = checked(args, settings, inputs)
        original = args.target.stat()
        data = Path(tempfile.mkdtemp(prefix="upgrade-data-", dir=args.root))
        log("升级数据备份目录（含凭据，请妥善保管） " + str(data))
        if snapshot(protected_files(args), data) != inputs:
            raise GateError("预检后配置已变化，未切换脚本")
        published = snapshot(publication_files(args), data) if enabled else {}

        def verify():
            compare_inputs(args, inputs)
            log("已切换脚本，开始核对新版运行状态。")
            if enabled:
                outputs, report = render_installed(args, settings)
                # Keep both old generations alive until every gate has passed.
                with sub.output_publication(args, settings, outputs, report):
                    checked(args, settings, inputs, baseline)
            else:
                checked(args, settings, inputs, baseline)

        try:
            old_script = release.switch_scripts(source, args.target, verify)
        except (Exception, KeyboardInterrupt) as error:
            reason = str(error) if isinstance(error, (GateError, release.RollbackError)) else "脚本切换、订阅刷新或验证异常"
            log(reason + "，升级失败，正在复检原版本。")
            try:
                if not os.path.samestat(original, args.target.stat()):
                    raise GateError("未恢复原脚本目录")
                if enabled and snapshot(publication_files(args)) != published:
                    raise GateError("旧订阅文件或报告未完整恢复")
                checked(args, settings, inputs, baseline)
            except (Exception, KeyboardInterrupt) as recovery:
                detail = str(recovery) if isinstance(recovery, GateError) else "无法确认运行状态"
                raise GateError(f"回滚复检失败：{detail}。请人工检查，保留备份 {data}") from None
            raise GateError("已保留或回滚到原版本，复检通过。") from None
        log("升级健康门通过，节点、订阅设置、Hy2 范围和 UFW 规则保持不变。")
        return old_script


def main(source, target):
    def cancel(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGHUP, cancel)
    try:
        print(upgrade(source, layout(target)))
    except GateError as error:
        sys.exit("升级未完成：" + str(error))
    except (Exception, KeyboardInterrupt):
        sys.exit("升级未完成，请检查配置、依赖和权限。")
