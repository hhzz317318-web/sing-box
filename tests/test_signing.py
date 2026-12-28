"""End-to-end package signature tests. All GitHub calls are in-memory fakes."""
import base64
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from signed_fixture import ROOT, configured_source, metadata, sign, tool
sys.path.insert(0, str(ROOT / "scripts"))
import release_tool as builder
import publish_release as publisher


class SigningPolicy(unittest.TestCase):
    def test_install_and_update_have_same_pinned_bootstrap(self):
        scripts = [(ROOT / name).read_text(encoding="utf8") for name in builder.KEY_FILES]
        helpers = [s.split("verify_signed_archive() {")[1].split("\n}")[0] for s in scripts]
        self.assertEqual(*helpers)
        self.assertEqual(*(s.split("\nrelease_pubkey=")[1].splitlines()[0] for s in scripts))
        self.assertLess(scripts[0].index('verify_signed_archive "$tmpsh"'), scripts[0].index('tar -xOzf "$tmpsh"'))
        self.assertLess(scripts[1].index('verify_signed_archive "$tmpfile"'), scripts[1].index('python3 -I -B "$verifier"'))

    def test_placeholder_or_malformed_key_never_accepted(self):
        for value in ("", "UNCONFIGURED", "RW" + "." * 54, "A" * 56, "RWA" + "A" * 53):
            with self.assertRaises(ValueError):
                builder.require_key(value)

    def test_publish_job_is_manual_and_has_no_signing_secret(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf8")
        self.assertIn("github.event_name == 'workflow_dispatch'", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("needs: test", workflow)
        self.assertIn("scripts/publish_release.py", workflow)
        self.assertNotIn("minisign -S", workflow)
        self.assertNotIn("gh release create", workflow)

    def test_missing_immutable_read_permission_fails_closed(self):
        with patch.dict("os.environ", {"IMMUTABILITY_READ_TOKEN": ""}), patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                publisher.check_settings()
            run.assert_not_called()


@unittest.skipUnless(shutil.which("minisign"), "Minisign CLI required")
class SignedRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        group = tempfile.TemporaryDirectory()
        cls.addClassCleanup(group.cleanup)
        cls.dir = Path(group.name)
        cls.source, secret = configured_source(cls.dir)
        cls.package = cls.dir / "package"
        cls.archive = cls.package / builder.ARCHIVE
        tool(cls.source, "pack", cls.package)
        cls.signature = sign(cls.archive, secret).read_bytes()
        cls.version = builder.release.VERSION

    def test_rebuild_matches_offline_signature_and_excludes_handoff(self):
        rebuilt = self.dir / "rebuilt"
        tool(self.source, "pack", rebuilt)
        self.assertEqual((rebuilt / builder.ARCHIVE).read_bytes(), self.archive.read_bytes())
        tool(self.source, "verify", self.package)
        with patch.object(builder, "ROOT", self.source):
            self.assertNotIn("docs/subscription-handoff.md", builder.sources())
            self.assertNotIn(b"subscription-handoff", builder.sources()["README.md"])

    def test_missing_signature_and_corrupt_bytes_fail_verification(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / builder.ARCHIVE
            shutil.copy2(self.archive, path)
            shutil.copy2(str(self.archive) + ".sha256", str(path) + ".sha256")
            self.assertNotEqual(tool(self.source, "verify", d, check=False).returncode, 0)
            Path(str(path) + ".minisig").write_bytes(self.signature)
            path.write_bytes(path.read_bytes() + b"inert extra bytes")
            Path(str(path) + ".sha256").write_bytes((builder.digest(path.read_bytes()) + "  code.tar.gz\n").encode())
            self.assertNotEqual(tool(self.source, "verify", d, check=False).returncode, 0)

    def test_downgrade_bad_versions_and_nonimmutable_metadata_rejected(self):
        path = self.dir / "meta.json"
        valid = metadata(self.version, self.archive)
        path.write_text(json.dumps(valid))
        verify = builder.release.verify_download
        verify(self.archive, self.version, path)
        for version in ("v1.29", "v1.30-rc1", "v1.030", "../v1.30", "v1.29.0"):
            with self.assertRaises(ValueError):
                verify(self.archive, version, "--offline")
        for edit in (dict(immutable=False), dict(immutable=1), dict(immutable=None), dict(prerelease=True),
                     dict(draft=True), dict(tag_name="v9.9"), dict(assets=valid["assets"][:-1]),
                     dict(assets=valid["assets"] * 2),
                     dict(assets=[dict(a, digest="sha256:" + "0" * 64) for a in valid["assets"]])):
            path.write_text(json.dumps(dict(valid, **edit)))
            with self.assertRaises(ValueError):
                verify(self.archive, self.version, path)

    def test_draft_gate_and_immutable_release_confirmation(self):
        sha = "a" * 40
        for mode in ("bad_signature", "disabled", "tag_exists", "disabled_after", "wrong_upload",
                     "missing_lock", "wrong_tag", "success"):
            calls = []
            def fake(*args, admin=False):
                calls.append(args)
                if args[:2] == ("release", "create"):
                    self.assertIn("--draft", args)
                    return b""
                if args[:2] == ("release", "view"):
                    return b"42\n"
                self.assertEqual(args[0], "api")
                if args[1].endswith("/immutable-releases"):
                    self.assertTrue(admin)
                    enabled = mode != "disabled" and not (mode == "disabled_after" and calls.count(args) == 2)
                    return json.dumps(dict(enabled=enabled)).encode()
                if "/matching-refs/" in args[1]:
                    return json.dumps([{"ref": "refs/tags/" + self.version}] if mode == "tag_exists" else []).encode()
                if "/git/ref/" in args[1]:
                    return json.dumps({"object": {"sha": sha if mode != "wrong_tag" else "c" * 40}}).encode()
                self.assertTrue(args[1].endswith("/releases/42"))
                info = metadata(self.version, self.archive)
                if mode == "wrong_upload":
                    info["assets"][-1]["digest"] = "sha256:" + "f" * 64
                info.update(draft="PATCH" not in args, immutable=mode != "missing_lock", target_commitish=sha)
                return json.dumps(info).encode()

            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(builder, "ROOT", self.source), \
                    patch.object(builder.release, "__file__", str(self.source / "src/release.py")), \
                    patch.object(publisher, "gh", side_effect=fake), contextlib.redirect_stdout(io.StringIO()):
                sig = base64.b64encode(b"invalid" if mode == "bad_signature" else self.signature)
                if mode == "success":
                    publisher.publish(Path(tmp), sig, sha)
                else:
                    with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                        publisher.publish(Path(tmp), sig, sha)
                self.assertEqual(any("PATCH" in c for c in calls), mode in ("success", "missing_lock", "wrong_tag"))
                if mode in ("bad_signature", "disabled", "tag_exists"):
                    self.assertFalse(any(c[:2] == ("release", "create") for c in calls))
                if mode == "bad_signature":
                    self.assertFalse(calls)
