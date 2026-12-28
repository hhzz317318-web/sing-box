"""Exercise real staged filesystem updates with fake programs/services; no network."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tarfile
import tempfile
import unittest
import sys
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
import release
import hy2_hopping
import signed_fixture


def program(version):
    return ("#!/bin/bash\n"
            "if [[ $1 == version ]]; then echo " + version + "; exit 0; fi\n"
            "[[ ! $TEST_FAIL_CONFIG ]]\n").encode()


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "Linux filesystem/service integration")
class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        group = tempfile.TemporaryDirectory(prefix="ephemeral-signing-")
        cls.addClassCleanup(group.cleanup)
        cls.source, cls.secret = signed_fixture.configured_source(Path(group.name))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="update-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "sing-box"
        self.root.mkdir()
        for name in ("bin", "conf", "sh", "caddy", "work"):
            (self.root / name).mkdir()
        for name in ("sing-box", "caddy"):
            path = self.root / "bin" / name
            path.write_bytes(program("old"))
            path.chmod(0o755)
        (self.root / "config.json").write_text("{}")
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.udp.close)
        self.udp.bind(("0.0.0.0", 0))
        port = self.udp.getsockname()[1]
        node = dict(type="hysteria2", listen="0.0.0.0", listen_port=port,
                    users=[dict(uuid="existing-node", password="existing-password")], private_key="keep-key")
        (self.root / "conf/node.json").write_text(json.dumps({"inbounds": [node]}))
        (self.root / "bin/tls.key").write_text("existing private certificate key")
        (self.root / "hy2-hopping").mkdir()
        state = dict(version=1, applied=True, nodes={"node.json:0": dict(file="node.json", index=0, port=port,
                                                                       start=20000, end=22999, enabled=True)})
        (self.root / "hy2-hopping/state.json").write_text(json.dumps(state))
        # Private command fixtures: no requests to the host service manager or firewall.
        self.tools = self.root / "tools"
        self.tools.mkdir()
        for name, command in {
            "systemctl": """
if [ -z "$TEST_CORE" ]; then
    test "$*" = "is-active --quiet sing-box"
    exit $?
