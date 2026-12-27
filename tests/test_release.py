"""Test the bootstrap trust chain without contacting a live release."""
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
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
        for filename in ("docs/subscription.md", "docs/hy2-hopping.md"):
            text = (ROOT / filename).read_text(encoding="utf8")
            commands = re.findall(r"^  wget -qO .*?/sing-box/([^/]+)/install.sh &&\n  printf .*? ([0-9a-f]{64}) ", text, re.M)
            self.assertTrue(commands, filename)
            self.assertEqual(set(commands), {(release.VERSION, digest)})
            self.assertNotIn("/main/install.sh", text)

    def quick_commands(self):
        readme = (ROOT / "README.md").read_text(encoding="utf8")
        self.assertNotIn("/main/install.sh", readme)
        upgrade, install = re.findall(r"^```bash\n(.*?)\n```$", readme, re.M | re.S)[:2]
        self.assertNotIn("\n", upgrade + install)
        return upgrade, install

    def test_readme_shortcuts_use_pinned_release_and_check_before_install(self):
        upgrade, install = self.quick_commands()
        self.assertEqual(upgrade, install[:-1] + " sb-install --upgrade-script --no-subscription)")
        self.assertIn('bash "$f" --upgrade-script --no-subscription\n)',
                      (ROOT / "docs/subscription.md").read_text(encoding="utf8"))
        url = f"https://raw.githubusercontent.com/hhzz317318-web/sing-box/{release.VERSION}/install.sh"
        digest = hashlib.sha256(self.files["install.sh"]).hexdigest()
        self.assertIn(url, install)
        self.assertIn(digest, install)
        self.assertLess(install.index("sha256sum"), install.index("bash -c"))

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("sha256sum"),
                         "Bash quick installation")
    def test_readme_install_refuses_bad_or_failed_downloads(self):
        upgrade, install = self.quick_commands()
        # Intercept the download and execution. Only the real SHA-256 checker runs.
        fixture = r"""
wget() { cat; return "$DOWNLOAD_EXIT"; }
bash() {
    echo "RUN_INSTALLER"
    [[ $1 == -c ]] || return 1
    if [[ $UPGRADE == 1 ]]; then
        [[ $# == 5 && $3 == sb-install && $4 == --upgrade-script && $5 == --no-subscription ]] || return 1
    else
        [[ $# == 2 ]] || return 1
    fi
    printf '%s\n' "$2"
}
"""
        payload = self.files["install.sh"]
        cases = ((payload, 0), (payload, 1), (payload + b"# modified\n", 0), (payload[:40], 0), (b"", 0))
        for mode, command in enumerate((install, upgrade)):
            for data, code in cases:
                with self.subTest(upgrade=mode, size=len(data), download_exit=code):
                    result = subprocess.run(["bash", "-c", fixture + command], input=data, capture_output=True,
                                            env=dict(os.environ, DOWNLOAD_EXIT=str(code), UPGRADE=str(mode)), timeout=10)
                    if data == payload and not code:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertTrue(result.stdout.endswith(b"RUN_INSTALLER\n" + payload))
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn(b"RUN_INSTALLER", result.stdout)

    def test_modified_sources_checker_or_version_are_refused(self):
        for name in ("src/release.py", "install.sh", "src/core.sh", "src/subscription.py", "src/upgrade.py"):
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
