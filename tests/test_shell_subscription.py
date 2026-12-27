"""Linux shell integration with deterministic IP lookups; no external requests."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from fixtures import PUBLIC_IP


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "Linux Bash integration")
class ShellSubscriptionTests(unittest.TestCase):
    def run_shell(self, body):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            script = '''
is_core_dir=$3
is_sh_dir=$2
is_conf_dir=$3/conf
is_caddy_dir=$3/caddy
source "$1"
sub_python=$4
mkdir -p "$is_core_dir/subscription"
subscription_run() { "$sub_python" "$is_sh_dir/src/subscription.py" "$@"; }
''' + body
            return subprocess.run(["bash", "-c", script, "test", str(repo / "src/subscription.sh"),
                                   str(repo), directory, sys.executable], capture_output=True, text=True,
                                  encoding="utf-8", timeout=20)

    def test_detection_rejects_private_ipv4_then_uses_public_ipv6(self):
        result = self.run_shell('''
wget() {
    if [[ $1 == -4 ]]; then
        [[ $* == *cdn-cgi/trace* ]] && echo 'ip=10.0.0.1' || echo '10.0.0.1'
    else
        echo 'ip=2606:4700:4700::1111'
    fi
}
subscription_detect_ip
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "2606:4700:4700::1111")

    def test_setup_without_arguments_detects_ip_without_domain_prompt(self):
        result = self.run_shell('''
subscription_python() { return 0; }
wget() { echo 'ip=''' + PUBLIC_IP + ''''; }
is_caddy=1
is_systemd=1
systemctl() { echo root; }
subscription_run() {
    case $1 in
    check-caddy) return 0 ;;
    setup) printf '%s\\n' "$@" ;;
    *) "$sub_python" "$is_sh_dir/src/subscription.py" "$@" ;;
    esac
}
subscription_setup
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--server\n" + PUBLIC_IP + "\n", result.stdout)
        self.assertNotIn("--domain", result.stdout)

    @unittest.skipUnless(Path("/etc/ssl/certs/ca-certificates.crt").is_file(), "Debian/Ubuntu CA bundle")
    def test_dependency_check_recovers_from_wrong_python_default_ca_paths(self):
        result = self.run_shell('''
mkdir -p "$is_core_dir/empty-ca"
export SSL_CERT_FILE="$is_core_dir/missing-ca.pem"
export SSL_CERT_DIR="$is_core_dir/empty-ca"
"$sub_python" -c 'import ssl; assert not ssl.create_default_context().get_ca_certs()' || exit 99
cmd=/bin/false
subscription_python
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("安装本地订阅", result.stdout)

    @unittest.skipUnless(shutil.which("update-ca-certificates"), "CA update utility")
    def test_existing_ca_package_is_rebuilt_before_second_check(self):
        result = self.run_shell('''
cmd=apt-get
apt-get() { return 0; }
update-ca-certificates() { touch "$is_core_dir/ca-rebuilt"; }
subscription_run() { [[ $1 == check-ca && -f $is_core_dir/ca-rebuilt ]]; }
subscription_python
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_package_installation_failure_has_an_explicit_error(self):
        result = self.run_shell('''
cmd=apt-get
apt-get() { return 7; }
subscription_run() { return 1; }
subscription_python
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("依赖安装失败", result.stderr)

    def test_read_only_commands_do_not_scan_or_refresh(self):
        result = self.run_shell('''
touch "$is_sub_settings"
subscription_fingerprint() { echo UNEXPECTED_SCAN >>"$is_core_dir/calls"; return 1; }
subscription_run() { echo UNEXPECTED_REFRESH >>"$is_core_dir/calls"; }
for command in status info help version url sub subscription hy2-hop backups; do
    subscription_watch_begin "$command"
    subscription_auto_refresh
done
[[ ! -f $is_core_dir/calls ]] || cat "$is_core_dir/calls"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("UNEXPECTED", result.stdout + result.stderr)

    def test_cancelled_mutation_does_not_refresh(self):
        result = self.run_shell('''
touch "$is_sub_settings"
subscription_run() { echo UNEXPECTED_REFRESH >>"$is_core_dir/calls"; }
subscription_watch_begin change
subscription_auto_refresh
[[ ! -f $is_core_dir/calls ]] || cat "$is_core_dir/calls"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("UNEXPECTED", result.stdout)

    def test_node_change_refreshes_once_without_writing_configuration(self):
        result = self.run_shell('''
touch "$is_sub_settings"
mkdir -p "$is_conf_dir"
echo ORIGINAL >"$is_conf_dir/node.json"
subscription_run() { echo REFRESHED >>"$is_core_dir/calls"; }
subscription_watch_begin change
echo CHANGED >"$is_conf_dir/node.json"
subscription_auto_refresh
[[ $(cat "$is_conf_dir/node.json") == CHANGED ]]
cat "$is_core_dir/calls"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("REFRESHED"), 1)


if __name__ == "__main__":
    unittest.main()
