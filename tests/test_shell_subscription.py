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
source "$1"
sub_python=$4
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


if __name__ == "__main__":
    unittest.main()
