#!/usr/bin/env python3
"""Real Hy2 hopping through IPv4 and IPv6 NAT in disposable Linux network namespaces.

Run as root in CI. The outer process only starts unshare; all interface and
iptables changes happen after a check that we left the host network namespace.
No VPS, Internet connection, system firewall file or public CA is used.
"""
import argparse
import errno
import json
import os
from pathlib import Path
import secrets
import select
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import hy2_hopping as hop
import subscription as sub


def run(command, text=None):
    result = subprocess.run([str(x) for x in command], input=text, text=True,
                            capture_output=True, timeout=20)
    if result.returncode:
        raise RuntimeError("Command failed: " + str(command[0]) + "\n" + result.stderr)
    return result.stdout


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def isolated_only():
    if os.readlink("/proc/self/ns/net") == os.readlink("/proc/1/ns/net"):
        raise RuntimeError("Refusing to change the host network namespace")


def receive(stream, size):
    result = b""
    while len(result) < size:
        data = stream.recv(size - len(result))
        if not data:
            raise RuntimeError("Hy2 echo connection closed")
        result += data
    return result


def peer(binary, directory):
    isolated_only()
    print("READY", flush=True)
    if sys.stdin.readline().strip() != "GO":
        raise RuntimeError("Missing isolated peer start signal")
    manifest = json.loads((directory / "peer.json").read_text())
    process = None
    with (directory / "client.log").open("w") as log:
        try:
            process = subprocess.Popen([str(binary), "run", "-c", str(directory / "client.json")],
                                       stdout=log, stderr=log)
            deadline = time.monotonic() + 8
            while True:
                if process.poll() is not None:
                    raise RuntimeError((directory / "client.log").read_text())
                try:
                    stream = socket.create_connection(("127.0.0.1", 10880), timeout=2)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            with stream:
                stream.settimeout(8)
                stream.sendall(b"\x05\x01\x00")
                assert receive(stream, 2) == b"\x05\x00", "SOCKS negotiation failed"
                stream.sendall(b"\x05\x01\x00\x01" + socket.inet_aton("127.0.0.1") +
                               struct.pack("!H", manifest["echo_port"]))
                reply = receive(stream, 4)
                assert reply[:2] == b"\x05\x00", "Hy2 tunnel could not connect to the echo server"
                address_length = {1: 4, 4: 16}.get(reply[3])
                if reply[3] == 3:
                    address_length = receive(stream, 1)[0]
                assert address_length is not None
                receive(stream, address_length + 2)
                deadline, messages = time.monotonic() + 13, 0
                while time.monotonic() < deadline:
                    payload = secrets.token_bytes(512)
                    stream.sendall(payload)
                    assert receive(stream, len(payload)) == payload, "Hy2 corrupted tunneled data"
                    messages += 1
                    time.sleep(0.15)
            print(json.dumps({"echo_messages": messages}), flush=True)
        finally:
            stop(process)


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        while True:
            data = self.request.recv(8192)
            if not data:
                return
            self.request.sendall(data)


class NamespaceBackend(hop.UfwBackend):
    def __init__(self, before, before6):
        super().__init__()
        self.before = before
        self.before6 = before6
        self.enabled = True

    def ipv6(self):
        return hop.UfwBackend("ip6tables") if self.before6.exists() else None

    def active(self):
        return self.enabled

    def reload(self):
        # Exercise the real kernel NAT transaction without starting the host's
        # UFW service. File preservation and UFW calls are covered separately.
        self.run(["iptables-restore", "--noflush"], hop.nat_table(self.before.read_text()))
        if self.before6.exists():
            self.run(["ip6tables-restore", "--noflush"], hop.nat_table(self.before6.read_text()))


