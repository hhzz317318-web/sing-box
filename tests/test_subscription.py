import base64
from contextlib import redirect_stdout
import copy
import hashlib
import importlib.util
import json
from io import StringIO
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import ssl
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from fixtures import fixture, PASSWORD, PRIVATE_SENTINEL, PUBLIC_KEY, PUBLIC_IP, TEST_CERTS

spec = importlib.util.spec_from_file_location("subscription", Path(__file__).parents[1] / "src" / "subscription.py")
sub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sub)


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.args, self.settings = fixture(self.temp.name)
        self.tls_check = patch.object(sub, "wait_for_https")
        self.mock_tls = self.tls_check.start()
        self.addCleanup(self.tls_check.stop)

    def publish_private_fixture(self):
        sub.atomic_write(self.args.settings, json.dumps(self.settings))
        site = self.args.caddy_dir / "sites" / "sing-box-subscription.conf"
        sub.atomic_write(site, sub.caddy_site(self.args, self.settings))
        sub.write_outputs(self.args, self.settings, *sub.render(self.args, self.settings))
        return site

    @unittest.skipUnless(os.name == "posix", "requires Unix file modes")
    def test_health_flags_readable_credentials_without_changing_permissions(self):
        site = self.publish_private_fixture()
        self.assertTrue(sub.credential_permissions_ok(self.args, self.settings))
        for path in (self.args.settings, site, *self.args.output_dir.iterdir()):
            path.chmod(0o644)
            self.assertFalse(sub.credential_permissions_ok(self.args, self.settings))
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            path.chmod(0o600)
        with patch.object(sub, "output_access", return_value=site.stat().st_gid):
            site.chmod(0o640)
            self.assertTrue(sub.credential_permissions_ok(self.args, self.settings))
            self.args.settings.chmod(0o640)
            self.assertFalse(sub.credential_permissions_ok(self.args, self.settings))

    def test_credential_warning_uses_stderr_without_repeating_links(self):
        with patch.object(sys, "stderr", new_callable=StringIO) as warning, redirect_stdout(StringIO()) as links:
            sub.print_urls(self.settings)
        self.assertEqual(links.getvalue().count(self.settings["token"]), 4)
        self.assertIn("UUID", warning.getvalue())
        self.assertNotIn(self.settings["token"], warning.getvalue())

    def test_health_is_read_only_and_redacts_token_and_address(self):
        self.publish_private_fixture()
        before = {p: p.read_bytes() for p in Path(self.temp.name).rglob("*") if p.is_file()}
        argv = ["subscription", "--settings", str(self.args.settings), "--conf-dir", str(self.args.conf_dir),
                "--caddy-dir", str(self.args.caddy_dir), "--output-dir", str(self.args.output_dir), "health"]
        with patch.object(sys, "argv", argv), patch.object(sub, "locked", side_effect=AssertionError), \
                patch.object(sub, "service_active", return_value=True), \
                patch.object(sub, "observed_ip", return_value=PUBLIC_IP), \
                patch.object(sub, "check_routes", return_value=(sub.time.time() + 48 * 3600, 4)), \
                patch.object(sub, "create_subscription_context", return_value=Mock()), \
                redirect_stdout(StringIO()) as output:
            self.assertEqual(sub.main(), 0)
        self.assertIn("4/4", output.getvalue())
        for sensitive in (PUBLIC_IP, self.settings["token"], PASSWORD, "/sub/"):
            self.assertNotIn(sensitive, output.getvalue())
        self.assertEqual(before, {p: p.read_bytes() for p in Path(self.temp.name).rglob("*") if p.is_file()})

    def health_with_good_https(self):
        with patch.object(sub, "service_active", return_value=True), \
                patch.object(sub, "observed_ip", return_value=PUBLIC_IP), \
                patch.object(sub, "check_routes", return_value=(sub.time.time() + 48 * 3600, 4)), \
                patch.object(sub, "create_subscription_context", return_value=Mock()), \
                redirect_stdout(StringIO()) as output:
            result = sub.health(self.args, self.settings)
        self.assertNotIn(self.settings["token"], output.getvalue())
        self.assertNotIn(PASSWORD, output.getvalue())
        self.assertNotIn(PUBLIC_IP, output.getvalue())
        return result, output.getvalue()

    def test_health_counts_nodes_and_does_not_treat_four_empty_exports_as_success(self):
        self.publish_private_fixture()
        result, output = self.health_with_good_https()
        self.assertEqual(result, 0)
        for client, count in (("v2rayN", 10), ("Shadowrocket", 10), ("Mihomo", 11), ("sing-box", 12)):
            self.assertIn(f"{client} 可导入节点 {count} 个", output)
        for path in self.args.conf_dir.glob("*.json"):
            path.unlink()
        self.publish_private_fixture()
        result, output = self.health_with_good_https()
        self.assertEqual(result, 1)
        self.assertIn("4/4", output)
        self.assertIn("没有可导出", output)
        self.assertIn("检查未通过", output)

    def test_health_warns_when_only_some_client_formats_are_empty(self):
        nodes, _ = sub.node_outbounds(self.args, self.settings)
        limited = next(n for n in nodes if n.get("transport", {}).get("type") == "http")
        with patch.object(sub, "node_outbounds", return_value=([limited], [])):
            self.publish_private_fixture()
            result, output = self.health_with_good_https()
        self.assertEqual(result, 1)
        self.assertIn("v2rayN 可导入节点 0 个", output)
        self.assertIn("sing-box 可导入节点 1 个", output)
        self.assertIn("协议兼容性", output)

    def test_health_checks_runtime_nat_without_sync_or_repair(self):
        self.publish_private_fixture()
        with patch.object(sub.hy2_hopping, "configure", side_effect=AssertionError), \
                patch.object(sub.hy2_hopping, "check_runtime", return_value=2) as check:
            result, output = self.health_with_good_https()
            self.assertEqual(result, 0)
            self.assertIn("2 条运行中的 NAT 规则", output)
            check.side_effect = sub.hy2_hopping.HoppingError("模拟 NAT 不匹配")
            result, output = self.health_with_good_https()
            self.assertEqual(result, 1)
            self.assertIn("sb hy2-hop status", output)

    def test_health_does_not_accept_a_stale_export_after_certificate_change(self):
        self.publish_private_fixture()
        original = {p: p.read_bytes() for p in self.args.output_dir.iterdir()}
        for pem in (TEST_CERTS[1][0], "broken"):
            (self.args.conf_dir.parent / "bin/tls.cer").write_text(pem, encoding="ascii")
            with patch.object(sub, "service_active", return_value=True), \
                    patch.object(sub, "observed_ip", return_value=PUBLIC_IP), \
                    patch.object(sub, "check_routes", return_value=(sub.time.time() + 48 * 3600, 4)), \
                    patch.object(sub, "create_subscription_context", return_value=Mock()), \
                    redirect_stdout(StringIO()) as output:
                self.assertEqual(sub.health(self.args, self.settings), 1)
            self.assertIn("sb sub refresh", output.getvalue())
            self.assertEqual(original, {p: p.read_bytes() for p in self.args.output_dir.iterdir()})

    def test_failed_token_reset_does_not_report_success_or_disclose_token(self):
        self.args.settings.write_text(json.dumps(self.settings))
        (self.args.conf_dir.parent / "bin/tls.cer").write_text("broken", encoding="ascii")
        argv = ["subscription", "--settings", str(self.args.settings), "--conf-dir", str(self.args.conf_dir),
                "--caddy-dir", str(self.args.caddy_dir), "--output-dir", str(self.args.output_dir), "reset-token"]
        with patch.object(sys, "argv", argv), patch.object(sub, "require_caddy_version"), \
                patch.object(sys, "stderr", new_callable=StringIO) as stderr:
            self.assertEqual(sub.main(), 1)
        self.assertEqual(json.loads(self.args.settings.read_text()), self.settings)
        self.assertIn("sb sub disable", stderr.getvalue())
        self.assertNotIn(self.settings["token"], stderr.getvalue())

    def test_health_reports_unavailable_or_expiring_certificates_and_other_failures(self):
        self.publish_private_fixture()
        for active, observed, hours, count in ((True, PUBLIC_IP, 23, 4), (True, PUBLIC_IP, None, 0),
                                                (False, PUBLIC_IP, 48, 4), (True, PUBLIC_IP, 48, 3),
                                                (True, "1.1.1.1", 48, 4), (True, None, 48, 4)):
            expiry = sub.time.time() + hours * 3600 if hours else None
            with self.subTest(active=active, observed=observed, hours=hours, count=count), \
                    patch.object(sub, "service_active", return_value=active), \
                    patch.object(sub, "observed_ip", return_value=observed), \
                    patch.object(sub, "check_routes", return_value=(expiry, count)), \
                    patch.object(sub, "create_subscription_context", return_value=Mock()), \
                    redirect_stdout(StringIO()) as output:
                self.assertEqual(sub.health(self.args, self.settings), 1)
                self.assertNotIn(self.settings["token"], output.getvalue())

    def test_disabled_health_makes_no_requests(self):
        with patch.object(sub, "service_active", side_effect=AssertionError), \
                patch.object(sub, "observed_ip", side_effect=AssertionError), \
                patch.object(sub, "check_routes", side_effect=AssertionError), redirect_stdout(StringIO()):
            self.assertEqual(sub.health(self.args, dict(self.settings, enabled=False)), 1)

    def test_health_checks_correct_ip_family_without_token(self):
        for server, family in ((PUBLIC_IP, "-4"), ("2606:4700:4700::1111", "-6")):
            with patch.object(sub.subprocess, "run", return_value=Mock(stdout=("ip=" + server).encode())) as run:
                self.assertEqual(sub.observed_ip(server), server)
                args = run.call_args.args[0]
                self.assertIn(family, args)
                self.assertIn("--no-proxy", args)
                self.assertNotIn(self.settings["token"], str(args))

    def test_health_refuses_an_insecure_context(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        with self.assertRaises(sub.SubscriptionError):
            sub.check_routes(self.args, self.settings, context)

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
        path = self.args.conf_dir / "Hysteria2.json"
        document = sub.read_json(path)
        document["inbounds"][0]["obfs"] = {"type": "salamander", "password": "test+?#&="}
        path.write_text(json.dumps(document), encoding="utf-8")
        outputs, report = sub.render(self.args, self.settings)
        expected = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate.read_text())).hexdigest()
        for name in ("v2rayn.txt", "shadowrocket.txt"):
            links = base64.b64decode(outputs[name]).decode().splitlines()
            hy2 = urlsplit(next(x for x in links if x.startswith("hysteria2://")))
            self.assertEqual(unquote(hy2.username), PASSWORD)
            self.assertEqual(parse_qs(hy2.query, keep_blank_values=True),
                             {"pinSHA256": [expected], "alpn": ["h3"], "sni": ["tls"],
                              "obfs": ["salamander"], "obfs-password": ["test+?#&="]})
            for scheme in ("trojan://", "tuic://"):
                query = parse_qs(urlsplit(next(x for x in links if x.startswith(scheme))).query)
                self.assertEqual((query["insecure"], query["allowInsecure"]), (["1"], ["1"]))
        self.assertNotIn("AnyTLS", " ".join(report["warnings"]))
        self.assertNotIn("_certificate_sha256", outputs["sing-box.json"])
        trojan = next(n for n in json.loads(outputs["mihomo.yaml"])["proxies"] if n["type"] == "trojan")
        self.assertEqual(trojan["fingerprint"], expected)

    def test_self_signed_hy2_uri_refuses_missing_or_invalid_pin(self):
        nodes, _ = sub.node_outbounds(self.args, self.settings)
        node = next(n for n in nodes if n["type"] == "hysteria2")
        del node["_certificate_sha256"]
        for bad in (None, "", "a" * 63, "z" * 64):
            if bad is not None:
                node["_certificate_sha256"] = bad
            with self.subTest(pin=bad), self.assertRaises(sub.CertificateError):
                sub.uri(node)

    def test_public_hy2_and_anytls_have_no_pin_or_skip_flags(self):
        path = self.args.conf_dir / "Hysteria2.json"
        document = sub.read_json(path)
        document["inbounds"][0]["tls"] = {"enabled": True, "alpn": ["h3"],
                                            "acme": {"domain": ["hy2.example.com"]}}
        path.write_text(json.dumps(document), encoding="utf-8")
        outputs, report = sub.render(self.args, self.settings)
        for name in ("v2rayn.txt", "shadowrocket.txt"):
            links = base64.b64decode(outputs[name]).decode().splitlines()
            for scheme, host in (("hysteria2", "hy2.example.com"), ("anytls", "anytls.example.com")):
                link = urlsplit(next(x for x in links if x.startswith(scheme + "://")))
                self.assertEqual(link.hostname, host)
                query = parse_qs(link.query, keep_blank_values=True)
                self.assertEqual(query["sni"], [host])
                self.assertFalse({"insecure", "allowInsecure", "pinSHA256"} & query.keys())
        self.assertFalse(any("Hy2" in w or "AnyTLS" in w for w in report["warnings"]))

    def test_self_signed_anytls_warns_for_uris_and_pins_full_profiles(self):
        path = self.args.conf_dir / "AnyTLS.json"
        document = sub.read_json(path)
        document["inbounds"][0]["tls"] = sub.read_json(self.args.conf_dir / "Trojan.json")["inbounds"][0]["tls"]
        path.write_text(json.dumps(document), encoding="utf-8")
        outputs, report = sub.render(self.args, self.settings)
        for name in ("v2rayn.txt", "shadowrocket.txt"):
            links = base64.b64decode(outputs[name]).decode().splitlines()
            link = urlsplit(next(x for x in links if x.startswith("anytls://")))
            self.assertEqual(parse_qs(link.query, keep_blank_values=True),
                             {"sni": ["tls"], "insecure": ["1"], "allowInsecure": ["1"]})
        warning, = [w for w in report["warnings"] if "AnyTLS" in w]
        self.assertIn("未固定证书", warning)
        self.assertNotIn(PASSWORD, warning)
        pem, spki = TEST_CERTS[0]
        node = next(n for n in json.loads(outputs["sing-box.json"])["outbounds"] if n["type"] == "anytls")
        self.assertNotIn("insecure", node["tls"])
        self.assertEqual(node["tls"]["certificate_public_key_sha256"], [spki])
        proxy = next(n for n in json.loads(outputs["mihomo.yaml"])["proxies"] if n["type"] == "anytls")
        self.assertFalse(proxy["skip-cert-verify"])
        self.assertEqual(proxy["fingerprint"], hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest())

    def test_shared_fingerprint_is_read_once_per_refresh_and_tracks_rotation(self):
        certificate = self.args.conf_dir.parent / "bin" / "tls.cer"
        path = self.args.conf_dir / "Hysteria2.json"
        document = sub.read_json(path)
        document["inbounds"][0]["users"].append({"password": "another-user"})
        path.write_text(json.dumps(document), encoding="utf-8")
        original_read = Path.read_text
        reads = []

        def count_reads(file, *args, **kwargs):
            if file == certificate:
                reads.append(file)
            return original_read(file, *args, **kwargs)

        with patch.object(Path, "read_text", count_reads):
            for count, (pem, spki) in enumerate(TEST_CERTS, 1):
                raw = ssl.PEM_cert_to_DER_cert(pem)
                certificate.write_text(pem, encoding="ascii")
                outputs, _ = sub.render(self.args, self.settings)
                self.assertEqual(len(reads), count)
                expected = hashlib.sha256(raw).hexdigest()
                proxies = json.loads(outputs["mihomo.yaml"])["proxies"]
                shared = [p for p in proxies if p["type"] in ("hysteria2", "trojan")]
                self.assertEqual([p["fingerprint"] for p in shared], [expected] * 3)
                self.assertFalse(any(p["skip-cert-verify"] for p in shared))
                nodes = json.loads(outputs["sing-box.json"])["outbounds"]
                pinned = [n["tls"] for n in nodes if n["type"] in ("hysteria2", "trojan", "tuic")]
                self.assertEqual([t["certificate_public_key_sha256"] for t in pinned], [[spki]] * 4)
                self.assertFalse(any(t.get("insecure") for t in pinned))
                self.assertNotIn("_spki_sha256", outputs["sing-box.json"])
                self.assertNotIn("certificate_public_key_sha256", next(n["tls"] for n in nodes if n["type"] == "anytls"))

    def test_missing_or_corrupt_node_certificate_keeps_published_files(self):
        sub.write_outputs(self.args, self.settings, *sub.render(self.args, self.settings))
        before = {p: p.read_bytes() for p in self.args.output_dir.iterdir()}
        cert = self.args.conf_dir.parent / "bin/tls.cer"
        cert.unlink()
        for bad in (None, "not PEM", "-----BEGIN CERTIFICATE-----\nAQID\n-----END CERTIFICATE-----\n"):
            if bad:
                cert.write_text(bad, encoding="ascii")
            with self.assertRaises(sub.CertificateError):
                sub.write_outputs(self.args, self.settings, *sub.render(self.args, self.settings))
            self.assertEqual(before, {p: p.read_bytes() for p in self.args.output_dir.iterdir()})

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

    def test_failed_batch_generation_preserves_every_client_and_report(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        old_report = (self.args.settings.parent / "report.json").read_bytes()
        real_write = sub.atomic_write

        def disk_full(path, text, *args, **kwargs):
            if path.name == "shadowrocket.txt":
                raise OSError("simulated disk full")
            # Preparing any replacement file must leave the old public batch visible.
            self.assertEqual((self.args.output_dir / "v2rayn.txt").read_text(encoding="utf-8"), outputs["v2rayn.txt"])
            return real_write(path, text, *args, **kwargs)

        with patch.object(sub, "atomic_write", side_effect=disk_full), self.assertRaises(OSError):
            sub.write_outputs(self.args, self.settings, {name: "NEW" for name in sub.FILES}, {"nodes": 999})
        for name, text in outputs.items():
            self.assertEqual((self.args.output_dir / name).read_text(encoding="utf-8"), text)
        self.assertEqual((self.args.settings.parent / "report.json").read_bytes(), old_report)

    def test_failed_public_switch_restores_old_batch_and_report(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        old_report = (self.args.settings.parent / "report.json").read_bytes()
        real_replace = os.replace
        failed = False

        def fail_once(source, target):
            nonlocal failed
            if Path(target) == self.args.output_dir and not failed:
                failed = True
                raise OSError("simulated publication failure")
            return real_replace(source, target)

        with patch.object(sub.os, "replace", side_effect=fail_once), self.assertRaises(OSError):
            sub.write_outputs(self.args, self.settings, {name: "NEW" for name in sub.FILES}, {"nodes": 999})
        for name, text in outputs.items():
            self.assertEqual((self.args.output_dir / name).read_text(encoding="utf-8"), text)
        self.assertEqual((self.args.settings.parent / "report.json").read_bytes(), old_report)

    def test_report_write_failure_does_not_publish_any_new_client(self):
        outputs, report = sub.render(self.args, self.settings)
        sub.write_outputs(self.args, self.settings, outputs, report)
        real_write = sub.atomic_write

        def fail_report(path, text, *args, **kwargs):
            if path.name == "report.json":
                raise OSError("report disk full")
            return real_write(path, text, *args, **kwargs)

        with patch.object(sub, "atomic_write", side_effect=fail_report), self.assertRaises(OSError):
            sub.write_outputs(self.args, self.settings, {name: "NEW" for name in sub.FILES}, {"nodes": 999})
        self.assertEqual((self.args.output_dir / "v2rayn.txt").read_text(encoding="utf-8"), outputs["v2rayn.txt"])

    def test_caddy_root_keeps_unicode_characters(self):
        self.args.output_dir = self.args.output_dir.parent / "中文订阅"
        site = sub.caddy_site(self.args, self.settings)
        self.assertIn("中文订阅", site)
        self.assertNotIn(r"\u4e2d", site)

    def test_hy2_hopping_exports_all_client_formats_without_changing_listener(self):
        node_path = self.args.conf_dir / "Hysteria2.json"
        original = node_path.read_bytes()
        listen = json.loads(original)["inbounds"][0]["listen_port"]
        state_path = self.args.conf_dir.parent / "hy2-hopping/state.json"
        state_path.parent.mkdir()
        state = {"version": 1, "applied": True, "nodes": {"Hysteria2.json:0": {
            "file": "Hysteria2.json", "index": 0, "port": listen,
            "start": 42000, "end": 44999, "enabled": True}}}
        state_path.write_text(json.dumps(state))
        outputs, report = sub.render(self.args, self.settings)
        self.assertIn("3000", " ".join(report["warnings"]))
        node = next(n for n in json.loads(outputs["sing-box.json"])["outbounds"] if n["type"] == "hysteria2")
        self.assertEqual(node["server_port"], listen)
        self.assertEqual(node["server_ports"], ["42000:44999"])
        self.assertEqual(node["hop_interval"], "30s")
        proxy = next(n for n in json.loads(outputs["mihomo.yaml"])["proxies"] if n["type"] == "hysteria2")
        self.assertEqual(proxy["ports"], "42000-44999")
        self.assertEqual(proxy["hop-interval"], 30)
        for name in ("v2rayn.txt", "shadowrocket.txt"):
            link = next(x for x in base64.b64decode(outputs[name]).decode().splitlines() if x.startswith("hysteria2://"))
            self.assertEqual(urlsplit(link).port, listen)
            query = parse_qs(urlsplit(link).query, keep_blank_values=True)
            self.assertEqual(query["mport"], ["42000-44999"])
            self.assertEqual(query["pinSHA256"], [proxy["fingerprint"]])
            self.assertFalse({"insecure", "allowInsecure"} & query.keys())
        self.assertEqual(node_path.read_bytes(), original)
        self.assertNotIn("_hy2_hop", outputs["sing-box.json"])

        state["applied"] = False
        state_path.write_text(json.dumps(state))
        pending, report = sub.render(self.args, self.settings)
        self.assertNotIn("3000", " ".join(report["warnings"]))
        self.assertNotIn("server_ports", pending["sing-box.json"])
        self.assertNotIn("mport=", base64.b64decode(pending["v2rayn.txt"]).decode())

    def test_hy2_ipv6_exports_only_verified_family_and_wildcard_listener(self):
        path = self.args.conf_dir / "Hysteria2.json"
        source = json.loads(path.read_text(encoding="utf8"))
        listen = source["inbounds"][0]["listen_port"]
        state_path = self.args.conf_dir.parent / "hy2-hopping/state.json"
        state_path.parent.mkdir()
        record = {"file": path.name, "index": 0, "port": listen, "start": 42000,
                  "end": 44999, "enabled": True, "ipv6": True}
        state = {"version": 1, "applied": False, "applied6": True, "nodes": {path.name + ":0": record}}
        address = "2606:4700:4700::1111"
        for enabled, applied6, bind in ((True, True, "::"), (False, True, "::"),
                                       (True, False, "::"), (True, True, "0.0.0.0")):
            expected = enabled and applied6 and bind == "::"
            source["inbounds"][0]["listen"] = bind
            path.write_text(json.dumps(source))
            record["enabled"] = enabled
            state["applied6"] = applied6
            state_path.write_text(json.dumps(state))
            outputs, _ = sub.render(self.args, dict(self.settings, server=address))
            node = next(n for n in json.loads(outputs["sing-box.json"])["outbounds"] if n["type"] == "hysteria2")
            self.assertEqual((node["server"], node["server_port"]), (address, listen))
            self.assertEqual(node.get("server_ports"), ["42000:44999"] if expected else None)
            self.assertEqual(node.get("hop_interval"), "30s" if expected else None)
            proxy = next(n for n in json.loads(outputs["mihomo.yaml"])["proxies"] if n["type"] == "hysteria2")
            self.assertEqual(proxy["server"], address)
            self.assertEqual(proxy.get("ports"), "42000-44999" if expected else None)
            self.assertEqual(proxy.get("hop-interval"), 30 if expected else None)
            for client in ("v2rayn.txt", "shadowrocket.txt"):
                uri = next(line for line in base64.b64decode(outputs[client]).decode().splitlines()
                           if line.startswith("hysteria2://"))
                self.assertIn(f"@[{address}]:{listen}?", uri)
                self.assertEqual((urlsplit(uri).hostname, urlsplit(uri).port), (address, listen))
                query = parse_qs(urlsplit(uri).query, keep_blank_values=True)
                self.assertEqual(query.get("mport"), ["42000-44999"] if expected else None)
                self.assertEqual(query["pinSHA256"], [proxy["fingerprint"]])
                self.assertFalse({"insecure", "allowInsecure"} & query.keys())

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
        old_global = (self.args.caddy_dir / "Caddyfile").read_text(encoding="utf-8")
        changed = dict(self.settings, token="b" * 64)
        restart = Mock()
        with patch.object(sub.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "caddy")):
            with self.assertRaises(sub.SubscriptionError):
                sub.apply_settings(self.args, changed, restart)
        self.assertEqual(site.read_text(encoding="utf-8"), old_site)
        self.assertEqual((self.args.caddy_dir / "Caddyfile").read_text(encoding="utf-8"), old_global)
        self.assertEqual(json.loads(self.args.settings.read_text(encoding="utf-8")), self.settings)
        self.assertEqual((self.args.output_dir / "mihomo.yaml").read_text(encoding="utf-8"), outputs["mihomo.yaml"])
        restart.assert_not_called()
        self.mock_tls.assert_not_called()

    def test_ip_https_uses_public_acme_profile_and_ipv6_urls(self):
        site = sub.caddy_site(self.args, self.settings)
        self.assertIn("https://" + PUBLIC_IP + ":443 {", site)
        self.assertIn("issuer acme https://acme-v02.api.letsencrypt.org/directory", site)
        self.assertIn("profile shortlived", site)
        self.assertNotIn("tls internal", site)
        value = dict(self.settings, server="2606:4700:4700::1111", https_port=8443)
        with redirect_stdout(StringIO()) as captured:
            sub.print_urls(value)
        self.assertEqual(captured.getvalue().count("https://[2606:4700:4700::1111]:8443/sub/"), 4)

    def test_only_public_ip_is_accepted_for_subscription(self):
        for value in ("sub.example.com", "10.0.0.1", "127.0.0.1", "::1", "203.0.113.1", "224.0.0.1", "fe80::1%eth0", "https://" + PUBLIC_IP):
            with self.subTest(value=value), self.assertRaises(sub.SubscriptionError):
                sub.public_ip(value)
        self.assertEqual(sub.public_ip(PUBLIC_IP), PUBLIC_IP)
        self.assertEqual(sub.public_ip("[2606:4700:4700::1111]"), "2606:4700:4700::1111")

    def test_managed_sni_preserves_global_settings_and_is_removed_on_disable(self):
        original = "# custom\n{\n admin off\n http_port 80\n}\nimport /etc/caddy/sites/*.conf\n"
        updated = sub.caddy_ip_defaults(original, self.settings)
        self.assertIn("  default_sni " + PUBLIC_IP, updated)
        self.assertIn(" admin off\n http_port 80\n", updated)
        self.assertEqual(sub.caddy_ip_defaults(updated, self.settings), updated)
        self.assertEqual(sub.caddy_ip_defaults(updated, dict(self.settings, enabled=False)), original)
        changed = sub.caddy_ip_defaults(updated, dict(self.settings, server="1.1.1.1"))
        self.assertIn("default_sni 1.1.1.1", changed)
        self.assertNotIn("default_sni " + PUBLIC_IP, changed)

    def test_user_managed_sni_conflict_is_not_overwritten(self):
        with self.assertRaises(sub.SubscriptionError):
            sub.caddy_ip_defaults("{\n default_sni existing.example.com\n}\n", self.settings)

    def test_unready_certificate_restores_settings_routes_and_global_options(self):
        _, site = self.prepare_old_deployment()
        old_site = site.read_text(encoding="utf-8")
        main = self.args.caddy_dir / "Caddyfile"
        old_main = main.read_text(encoding="utf-8")
        self.mock_tls.side_effect = sub.SubscriptionError("HTTPS IP 证书未就绪")
        restart = Mock()
        with patch.object(sub.subprocess, "run"):
            with self.assertRaisesRegex(sub.SubscriptionError, "HTTPS IP 证书未就绪"):
                sub.apply_settings(self.args, dict(self.settings, token="b" * 64), restart)
        self.assertEqual(restart.call_count, 2)
        self.assertEqual(site.read_text(encoding="utf-8"), old_site)
        self.assertEqual(main.read_text(encoding="utf-8"), old_main)
        self.assertEqual(json.loads(self.args.settings.read_text(encoding="utf-8")), self.settings)

    def test_existing_domain_subscription_migrates_to_ip_without_touching_nodes(self):
        old = dict(self.settings, version=1, domain="sub.old.example")
        sub.atomic_write(self.args.settings, sub.json_text(old))
        site = self.args.caddy_dir / "sites" / "sing-box-subscription.conf"
        site.write_text("sub.old.example:443 { respond 404 }\n", encoding="utf-8")
        before = {path.name: path.read_bytes() for path in self.args.conf_dir.glob("*.json")}
        arguments = ["subscription.py", "--settings", str(self.args.settings), "--conf-dir", str(self.args.conf_dir),
                     "--output-dir", str(self.args.output_dir), "--caddy-dir", str(self.args.caddy_dir),
                     "setup", "--server", PUBLIC_IP]
        successful = subprocess.CompletedProcess([], 0, stdout="v2.11.9", stderr="")
        with patch.object(sys, "argv", arguments), patch.object(sub.subprocess, "run", return_value=successful), redirect_stdout(StringIO()) as output:
            self.assertEqual(sub.main(), 0)
        saved = json.loads(self.args.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], 2)
        self.assertNotIn("domain", saved)
        self.assertEqual(saved["token"], old["token"])
        self.assertNotIn("sub.old.example", site.read_text(encoding="utf-8"))
        self.assertEqual(output.getvalue().count("https://" + PUBLIC_IP + "/sub/"), 4)
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.args.conf_dir.glob("*.json")})

    def test_cancelling_certificate_wait_restores_previous_configuration(self):
        _, site = self.prepare_old_deployment()
        original_site = site.read_text(encoding="utf-8")
        caddyfile = self.args.caddy_dir / "Caddyfile"
        original_caddyfile = caddyfile.read_text(encoding="utf-8")
        changed = dict(self.settings, token="b" * 64)
        def cancel_wait(*args):
            self.assertEqual(json.loads(self.args.settings.read_text(encoding="utf-8")), self.settings)
            raise KeyboardInterrupt
        self.mock_tls.side_effect = cancel_wait
        restart = Mock()
        with patch.object(sub.subprocess, "run"), self.assertRaisesRegex(sub.SubscriptionError, "操作已取消"):
            sub.apply_settings(self.args, changed, restart)
        self.assertEqual(restart.call_count, 2)
        self.assertEqual(site.read_text(encoding="utf-8"), original_site)
        self.assertEqual(caddyfile.read_text(encoding="utf-8"), original_caddyfile)
        self.assertEqual(json.loads(self.args.settings.read_text(encoding="utf-8")), self.settings)

    def test_legacy_links_remain_readable_until_explicit_migration(self):
        with redirect_stdout(StringIO()) as output:
            sub.print_urls(dict(self.settings, version=1, domain="sub.old.example"))
        self.assertIn("sb sub setup", output.getvalue())
        self.assertEqual(output.getvalue().count("https://sub.old.example/sub/"), 4)

    def test_caddy_version_guard_rejects_older_builds(self):
        for version, accepted in (("v2.10.2", False), ("v2.11.0-beta.2", False), ("v2.11.1", True), ("v2.11.9 abc", True)):
            with self.subTest(version=version), patch.object(sub.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=version)):
                if accepted:
                    sub.require_caddy_version(self.args)
                else:
                    with self.assertRaises(sub.SubscriptionError):
                        sub.require_caddy_version(self.args)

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


