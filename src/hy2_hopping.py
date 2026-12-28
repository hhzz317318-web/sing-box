#!/usr/bin/env python3
"""Persistent IPv4/IPv6 Hy2 port ranges; owns NAT rules only, never UFW allow/deny."""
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
import shutil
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
        if "applied6" in state and not isinstance(state["applied6"], bool):
            raise ValueError()
        spans = []
        for key, item in state["nodes"].items():
            if not isinstance(item["index"], int) or isinstance(item["index"], bool) or item["index"] < 0 or not isinstance(item.get("enabled", True), bool):
                raise ValueError()
            if not isinstance(item.get("ipv6", False), bool):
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
                        "file": path.name, "index": index, "port": port(inbound["listen_port"]),
                        "ipv6": inbound.get("listen", "::") == "::"}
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


def nat_rules(state, family=4):
    lines = []
    for key, item in sorted(state["nodes"].items()):
        if item.get("enabled", True) and (family == 4 or item.get("ipv6", False)):
            identity = hashlib.sha256(key.encode()).hexdigest()[:12]
            lines.append("-A PREROUTING -p udp -m addrtype --dst-type LOCAL --dport " +
                         str(item["start"]) + ":" + str(item["end"]) +
                         " -m comment --comment sb-hy2-" + identity +
                         " -j REDIRECT --to-ports " + str(item["port"]))
    return lines


def update_nat(text, rules):
    """Keep all non-owned text (including every *filter rule) byte-for-byte."""
    if "\r\n" in text and "\n" not in text.replace("\r\n", ""):
        return update_nat(text.replace("\r\n", "\n"), rules).replace("\n", "\r\n")
    for first, last in ((BEGIN, END), (TABLE_BEGIN, TABLE_END)):
        if text.count(first) != text.count(last) or text.count(first) > 1:
            raise HoppingError("UFW 规则文件中的跳跃管理标记不完整，未修改文件")
        if first in text:
            pattern = r"(?m)^" + re.escape(first) + r"\n([\s\S]*?)^" + re.escape(last) + r"(?:\n|$)"
            match = re.search(pattern, text)
            if match is None:
                raise HoppingError("UFW 规则文件中的跳跃管理标记顺序无效，未修改文件")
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
    text = text.replace("\r\n", "\n")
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
    def __init__(self, tool="iptables"):
        self.tool = tool

    def ipv6(self):
        """Opt in only when both UFW and the IPv6 NAT backend support it."""
        defaults = Path("/etc/default/ufw")
        if not defaults.is_file() or not Path("/proc/net/if_inet6").is_file():
            return None
        values = re.findall(r"(?m)^[ \t]*IPV6[ \t]*=[ \t]*([^#\n]*)", defaults.read_text(encoding="utf-8"))
        if not values or values[-1].strip().strip("\"'").lower() != "yes":
            return None
        if not all(shutil.which(tool) for tool in ("ip6tables", "ip6tables-restore")):
            return None
        other = UfwBackend("ip6tables")
        try:
            other.owned_rules()
        except (OSError, subprocess.SubprocessError):
            return None
        return other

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
        self.run([self.tool + "-restore", "--test"], nat_table(text))

    def reload(self):
        self.run(["ufw", "reload"])

    @staticmethod
    def owns(words):
        return (words[:2] == ["-A", "PREROUTING"] and "--comment" in words and
                re.fullmatch(r"sb-hy2-[0-9a-f]{12}", words[words.index("--comment") + 1]) is not None)

    def owned_rules(self):
        actual = self.run([self.tool, "-t", "nat", "-S", "PREROUTING"]).stdout
        return [line for line in actual.splitlines() if self.owns(shlex.split(line))]

    def apply_owned(self, rules):
        # UFW normally restores with --noflush: deleted or repeated before.rules
        # entries can linger in builtin NAT chains. Reconcile only our marked
        # rules, in one NAT transaction; never flush a chain or touch filtering.
        changes = [line.replace("-A ", "-D ", 1) for line in self.owned_rules()]
        changes.extend(rules)
        if changes:
            self.run([self.tool + "-restore", "--noflush"], "*nat\n" + "\n".join(changes) + "\nCOMMIT\n")

    def verify(self, rules):
        for rule in rules:
            self.run([self.tool, "-t", "nat", "-C"] + shlex.split(rule)[1:])
        if len(self.owned_rules()) != len(rules):
            raise HoppingError("运行中的 Hy2 NAT 规则数量与保存的分配不一致")