def verify(binary, directory, family):
    isolated_only()
    v6 = family == 6
    table = "ip6tables" if v6 else "iptables"
    source, dest = ("fd23:3::2", "fd23:3::1") if v6 else ("10.233.0.2", "10.233.0.1")
    suffix = "/64" if v6 else "/30"
    flags = ["nodad"] if v6 else []
    run(["ip", "link", "set", "lo", "up"])
    peer_process, server = None, None
    echo = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Echo)
    echo.daemon_threads = True
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    done, incoming, capture_errors = threading.Event(), set(), []
    capture = None
    try:
        peer_process = subprocess.Popen(["unshare", "--net", "--", sys.executable, __file__,
                                         "--sing-box", str(binary), "--peer", str(directory)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
        if not select.select([peer_process.stdout], [], [], 8)[0] or peer_process.stdout.readline().strip() != "READY":
            raise RuntimeError("Isolated peer did not start")
        run(["ip", "link", "add", "hy2-s", "type", "veth", "peer", "name", "hy2-c"])
        run(["ip", "link", "set", "hy2-c", "netns", str(peer_process.pid)])
        run(["ip", "addr", "add", dest + suffix, "dev", "hy2-s"] + flags)
        run(["ip", "link", "set", "hy2-s", "up"])
        for command in (["link", "set", "lo", "up"], ["addr", "add", source + suffix, "dev", "hy2-c"] + flags,
                        ["link", "set", "hy2-c", "up"]):
            run(["nsenter", "-t", str(peer_process.pid), "-n", "ip"] + command)

        conf = directory / "conf"
        conf.mkdir()
        before = directory / "before.rules"
        original_before = "# filter sentinel: never rewritten by NAT management\n*filter\n:ufw-before-input - [0:0]\nCOMMIT\n"
        before.write_text(original_before)
        before6 = directory / "before6.rules"
        if v6:
            before6.write_text(original_before)
        users = directory / ("user6.rules" if v6 else "user.rules")
        users.write_text("ten operator-owned allow entries remain unchanged\n")
        run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-keyout", directory / "tls.key", "-out", directory / "tls.crt", "-subj", "/CN=hy2.test",
             "-addext", "subjectAltName=DNS:hy2.test"])
        (directory / "bin").mkdir()
        certificate = directory / "bin/tls.cer"
        certificate.write_bytes((directory / "tls.crt").read_bytes())
        password = "isolated-test-password"
        inbound = {"type": "hysteria2", "tag": "existing-hy2", "listen": "::" if v6 else "0.0.0.0", "listen_port": 30251,
                   "users": [{"password": password}], "tls": {"enabled": True,
                   "certificate_path": str(certificate), "key_path": str(directory / "tls.key")}}
        node = conf / "Hysteria2-30251.json"
        node.write_text(json.dumps({"inbounds": [inbound]}))
        original_node, original_key = node.read_bytes(), (directory / "tls.key").read_bytes()

        # Exactly ten INPUT rules, with only the actual Hy2 UDP listener allowed.
        run([table, "-P", "INPUT", "DROP"])
        for rule in (["-i", "lo", "-j", "ACCEPT"],
                     ["-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"],
                     ["-p", "udp", "--dport", "30251", "-j", "ACCEPT"]):
            run([table, "-A", "INPUT"] + rule)
        if v6:
            # Neighbour discovery needs ICMPv6 on the isolated link.
            run([table, "-A", "INPUT", "-p", "ipv6-icmp", "-j", "ACCEPT"])
        for number in range(6 if v6 else 7):
            run([table, "-A", "INPUT", "-p", "tcp", "--dport", str(8000 + number), "-j", "ACCEPT"])
        original_filter = run([table, "-S", "INPUT"])
        assert original_filter.count("-A INPUT ") == 10

        args = SimpleNamespace(conf_dir=conf, state_file=directory / "hy2-hopping/state.json",
                               before_file=before, node=None, size=3000)
        backend = NamespaceBackend(before, before6)
        state = hop.configure(args, "setup", backend)
        allocation = next(iter(state["nodes"].values()))
        assert allocation["end"] - allocation["start"] + 1 == 3000
        assert len(hop.nat_rules(state)) == 1
        assert state["applied"] and bool(state.get("applied6")) == v6
        assert len(hop.nat_rules(state, 6)) == int(v6)
        assert hop.configure(args, "setup", backend) == state
        # Model a manual UFW reload leaving another copy in the builtin chain.
        backend.reload()
        assert run([table, "-t", "nat", "-S", "PREROUTING"]).count("sb-hy2-") == 2
        try:
            hop.check_runtime(conf, backend)
        except hop.HoppingError:
            pass
        else:
            raise AssertionError("Health check missed a duplicate NAT rule")
        assert run([table, "-t", "nat", "-S", "PREROUTING"]).count("sb-hy2-") == 2
        assert hop.configure(args, "sync", backend) == state
        assert run([table, "-t", "nat", "-S", "PREROUTING"]).count("sb-hy2-") == 1
        assert hop.check_runtime(conf, backend) == (2 if v6 else 1)

        server_config = directory / "server.json"
        server_config.write_text(json.dumps({"log": {"disabled": True}, "inbounds": [inbound],
                                            "outbounds": [{"type": "direct", "tag": "direct"}]}))
        (directory / "peer.json").write_text(json.dumps({"echo_port": echo.server_address[1]}))
        outputs, _ = sub.render(args, {"server": dest})
        outbound = next(n for n in json.loads(outputs["sing-box.json"])["outbounds"] if n["type"] == "hysteria2")
        assert outbound["tls"]["certificate_public_key_sha256"] and not outbound["tls"].get("insecure")
        assert outbound["server_ports"] == [str(allocation["start"]) + ":" + str(allocation["end"])]
        outbound["hop_interval"] = "5s"  # Observe multiple ports within the short integration test.
        (directory / "client.json").write_text(json.dumps({"log": {"disabled": True},
            "inbounds": [{"type": "socks", "listen": "127.0.0.1", "listen_port": 10880}],
            "outbounds": [outbound]}))
        capture = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x86DD if v6 else 0x0800))
        capture.bind(("hy2-s", 0))
        capture.settimeout(0.25)

        def capture_ports():
            while not done.is_set():
                try:
                    packet = capture.recv(65535)
                except socket.timeout:
                    continue
                except OSError as error:
                    # The peer namespace disappears on normal process exit,
                    # which tears down the veth before communicate() returns.
                    if not done.is_set() and error.errno != errno.ENETDOWN:
                        capture_errors.append(str(error))
                    return
                if v6:
                    if (len(packet) < 62 or packet[12:14] != b"\x86\xdd" or packet[20] != 17 or
                            packet[22:38] != socket.inet_pton(socket.AF_INET6, source) or
                            packet[38:54] != socket.inet_pton(socket.AF_INET6, dest)):
                        continue
                    offset = 54
                else:
                    if (len(packet) < 42 or packet[12:14] != b"\x08\x00" or packet[23] != 17 or
                            packet[26:30] != socket.inet_aton(source) or packet[30:34] != socket.inet_aton(dest)):
                        continue
                    offset = 14 + (packet[14] & 15) * 4
                incoming.add(struct.unpack("!H", packet[offset + 2:offset + 4])[0])

        capture_thread = threading.Thread(target=capture_ports, daemon=True)
        capture_thread.start()
        with (directory / "server.log").open("w") as log:
            server = subprocess.Popen([str(binary), "run", "-c", str(server_config)], stdout=log, stderr=log)
            time.sleep(0.4)
            if server.poll() is not None:
                raise RuntimeError((directory / "server.log").read_text())
            output, errors = peer_process.communicate("GO\n", timeout=40)
            if peer_process.returncode:
                raise RuntimeError(errors + (directory / "client.log").read_text())
        done.set()
        capture_thread.join(timeout=2)
        assert not capture_errors, capture_errors
        assert len(incoming) >= 2, "Did not observe actual client port hopping: " + str(incoming)
        assert all(allocation["start"] <= number <= allocation["end"] for number in incoming), incoming
        assert run([table, "-S", "INPUT"]) == original_filter
        assert node.read_bytes() == original_node
        assert (directory / "tls.key").read_bytes() == original_key
        assert users.read_text() == "ten operator-owned allow entries remain unchanged\n"
        assert before.read_text().endswith(original_before)
        assert hop.configure(args, "sync", backend) == state
        # A second, disposable node exercises an edit through the kernel's NAT table.
        other = conf / "Hysteria2-7301.json"
        other.write_text(json.dumps({"inbounds": [dict(inbound, tag=other.name, listen_port=7301)]}))
        args.node = other.name
        second = hop.configure(args, "setup", backend)["nodes"][other.name + ":0"]
        args.previous, args.node, args.listen_port = other.name, "Hysteria2-7302.json", 7302
        changed = hop.configure(args, "edit", backend)
        moved = changed["nodes"][args.node + ":0"]
        assert moved == dict(second, file=args.node, port=7302)
        assert hop.check_runtime(conf, backend) == (4 if v6 else 2)
        live = run([table, "-t", "nat", "-S", "PREROUTING"])
        assert "--to-ports 7302" in live and "--to-ports 7301" not in live
        hop.configure(args, "disable", backend)
        args.previous = args.node
        changed = hop.configure(args, "edit", backend, password="rotated-test-credential")
        assert changed["nodes"][args.node + ":0"] == dict(moved, enabled=False)
        assert hop.check_runtime(conf, backend) == (2 if v6 else 1)
        assert run([table, "-S", "INPUT"]) == original_filter
        assert node.read_bytes() == original_node
        (conf / args.node).unlink()
        args.node = None
        assert hop.configure(args, "sync", backend) == state
        backend.enabled = False
        disabled = hop.configure(args, "disable", backend)
        assert not hop.nat_rules(disabled)
        assert before.read_text() == original_before
        if v6:
            assert before6.read_text() == original_before
            assert "sb-hy2-" not in run(["ip6tables", "-t", "nat", "-S", "PREROUTING"])
        assert "sb-hy2-" not in run(["iptables", "-t", "nat", "-S", "PREROUTING"])
        assert run([table, "-S", "INPUT"]) == original_filter
        print(json.dumps({"result": "passed", "family": family, "range_size": 3000, "observed_external_udp_ports": sorted(incoming),
                          "exported_spki_pin": True, "unchanged_input_rules": 10, "unchanged_existing_node_and_key": True,
                          "edited_range_preserved": True, "disabled_edit_stays_disabled": True,
                          "read_only_nat_check": True, "noflush_reload_deduplicated": True, "inactive_ufw_disable_clears_nat": True,
                          "peer": json.loads(output.strip()), "isolation": "two disposable network namespaces"}))
    finally:
        done.set()
        stop(peer_process)
        stop(server)
        if capture is not None:
            capture.close()
        echo.shutdown()
        echo.server_close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sing-box", type=Path, required=True)
    parser.add_argument("--family", type=int, choices=(4, 6))
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--peer", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or os.geteuid() != 0:
        parser.error("Run with sudo on Linux; network changes are isolated with unshare")
    binary = args.sing_box.resolve(strict=True)
    if args.peer:
        peer(binary, args.peer)
    elif args.isolated:
        isolated_only()
        with tempfile.TemporaryDirectory(prefix="hy2-netns-") as directory:
            verify(binary, Path(directory), args.family)
    else:
        for family in ([args.family] if args.family else [4, 6]):
            result = subprocess.run(["unshare", "--net", "--", sys.executable, __file__,
                                     "--sing-box", str(binary), "--isolated", "--family", str(family)], timeout=90)
            if result.returncode:
                return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