fi
case "$*" in "is-active --quiet sing-box"|"restart sing-box") ;; *) exit 1;; esac
case "$("$TEST_BINARY" version)" in "sing-box version 9.99") v=new;; *) v=old;; esac
echo "$1 $v" >> "$TEST_HISTORY"
if [ "$1" = restart ] && [ -n "$TEST_FAIL_START" ] && [ "$v" = new ]; then exit 1; fi
exit 0
""",
            "ufw": 'test "$*" = status && echo "Status: active"',
            "iptables": "case \"$*\" in '-t nat -C PREROUTING '*) exit 0;; '-t nat -S PREROUTING') echo '"
                        + hy2_hopping.nat_rules(state)[0] + "';; *) exit 1;; esac",
        }.items():
            tool = self.tools / name
            tool.write_text("#!/bin/sh\n" + command + "\n")
            tool.chmod(0o755)
        (self.root / "sh/operator-note").write_text("keep local script file")
        (self.root / "caddy/Caddyfile").write_text("existing Caddy configuration")
        self.node_files = {path: path.read_bytes() for path in (
            self.root / "config.json", self.root / "conf/node.json", self.root / "bin/tls.key",
            self.root / "caddy/Caddyfile", self.root / "hy2-hopping/state.json")}
        self.archive = self.root / "code.tar.gz"
        self.checksum = self.root / "code.tar.gz.sha256"
        self.metadata = self.root / "release.json"
        for name in ("user.rules", "before.rules", "before6.rules", "user6.rules"):
            path = self.root.parent / "ufw" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text("unchanged sentinel " + name)
            self.node_files[path] = path.read_bytes()
        settings = self.root / "subscription/settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps(dict(version=2, server="1.1.1.1", enabled=False,
                                             token="a" * 64, https_port=443)))
        self.node_files[settings] = settings.read_bytes()

    def tearDown(self):
        for path, data in self.node_files.items():
            self.assertEqual(path.read_bytes(), data, "Node configuration/key must not change")

    def package(self, kind="core", version="new", tamper=False):
        if kind == "sh":
            with tarfile.open(self.archive, "w:gz") as bundle:
                for name in ("install.sh", "sing-box.sh", "src", "LICENSE", "README.md", "docs"):
                    def filtered(entry):
                        if "__pycache__" in entry.name:
                            return None
                        if tamper and entry.name == "src/core.sh":
                            entry.size -= 1
                        return entry
                    bundle.add(self.source / name, arcname=name, filter=filtered)
        else:
            name = "sing-box-9.99/sing-box" if kind == "core" else "caddy"
            data = program("sing-box version 9.99" if kind == "core" and version == "new" else version)
            with tarfile.open(self.archive, "w:gz") as bundle:
                entry = tarfile.TarInfo(name)
                entry.size, entry.mode = len(data), 0o755
                bundle.addfile(entry, io.BytesIO(data))
        self.checksum.write_text(hashlib.sha256(self.archive.read_bytes()).hexdigest() + "  code.tar.gz\n")

        if kind == "sh":
            signed_fixture.sign(self.archive, self.secret)
            self.metadata.write_text(json.dumps(signed_fixture.metadata(release.VERSION, self.archive)))
            return
        filename = {"core": "sing-box-9.99-linux-amd64.tar.gz",
                    "caddy": "caddy_9.99_linux_amd64.tar.gz"}[kind]
        self.metadata.write_text(json.dumps({"tag_name": "v9.99", "draft": False,
            "assets": [{"name": filename, "digest": "sha256:" + hashlib.sha256(self.archive.read_bytes()).hexdigest()}]}))

    def run_update(self, body, **options):
        history = self.root / "history"
        environment = dict(os.environ, TEST_CORE="1" if "update core" in body else "",
                           TEST_BINARY=str(self.root / "bin/sing-box"), TEST_HISTORY=str(history),
                           TEST_ARCHIVE=str(self.archive), TEST_CHECKSUM=str(self.checksum),
                           TEST_METADATA=str(self.metadata), PATH=str(self.tools) + os.pathsep + os.environ["PATH"],
                           **options)
        if "update sh" in body or "upgrade_script=1" in body:
            # The test process owns the real UDP socket checked via /proc.
            binary = self.root / "bin/sing-box"
            binary.unlink()
            binary.symlink_to(sys.executable)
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
_wget() {
    if [[ $* == *"code.tar.gz.minisig -O "* ]]; then cp "$TEST_ARCHIVE.minisig" "${@: -1}"
    elif [[ $* == *"code.tar.gz.sha256 -O "* ]]; then cp "$TEST_CHECKSUM" "${@: -1}"
    elif [[ $* == *" -O "* ]]; then cp "$TEST_METADATA" "${@: -1}"
    elif [[ $BAD_METADATA ]]; then echo "$BAD_METADATA"
    else cat "$TEST_METADATA"
    fi
}
# In this shell fixture the Python test process owns the UDP socket. Keep
# the real /proc probe, substituting only the owner for the shell doubles.
python3() {
    if [[ $4 != switch-core ]]; then command python3 "$@"; return; fi
    shift 2
    command python3 -I -B -c '
import sys, runpy
from pathlib import Path
from unittest.mock import patch
sys.argv = sys.argv[1:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
import upgrade
probe = upgrade.core_listeners
with patch.object(upgrade, "core_listeners", lambda binary: probe(Path(sys.executable))):
    runpy.run_path(sys.argv[0], run_name="__main__")
' "$@"
}
sleep() { :; }
systemctl() {
    local binary=$is_core_bin
    [[ ${@: -1} == caddy ]] && binary=$is_caddy_bin
    printf 'SERVICE %s %s\\n' "$1" "$("$binary" version)"
    [[ ! ( $TEST_FAIL_START && $("$binary" version) == new ) ]]
}
''' + body
        return subprocess.run(["bash", "-c", script, "test", str(self.root), str(self.source)],
                              capture_output=True, text=True, encoding="utf-8", timeout=30, env=environment)

    def service_history(self):
        return (self.root / "history").read_text().splitlines()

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
        self.assertIn("现有配置检查未通过", result.stderr)
        self.assertEqual(self.service_history(), ["is-active old"])

    def test_core_rejects_wrong_version_before_restart(self):
        self.package(version="sing-box version 1.0")
        result = self.run_update("update core v9.99")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("版本不一致", result.stderr)
        self.assertEqual(self.service_history(), ["is-active old"])
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("old"))

    def test_failed_new_service_restores_and_restarts_old_program(self):
        self.package()
        result = self.run_update("update core v9.99", TEST_FAIL_START="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("old"))
        self.assertEqual(self.service_history(), ["is-active old", "restart new", "restart old", "is-active old"])
        self.assertIn("已回滚到原版本，复检通过", result.stderr)
        self.assertNotIn("更新成功", result.stdout)

    def test_success_is_reported_only_after_service_health_check(self):
        self.package()
        result = self.run_update('update core; result=$?; echo "BACKUP=$is_download_backup"; exit "$result"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "bin/sing-box").read_bytes(), program("sing-box version 9.99"))
        self.assertEqual(self.service_history(), ["is-active old", "restart new", "is-active new"])
        self.assertIn("内核升级健康门通过", result.stderr)
        self.assertIn("订阅未开启", result.stderr)
        self.assertIn("更新成功", result.stdout)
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
        result = self.run_update(f"update sh {release.VERSION}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "sh/src/subscription.py").read_bytes(), (REPO / "src/subscription.py").read_bytes())
        self.assertEqual((self.root / "sh/operator-note").read_text(), "keep local script file")
        self.assertNotIn("SERVICE", result.stdout)

    def test_installed_updater_follows_a_signed_new_version(self):
        old_version = release.VERSION
        major, minor = old_version.split(".")
        new_version = major + "." + str(int(minor) + 1)
        candidate = self.root / "next"
        shutil.copytree(self.source, candidate)
        for name in ("install.sh", "sing-box.sh", "src/release.py"):
            path = candidate / name
            path.write_bytes(path.read_bytes().replace(old_version.encode(), new_version.encode()))
        signed_fixture.tool(candidate, "refresh")
        signed_fixture.tool(candidate, "pack", self.root)
        signed_fixture.sign(self.archive, self.secret)
        self.metadata.write_text(json.dumps(signed_fixture.metadata(new_version, self.archive)))
        result = self.run_update(f"is_sh_ver={old_version}\nupdate sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("升级健康门通过", result.stderr)
        self.assertIn(new_version, (self.root / "sh/sing-box.sh").read_text())
        self.assertEqual((self.root / "sh/src/release.py").read_bytes(), (candidate / "src/release.py").read_bytes())

    def test_update_sh_returns_failure_after_automatic_health_rollback(self):
        self.package("sh")
        target = self.root / "sh"
        inode = target.stat().st_ino
        (self.tools / "systemctl").write_text(f'#!/bin/sh\ntest ! -f "{target}/sing-box.sh"\n')
        result = self.run_update(f"update sh {release.VERSION}")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("复检通过", result.stderr)
        self.assertNotIn("更新成功", result.stdout)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual((target / "operator-note").read_text(), "keep local script file")
        self.assertFalse((target / "sing-box.sh").exists())

    def test_atomic_script_switch_keeps_original_after_copy_or_exchange_failure(self):
        target = self.root / "sh"
        old = (target / "operator-note").read_bytes()
        original_inode = target.stat().st_ino
        for stage in ("copytree", "exchange_dirs"):
            with patch.object(shutil if stage == "copytree" else release, stage, side_effect=OSError("simulated")):
                with self.assertRaises(OSError):
                    release.switch_scripts(REPO, target)
            self.assertEqual(target.stat().st_ino, original_inode)
            self.assertEqual((target / "operator-note").read_bytes(), old)
            self.assertFalse((target / "src").exists())
            self.assertFalse(list(self.root.glob("sh-backup-*")))

    def test_post_switch_check_failure_rolls_back_whole_directory(self):
        target = self.root / "sh"
        inode = target.stat().st_ino
        with patch.object(release, "check_copy", side_effect=[None, ValueError("damaged")]) as verify:
            with self.assertRaises(ValueError):
                release.switch_scripts(REPO, target)
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual({p.name for p in target.iterdir()}, {"operator-note"})
        self.assertFalse(list(self.root.glob("sh-backup-*")))

    def test_script_upgrade_never_follows_operator_symlinks(self):
        (self.root / "sh/src").symlink_to(self.root / "conf", target_is_directory=True)
        self.package("sh")
        result = self.run_update(f"update sh {release.VERSION}")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([p.name for p in (self.root / "conf").iterdir()], ["node.json"])
        self.assertTrue((self.root / "sh/src").is_symlink())

    def test_backups_reports_legacy_and_current_files_without_deleting(self):
        self.package("sh")
        result = self.run_update(f"update sh {release.VERSION}")
        self.assertEqual(result.returncode, 0, result.stderr)
        backup, = self.root.glob("sh-backup-*")
        self.assertEqual({p.name for p in backup.iterdir()}, {"operator-note"})
        self.assertTrue(os.access(self.root / "sh/sing-box.sh", os.X_OK))
        (self.root / ".sh-previous.123").mkdir()
        (self.root / ".sh-previous.123" / "old").write_text("old")
        (self.root / "bin/.program-previous.123").write_bytes(b"x" * 1048576)
        (self.root / "bin/.program-previous.link").symlink_to(self.root / "config.json")
        orig = {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.run_update('is_sh_dir=$2; main backups')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4 份备份", result.stdout)
        self.assertIn("upgrade-data-", result.stdout)
        self.assertIn("1.00 MiB", result.stdout)
        self.assertNotIn("previous.link", result.stdout)
        self.assertEqual(orig, {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_signature_failures_stop_before_upgrade(self):
        self.package("sh")
        signature = Path(str(self.archive) + ".minisig")
        valid = signature.read_bytes()
        inode = (self.root / "sh").stat().st_ino
        for case in ("missing", "invalid", "other_key", "changed_bytes", "unlocked", "wrong_tag"):
            with self.subTest(case=case):
                signature.write_bytes(valid)
                original = self.archive.read_bytes()
                if case == "missing":
                    signature.unlink()
                elif case == "invalid":
                    signature.write_bytes(b"bad signature")
                elif case == "other_key":
                    signed_fixture.sign(self.archive, signed_fixture.keypair(self.root, "other")[1])
                elif case == "changed_bytes":
                    self.archive.write_bytes(original + b"tamper")
                self.checksum.write_text(hashlib.sha256(self.archive.read_bytes()).hexdigest() + "  code.tar.gz\\n")
                if signature.exists():
                    metadata = signed_fixture.metadata(release.VERSION, self.archive)
                    if case == "unlocked":
                        metadata["immutable"] = False
                    if case == "wrong_tag":
                        metadata["tag_name"] = "v1.29"
                    self.metadata.write_text(json.dumps(metadata))
                result = self.run_update(f"update sh {release.VERSION}")
                self.assertNotEqual(result.returncode, 0, case)
                self.assertNotIn("升级预检", result.stderr)
                self.assertEqual((self.root / "sh").stat().st_ino, inode)
                self.assertFalse(list(self.root.glob("upgrade-data-*")))
                self.archive.write_bytes(original)

    def test_wrong_script_checksum_preserves_existing_script(self):
        self.package("sh")
        self.checksum.write_text("0" * 64)
        result = self.run_update(f"update sh {release.VERSION}")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "sh/operator-note").read_text(), "keep local script file")
        self.assertFalse((self.root / "sh/src").exists())

    def test_rejects_unverified_programs_before_execution(self):
        for kind in ("core", "caddy"):
            self.package(kind)
            for mode in ("wrong", "missing", "different_name", "duplicate"):
                metadata = json.loads(self.metadata.read_text())
                if mode == "wrong":
                    metadata["assets"][0]["digest"] = "sha256:" + "0" * 64
                elif mode == "missing":
                    metadata["assets"][0]["digest"] = None
                elif mode == "different_name":
                    metadata["assets"][0]["name"] += ".bak"
                else:
                    metadata["assets"] *= 2
                result = self.run_update("update " + kind + " v9.99", BAD_METADATA=json.dumps(metadata))
                self.assertNotEqual(result.returncode, 0, (mode, result.stdout))
                self.assertNotIn("SERVICE", result.stdout)
                self.assertIn("SHA256", result.stderr)
            for name in ("sing-box", "caddy"):
                self.assertEqual((self.root / "bin" / name).read_bytes(), program("old"))

    def test_changed_script_is_rejected_even_with_matching_release_checksums(self):
        self.package("sh", tamper=True)
        result = self.run_update(f"update sh {release.VERSION}")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SERVICE", result.stdout)
        self.assertFalse((self.root / "sh/src").exists())

    def test_downloaded_installer_uses_tag_and_preserves_firewall_and_nodes(self):
        self.package("sh")
        installer = (self.source / "install.sh").read_text(encoding="utf-8")
        functions = installer[installer.index("stage_scripts() {"):installer.index("# get server ip")]
        pins = "\n".join(line for line in installer.splitlines() if line.startswith(("script_version=", "verifier_sha256=", "release_pubkey=")))
        body = '''
upgrade_script=1
unset local_install is_core_ver is_core_file
subscription_auto=0
is_pkg_ok=$is_core_dir/package-ok
tmpdir=$is_core_dir/work
tmpsh=$tmpdir/tmpsh
pass_args() { :; }
install_pkg() { touch "$is_pkg_ok"; }
_wget() {
    echo "$*" >>"$is_core_dir/requests"
    case "$*" in
        *"code.tar.gz.minisig -O "*) cp "$TEST_ARCHIVE.minisig" "${@: -1}" ;;
        *"code.tar.gz.sha256 -O "*) cp "$TEST_CHECKSUM" "${@: -1}" ;;
        *"api.github.com/"*) cp "$TEST_METADATA" "${@: -1}" ;;
        *) cp "$TEST_ARCHIVE" "${@: -1}" ;;
    esac
}
ufw() { touch "$is_core_dir/firewall-called"; exit 1; }
''' + pins + "\n" + functions + installer[installer.index("exit_and_del_tmpdir() {"):installer.index("# start.")] + '\nmain --upgrade-script --no-subscription\n'
        result = self.run_update(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = (self.root / "requests").read_text().splitlines()
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(f"/releases/download/{release.VERSION}/code.tar.gz" in call for call in calls[:3]))
        self.assertIn(f"/releases/tags/{release.VERSION}", calls[3])
        self.assertFalse((self.root / "firewall-called").exists())
        self.assertEqual((self.root / "sh/src/release.py").read_bytes(), (self.source / "src/release.py").read_bytes())
        self.assertTrue(list(self.root.glob("sh-backup-*")))

    def test_default_binaries_use_pins_without_network_metadata(self):
        result = self.run_update('''
_wget() { echo "NETWORK" >&2; return 1; }
for arch in amd64 arm64; do
    asset_digest SagerNet/sing-box "$core_release" "sing-box-${core_release:1}-linux-$arch.tar.gz" || exit 2
    asset_digest caddyserver/caddy "$caddy_release" "caddy_${caddy_release:1}_linux_$arch.tar.gz" || exit 3
    asset_digest jqlang/jq "$jq_release" "jq-linux-$arch" || exit 4
done
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        hashes = result.stdout.splitlines()
        self.assertEqual(len(set(hashes)), 6)
        self.assertTrue(all(len(x) == 64 for x in hashes))
        self.assertNotIn("NETWORK", result.stderr)

    def test_invalid_jq_or_core_never_becomes_installable(self):
        installer = (self.source / "install.sh").read_text(encoding="utf-8")
        for kind in ("jq", "core"):
            result = self.run_update(installer[installer.index("install_binary() ("):installer.index("# get server ip")] + '''
tmpdir=$is_core_dir/work
mkdir -p "$tmpdir/staged/src"
cp "$2/src/download.sh" "$tmpdir/staged/src/"
tmpjq=$tmpdir/tmpjq
tmpcore=$tmpdir/tmpcore
is_core_ok=$tmpdir/core-ok
is_jq_ok=$tmpdir/jq-ok
is_core_repo=SagerNet/sing-box
unset is_core_ver
_wget() { echo invalid >"${@: -1}"; }
install_binary ''' + kind)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SHA256", result.stderr)
            self.assertFalse((self.root / "work" / (kind + "-ok")).exists())

    def test_install_upgrade_preserves_existing_node_configuration(self):
        self.package("sh")
        installer = (self.source / "install.sh").read_text(encoding="utf-8")
        main = (installer[installer.index("stage_scripts() {"):installer.index("# get server ip")] +
                installer[installer.index("exit_and_del_tmpdir() {"):installer.index("# start.")])
        body = '''
upgrade_script=1
subscription_auto=0
unset is_core_ver is_core_file
is_pkg_ok=$is_core_dir/package-ok
tmpdir=$is_core_dir/work
tmpsh=$tmpdir/tmpsh
pass_args() { local_install=1; }
install_pkg() { touch "$is_pkg_ok"; }
cd "$1" || exit 1
''' + "\n".join(line for line in installer.splitlines() if line.startswith(
            ("script_version=", "verifier_sha256=", "release_pubkey="))) + "\n" + main + '\nmain --upgrade-script --no-subscription\n'
        result = self.run_update(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "sh/src/subscription.py").read_bytes(), (REPO / "src/subscription.py").read_bytes())
        self.assertEqual((self.root / "sh/operator-note").read_text(), "keep local script file")


if __name__ == "__main__":
    unittest.main()