def runtime_matches(backend, rules):
    try:
        backend.verify(rules)
        return True
    except (OSError, subprocess.SubprocessError, HoppingError):
        return False


def apply_runtime(backend, plans, *, reload_ufw, restoring=False):
    """On rollback, still restore the other family if a reload or one table fails."""
    failures = []
    if reload_ufw:
        try:
            backend.reload()
        except (OSError, subprocess.SubprocessError, HoppingError) as error:
            if not restoring:
                raise
            failures.append(error)
    for driver, rules in plans:
        try:
            driver.apply_owned(rules)
            driver.verify(rules)
        except (OSError, subprocess.SubprocessError, HoppingError) as error:
            if not restoring:
                raise
            failures.append(error)
    if failures:
        raise HoppingError("未能恢复全部 NAT 规则") from failures[0]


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
    """Only check families enrolled by setup/sync. Legacy state is IPv4-only."""
    path = conf_dir.parent / "hy2-hopping" / "state.json"
    state = read_state(path)
    if not path.exists():
        return None
    backend = backend or UfwBackend()
    nodes, _ = scan_nodes(conf_dir)
    for key, item in state["nodes"].items():
        if key not in nodes or nodes[key]["port"] != item["port"]:
            raise HoppingError("记录与节点监听端口不一致")
        if state.get("applied6") and item.get("enabled", True) and item.get("ipv6") and not nodes[key]["ipv6"]:
            raise HoppingError("IPv6 跳跃记录与节点监听地址不一致")
    rules = nat_rules(state)
    if rules:
        if not state["applied"] and not state.get("applied6"):
            raise HoppingError("范围已保存，NAT 尚未应用")
        if not backend.active():
            raise HoppingError("UFW 未启用，记录仍标记为已应用")
    count = 0
    if state["applied"] or not state.get("applied6"):
        if not runtime_matches(backend, rules):
            raise HoppingError("无法确认运行中的 IPv4 NAT 规则与保存记录一致")
        count = len(rules)
    if "applied6" in state:
        rules6 = nat_rules(state, 6)
        ipv6 = backend.ipv6()
        if bool(rules6) != state["applied6"] or (rules6 and ipv6 is None):
            raise HoppingError("IPv6 NAT 未应用或不可用")
        if ipv6 is not None and not runtime_matches(ipv6, rules6):
            raise HoppingError("无法确认运行中的 IPv6 NAT 规则与保存记录一致")
        count += len(rules6)
    return count


def read_rules(path):
    if path.is_symlink():
        raise HoppingError(path.name + " 不能是符号链接")
    return path.read_bytes().decode("utf-8") if path.exists() else None


