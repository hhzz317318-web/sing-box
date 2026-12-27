"""Upgrade gate tests. All service, HTTPS and firewall observations are local fixtures."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fixtures import fixture, PASSWORD, PUBLIC_IP
import upgrade as gate


class ProbeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args, self.settings = fixture(self.root)
        self.args.root = self.root

    def test_transport_match_handles_real_tcp_udp_quic_and_tcp_only_ss(self):
        expected = gate.inbound_endpoints(self.args)
        for name, network in (("AnyTLS", "tcp"), ("VMess-QUIC", "udp"), ("Hysteria2", "udp"),
                              ("TUIC", "udp"), ("Shadowsocks", "tcp"), ("Shadowsocks", "udp")):
            node = gate.sub.read_json(self.args.conf_dir / (name + ".json"))["inbounds"][0]
            self.assertIn((network, "::", node["listen_port"]), expected)
        self.assertIn(("tcp", "127.0.0.1", 31000), expected)
        ss_path = self.args.conf_dir / "Shadowsocks.json"
        ss = gate.sub.read_json(ss_path)
        ss["inbounds"][0]["network"] = "tcp"
        ss_path.write_text(json.dumps(ss))
        expected.remove(("udp", "::", ss["inbounds"][0]["listen_port"]))
        self.assertEqual(gate.inbound_endpoints(self.args), expected)
        with patch.object(gate.sub, "service_active", return_value=True), \
                patch.object(gate, "core_listeners", return_value=expected):
            self.assertEqual(gate.check_inbounds(self.args), expected)
            expected.remove(("tcp", "127.0.0.1", 31000))
            expected.add(("udp", "127.0.0.1", 31000))
            with self.assertRaisesRegex(gate.GateError, "TCP"):
                gate.check_inbounds(self.args)

    def test_external_probe_and_short_lifetime_are_advisory_only_during_upgrade(self):
        with patch.object(gate.sub, "observed_ip", return_value=None), \
                patch.object(gate.sub, "service_active", return_value=True), \
                patch.object(gate.sub, "credential_permissions_ok", return_value=True), \
                patch.object(gate.sub, "create_subscription_context"), \
                patch.object(gate.sub, "check_routes", return_value=(gate.time.time() + 1800, 4)) as routes, \
                redirect_stdout(StringIO()):
            gate.sub.write_outputs(self.args, self.settings, *gate.sub.render(self.args, self.settings))
            self.assertEqual(gate.sub.health(self.args, self.settings), 1)
            self.assertEqual(gate.sub.health(self.args, self.settings, upgrade=True), 0)
            for bad in ((gate.time.time() - 10, 4), (None, 0), (gate.time.time() + 3600, 3)):
                routes.return_value = bad
                self.assertEqual(gate.sub.health(self.args, self.settings, upgrade=True), 1)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux /proc")
    def test_loader_requires_installed_binary_executable_mapping(self):
        loader = self.root / "ld-musl-x86_64.so.1"
        loader.touch()
        binary = self.root / "sing-box"
        binary.touch()
        (self.root / "exe").symlink_to(loader)
        info = binary.stat()
        device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}"
        for perms, dev, inode, ok in (("r-xp", device, info.st_ino, True),
                                      ("rw-p", device, info.st_ino, False),
                                      ("r-xp", device, info.st_ino + 1, False),
                                      ("r-xp", "ff:ffff", info.st_ino, False)):
            (self.root / "maps").write_text(f"1000-2000 {perms} 00000000 {dev} {inode} {binary}\n")
            self.assertEqual(gate.owns_binary(self.root, binary), ok)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux /proc")
    def test_listener_must_belong_to_the_correct_executable(self):
        with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            tcp.bind(("127.0.0.1", 0))
            tcp.listen()
            udp.bind(("127.0.0.1", 0))
            own = gate.core_listeners(Path(sys.executable))
            other = gate.core_listeners(Path("/bin/sh"))
            for kind, sock in (("tcp", tcp), ("udp", udp)):
                address = (kind, *sock.getsockname())
                self.assertIn(address, own)
                self.assertNotIn(address, other)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux directory exchange and flock")
class GateTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        args, settings = fixture(root)
        self.args, self.settings = args, settings
        args.root = root
        args.ufw_dir = root / "ufw"
        args.ufw_dir.mkdir()
        (args.ufw_dir / "user.rules").write_bytes(b"unchanged firewall\n")
        args.target = root / "sh"
        args.target.mkdir()
        (args.target / "operator-file").write_text("keep")
        (args.target / "sing-box.sh").write_text("old")
        self.old_inode = args.target.stat().st_ino
        gate.sub.atomic_write(args.settings, json.dumps(settings))
        gate.sub.atomic_write(args.caddy_dir / "sites/sing-box-subscription.conf", "test site")
        self.original, self.report = gate.sub.render(args, settings)
        gate.sub.write_outputs(args, settings, self.original, self.report)
        self.old_link = os.readlink(args.output_dir)
        self.published = gate.snapshot(gate.publication_files(args))
        self.inputs = gate.snapshot(gate.protected_files(args))
        self.log = stack.enter_context(redirect_stderr(StringIO()))
        stack.enter_context(patch.object(gate.time, "sleep"))
        self.service = stack.enter_context(patch.object(gate.sub, "service_active", return_value=True))
        self.firewall = stack.enter_context(patch.object(gate, "firewall_status", return_value=b"same"))
        self.live = stack.enter_context(patch.object(gate, "core_listeners",
                                                      return_value=gate.inbound_endpoints(args)))
        self.nat = stack.enter_context(patch.object(gate.hy2_hopping, "check_runtime", return_value=1))
        stack.enter_context(patch.object(gate.sub, "observed_ip", return_value=PUBLIC_IP))
        stack.enter_context(patch.object(gate.sub, "create_subscription_context"))
        self.good = (gate.time.time() + 48 * 3600, 4)
        self.routes = stack.enter_context(patch.object(gate.sub, "check_routes", return_value=self.good))
        self.render = stack.enter_context(patch.object(gate, "render_installed", side_effect=self.generate))

    def generate(self, args, settings):
        if args.target.stat().st_ino == self.old_inode:
            return self.original, self.report
        return ({name: text + "\n" for name, text in self.original.items()}, dict(self.report, updated=True))

    def check_restored(self):
        self.assertEqual(self.args.target.stat().st_ino, self.old_inode)
        self.assertEqual((self.args.target / "sing-box.sh").read_text(), "old")
        self.assertEqual(os.readlink(self.args.output_dir), self.old_link)
        self.assertEqual(gate.snapshot(gate.publication_files(self.args)), self.published)
        self.assertEqual(gate.snapshot(gate.protected_files(self.args)), self.inputs)
        for secret in (self.settings["token"], PUBLIC_IP, PASSWORD, "/sub/"):
            self.assertNotIn(secret, self.log.getvalue())
        self.assertNotIn("健康门通过", self.log.getvalue())

    def test_success_refreshes_once_and_keeps_private_backup(self):
        old = gate.upgrade(ROOT, self.args)
        self.assertEqual(old.stat().st_ino, self.old_inode)
        self.assertEqual((self.args.target / "operator-file").read_text(), "keep")
        self.assertNotEqual(os.readlink(self.args.output_dir), self.old_link)
        self.assertEqual(gate.snapshot(gate.protected_files(self.args)), self.inputs)
        backup, = self.args.root.glob("upgrade-data-*")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        self.assertEqual((backup / "subscription/settings.json").read_bytes(), self.args.settings.read_bytes())
        for name, old_text in self.original.items():
            self.assertEqual((backup / "public" / name).read_text(), old_text)
            self.assertEqual((self.args.output_dir / name).read_text(), old_text + "\n")
        self.assertEqual(self.routes.call_count, 2)

    def test_bad_baseline_stops_before_backup_and_switch(self):
        self.live.return_value = set()
        with self.assertRaisesRegex(gate.GateError, "入站"):
            gate.upgrade(ROOT, self.args)
        self.check_restored()
        self.assertFalse(list(self.args.root.glob("*-backup-*")))
        self.assertFalse(list(self.args.root.glob("upgrade-data-*")))

    def test_transaction_honors_existing_subscription_writer(self):
        with gate.sub.locked(self.args.settings), self.assertRaisesRegex(gate.GateError, "正在运行"):
            gate.upgrade(ROOT, self.args)
        self.check_restored()

    def test_temporary_https_failure_retries_without_refreshing_again(self):
        self.routes.side_effect = [self.good, (None, 0), self.good]
        with patch.object(gate.sub, "output_publication", wraps=gate.sub.output_publication) as publish:
            gate.upgrade(ROOT, self.args)
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(self.routes.call_count, 3)

    def test_https_failure_rolls_back_both_generations_and_rechecks(self):
        self.routes.side_effect = [self.good, (None, 0), (None, 0), self.good]
        with self.assertRaisesRegex(gate.GateError, "复检通过"):
            gate.upgrade(ROOT, self.args)
        self.check_restored()
        self.assertEqual(self.routes.call_count, 4)

    def test_caddy_stopped_after_upgrade_rolls_back(self):
        def running(init_system, service="caddy"):
            return service == "sing-box" or self.args.target.stat().st_ino == self.old_inode
        self.service.side_effect = running
        with self.assertRaisesRegex(gate.GateError, "复检通过"):
            gate.upgrade(ROOT, self.args)
        self.assertIn("未能确认 Caddy", self.log.getvalue())
        self.check_restored()

    def test_failed_script_recovery_reports_preserved_backup(self):
        original_exchange = gate.release.exchange_dirs
        def fail_recovery(left, right):
            if right.stat().st_ino != self.old_inode:
                raise OSError("exchange failed")
            original_exchange(left, right)
        self.routes.side_effect = [self.good, (None, 0), (None, 0)]
        with patch.object(gate.release, "exchange_dirs", side_effect=fail_recovery):
            with self.assertRaisesRegex(gate.GateError, "回滚复检失败.*未恢复原脚本目录"):
                gate.upgrade(ROOT, self.args)
        backup, = self.args.root.glob("sh-backup-*")
        self.assertIn(str(backup), self.log.getvalue())
        self.assertEqual(backup.stat().st_ino, self.old_inode)
        self.assertEqual(gate.snapshot(gate.publication_files(self.args)), self.published)

    def test_fewer_importable_nodes_roll_back_even_if_all_formats_are_nonempty(self):
        def fewer(args, settings):
            outputs, report = self.generate(args, settings)
            if report.get("updated"):
                report = dict(report, clients=dict(report["clients"], v2rayN=1))
            return outputs, report
        self.render.side_effect = fewer
        with self.assertRaisesRegex(gate.GateError, "复检通过"):
            gate.upgrade(ROOT, self.args)
        self.assertIn("节点数减少", self.log.getvalue())
        self.check_restored()

    def test_missing_listener_or_service_or_nat_rolls_back(self):
        for probe, bad in ((self.live, set()), (self.service, False),
                           (self.nat, gate.hy2_hopping.HoppingError("nat"))):
            with self.subTest(probe=probe):
                def observe(*args, **kwargs):
                    if self.args.target.stat().st_ino != self.old_inode:
                        if isinstance(bad, Exception):
                            raise bad
                        return bad
                    return probe.return_value
                probe.side_effect = observe
                with self.assertRaisesRegex(gate.GateError, "复检通过"):
                    gate.upgrade(ROOT, self.args)
                probe.side_effect = None
                self.check_restored()

    def test_publish_error_or_interrupt_restores_previous_state(self):
        for failure in (OSError("disk"), KeyboardInterrupt()):
            with self.subTest(error=type(failure)), patch.object(gate.sub, "atomic_write", side_effect=failure):
                with self.assertRaisesRegex(gate.GateError, "复检通过"):
                    gate.upgrade(ROOT, self.args)
                self.check_restored()

    def test_ufw_drift_never_overwrites_an_operator_change(self):
        rules = self.args.ufw_dir / "user.rules"
        def change(args, settings):
            if args.target.stat().st_ino != self.old_inode:
                rules.write_bytes(b"operator added SSH rule")
            return self.generate(args, settings)
        self.render.side_effect = change
        with self.assertRaisesRegex(gate.GateError, "回滚复检失败.*UFW"):
            gate.upgrade(ROOT, self.args)
        self.assertEqual(self.args.target.stat().st_ino, self.old_inode)
        self.assertEqual(rules.read_bytes(), b"operator added SSH rule")
        self.assertEqual(gate.snapshot(gate.publication_files(self.args)), self.published)

    def test_failed_recheck_stops_after_one_recovery_and_keeps_backup(self):
        self.routes.side_effect = [self.good, (None, 0), (None, 0), (None, 0), (None, 0)]
        with patch.object(gate.release, "exchange_dirs", wraps=gate.release.exchange_dirs) as exchange:
            with self.assertRaisesRegex(gate.GateError, "回滚复检失败"):
                gate.upgrade(ROOT, self.args)
            self.assertEqual(exchange.call_count, 2)
        self.assertEqual(self.routes.call_count, 5)
        self.assertTrue(list(self.args.root.glob("upgrade-data-*")))
        self.check_restored()
