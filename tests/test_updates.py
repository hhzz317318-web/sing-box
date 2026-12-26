"""Exercise real staged filesystem updates with fake programs/services; no network."""
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]


def program(version):
    return ("#!/bin/bash\n"
            "if [[ $1 == version ]]; then echo " + version + "; exit 0; fi\n"
            "[[ ! $TEST_FAIL_CONFIG ]]\n").encode()


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "Linux filesystem/service integration")
class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="update-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("bin", "conf", "sh", "caddy", "work"):
            (self.root / name).mkdir()
        for name in ("sing-box", "caddy"):
            path = self.root / "bin" / name
            path.write_bytes(program("old"))
            path.chmod(0o755)
        (self.root / "config.json").write_text("{}")
        (self.root / "conf/node.json").write_text('{"uuid":"existing-node","password":"existing-password","listen_port":23456,"private_key":"keep-key"}')
        (self.root / "bin/tls.key").write_text("existing private certificate key")
        (self.root / "hy2-hopping").mkdir()
        (self.root / "hy2-hopping/state.json").write_text('{"version":1,"applied":true,"nodes":{"node.json:0":{"file":"node.json","index":0,"port":23456,"start":42000,"end":44999,"enabled":true}}}')
        (self.root / "sh/operator-note").write_text("keep local script file")
        (self.root / "caddy/Caddyfile").write_text("existing Caddy configuration")
        self.node_files = {path: path.read_bytes() for path in (
            self.root / "config.json", self.root / "conf/node.json", self.root / "bin/tls.key",
            self.root / "caddy/Caddyfile", self.root / "hy2-hopping/state.json")}
        self.archive = self.root / "package.tar.gz"
        self.checksum = self.root / "checksum"

    def tearDown(self):
        for path, data in self.node_files.items():
            self.assertEqual(path.read_bytes(), data, "Node configuration/key must not change")

    def package(self, kind="core", version="new"):
        if kind == "sh":
            with tarfile.open(self.archive, "w:gz") as bundle:
                for name in ("install.sh", "sing-box.sh", "src", "LICENSE", "README.md", "docs"):
                    bundle.add(REPO / name, arcname=name)
        else:
            name = "sing-box-9.99/sing-box" if kind == "core" else "caddy"
            data = program(version)
            with tarfile.open(self.archive, "w:gz") as bundle:
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode = len(data), 0o755
                bundle.addfile(entry, io.BytesIO(data))
        self.checksum.write_text(hashlib.sha256(self.archive.read_bytes()).hexdigest() + "  code.tar.gz\n")

    def run_update(self, body, **options):
        environment = dict(os.environ, TEST_ARCHIVE=str(self.archive), TEST_CHECKSUM=str(self.checksum), **options)
        script = '''
is_core=sing-box
is_core_name=sing-box
is_core_dir=$1
is_core_bin=$1/bin/sing-box
is_conf_dir=$1/conf
is_config_json=$1/config.json
is_sh_dir=$1/sh
is_sh_repo=test/fork
is_sh_ver=v1.23
is_core_ver=1.0
is_core_repo=test/core
is_caddy=1
is_caddy_bin=$1/bin/caddy
is_caddyfile=$1/caddy/Caddyfile
is_caddy_ver=v1.0
is_caddy_repo=test/caddy
is_arch=amd64
is_systemd=1
source "$2/src/core.sh"
source "$2/src/download.sh"
load() { :; }
msg() { printf '%s\\n' "$*"; }
warn() { printf '%s\\n' "$*" >&2; }
_green() { printf '%s' "$*"; }
download_file() { cp -- "$TEST_ARCHIVE" "$tmpfile"; }
_wget() { cat "$TEST_CHECKSUM"; }
sleep() { :; }
systemctl() {
    local binary=$is_core_bin
    [[ ${@: -1} == caddy ]] && binary=$is_caddy_bin
    printf 'SERVICE %s %s\\n' "$1" "$("$binary" version)"
    [[ ! ( $TEST_FAIL_START && $("$binary" version) == new ) ]]
}
''' + body
        return subprocess.run(["bash", "-c", script, "test", str(self.root), str(REPO)],
                              capture_output=True, text=True, encoding="utf-8", timeout=30, env=environment)

    def test_bad_archive_cannot_replace_existing_program(self):
        self.archive.write_bytes(b"not a tar archive")
        result = self.run_update("update core v9.99")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("old"))
        self.assertNotIn("更新成功", result.stdout)

    def test_extraction_failure_is_not_reported_as_success(self):
        self.package()
        result = self.run_update('''
tar() { [[ $1 != xzf ]] || return 2; command tar "$@"; }
update core v9.99
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("old"))
        self.assertNotIn("更新成功", result.stdout)

    def test_incompatible_config_keeps_old_program(self):
        self.package()
        result = self.run_update("update core v9.99", TEST_FAIL_CONFIG="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("old"))
        self.assertNotIn("SERVICE", result.stdout)

    def test_failed_new_service_restores_and_restarts_old_program(self):
        self.package()
        result = self.run_update("update core v9.99", TEST_FAIL_START="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("old"))
        self.assertIn("SERVICE restart new", result.stdout)
        self.assertIn("SERVICE restart old", result.stdout)
        self.assertNotIn("更新成功", result.stdout)

    def test_success_is_reported_only_after_service_health_check(self):
        self.package()
        result = self.run_update('update core v9.99; result=$?; echo "BACKUP=$is_download_backup"; exit "$result"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("new"))
        self.assertLess(result.stdout.index("SERVICE is-active new"), result.stdout.index("更新成功"))
        backup = next(line[7:] for line in result.stdout.splitlines() if line.startswith("BACKUP="))
        self.assertEqual(Path(backup).read_bytes(), program("old"))

    def test_caddy_start_failure_restores_old_binary_and_config(self):
        self.package("caddy")
        result = self.run_update("update caddy v9.99", TEST_FAIL_START="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/caddy").read_bytes(), program("old"))
        self.assertIn("SERVICE restart old", result.stdout)

    def test_script_update_preserves_operator_files_and_nodes(self):
        self.package("sh")
        result = self.run_update("update sh v9.99")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "sh/src/subscription.py").read_bytes(), (REPO / "src/subscription.py").read_bytes())
        self.assertEqual((self.root / "sh/operator-note").read_text(), "keep local script file")
        self.assertNotIn("SERVICE", result.stdout)

    def test_wrong_script_checksum_preserves_existing_script(self):
        self.package("sh")
        self.checksum.write_text("0" * 64)
        result = self.run_update("update sh v9.99")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "sh/operator-note").read_text(), "keep local script file")
        self.assertFalse((self.root / "sh/src").exists())

    def test_install_upgrade_preserves_existing_node_configuration(self):
        installer = (REPO / "install.sh").read_text(encoding="utf-8")
        main = installer[installer.index("main() {"):installer.index("# start.")]
        body = '''
upgrade_script=1
local_install=1
subscription_auto=0
unset is_core_ver is_core_file
is_pkg_ok=$is_core_dir/package-ok
tmpdir=$is_core_dir/work
pass_args() { :; }
install_pkg() { touch "$is_pkg_ok"; }
exit_and_del_tmpdir() { [[ $1 == ok ]] && exit 0; exit 1; }
cd "$2" || exit 1
''' + main + '\nmain --upgrade-script --no-subscription\n'
        result = self.run_update(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "sh/src/subscription.py").read_bytes(), (REPO / "src/subscription.py").read_bytes())
        self.assertEqual((self.root / "sh/operator-note").read_text(), "keep local script file")


if __name__ == "__main__":
    unittest.main()