def configure(args, action, backend=None, occupied=None, password=None):
    backend = backend or UfwBackend()
    with locked(args.state_file):
        old = read_state(args.state_file)
        state = copy.deepcopy(old)
        nodes, node_ports = scan_nodes(args.conf_dir)
        commit_node = None
        if action == "edit":
            commit_node = prepare_edit(args, state, nodes, node_ports, password)
            if not state["nodes"]:
                commit_node()
                return state
        state["nodes"] = {key: item for key, item in state["nodes"].items() if key in nodes}
        for key, item in state["nodes"].items():
            item.update(nodes[key])
        selected = {key for key, node in nodes.items() if not args.node or node["file"] == args.node}
        if args.node and not selected:
            raise HoppingError("未找到默认通配监听的 Hy2 节点：" + args.node)

        # UFW has one service but separate persistent files and kernel NAT tables.
        before = args.before_file
        before6 = getattr(args, "before6_file", None) or before.with_name("before6.rules")
        if before == before6 or (before.exists() and before6.exists() and before.samefile(before6)):
            raise HoppingError("IPv4 和 IPv6 规则文件必须不同")
        original = read_rules(before)
        original6 = read_rules(before6)
        if original is None and old["applied"]:
            raise HoppingError("找不到 before.rules，已保留正在使用的跳跃规则和记录")
        if original6 is None and old.get("applied6"):
            raise HoppingError("找不到 before6.rules，已保留正在使用的跳跃规则和记录")
        active = backend.active() if original is not None or original6 is not None else False
        if active is not True and active is not False:
            raise HoppingError("UFW 状态未知，未修改跳跃规则或记录")
        families = {}
        if original is not None:
            families[4] = (backend, before, original)
        eligible = any(nodes[k]["ipv6"] for k in state["nodes"]) or (
            action == "setup" and any(nodes[k]["ipv6"] for k in selected))
        if original6 is not None and (eligible or "applied6" in old or BEGIN in original6):
            ipv6 = backend.ipv6()
            if ipv6 is not None:
                families[6] = (ipv6, before6, original6)
            elif old.get("applied6") or BEGIN in original6:
                raise HoppingError("已管理的 IPv6 NAT 不可用，请检查 UFW 的 IPV6 设置及 ip6tables")
        reserved = {family: foreign_ranges(text) for family, (_, _, text) in families.items()}
        if action == "setup":
            if not selected:
                raise HoppingError("没有找到默认通配监听的 Hy2 节点")
            blocked = [(p, p) for p in node_ports | (bound_udp_ports() if occupied is None else occupied)]
            blocked.extend(reserved.get(4, []))
            blocked.extend((n["start"], n["end"]) for n in state["nodes"].values())
            for key in sorted(selected):
                if key not in state["nodes"]:
                    extra = reserved.get(6, []) if nodes[key]["ipv6"] else []
                    start, end = allocate_range(args.size, blocked + extra)
                    state["nodes"][key] = dict(nodes[key], start=start, end=end, enabled=True)
                    blocked.append((start, end))
                state["nodes"][key]["enabled"] = True
        elif action == "disable":
            for key in selected:
                if key in state["nodes"]:
                    state["nodes"][key]["enabled"] = False
        for item in state["nodes"].values():
            if any(item["start"] <= p <= item["end"] for p in node_ports):
                raise HoppingError("已有跳跃范围与节点监听端口冲突，未修改节点或规则")
            if not item.get("enabled", True):
                continue
            for family, spans in reserved.items():
                if (family == 4 or item["ipv6"]) and any(item["start"] <= b and a <= item["end"] for a, b in spans):
                    raise HoppingError(f"已有跳跃范围与 IPv{family} UDP NAT 规则冲突，未修改规则")

        desired_tables, live_rules, previous_rules = [], [], []
        changed_runtime = False
        state["applied"] = active and 4 in families
        state.pop("applied6", None)
        for family, (driver, path, text) in families.items():
            rules = nat_rules(state, family)
            desired = update_nat(text, rules)
            flag = "applied6" if family == 6 else "applied"
            if family == 6:
                state[flag] = active and bool(rules)
            desired_tables.append((driver, path, text, desired))
            live_rules.append((driver, rules if active else []))
            previous_rules.append((driver, nat_rules(old, family) if old.get(flag) else []))
            if active:
                changed_runtime |= (text != desired or (bool(rules) and not old.get(flag))
                                    or action == "setup" or not runtime_matches(driver, rules))
            else:
                changed_runtime |= bool(old.get(flag)) or action == "disable"

        serialized = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        old_text = args.state_file.read_text(encoding="utf-8") if args.state_file.exists() else None
        written = []
        touched_runtime = False
        try:
            # Validate both tables before the first write. Reload UFW just once.
            if active and changed_runtime:
                for driver, _, _, desired in desired_tables:
                    driver.validate(desired)
            for _, path, text, desired in desired_tables:
                if read_rules(path) != text:
                    raise HoppingError(path.name + " 已被其他操作修改，请重试")
                if text != desired:
                    atomic_write(path, desired)
                    written.append((path, text))
            if changed_runtime:
                touched_runtime = True
                apply_runtime(backend, live_rules, reload_ufw=active)
            if serialized != old_text:
                atomic_write(args.state_file, serialized, private=True)
            if commit_node:
                commit_node()
        except (OSError, subprocess.SubprocessError, HoppingError, KeyboardInterrupt) as error:
            failed = False
            for path, text in reversed(written):
                try:
                    atomic_write(path, text)
                except (OSError, HoppingError):
                    failed = True
            if touched_runtime:
                try:
                    apply_runtime(backend, previous_rules, reload_ufw=active, restoring=True)
                except (OSError, subprocess.SubprocessError, HoppingError):
                    failed = True
            if failed:
                restored = dict(old, applied=False)
                if 6 in families:
                    restored["applied6"] = False
                atomic_write(args.state_file, json.dumps(restored) + "\n", private=True)
                raise HoppingError("NAT 回滚未能全部核验，请检查 IPv4/IPv6 防火墙状态") from error
            if old_text is None:
                args.state_file.unlink(missing_ok=True)
            elif args.state_file.read_text(encoding="utf-8") != old_text:
                atomic_write(args.state_file, old_text, private=True)
            raise HoppingError("端口跳跃未应用，已恢复此前的 NAT 配置，节点配置未修改") from error
        return state


