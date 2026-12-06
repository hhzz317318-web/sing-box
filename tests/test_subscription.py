import base64
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).parent))
from fixtures import fixture, PASSWORD, PRIVATE_SENTINEL, PUBLIC_KEY

spec = importlib.util.spec_from_file_location("subscription", Path(__file__).parents[1] / "src" / "subscription.py")
sub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sub)


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.args, self.settings = fixture(self.temp.name)

    def test_all_protocols_and_client_counts(self):
        outputs, report = sub.render(self.args, self.settings)
        self.assertEqual(report["clients"], {"v2rayN": 10, "Shadowrocket": 10, "Mihomo": 11, "sing-box": 12})
        self.assertEqual(set(outputs), set(sub.FILES))
        self.assertEqual(len(json.loads(outputs["mihomo.yaml"])["proxies"]), 11)

    def test_no_server_keys_in_any_export(self):
        outputs, _ = sub.render(self.args, self.settings)
        for filename, content in outputs.items():
            if filename.endswith(".txt"):
                content = base64.b64decode(content).decode()
                for line in content.splitlines():
                    if line.startswith("vmess://"):
                        self.assertNotIn(PRIVATE_SENTINEL, base64.b64decode(line[8:]).decode())
            self.assertNotIn(PRIVATE_SENTINEL, content)
            self.assertNotIn("private_key", content)
            self.assertNotIn("key_path", content)

    def test_reality_public_key_and_short_id_survive(self):
        outputs, _ = sub.render(self.args, self.settings)
        link = next(x for x in base64.b64decode(outputs["v2rayn.txt"]).decode().splitlines() if x.startswith("vless://") and "pbk=" in x)
        query = parse_qs(urlsplit(link).query)
        self.assertEqual(query["pbk"], [PUBLIC_KEY])
        self.assertEqual(query["sid"], ["ab12"])
        self.assertEqual(query["flow"], ["xtls-rprx-vision"])

    def test_special_password_and_ipv6_are_encoded(self):
        self.settings["server"] = "2001:db8::1"
        outputs, _ = sub.render(self.args, self.settings)
        links = base64.b64decode(outputs["shadowrocket.txt"]).decode().splitlines()
        trojan = urlsplit(next(x for x in links if x.startswith("trojan://")))
        self.assertEqual(unquote(trojan.username), PASSWORD)
        self.assertEqual(trojan.hostname, "2001:db8::1")
        self.assertGreater(trojan.port, 0)

    def test_self_signed_hysteria_fingerprint_is_preserved(self):
        certificate = self.args.conf_dir.parent / "bin" / "tls.cer"
        certificate.parent.mkdir()
        certificate.write_text("-----BEGIN CERTIFICATE-----\nAQID\n-----END CERTIFICATE-----\n", encoding="ascii")
        outputs, _ = sub.render(self.args, self.settings)
        expected = hashlib.sha256(bytes((1, 2, 3))).hexdigest()
        link = next(x for x in base64.b64decode(outputs["v2rayn.txt"]).decode().splitlines() if x.startswith("hysteria2://"))
        self.assertEqual(parse_qs(urlsplit(link).query)["pinSHA256"], [expected])
        self.assertNotIn("_certificate_sha256", outputs["sing-box.json"])
        trojan = next(n for n in json.loads(outputs["mihomo.yaml"])["proxies"] if n["type"] == "trojan")
        self.assertEqual(trojan["fingerprint"], expected)

    def test_caddy_uses_public_port_and_trusted_tls(self):
        outputs, _ = sub.render(self.args, self.settings)
        nodes = json.loads(outputs["sing-box.json"])["outbounds"]
        mapped = [n for n in nodes if n["tag"].startswith("node-mapped-")]
        self.assertEqual(len(mapped), 3)
        for node in mapped:
            self.assertEqual(node["server_port"], 8443)
            self.assertTrue(node["server"].endswith(".example.com"))
            self.assertNotIn("insecure", node["tls"])

    def test_deletion_and_last_node_removal_clear_exports(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        (self.args.conf_dir / "Trojan.json").unlink()
        changed, report = sub.render(self.args, self.settings)
        self.assertNotIn("node-Trojan", base64.b64decode(changed["v2rayn.txt"]).decode())
        for path in self.args.conf_dir.glob("*.json"):
            path.unlink()
        empty, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, empty, report)
        self.assertEqual(base64.b64decode((self.args.output_dir / "v2rayn.txt").read_text(encoding="utf-8")), b"")
        self.assertEqual(json.loads(empty["mihomo.yaml"])["proxies"], [])
        self.assertEqual(report["nodes"], 0)

    def test_jsonc_preserves_urls_and_quotes(self):
        path = Path(self.temp.name) / "jsonc.json"
        path.write_text('{ // comment\n "path": "https://example.com/a//b/*x*/", /* block */ "name": "a\\\"b"}', encoding="utf-8")
        self.assertEqual(sub.read_json(path), {"path": "https://example.com/a//b/*x*/", "name": 'a"b'})

    def test_corrupt_json_does_not_replace_previous_files(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        (self.args.conf_dir / "Trojan.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(sub.SubscriptionError):
            sub.render(self.args, self.settings)
        self.assertEqual((self.args.output_dir / "v2rayn.txt").read_text(encoding="utf-8"), outputs["v2rayn.txt"])

    def test_unmatched_loopback_node_is_not_advertised(self):
        (self.args.caddy_dir / "233boy" / "node0.example.com.conf").unlink()
        outputs, report = sub.render(self.args, self.settings)
        self.assertEqual(report["nodes"], 11)
        self.assertNotIn("node-mapped-ws", outputs["sing-box.json"])
        self.assertTrue(any("Caddy" in issue["reason"] for issue in report["skipped"]))

    def test_token_route_has_no_directory_or_settings_access(self):
        site = sub.caddy_site(self.args, self.settings)
        self.assertIn("@subscription path /sub/" + self.settings["token"] + "/v2rayn.txt", site)
        self.assertIn("respond 404", site)
        self.assertNotIn("browse", site)
        self.assertNotIn("settings.json", site)
        self.assertNotIn("report.json", site)

    def test_invalid_addresses_cannot_inject_caddy_configuration(self):
        for value in ("https://example.com/a", "example.com { respond hello }", "example.com\n}", "0.0.0.0", "127.0.0.1"):
            with self.subTest(value=value), self.assertRaises(sub.SubscriptionError):
                sub.hostname(value, domain_only=True)

    def prepare_old_deployment(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        sub.atomic_write(self.args.settings, sub.json_text(self.settings))
        site = self.args.caddy_dir / "sites" / "sing-box-subscription.conf"
        sub.atomic_write(site, sub.caddy_site(self.args, self.settings))
        return outputs, site

    def test_failed_validation_restores_all_previous_files(self):
        outputs, site = self.prepare_old_deployment()
        old_site = site.read_text(encoding="utf-8")
        changed = dict(self.settings, token="b" * 64)
        restart = Mock()
        with patch.object(sub.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "caddy")):
            with self.assertRaises(sub.SubscriptionError):
                sub.apply_settings(self.args, changed, restart)
        self.assertEqual(site.read_text(encoding="utf-8"), old_site)
        self.assertEqual(json.loads(self.args.settings.read_text(encoding="utf-8")), self.settings)
        self.assertEqual((self.args.output_dir / "mihomo.yaml").read_text(encoding="utf-8"), outputs["mihomo.yaml"])
        restart.assert_not_called()

    def test_failed_restart_restores_token_and_restarts_old_config(self):
        _, site = self.prepare_old_deployment()
        old_site = site.read_text(encoding="utf-8")
        restart = Mock(side_effect=[subprocess.CalledProcessError(1, "systemctl"), None])
        with patch.object(sub.subprocess, "run"):
            with self.assertRaises(sub.SubscriptionError):
                sub.apply_settings(self.args, dict(self.settings, token="b" * 64), restart)
        self.assertEqual(restart.call_count, 2)
        self.assertEqual(site.read_text(encoding="utf-8"), old_site)
        self.assertEqual(json.loads(self.args.settings.read_text(encoding="utf-8"))["token"], "a" * 64)

    def test_disable_removes_routes_and_public_credentials(self):
        _, site = self.prepare_old_deployment()
        with patch.object(sub.subprocess, "run"):
            sub.apply_settings(self.args, dict(self.settings, enabled=False, token="b" * 64), Mock())
        self.assertFalse(site.exists())
        for name in sub.FILES:
            self.assertFalse((self.args.output_dir / name).exists())
        self.assertFalse(json.loads(self.args.settings.read_text(encoding="utf-8"))["enabled"])

    def test_duplicate_nodes_are_deduplicated_without_merging_users(self):
        path = self.args.conf_dir / "VMess-TCP.json"
        duplicate = self.args.conf_dir / "duplicate.json"
        duplicate.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        _, report = sub.render(self.args, self.settings)
        self.assertEqual(report["nodes"], 12)
        document = json.loads(path.read_text(encoding="utf-8"))
        document["inbounds"][0]["users"].append({"uuid": "af000d23-0752-40b4-affe-68f7707a9661"})
        path.write_text(json.dumps(document), encoding="utf-8")
        _, report = sub.render(self.args, self.settings)
        self.assertEqual(report["nodes"], 13)

    @unittest.skipUnless(os.name == "posix", "POSIX permission checks")
    def test_private_file_permissions(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        self.assertEqual((self.args.output_dir / "v2rayn.txt").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.args.settings.parent / "report.json").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
