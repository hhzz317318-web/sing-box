#!/usr/bin/env python3
"""Persistent IPv4 Hy2 port ranges; owns NAT rules only, never UFW allow/deny."""
import argparse
import contextlib
import copy
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import tempfile

from config_json import parse_jsonc


BEGIN = "# BEGIN sing-box Hy2 hopping"
END = "# END sing-box Hy2 hopping"
TABLE_BEGIN = "# BEGIN sing-box Hy2 NAT table"
TABLE_END = "# END sing-box Hy2 NAT table"
LOW, HIGH, SIZE, INTERVAL = 10000, 65535, 3000, 30


class HoppingError(Exception):
    pass


def port(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise HoppingError("Hy2 端口配置无效")
    return value


def read_state(path):
    if path.is_symlink():
        raise HoppingError("跳跃状态文件不能是符号链接")
    if not path.exists():
        return {"version": 1, "applied": False, "nodes": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["version"] != 1 or not isinstance(state["nodes"], dict) or not isinstance(state["applied"], bool):
            raise ValueError()
        spans = []
        for key, item in state["nodes"].items():
            if not isinstance(item["index"], int) or isinstance(item["index"], bool) or item["index"] < 0 or not isinstance(item.get("enabled", True), bool):
                raise ValueError()
            if key != item["file"] + ":" + str(item["index"]) or Path(item["file"]).name != item["file"] or "\\" in item["file"]:
                raise ValueError()
            start, end = port(item["start"]), port(item["end"])
            port(item["port"])
            if start >= end or any(start <= b and a <= end for a, b in spans):
                raise ValueError()
            spans.append((start, end))
        return state
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HoppingError("跳跃状态文件无效，请恢复备份；不会重新随机已有范围") from None


def scan_nodes(conf_dir):
    if not conf_dir.is_dir():
        raise HoppingError("节点配置目录不存在")
    nodes, occupied = {}, set()
    for path in sorted(conf_dir.glob("*.json")):
        if path.is_symlink() or path.stat().st_size > 1024 * 1024:
            raise HoppingError("节点配置不可读取：" + path.name)
        try:
            document = parse_jsonc(path.read_text(encoding="utf-8-sig"))
            for index, inbound in enumerate(document.get("inbounds", [])):
                if "listen_port" in inbound:
                    occupied.add(port(inbound["listen_port"]))
                if inbound.get("type") == "hysteria2" and inbound.get("listen", "::") in ("::", "0.0.0.0"):
                    nodes[path.name + ":" + str(index)] = {
                        "file": path.name, "index": index, "port": port(inbound["listen_port"])}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HoppingError("节点配置无效：" + path.name) from None
    return nodes, occupied


def bound_udp_ports():
    result = set()
    for name in ("udp", "udp6"):
        path = Path("/proc/net") / name
        if path.is_file():
            for line in path.read_text().splitlines()[1:]:
                try:
                    result.add(int(line.split()[1].rsplit(":", 1)[1], 16))
                except (ValueError, IndexError):
                    continue
    return result


def allocate_range(size, blocked, randbelow=secrets.randbelow):
    if not 2 <= size <= HIGH - LOW + 1:
        raise HoppingError("端口范围宽度应在 2–55536 之间")
    maximum = HIGH - size + 1
    forbidden = sorted((max(LOW, a - size + 1), min(maximum, b)) for a, b in blocked
                       if b >= LOW and a <= HIGH)
    choices, cursor = [], LOW
    for start, end in forbidden:
        if start > end:
            continue
        if cursor < start:
            choices.append((cursor, start - 1))
        cursor = max(cursor, end + 1)
    if cursor <= maximum:
        choices.append((cursor, maximum))
    count = sum(b - a + 1 for a, b in choices)
    if not count:
        raise HoppingError("找不到不冲突的连续 UDP 端口范围，请减少 --size 或检查端口占用")
    selected = randbelow(count)
    for start, end in choices:
        if selected <= end - start:
            start += selected
            return start, start + size - 1
        selected -= end - start + 1
    raise HoppingError("随机端口范围分配失败")


def nat_rules(state):
    lines = []
    for key, item in sorted(state["nodes"].items()):
        if item.get("enabled", True):
            identity = hashlib.sha256(key.encode()).hexdigest()[:12]
            lines.append("-A PREROUTING -p udp -m addrtype --dst-type LOCAL --dport " +
                         str(item["start"]) + ":" + str(item["end"]) +
                         " -m comment --comment sb-hy2-" + identity +
                         " -j REDIRECT --to-ports " + str(item["port"]))
    return lines


def update_nat(text, rules):
    """Keep all non-owned text (including every *filter rule) byte-for-byte."""
    for first, last in ((BEGIN, END), (TABLE_BEGIN, TABLE_END)):
        if text.count(first) != text.count(last) or text.count(first) > 1:
            raise HoppingError("before.rules 中的跳跃管理标记不完整，未修改文件")
        if first in text:
            pattern = r"(?m)^" + re.escape(first) + r"\n([\s\S]*?)^" + re.escape(last) + r"(?:\n|$)"
            match = re.search(pattern, text)
            if match is None:
                raise HoppingError("before.rules 中的跳跃管理标记顺序无效，未修改文件")
            replacement = ""
            if first == TABLE_BEGIN:
                # If the operator added another rule to our initially empty NAT
                # table, retain that table and remove only our ownership marks.
                empty = "*nat\n:PREROUTING ACCEPT [0:0]\nCOMMIT\n"
                replacement = "" if match[1] == empty else match[1]
            text = text[:match.start()] + replacement + text[match.end():]
    if not rules:
        return text
    tables = list(re.finditer(r"(?m)^\*nat[ \t]*\n[\s\S]*?^COMMIT[ \t]*(?:\n|$)", text))
    if len(tables) > 1 or text.count("*nat") > len(tables):
        raise HoppingError("无法安全识别现有 NAT 表，未修改文件")
    block = BEGIN + "\n" + "\n".join(rules) + "\n" + END + "\n"
    if tables:
        table = tables[0]
        commit = re.search(r"(?m)^COMMIT", table[0]).start() + table.start()
        if not re.search(r"(?m)^:PREROUTING\s", table[0]):
            block = BEGIN + "\n:PREROUTING ACCEPT [0:0]\n" + "\n".join(rules) + "\n" + END + "\n"
        return text[:commit] + block + text[commit:]
    return (TABLE_BEGIN + "\n*nat\n:PREROUTING ACCEPT [0:0]\n" +
            block + "COMMIT\n" + TABLE_END + "\n" + text)


def nat_table(text):
    match = re.search(r"(?m)^\*nat[ \t]*\n[\s\S]*?^COMMIT[ \t]*(?:\n|$)", text)
    return match[0] if match else "*nat\n:PREROUTING ACCEPT [0:0]\nCOMMIT\n"


def foreign_ranges(text):
    """Do not allocate over an operator's other UDP DNAT/REDIRECT rules."""
    result = []
    for line in nat_table(update_nat(text, [])).splitlines():
        words = shlex.split(line, comments=True)
        if len(words) < 2 or words[:2] != ["-A", "PREROUTING"] or not any(x in words for x in ("DNAT", "REDIRECT")):
            continue
        if "tcp" in words or "icmp" in words:
            continue
        if "!" in words:
            result.append((1, 65535))
            continue
        flag = next((x for x in ("--dport", "--destination-port", "--dports") if x in words), None)
        if flag is None:
            result.append((1, 65535))
            continue
        try:
            for value in words[words.index(flag) + 1].split(","):
                numbers = value.replace("-", ":").split(":")
                start, end = (int(numbers[0]), int(numbers[-1]))
                result.append((port(start), port(end)))
        except (ValueError, IndexError):
            raise HoppingError("现有 UDP NAT 规则的端口无法识别，未修改规则") from None
    return result


def atomic_write(path, text, private=False, copy_from=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise HoppingError("拒绝替换符号链接：" + path.name)
    previous = copy_from.stat() if copy_from else (path.stat() if path.exists() else None)
    fd, filename = tempfile.mkstemp(prefix=".hy2-", dir=path.parent)
    try:
        os.chmod(filename, 0o600 if private or previous is None else previous.st_mode & 0o777)
        if previous is not None and os.name == "posix":
            os.chown(filename, previous.st_uid, previous.st_gid)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if copy_from:
            os.link(filename, path)
        else:
            os.replace(filename, path)
    finally:
        if os.path.exists(filename):
            os.unlink(filename)


@contextlib.contextmanager
def locked(state_file):
    state_file.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(state_file.parent, 0o700)
    with (state_file.parent / ".lock").open("a+b") as stream:
        if os.name == "posix":
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


class UfwBackend:
    def run(self, command, text=None):
        return subprocess.run(command, input=text, text=True, encoding="utf-8", capture_output=True,
                              timeout=45, check=True, env=dict(os.environ, LC_ALL="C"))

    def active(self):
        try:
            output = self.run(["ufw", "status"]).stdout
        except (OSError, subprocess.SubprocessError, UnicodeError) as error:
            raise HoppingError("无法查询 UFW 状态，未修改跳跃规则或记录") from error
        status = [line.strip() for line in output.splitlines() if line.strip().startswith("Status:")]
        if status == ["Status: active"]:
            return True
        if status == ["Status: inactive"]:
            return False
        raise HoppingError("无法识别 UFW 状态，未修改跳跃规则或记录")

    def validate(self, text):
        self.run(["iptables-restore", "--test"], nat_table(text))

    def reload(self):
        self.run(["ufw", "reload"])

    @staticmethod
    def owns(words):
        return (words[:2] == ["-A", "PREROUTING"] and "--comment" in words and
                re.fullmatch(r"sb-hy2-[0-9a-f]{12}", words[words.index("--comment") + 1]) is not None)

    def owned_rules(self):
        actual = self.run(["iptables", "-t", "nat", "-S", "PREROUTING"]).stdout
        return [line for line in actual.splitlines() if self.owns(shlex.split(line))]

    def apply_owned(self, rules):
        # UFW normally restores with --noflush: deleted or repeated before.rules
        # entries can linger in builtin NAT chains. Reconcile only our marked
        # rules, in one NAT transaction; never flush a chain or touch filtering.
        changes = [line.replace("-A ", "-D ", 1) for line in self.owned_rules()]
        changes.extend(rules)
        if changes:
            self.run(["iptables-restore", "--noflush"], "*nat\n" + "\n".join(changes) + "\nCOMMIT\n")

    def verify(self, rules):
        for rule in rules:
            self.run(["iptables", "-t", "nat", "-C"] + shlex.split(rule)[1:])
        if len(self.owned_rules()) != len(rules):
            raise HoppingError("运行中的 Hy2 NAT 规则数量与保存的分配不一致")


def runtime_matches(backend, rules):
    try:
        backend.verify(rules)
        return True
    except (OSError, subprocess.SubprocessError, HoppingError):
        return False


def apply_runtime(backend, rules, *, reload_ufw):
    if reload_ufw:
        backend.reload()
    backend.apply_owned(rules)
    backend.verify(rules)


def prepare_edit(args, state, nodes, occupied, password):
    """Plan a menu edit without removing the live node before NAT validation."""
    for name in (args.previous, args.node):
        if not name or Path(name).name != name or not name.endswith(".json") or "\\" in name:
            raise HoppingError("Hy2 节点文件名无效")
    source, target = args.conf_dir / args.previous, args.conf_dir / args.node
    old_key, new_key = source.name + ":0", target.name + ":0"
    if old_key not in nodes or source.is_symlink():
        raise HoppingError("未找到原 Hy2 节点，已停止修改")
    if source != target and (target.exists() or target.is_symlink() or new_key in state["nodes"]):
        raise HoppingError("目标文件名或跳跃记录已存在，未覆盖其他节点")
    original = source.read_bytes()
    document = parse_jsonc(original.decode("utf-8-sig"))
    inbound = document["inbounds"][0]
    listener = port(args.listen_port)
    if listener != inbound["listen_port"] and listener in occupied:
        raise HoppingError("新监听端口与其他节点冲突")
    inbound["listen_port"] = listener
    if inbound.get("tag") == source.name:
        inbound["tag"] = target.name
    if password is not None:
        if not password or not inbound.get("users") or not isinstance(inbound["users"][0], dict):
            raise HoppingError("Hy2 密码或用户信息无效")
        inbound["users"][0]["password"] = password
    # An allocation belongs to its inbound, not to the port in its filename.
    for key, item in list(nodes.items()):
        if item["file"] != source.name:
            continue
        moved = target.name + ":" + str(item["index"])
        if moved != key and moved in state["nodes"]:
            raise HoppingError("新文件名已有跳跃记录")
        item["file"] = target.name
        if key == old_key:
            item["port"] = listener
        nodes[moved] = nodes.pop(key)
        if key in state["nodes"]:
            entry = state["nodes"].pop(key)
            entry.update(item)
            state["nodes"][moved] = entry
    occupied.add(listener)

    def commit():
        if source.is_symlink() or source.read_bytes() != original:
            raise HoppingError("节点已被其他操作修改，请重试")
        content = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        if source == target:
            atomic_write(source, content)
        else:
            # Publish without overwriting a file created since validation.
            atomic_write(target, content, copy_from=source)
            try:
                source.unlink()
            except OSError:
                target.unlink()
                raise
    return commit


def check_runtime(conf_dir, backend=None):
    """Read-only check of the saved mappings, listeners and owned live redirects."""
    path = conf_dir.parent / "hy2-hopping" / "state.json"
    state = read_state(path)
    if not path.exists():
        return None
    backend = backend or UfwBackend()
    nodes, _ = scan_nodes(conf_dir)
    if any(key not in nodes or nodes[key]["port"] != item["port"] for key, item in state["nodes"].items()):
        raise HoppingError("记录与节点监听端口不一致")
    rules = nat_rules(state)
    if rules:
        if not state["applied"]:
            raise HoppingError("范围已保存，NAT 尚未应用")
        if not backend.active():
            raise HoppingError("UFW 未启用，记录仍标记为已应用")
    if not runtime_matches(backend, rules):
        raise HoppingError("无法确认运行中的 NAT 规则与保存记录一致")
    return len(rules)


def configure(args, action, backend=None, occupied=None, password=None):
    backend = backend or UfwBackend()
    with locked(args.state_file):
        old = read_state(args.state_file)
        state = copy.deepcopy(old)
        before = args.before_file
        if before.is_symlink():
            raise HoppingError("before.rules 不能是符号链接")
        original = before.read_text(encoding="utf-8") if before.exists() else None
        reserved = foreign_ranges(original) if original is not None else []
        nodes, node_ports = scan_nodes(args.conf_dir)
        commit_node = None
        if action == "edit":
            commit_node = prepare_edit(args, state, nodes, node_ports, password)
            if not state["nodes"]:
                commit_node()
                return state
        state["nodes"] = {key: item for key, item in state["nodes"].items() if key in nodes}
        for key, item in state["nodes"].items():
            item["port"] = nodes[key]["port"]
        selected = {key for key, node in nodes.items() if not args.node or node["file"] == args.node}
        if args.node and not selected:
            raise HoppingError("未找到默认通配监听的 Hy2 节点：" + args.node)
        if action == "setup":
            if not selected:
                raise HoppingError("没有找到默认通配监听的 Hy2 节点")
            blocked = [(p, p) for p in node_ports | (bound_udp_ports() if occupied is None else occupied)]
            blocked.extend(reserved)
            blocked.extend((n["start"], n["end"]) for n in state["nodes"].values())
            for key in sorted(selected):
                if key not in state["nodes"]:
                    start, end = allocate_range(args.size, blocked)
                    state["nodes"][key] = dict(nodes[key], start=start, end=end, enabled=True)
                    blocked.append((start, end))
                state["nodes"][key]["enabled"] = True
        elif action == "disable":
            for key in selected:
                if key in state["nodes"]:
                    state["nodes"][key]["enabled"] = False
        for item in state["nodes"].values():
            if any(item["start"] <= p <= item["end"] for p in node_ports):
                raise HoppingError("已有跳跃范围与节点监听端口冲突；未修改节点或规则")
            if any(item["start"] <= end and start <= item["end"] for start, end in reserved):
                raise HoppingError("已有跳跃范围与其他 UDP NAT 规则冲突；未修改规则")
        if original is None and old["applied"]:
            raise HoppingError("找不到 before.rules，已保留正在使用的跳跃规则和记录")
        active = original is not None and backend.active()
        if active is not True and active is not False:
            raise HoppingError("UFW 状态未知，未修改跳跃规则或记录")
        rules = nat_rules(state)
        desired = update_nat(original, rules) if original is not None else None
        state["applied"] = bool(active)
        serialized = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        old_text = args.state_file.read_text(encoding="utf-8") if args.state_file.exists() else None
        changed_rules = original is not None and desired != original
        wrote_rules = False
        changed_runtime = False
        try:
            if changed_rules:
                if active:
                    backend.validate(desired)
                if before.read_text(encoding="utf-8") != original:
                    raise HoppingError("before.rules 已被其他操作修改，请重试")
                atomic_write(before, desired)
                wrote_rules = True
            if active:
                # Even unchanged files can have missing or duplicate live rules.
                changed_runtime = (changed_rules or not old["applied"] or action == "setup"
                                   or not runtime_matches(backend, rules))
            else:
                # Disabling UFW does not necessarily clear builtin NAT chains.
                changed_runtime = old["applied"] or action == "disable"
            if changed_runtime:
                apply_runtime(backend, rules if active else [], reload_ufw=active)
            if serialized != old_text:
                atomic_write(args.state_file, serialized, private=True)
            if commit_node:
                commit_node()
        except (OSError, subprocess.SubprocessError, HoppingError, KeyboardInterrupt) as error:
            if wrote_rules:
                atomic_write(before, original)
            if changed_runtime:
                try:
                    previous_rules = nat_rules(old) if active or old["applied"] else []
                    apply_runtime(backend, previous_rules, reload_ufw=active)
                except (OSError, subprocess.SubprocessError, HoppingError):
                    restored = copy.deepcopy(old)
                    restored["applied"] = False
                    atomic_write(args.state_file, json.dumps(restored) + "\n", private=True)
                    raise HoppingError("规则文件已恢复，但运行中的 NAT 回滚失败，请检查防火墙状态") from error
            if old_text is None:
                args.state_file.unlink(missing_ok=True)
            else:
                atomic_write(args.state_file, old_text, private=True)
            raise HoppingError("端口跳跃未应用，已恢复此前的 NAT 配置；节点配置未修改") from error
        return state


def client_range(state, filename, index, listen_port, server):
    try:
        if ipaddress.ip_address(server).version != 4 or not state.get("applied"):
            return None
    except ValueError:
        return None
    item = state["nodes"].get(filename + ":" + str(index))
    if item and item.get("enabled", True) and item["port"] == listen_port:
        return str(item["start"]) + "-" + str(item["end"])
    return None


def main():
    parser = argparse.ArgumentParser(description="Hy2 IPv4 端口跳跃；仅维护 NAT，不添加 UFW 放行规则")
    parser.add_argument("--conf-dir", type=Path, default=Path("/etc/sing-box/conf"))
    parser.add_argument("--state-file", type=Path, default=Path("/etc/sing-box/hy2-hopping/state.json"))
    parser.add_argument("--before-file", type=Path, default=Path("/etc/ufw/before.rules"))
    parser.add_argument("action", choices=("setup", "sync", "status", "disable", "reserved", "uri", "edit"))
    parser.add_argument("--previous")
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("node", nargs="?")
    parser.add_argument("--size", type=int, default=SIZE, help="新分配范围宽度，已有范围保持不变")
    parser.add_argument("--server", default="")
    parser.add_argument("--listen-port", type=int)
    args = parser.parse_args()
    try:
        if args.action in ("reserved", "uri", "status"):
            state = read_state(args.state_file)
            if args.action == "reserved":
                _, occupied = scan_nodes(args.conf_dir)
                ranges = [(n["start"], n["end"]) for n in state["nodes"].values()]
                if args.node is None:
                    # One snapshot per random selection. Keep ranges compact,
                    # including disabled allocations reserved for later reuse.
                    for value in sorted(occupied):
                        print(value, value)
                    for start, end in ranges:
                        print(start, end)
                    return 0
                value = int(args.node)
                return 0 if value in occupied or any(a <= value <= b for a, b in ranges) else 1
            if args.action == "uri":
                for item in state["nodes"].values():
                    if item["file"] == args.node and item["index"] == 0:
                        ports = client_range(state, item["file"], item["index"], args.listen_port, args.server)
                        if ports:
                            print("mport=" + ports)
                        break
                return 0
            try:
                state = dict(state, ufw_active=UfwBackend().active())
            except HoppingError:
                print(json.dumps(dict(state, ufw_active=None), ensure_ascii=False, indent=2))
                raise
        else:
            if os.name != "posix" or os.geteuid() != 0:
                raise HoppingError("请在 Linux VPS 上以 root 管理端口跳跃")
            password = sys.stdin.read() if args.action == "edit" and args.password_stdin else None
            state = configure(args, args.action, password=password)
            if args.action == "edit":
                return 0
        print(json.dumps(state, ensure_ascii=False, indent=2))
        if args.action != "status":
            print("IPv4 NAT 已应用。请自行配置目标 UDP 端口的 UFW 放行及云安全组。" if state["applied"] else
                  "分配已保存，但 UFW 未启用或 before.rules 不存在，NAT 尚未应用；订阅继续使用单端口。")
        return 0
    except (HoppingError, OSError, ValueError) as error:
        print("Hy2 端口跳跃失败：" + str(error), file=sys.stderr)
        return 2 if args.action == "reserved" else 1


if __name__ == "__main__":
    sys.exit(main())
