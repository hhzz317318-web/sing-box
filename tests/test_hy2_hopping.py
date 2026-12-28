"""Hy2 range persistence and NAT-only UFW transactions; never touches host rules."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import hy2_hopping as hop


FILTER = "*filter\n:ufw-before-input - [0:0]\n-A ufw-before-input -i lo -j ACCEPT\nCOMMIT\n"
USER_RULES = "*filter\n:ufw-user-input - [0:0]\n" + "".join(
    "-A ufw-user-input -p udp --dport " + str(p) + " -j ACCEPT\n"
    for p in (22, 80, 443, 30251, 33333, 44444, 55555, 60001, 60002, 60003)) + "COMMIT\n"


class FakeBackend:
    def __init__(self, active=True, fail_validate=False, fail_reload=False, fail_verify=False):
        self.v6 = None
        self.enabled = active
        self.fail_validate = fail_validate
        self.fail_reload = fail_reload
        self.fail_verify = fail_verify
        self.reloads = 0
        self.validations = []
        self.verifications = []
        self.applied_rules = []

    def ipv6(self):
        return self.v6

    def active(self):
        return self.enabled

    def validate(self, text):
        self.validations.append(text)
        if self.fail_validate:
            raise subprocess.CalledProcessError(1, "iptables-restore --test")

    def reload(self):
        self.reloads += 1
        if self.fail_reload and self.reloads == 1:
            raise subprocess.CalledProcessError(1, "ufw reload")

    def verify(self, rules):
        self.verifications.append(rules)
        if self.fail_verify and len(self.verifications) == 1:
            raise hop.HoppingError("simulated absent NAT rule")

    def apply_owned(self, rules):
        self.applied_rules.append(rules)


class HoppingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hy2-unit-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.conf = self.root / "conf"
        self.conf.mkdir()
        self.before = self.root / "ufw/before.rules"
        self.before.parent.mkdir()
        self.before.write_text(FILTER, encoding="utf-8")
        self.users = self.before.parent / "user.rules"
        self.users.write_text(USER_RULES, encoding="utf-8")
        self.args = SimpleNamespace(conf_dir=self.conf, state_file=self.root / "hy2-hopping/state.json",
                                    before_file=self.before, node=None, size=3000)
        self.node = self.save_node("Hy2-30251.json", 30251)
        self.original_node = self.node.read_bytes()

    def tearDown(self):
        self.assertEqual(self.users.read_text(encoding="utf-8"), USER_RULES)
        text = self.before.read_text(encoding="utf-8")
        self.assertEqual(text[text.index("*filter"):], FILTER)

    def save_node(self, name, target):
        path = self.conf / name
        path.write_text(json.dumps({"inbounds": [{"type": "hysteria2", "listen": "::", "listen_port": target,
                         "users": [{"password": "existing-secret"}], "tls": {"key_path": "/keep/private.key"}}]}))
        return path

    def setup(self, backend=None):
        return hop.configure(self.args, "setup", backend or FakeBackend(), occupied=set())

    def test_allocates_exactly_3000_ports_and_preserves_existing_node(self):
        backend = FakeBackend()
        state = self.setup(backend)
        item = next(iter(state["nodes"].values()))
        self.assertEqual(item["end"] - item["start"] + 1, 3000)
        self.assertFalse(item["start"] <= 30251 <= item["end"])
        self.assertEqual(item["port"], 30251)
        self.assertEqual(self.node.read_bytes(), self.original_node)
        self.assertEqual(self.before.read_text().count("-A PREROUTING"), 1)
        self.assertIn("--to-ports 30251", self.before.read_text())
        self.assertEqual(backend.reloads, 1)
        self.assertTrue(state["applied"])
        self.assertNotIn("existing-secret", self.args.state_file.read_text())

    def test_jsonc_node_is_recognized_without_rewriting_its_contents(self):
        self.node.write_text('\ufeff{ // port\n "inbounds": [/* a node */ {"type": "hysteria2",'
                             '"listen_port": 30251, "users": [{"password":"a\\"//b/*c*/"}]}]}',
                             encoding="utf-8")
        before = self.node.read_bytes()
        state = self.setup()
        self.assertEqual(state["nodes"][self.node.name + ":0"]["port"], 30251)
        self.assertEqual(self.node.read_bytes(), before)

    def test_sync_repair_failure_restores_saved_rules_and_allocation(self):
        state = self.setup()
        original = self.before.read_bytes()
        backend = FakeBackend(fail_verify=True, fail_reload=True)
        with self.assertRaises(hop.HoppingError):
            hop.configure(self.args, "sync", backend)
        self.assertEqual(backend.reloads, 2)
        self.assertEqual(backend.applied_rules, [hop.nat_rules(state)])
        self.assertEqual(backend.verifications[-1], hop.nat_rules(state))
        self.assertEqual(self.before.read_bytes(), original)
        self.assertEqual(hop.read_state(self.args.state_file), state)
        self.assertEqual(self.node.read_bytes(), self.original_node)

    def test_repeated_setup_and_sync_reuse_saved_allocations(self):
        backend = FakeBackend()
        first = self.setup(backend)
        original_rules = self.before.read_bytes()
        self.args.size = 1000
        self.assertEqual(self.setup(backend), first)
        reloads = backend.reloads
        self.assertEqual(hop.configure(self.args, "sync", backend, occupied=set()), first)
        self.assertEqual(backend.reloads, reloads)
        self.assertEqual(self.before.read_bytes(), original_rules)

    def test_multiple_nodes_have_distinct_nonoverlapping_ranges(self):
        first = self.setup()
        self.save_node("Hy2-2000.json", 2000)
        state = self.setup()
        old = first["nodes"][self.node.name + ":0"]
        new = state["nodes"]["Hy2-2000.json:0"]
        self.assertEqual(state["nodes"][self.node.name + ":0"], old)
        self.assertTrue(new["end"] < old["start"] or old["end"] < new["start"])
        self.assertEqual(self.before.read_text().count("-A PREROUTING"), 2)

    def test_allocator_excludes_listening_ports_and_other_nat_ranges(self):
        blocked = [(10000, 15000), (20000, 24000), (45000, 65535), (30251, 30251)]
        for select in (lambda n: 0, lambda n: n - 1):
            start, end = hop.allocate_range(3000, blocked, select)
            self.assertEqual(end - start + 1, 3000)
            self.assertTrue(all(end < a or b < start for a, b in blocked))
        with self.assertRaises(hop.HoppingError):
            hop.allocate_range(3000, [(1, 65535)])

    def test_existing_nat_rules_are_preserved_and_excluded(self):
        original = "*nat\n:PREROUTING ACCEPT [0:0]\n-A PREROUTING -p udp --dport 10000:40000 -j REDIRECT --to-ports 9000\nCOMMIT\n" + FILTER
        self.before.write_text(original)
        state = self.setup()
        item = next(iter(state["nodes"].values()))
        self.assertGreater(item["start"], 40000)
        self.assertEqual(hop.update_nat(self.before.read_text(), []), original)

    def test_operator_rule_added_to_managed_table_is_never_removed(self):
        self.setup()
        custom = "-A PREROUTING -p udp --dport 9999 -j REDIRECT --to-ports 9000\n"
        text = self.before.read_text().replace("COMMIT\n", custom + "COMMIT\n", 1)
        self.before.write_text(text)
        hop.configure(self.args, "disable", FakeBackend(), occupied=set())
        self.assertEqual(self.before.read_text(), "*nat\n:PREROUTING ACCEPT [0:0]\n" + custom + "COMMIT\n" + FILTER)

    def test_lost_runtime_rule_is_reloaded_by_sync_without_new_allocation(self):
        original = self.setup()
        backend = FakeBackend(fail_verify=True)
        self.assertEqual(hop.configure(self.args, "sync", backend, occupied=set()), original)
        self.assertEqual(backend.reloads, 1)

    def test_rollback_verification_failure_marks_allocation_unapplied(self):
        self.setup()
        backend = FakeBackend()
        backend.verify = lambda rules: (_ for _ in ()).throw(hop.HoppingError("missing rule"))
        with self.assertRaises(hop.HoppingError):
            hop.configure(self.args, "disable", backend, occupied=set())
        self.assertFalse(hop.read_state(self.args.state_file)["applied"])
        self.assertIn("--to-ports 30251", self.before.read_text())

    def test_inactive_ufw_saves_pending_allocation_without_exporting_hopping(self):
        backend = FakeBackend(active=False)
        state = self.setup(backend)
        self.assertFalse(state["applied"])
        self.assertEqual(backend.reloads, 0)
        self.assertIsNone(hop.client_range(state, self.node.name, 0, 30251, "93.184.216.34"))
        backend.enabled = True
        active = self.setup(backend)
        self.assertEqual(active["nodes"], state["nodes"])
        self.assertTrue(active["applied"])

    def test_disabling_inactive_ufw_removes_persisted_nat(self):
        backend = FakeBackend(active=False)
        self.setup(backend)
        state = hop.configure(self.args, "disable", backend, occupied=set())
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertFalse(next(iter(state["nodes"].values()))["enabled"])

    def test_disabling_after_ufw_is_stopped_clears_only_owned_runtime_nat(self):
        backend = FakeBackend()
        self.setup(backend)
        backend.enabled = False
        reloads = backend.reloads
        state = hop.configure(self.args, "disable", backend, occupied=set())
        self.assertFalse(state["applied"])
        self.assertEqual(backend.applied_rules[-1], [])
        self.assertEqual(backend.verifications[-1], [])
        self.assertEqual(backend.reloads, reloads)

    def test_noflush_transaction_removes_only_marked_rules(self):
        backend = hop.UfwBackend()
        desired = "-A PREROUTING -p udp --dport 42000:44999 -m comment --comment sb-hy2-0123456789ab -j REDIRECT --to-ports 30251"
        custom = "-A PREROUTING -p udp --dport 9000 -j REDIRECT --to-ports 9001"
        with patch.object(backend, "run", return_value=SimpleNamespace(stdout=desired + "\n" + desired + "\n" + custom)) as run:
            backend.apply_owned([desired])
        command, transaction = run.call_args.args
        self.assertEqual(command, ["iptables-restore", "--noflush"])
        self.assertEqual(transaction.count("-D PREROUTING"), 2)
        self.assertEqual(transaction.count("-A PREROUTING"), 1)
        self.assertNotIn("--dport 9000", transaction)
        self.assertNotIn("-F", transaction)
        self.assertNotIn("*filter", transaction)

    def test_validation_failure_leaves_rules_state_and_nodes_unchanged(self):
        with self.assertRaises(hop.HoppingError):
            self.setup(FakeBackend(fail_validate=True))
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertFalse(self.args.state_file.exists())
        self.assertEqual(self.node.read_bytes(), self.original_node)

    def test_reload_failure_rolls_back_nat_and_allocation(self):
        backend = FakeBackend(fail_reload=True)
        with self.assertRaises(hop.HoppingError):
            self.setup(backend)
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertFalse(self.args.state_file.exists())
        self.assertEqual(backend.reloads, 2)

    def test_missing_runtime_rule_rolls_back_before_success_is_recorded(self):
        backend = FakeBackend(fail_verify=True)
        with self.assertRaises(hop.HoppingError):
            self.setup(backend)
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertFalse(self.args.state_file.exists())

    def test_state_write_failure_restores_previous_nat(self):
        real_write = hop.atomic_write

        def fail_state(path, text, *args, **kwargs):
            if path == self.args.state_file:
                raise OSError("disk full")
            return real_write(path, text, *args, **kwargs)

        with patch.object(hop, "atomic_write", side_effect=fail_state), self.assertRaises(hop.HoppingError):
            self.setup()
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertFalse(self.args.state_file.exists())

    def test_deleting_node_removes_owned_nat_and_nothing_else(self):
        self.setup()
        self.node.unlink()
        state = hop.configure(self.args, "sync", FakeBackend(), occupied=set())
        self.assertEqual(state["nodes"], {})
        self.assertEqual(self.before.read_text(), FILTER)

    def test_changed_listener_updates_target_without_rerandomizing_range(self):
        original = self.setup()
        self.save_node(self.node.name, 2000)
        expected = self.node.read_bytes()
        updated = hop.configure(self.args, "sync", FakeBackend(), occupied=set())
        before = next(iter(original["nodes"].values()))
        after = next(iter(updated["nodes"].values()))
        self.assertEqual((before["start"], before["end"]), (after["start"], after["end"]))
        self.assertEqual(after["port"], 2000)
        self.assertEqual(self.node.read_bytes(), expected)

    def test_ipv4_only_rules_leave_ipv6_and_domains_on_single_port(self):
        state = self.setup()
        self.assertIsNotNone(hop.client_range(state, self.node.name, 0, 30251, "93.184.216.34"))
        for address in ("2606:4700::1111", "example.com"):
            self.assertIsNone(hop.client_range(state, self.node.name, 0, 30251, address))
        self.assertIsNone(hop.client_range(state, self.node.name, 0, 30252, "93.184.216.34"))

    def dual(self):
        self.before6 = self.before.with_name("before6.rules")
        self.before6.write_bytes(FILTER.encode())
        users = self.before.with_name("user6.rules")
        users.write_bytes(USER_RULES.encode())
        self.addCleanup(lambda: self.assertEqual(users.read_bytes(), USER_RULES.encode()))
        backend = FakeBackend()
        backend.v6 = FakeBackend()
        return backend

    def test_dual_stack_one_allocation_one_reload_and_readonly_checks(self):
        backend = self.dual()
        state = self.setup(backend)
        self.assertTrue(state["applied"] and state["applied6"])
        self.assertEqual(hop.nat_rules(state), hop.nat_rules(state, 6))
        self.assertEqual(backend.applied_rules, backend.v6.applied_rules)
        self.assertEqual(backend.reloads, 1)
        self.assertEqual(backend.v6.reloads, 0)
        self.assertEqual(self.before.read_text(), self.before6.read_text())
        self.assertEqual(hop.check_runtime(self.conf, backend), 2)
        self.assertEqual(hop.configure(self.args, "sync", backend), state)
        self.assertEqual(backend.reloads, 1)
        ipv4 = hop.client_range(state, self.node.name, 0, 30251, "93.184.216.34")
        self.assertTrue(ipv4)
        self.assertEqual(hop.client_range(state, self.node.name, 0, 30251, "2606:4700::1111"), ipv4)
        for server in ("example.com", "::ffff:93.184.216.34", "fe80::1%eth0"):
            self.assertIsNone(hop.client_range(state, self.node.name, 0, 30251, server))
        self.assertEqual(self.node.read_bytes(), self.original_node)
        backend.v6.verify = lambda rules: (_ for _ in ()).throw(hop.HoppingError("missing IPv6"))
        with self.assertRaisesRegex(hop.HoppingError, "IPv6"):
            hop.check_runtime(self.conf, backend)
        self.assertEqual(backend.reloads, 1)

    def test_legacy_upgrade_defers_ipv6_until_sync_and_never_reallocates(self):
        state = self.setup()
        item = state["nodes"][self.node.name + ":0"]
        item.pop("ipv6", None)
        self.args.state_file.write_text(json.dumps(state))
        original = self.before.read_bytes()
        backend = self.dual()
        self.assertEqual(hop.check_runtime(self.conf, backend), 1)
        self.assertEqual(backend.v6.verifications, [])
        self.assertIsNone(hop.client_range(state, self.node.name, 0, 30251, "2606:4700::1111"))
        with patch.object(hop, "allocate_range", side_effect=AssertionError):
            active = hop.configure(self.args, "sync", backend)
        self.assertEqual(self.before.read_bytes(), original)
        self.assertEqual(active["nodes"][self.node.name + ":0"], dict(item, ipv6=True))
        self.assertTrue(active["applied6"])
        self.assertEqual(hop.check_runtime(self.conf, backend), 2)
        argv = [sys.executable, str(Path(hop.__file__)), "--conf-dir", str(self.conf), "--state-file", str(self.args.state_file),
                "uri", self.node.name, "--listen-port", "30251", "--server", "2606:4700::1111"]
        output = subprocess.run(argv, check=True, capture_output=True, text=True, timeout=10)
        self.assertEqual(output.stdout.strip(), f"mport={item['start']}-{item['end']}")

    def test_ipv4_specific_listener_has_no_ipv6_rule_in_mixed_installation(self):
        backend = self.dual()
        v4 = self.save_node("v4.json", 8080)
        v4.write_text(v4.read_text().replace('"::"', '"0.0.0.0"'))
        state = self.setup(backend)
        self.assertEqual(hop.check_runtime(self.conf, backend), 3)
        self.assertIn("--to-ports 8080", self.before.read_text())
        self.assertNotIn("--to-ports 8080", self.before6.read_text())
        self.assertIsNone(hop.client_range(state, v4.name, 0, 8080, "2606:4700::1111"))
        self.assertIsNotNone(hop.client_range(state, v4.name, 0, 8080, "93.184.216.34"))
        self.node.write_text(self.node.read_text().replace('"::"', '"0.0.0.0"'))
        with self.assertRaisesRegex(hop.HoppingError, "IPv6"):
            hop.check_runtime(self.conf, backend)
        hop.configure(self.args, "sync", backend)
        self.assertEqual(self.before6.read_text(), FILTER)

    def test_ipv6_only_file_does_not_advertise_ipv4(self):
        backend = self.dual()
        self.before.unlink()
        try:
            state = self.setup(backend)
            self.assertFalse(state["applied"])
            self.assertTrue(state["applied6"])
            self.assertEqual(hop.check_runtime(self.conf, backend), 1)
            self.assertIsNone(hop.client_range(state, self.node.name, 0, 30251, "93.184.216.34"))
            self.assertIsNotNone(hop.client_range(state, self.node.name, 0, 30251, "2606:4700::1111"))
            self.assertFalse(self.before.exists())
        finally:
            self.before.write_text(FILTER)

    def test_unavailable_ipv6_falls_back_and_inactive_ufw_never_exports(self):
        backend = self.dual()
        ipv6 = backend.v6
        backend.v6 = None
        state = self.setup(backend)
        self.assertTrue(state["applied"])
        self.assertFalse(state.get("applied6"))
        self.assertEqual(self.before6.read_text(), FILTER)
        backend.v6 = ipv6
        backend.enabled = False
        state = self.setup(backend)
        self.assertFalse(state["applied6"])
        self.assertIsNone(hop.client_range(state, self.node.name, 0, 30251, "2606:4700::1111"))
        self.assertIn("--to-ports 30251", self.before6.read_text())
        backend.enabled = True
        self.assertTrue(hop.configure(self.args, "sync", backend)["applied6"])
        backend.enabled = False
        hop.configure(self.args, "disable", backend)
        self.assertEqual(self.before6.read_text(), FILTER)
        self.assertEqual(ipv6.applied_rules[-1], [])

    def test_ipv6_operator_rules_excluded_and_existing_conflict_fails_before_reload(self):
        backend = self.dual()
        custom = ("*nat\n:PREROUTING ACCEPT [0:0]\n-A PREROUTING -p udp --dport 10000:40000 "
                  "-j REDIRECT --to-ports 9000\nCOMMIT\n" + FILTER)
        self.before6.write_text(custom)
        state = self.setup(backend)
        self.assertGreater(state["nodes"][self.node.name + ":0"]["start"], 40000)
        self.assertEqual(hop.update_nat(self.before6.read_text(), []), custom)
        self.before6.write_text(self.before6.read_text().replace("10000:40000", "10000:65535"))
        snapshot = [p.read_bytes() for p in (self.before, self.before6, self.args.state_file)]
        with self.assertRaisesRegex(hop.HoppingError, "IPv6"):
            hop.configure(self.args, "sync", backend)
        self.assertEqual(snapshot, [p.read_bytes() for p in (self.before, self.before6, self.args.state_file)])
        self.assertEqual(backend.reloads, 1)

    def test_ipv6_validation_or_apply_failure_restores_both_families(self):
        backend = self.dual()
        backend.v6.fail_validate = True
        with self.assertRaises(hop.HoppingError):
            self.setup(backend)
        self.assertEqual(backend.reloads, 0)
        self.assertFalse(self.args.state_file.exists())
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertEqual(self.before6.read_text(), FILTER)
        backend.v6.fail_validate = False
        state = self.setup(backend)
        before = [p.read_bytes() for p in (self.before, self.before6, self.args.state_file)]
        self.args.previous, self.args.node, self.args.listen_port = self.node.name, "new.json", 2000
        backend.v6.verifications.clear()
        backend.v6.fail_verify = True
        with self.assertRaises(hop.HoppingError):
            hop.configure(self.args, "edit", backend)
        self.assertEqual(backend.reloads, 3)
        self.assertEqual(backend.applied_rules[-1], hop.nat_rules(state))
        self.assertEqual(backend.v6.applied_rules[-1], hop.nat_rules(state, 6))
        self.assertEqual(before, [p.read_bytes() for p in (self.before, self.before6, self.args.state_file)])
        self.assertEqual(self.node.read_bytes(), self.original_node)
        self.assertFalse((self.conf / self.args.node).exists())

    def test_lost_ipv6_file_and_backend_block_downgrade(self):
        backend = self.dual()
        old = self.setup(backend)
        original = self.before.read_bytes()
        backend.v6 = None
        with self.assertRaisesRegex(hop.HoppingError, "IPv6"):
            hop.configure(self.args, "sync", backend)
        with self.assertRaisesRegex(hop.HoppingError, "IPv6"):
            hop.check_runtime(self.conf, backend)
        self.before6.unlink()
        with self.assertRaisesRegex(hop.HoppingError, "before6.rules"):
            hop.configure(self.args, "sync", backend)
        self.assertEqual(original, self.before.read_bytes())
        self.assertEqual(hop.read_state(self.args.state_file), old)
        self.assertEqual(backend.reloads, 1)

    def test_invalid_ipv6_flags_rejected(self):
        state = self.setup(self.dual())
        for bad in ("yes", 1, None):
            for obj, key in ((state, "applied6"), (next(iter(state["nodes"].values())), "ipv6")):
                obj[key] = bad
                self.args.state_file.write_text(json.dumps(state))
                with self.assertRaises(hop.HoppingError):
                    hop.read_state(self.args.state_file)
                obj[key] = True

    def test_bad_state_never_causes_fresh_random_allocation(self):
        self.args.state_file.parent.mkdir()
        self.args.state_file.write_text("{broken")
        with self.assertRaises(hop.HoppingError):
            self.setup()
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertEqual(self.node.read_bytes(), self.original_node)

    def test_direct_uri_requires_matching_listener_and_applied_family(self):
        state = self.setup()
        expected = next(iter(state["nodes"].values()))
        command = [sys.executable, str(Path(hop.__file__)), "--state-file", str(self.args.state_file),
                   "uri", self.node.name, "--listen-port"]
        for listener, address, active in ((30251, "93.184.216.34", True), (30252, "93.184.216.34", False),
                                          (30251, "2606:4700::1111", False)):
            result = subprocess.run(command + [str(listener), "--server", address], text=True,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            value = "mport=" + str(expected["start"]) + "-" + str(expected["end"]) if active else ""
            self.assertEqual(result.stdout.strip(), value)

    def test_ufw_query_errors_never_clear_live_state(self):
        saved = self.setup()
        original = self.before.read_bytes(), self.args.state_file.read_bytes()
        for failure in (subprocess.TimeoutExpired("ufw", 45), OSError("missing"),
                        subprocess.CalledProcessError(1, "ufw"), "unknown", "", "Status: active?\n"):
            backend = hop.UfwBackend()
            for action in ("setup", "sync", "disable"):
                with self.subTest(failure=failure, action=action), patch.object(backend, "run") as run:
                    if isinstance(failure, str):
                        run.return_value = SimpleNamespace(stdout=failure)
                    else:
                        run.side_effect = failure
                    with self.assertRaisesRegex(hop.HoppingError, "UFW"):
                        hop.configure(self.args, action, backend, occupied=set())
                    run.assert_called_once_with(["ufw", "status"])
                    self.assertEqual((self.before.read_bytes(), self.args.state_file.read_bytes()), original)
                    self.assertEqual(hop.read_state(self.args.state_file), saved)
        with patch.object(backend, "run", return_value=SimpleNamespace(stdout="Status: inactive\n")):
            self.assertIs(backend.active(), False)

    def test_missing_rules_file_does_not_clear_live_allocation(self):
        original = self.setup()
        self.before.rename(self.before.with_name("held"))
        try:
            backend = FakeBackend()
            with self.assertRaisesRegex(hop.HoppingError, "before.rules"):
                hop.configure(self.args, "sync", backend)
            self.assertEqual(backend.applied_rules, [])
            self.assertEqual(hop.read_state(self.args.state_file), original)
        finally:
            self.before.with_name("held").rename(self.before)

    def test_menu_port_edit_renames_record_and_preserves_other_fields(self):
        second = self.save_node("another.json", 3401)
        saved = self.setup()
        old_key = self.node.name + ":0"
        self.args.previous, self.args.node, self.args.listen_port = self.node.name, "Hy2-4001.json", 4001
        with patch.object(hop, "allocate_range", side_effect=AssertionError):
            updated = hop.configure(self.args, "edit", FakeBackend())
        self.assertNotIn(old_key, updated["nodes"])
        item = updated["nodes"][self.args.node + ":0"]
        self.assertEqual(item, dict(saved["nodes"][old_key], file=self.args.node, port=4001))
        self.assertEqual(updated["nodes"][second.name + ":0"], saved["nodes"][second.name + ":0"])
        self.assertFalse(self.node.exists())
        expected = json.loads(self.original_node)
        expected["inbounds"][0]["listen_port"] = 4001
        self.assertEqual(json.loads((self.conf / self.args.node).read_text()), expected)
        self.assertIn("--to-ports 4001", self.before.read_text())

    def test_failed_edit_restores_old_node_state_and_rules(self):
        saved = self.setup()
        before = self.before.read_bytes()
        self.args.previous, self.args.node, self.args.listen_port = self.node.name, "Hy2-4001.json", 4001
        for backend in (FakeBackend(fail_reload=True), FakeBackend(fail_verify=True), FakeBackend(active=None)):
            with self.assertRaises(hop.HoppingError):
                hop.configure(self.args, "edit", backend)
            self.assertFalse((self.conf / self.args.node).exists())
            self.assertEqual(self.node.read_bytes(), self.original_node)
            self.assertEqual(self.before.read_bytes(), before)
            self.assertEqual(hop.read_state(self.args.state_file), saved)
        with patch.object(hop.os, "link", side_effect=OSError("out of space")):
            with self.assertRaises(hop.HoppingError):
                hop.configure(self.args, "edit", FakeBackend())
        self.assertEqual(self.node.read_bytes(), self.original_node)
        self.assertEqual(self.before.read_bytes(), before)
        self.assertEqual(hop.read_state(self.args.state_file), saved)
        dest = self.save_node(self.args.node, 9930)
        other = dest.read_bytes()
        with self.assertRaises(hop.HoppingError):
            hop.configure(self.args, "edit", FakeBackend())
        self.assertEqual(dest.read_bytes(), other)

    def test_password_edit_does_not_auto_enable_or_allocate(self):
        self.args.previous = self.args.node = self.node.name
        self.args.listen_port = 30251
        hop.configure(self.args, "edit", FakeBackend(), password="first")
        self.assertFalse(self.args.state_file.exists())
        self.setup()
        disabled = hop.configure(self.args, "disable", FakeBackend())
        updated = hop.configure(self.args, "edit", FakeBackend(), password='changed @ "#')
        self.assertEqual(updated, disabled)
        self.assertFalse(hop.nat_rules(updated))
        self.assertEqual(self.before.read_text(), FILTER)
        self.assertEqual(json.loads(self.node.read_bytes())["inbounds"][0]["users"][0]["password"], 'changed @ "#')

    def test_readonly_nat_check_detects_missing_duplicate_and_stale_listeners(self):
        backend = FakeBackend()
        self.assertIsNone(hop.check_runtime(self.conf, backend))
        saved = self.setup()
        self.assertEqual(hop.check_runtime(self.conf, backend), 1)
        self.assertEqual(backend.verifications, [hop.nat_rules(saved)])
        for bad in (FakeBackend(fail_verify=True), FakeBackend(active=False)):
            with self.assertRaises(hop.HoppingError):
                hop.check_runtime(self.conf, bad)
            self.assertEqual((bad.reloads, bad.applied_rules), (0, []))
        self.save_node(self.node.name, 4001)
        with self.assertRaisesRegex(hop.HoppingError, "监听端口"):
            hop.check_runtime(self.conf, backend)
        self.assertEqual(hop.read_state(self.args.state_file), saved)
        self.assertEqual((backend.reloads, backend.applied_rules), (0, []))

    def test_backend_never_invokes_allow_deny_enable_or_user_rule_writes(self):
        backend = hop.UfwBackend()
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout="Status: active\n")) as run:
            backend.active()
            backend.validate(FILTER)
            backend.reload()
            backend.verify([])
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn(["ufw", "reload"], commands)
        self.assertFalse(any(cmd[:2] in (["ufw", "allow"], ["ufw", "deny"], ["ufw", "enable"], ["ufw", "disable"]) for cmd in commands))


if __name__ == "__main__":
    unittest.main()
