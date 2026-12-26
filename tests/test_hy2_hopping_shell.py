"""Exercise actual Bash hooks without changing any system firewall or service."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("jq"), "Linux Bash/jq integration")
class HoppingShellTests(unittest.TestCase):
    def run_shell(self, body):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="hy2-shell-") as directory:
            root = Path(directory)
            conf = root / "conf"
            conf.mkdir()
            original = '{"inbounds":[{"type":"hysteria2","listen":"::","listen_port":30251,"users":[{"password":"existing-password"}]}]}'
            (conf / "existing.json").write_text(original)
            script = '''
is_core=sing-box
is_core_dir=$1
is_conf_dir=$1/conf
is_sh_dir=$2
test_python=$3
source "$is_sh_dir/src/core.sh"
source "$is_sh_dir/src/hy2_hopping.sh"
source "$is_sh_dir/src/subscription.sh"
hy2_hopping_run() {
    "$test_python" "$is_sh_dir/src/hy2_hopping.py" --conf-dir "$is_conf_dir" \\
        --state-file "$is_hy2_hopping_state" --before-file "$is_core_dir/before.rules" "$@"
}
_green() { printf '%s' "$*"; }
manage() { :; }
info() { :; }
''' + body
            result = subprocess.run(["bash", "-c", script, "test", str(root), str(repo), sys.executable],
                                    text=True, capture_output=True, encoding="utf-8", timeout=25)
            self.assertEqual((conf / "existing.json").read_text(), original)
            return result, {path.name: json.loads(path.read_text()) for path in conf.glob("*.json")}

    @staticmethod
    def stub_generation():
        return '''
get_port() { tmp_port=44771; echo RANDOM_LISTENER; }
get() {
    case $1 in
    new) [[ $port ]] || { get_port; port=$tmp_port; } ;;
    protocol) is_protocol=hysteria2; net=hy2; json_str='users:[{password:"new-password"}]' ;;
    esac
}
hy2_hopping_auto_setup() {
    [[ -s $is_conf_dir/$1 ]] || exit 90
    echo "NAT_AFTER_SAVE $1"
}
'''

    def test_new_hy2_gets_random_listener_then_allocates_after_save(self):
        result, files = self.run_shell(self.stub_generation() + "add hy2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("RANDOM_LISTENER"), 1)
        self.assertIn("NAT_AFTER_SAVE Hysteria2-44771.json", result.stdout)
        self.assertEqual(files["Hysteria2-44771.json"]["inbounds"][0]["listen_port"], 44771)

    def test_explicit_listener_is_respected(self):
        result, files = self.run_shell(self.stub_generation() + "add hy2 44772\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("RANDOM_LISTENER", result.stdout)
        self.assertEqual(files["Hysteria2-44772.json"]["inbounds"][0]["listen_port"], 44772)

    def test_dry_generation_does_not_write_node_or_nat(self):
        result, files = self.run_shell(self.stub_generation() + "is_gen=1\nadd hy2\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("NAT_AFTER_SAVE", result.stdout)
        self.assertEqual(set(files), {"existing.json"})

    def test_new_node_direct_link_uses_saved_new_filename(self):
        result, _ = self.run_shell('''
is_protocol=hysteria2
net=hysteria2
ip=93.184.216.34
is_addr=$ip
port=44771
password=new-password
is_config_name=Hysteria2-44771.json
is_dont_show_info=1
unset is_config_file
openssl() { echo 'SHA256 Fingerprint=AA:BB'; }
hy2_hopping_uri_params() {
    [[ $1 == Hysteria2-44771.json && $2 == 93.184.216.34 && $3 == 44771 ]] && echo mport=42000-44999
}
unset -f info
source "$is_sh_dir/src/core.sh"
info
echo "$is_url"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mport=42000-44999", result.stdout)

    def test_random_listener_excludes_stopped_nodes_and_hopping_ranges(self):
        result, _ = self.run_shell('''
mkdir -p "${is_hy2_hopping_state%/*}"
echo '{"version":1,"applied":false,"nodes":{"existing.json:0":{"file":"existing.json","index":0,"port":30251,"start":42000,"end":44999,"enabled":true}}}' >"$is_hy2_hopping_state"
printf '30251\n42001\n45001\n' >"$is_core_dir/candidates"
shuf() {
    head -1 "$is_core_dir/candidates"
    tail -n +2 "$is_core_dir/candidates" >"$is_core_dir/rest"
    mv "$is_core_dir/rest" "$is_core_dir/candidates"
}
is_used_port=9999
get_port
echo "LISTEN $tmp_port"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("LISTEN 45001", result.stdout)

    def test_node_mutation_syncs_nat_before_refreshing_subscription(self):
        result, _ = self.run_shell('''
mkdir -p "${is_sub_settings%/*}"
touch "$is_sub_settings"
hy2_hopping_sync_existing() { echo NAT_SYNC >>"$is_core_dir/events"; }
subscription_run() { echo EXPORT_REFRESH >>"$is_core_dir/events"; }
subscription_watch_begin add
echo '{}' >"$is_conf_dir/added.json"
subscription_auto_refresh
cat "$is_core_dir/events"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "NAT_SYNC\nEXPORT_REFRESH")

    def test_nat_sync_still_runs_when_subscription_is_disabled(self):
        result, _ = self.run_shell('''
mkdir -p "${is_hy2_hopping_state%/*}"
touch "$is_hy2_hopping_state"
hy2_hopping_sync_existing() { echo NAT_SYNC; }
subscription_run() { echo UNEXPECTED_EXPORT; }
subscription_watch_begin del
echo '{}' >"$is_conf_dir/added.json"
subscription_auto_refresh
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "NAT_SYNC")


if __name__ == "__main__":
    unittest.main()