class HTTPSVerificationTests(unittest.TestCase):
    def empty_context(self):
        context = Mock(spec=ssl.SSLContext)
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        context.get_ca_certs.return_value = []
        return context

    def empty_paths(self, capath=None):
        return SimpleNamespace(cafile=None, capath=capath, openssl_capath_env="SUBSCRIPTION_TEST_CA_DIR")

    def test_system_ca_file_is_explicitly_loaded_when_defaults_are_empty(self):
        context = self.empty_context()
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "ca-bundle.pem"
            bundle.write_text("fixture CA data", encoding="ascii")
            def load_bundle(**kwargs):
                self.assertEqual(kwargs, {"cafile": str(bundle)})
                context.get_ca_certs.return_value = [{"subject": "fixture"}]
            context.load_verify_locations.side_effect = load_bundle
            with patch.object(sub.ssl, "create_default_context", return_value=context), \
                 patch.object(sub.ssl, "get_default_verify_paths", return_value=self.empty_paths()), \
                 patch.object(sub, "SYSTEM_CA_BUNDLES", (str(bundle),)):
                self.assertIs(sub.create_subscription_context(), context)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_hashed_ca_directory_is_valid_even_before_lazy_certificates_load(self):
        context = self.empty_context()
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "01234567.0").write_text("lazy CA fixture", encoding="ascii")
            with patch.object(sub.ssl, "create_default_context", return_value=context), \
                 patch.object(sub.ssl, "get_default_verify_paths", return_value=self.empty_paths(directory)), \
                 patch.object(sub, "SYSTEM_CA_BUNDLES", ()):
                self.assertIs(sub.create_subscription_context(), context)
            context.load_verify_locations.assert_called_once_with(capath=directory)
            self.assertEqual(context.get_ca_certs(), [])

    def test_missing_ca_source_reports_paths_and_repair_command(self):
        context = self.empty_context()
        with patch.object(sub.ssl, "create_default_context", return_value=context), \
             patch.object(sub.ssl, "get_default_verify_paths", return_value=self.empty_paths()), \
             patch.object(sub, "SYSTEM_CA_BUNDLES", ()), \
             patch.dict(sub.os.environ, {}, clear=True):
            with self.assertRaisesRegex(sub.SubscriptionError, "update-ca-certificates"):
                sub.create_subscription_context()

    def test_ca_preflight_never_accepts_disabled_verification(self):
        context = self.empty_context()
        context.check_hostname = False
        with patch.object(sub.ssl, "create_default_context", return_value=context):
            with self.assertRaises(sub.SubscriptionError):
                sub.create_subscription_context()

    def test_disabling_certificate_or_ip_verification_is_rejected(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with patch.object(sub.socket, "create_connection") as connect:
            with self.assertRaises(sub.SubscriptionError):
                sub.wait_for_https({"server": PUBLIC_IP, "https_port": 443}, context=context)
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