def client_range(state, filename, index, listen_port, server, listen="::"):
    try:
        address = ipaddress.ip_address(server)
    except ValueError:
        return None
    if not filename:
        return None
    item = state["nodes"].get(filename + ":" + str(index))
    if not item or not item.get("enabled", True) or item["port"] != listen_port:
        return None
    if address.version == 6:
        if (listen != "::" or not item.get("ipv6") or not state.get("applied6")
                or address.ipv4_mapped or getattr(address, "scope_id", None)):
            return None
    elif not state.get("applied"):
        return None
    return str(item["start"]) + "-" + str(item["end"])


def main():
    parser = argparse.ArgumentParser(description="Hy2 IPv4/IPv6 端口跳跃，仅维护 NAT，不添加 UFW 放行规则")
    parser.add_argument("--conf-dir", type=Path, default=Path("/etc/sing-box/conf"))
    parser.add_argument("--state-file", type=Path, default=Path("/etc/sing-box/hy2-hopping/state.json"))
    parser.add_argument("--before-file", type=Path, default=Path("/etc/ufw/before.rules"))
    parser.add_argument("--before6-file", type=Path, help="默认使用 before.rules 同目录的 before6.rules")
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
                ports = client_range(state, args.node, 0, args.listen_port, args.server)
                if ports and ":" in args.server:
                    nodes, _ = scan_nodes(args.conf_dir)
                    current = nodes.get(args.node + ":0", {})
                    if not current.get("ipv6") or current.get("port") != args.listen_port:
                        return 0
                if ports:
                    print("mport=" + ports)
                return 0
            state.setdefault("applied6", False)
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
            if not nat_rules(state):
                print("Hy2 跳跃已关闭。")
            else:
                for family, flag in ((4, "applied"), (6, "applied6")):
                    if nat_rules(state, family):
                        print(f"IPv{family} NAT " + ("已应用。" if state.get(flag) else "未应用，该地址族仍使用单端口。"))
                print("请自行核对 UFW 的 UDP 监听端口放行和云安全组。")
        return 0
    except (HoppingError, OSError, ValueError, subprocess.SubprocessError) as error:
        print("Hy2 端口跳跃失败：" + str(error), file=sys.stderr)
        return 2 if args.action == "reserved" else 1


if __name__ == "__main__":
    sys.exit(main())
