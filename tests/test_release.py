"""Test the bootstrap trust chain without contacting a live release."""
import hashlib
import io
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "code.tar.gz"
        paths = [ROOT / "install.sh", ROOT / "sing-box.sh", *ROOT.glob("src/*.py"), *ROOT.glob("src/*.sh")]
        self.files = {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in paths}

    def package(self, extra=None):
        with tarfile.open(self.path, "w:gz") as archive:
            for name, content in self.files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
            if extra is not None:
                archive.addfile(extra)

    def test_bootstrap_and_published_instructions_pin_current_code(self):
        self.package()
        self.assertEqual(release.read_package(self.path, release.VERSION), self.files)
        installer = self.files["install.sh"]
        self.assertIn(("script_version=" + release.VERSION + "\n").encode(), installer)
        self.assertNotIn(b"releases/latest/download", installer)
        digest = hashlib.sha256(installer).hexdigest()
        for filename in ("README.md", "docs/subscription.md", "docs/hy2-hopping.md"):
            text = (ROOT / filename).read_text(encoding="utf8")
            commands = re.findall(r"^  wget -qO .*?/sing-box/([^/]+)/install.sh &&\n  printf .*? ([0-9a-f]{64}) ", text, re.M)
            self.assertTrue(commands, filename)
            self.assertEqual(set(commands), {(release.VERSION, digest)})
            self.assertNotIn("/main/install.sh", text)

    def test_modified_sources_checker_or_version_are_refused(self):
        for name in ("src/release.py", "install.sh", "src/core.sh", "src/subscription.py"):
            original = self.files[name]
            self.files[name] += b"\n# changed\n"
            self.package()
            with self.assertRaises(ValueError, msg=name):
                release.read_package(self.path, release.VERSION)
            self.files[name] = original
        self.package()
        with self.assertRaises(ValueError):
            release.read_package(self.path, "v9.99")

    def test_unsafe_members_are_rejected_before_writing(self):
        link = tarfile.TarInfo("src/other.sh")
        link.type = tarfile.SYMTYPE
        link.linkname = "/tmp/ignored"
        for entry in (link, tarfile.TarInfo("src/core.sh"), tarfile.TarInfo("../other.sh"),
                      tarfile.TarInfo("/etc/ufw/user.rules")):
            self.package(entry)
            with self.assertRaises(ValueError, msg=entry.name):
                release.read_package(self.path, release.VERSION)
