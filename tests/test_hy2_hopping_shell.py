"""Exercise actual Bash hooks without changing any system firewall or service."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, unquote, urlsplit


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
    echo "$1" >>"$is_core_dir/python-calls"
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

    def edit_fixture(self, operation, enabled):
        # Invoke the real menu path with a fake UFW backend and a fixture tree.
        script = r'''
mkdir -p "$is_core_dir/bin" "$is_core_dir/hy2-hopping"
touch "$is_core_dir/bin/tls.cer" "$is_core_dir/bin/tls.key"
printf '*filter\nCOMMIT\n' >"$is_core_dir/before.rules"
echo '{"inbounds":[{"type":"hysteria2","listen":"::","listen_port":30401,"users":[{"password":"kept"}],"tls":{"key_path":"test-key"}}]}' >"$is_conf_dir/Hysteria2-30401.json"
echo '{"version":1,"applied":true,"nodes":{"Hysteria2-30401.json:0":{"file":"Hysteria2-30401.json","index":0,"port":30401,"start":42000,"end":44999,"enabled":ENABLED}}}' >"$is_hy2_hopping_state"
get_ip() { ip=93.184.216.34; }
get_uuid() { tmp_uuid=unused; }
is_used_port=30401
info() { if [[ ! $is_protocol ]]; then get info "$1"; fi; }
hy2_hopping_run() {
    "$test_python" -c '
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv.pop(1) + "/tests")
from test_hy2_hopping import hop, FakeBackend
with patch.object(hop, "UfwBackend", return_value=FakeBackend()), patch.object(hop.os, "geteuid", return_value=0):
    sys.exit(hop.main())
' "$is_sh_dir" --conf-dir "$is_conf_dir" --state-file "$is_hy2_hopping_state" --before-file "$is_core_dir/before.rules" "$@"
}
subscription_watch_begin change
main change Hysteria2-30401 OPERATION || exit 1
subscription_auto_refresh
cat "$is_hy2_hopping_state"
'''
        return self.run_shell(script.replace("ENABLED", json.dumps(enabled)).replace("OPERATION", operation))

    def test_menu_port_change_keeps_range_after_exit_hook(self):
        result, files = self.edit_fixture("port 30402", True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Hysteria2-30401.json", files)
        node = files["Hysteria2-30402.json"]["inbounds"][0]
        self.assertEqual((node["listen_port"], node["users"][0]["password"]), (30402, "kept"))
        self.assertEqual(node["tls"]["key_path"], "test-key")
        self.assertIn('"Hysteria2-30402.json:0"', result.stdout)
        self.assertIn('"start": 42000', result.stdout)
        self.assertIn('"end": 44999', result.stdout)

    def test_menu_password_change_keeps_hopping_disabled(self):
        result, files = self.edit_fixture("passwd 'new password #42'", False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(files["Hysteria2-30401.json"]["inbounds"][0]["users"][0]["password"], "new password #42")
        self.assertIn('"enabled": false', result.stdout)
        self.assertIn('"start": 42000', result.stdout)

    def test_shortcut_failure_does_not_retry_as_an_interactive_edit(self):
        result, _ = self.run_shell(r'''
change() {
    if [[ $is_try_change ]]; then is_change_id=4; return 0; fi
    [[ $# == 3 && $3 == "new password" ]] || { echo UNEXPECTED; return 0; }
    echo DECLINED
    return 1
}
main passwd existing "new password"
''')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout.strip(), "DECLINED")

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
password='test@?a&insecure=1#end'
is_config_name=Hysteria2-44771.json
is_dont_show_info=1
unset is_config_file
openssl() { printf 'SHA256 Fingerprint=%064d\\n' 1; }
hy2_hopping_uri_params() {
    [[ $1 == Hysteria2-44771.json && $2 == 93.184.216.34 && $3 == 44771 ]] && echo mport=42000-44999
}
unset -f info
source "$is_sh_dir/src/core.sh"
info
echo "$is_url"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        uri = urlsplit(result.stdout.strip())
        self.assertEqual(uri.port, 44771)
        self.assertEqual(unquote(uri.username), "test@?a&insecure=1#end")
        self.assertEqual(parse_qs(uri.query, keep_blank_values=True),
                         {"alpn": ["h3"], "pinSHA256": ["1".zfill(64)], "mport": ["42000-44999"]})

    def test_menu_ipv6_link_uses_verified_range_and_brackets(self):
        result, _ = self.run_shell(r'''
mkdir -p "$is_core_dir/hy2-hopping"
echo '{"version":1,"applied":true,"applied6":true,"nodes":{"existing.json:0":{"file":"existing.json","ipv6":true,"index":0,"port":30251,"start":42000,"end":44999,"enabled":true}}}' >"$is_hy2_hopping_state"
is_protocol=hysteria2
net=hysteria2
port=30251
password='test'
is_config_name=existing.json
is_dont_show_info=1
source "$is_sh_dir/src/core.sh"
get_ip() { ip=2606:4700:4700::1111; }
openssl() { printf 'SHA256 Fingerprint=%064d\n' 1; }
get addr
info
echo "$is_url"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        uri = urlsplit(result.stdout.strip())
        self.assertEqual((uri.hostname, uri.port), ("2606:4700:4700::1111", 30251))
        self.assertEqual(parse_qs(uri.query, keep_blank_values=True),
                         {"alpn": ["h3"], "pinSHA256": ["1".zfill(64)], "mport": ["42000-44999"]})

    def test_direct_links_and_qr_show_the_correct_tls_policy(self):
        result, _ = self.run_shell(r'''
source "$is_sh_dir/src/core.sh"
msg() { printf '%s\n' "$*"; }
warn() { printf 'WARN %s\n' "$*"; }
footer_msg() { :; }
openssl() { printf 'SHA256 Fingerprint=%064d\n' 2; }
is_addr=93.184.216.34
port=30251
password=test
net=anytls
is_protocol=$net
url_qr url
echo SECTION
net=hysteria2
is_protocol=$net
is_dont_show_info=
info
url_qr qr
echo SECTION
net=anytls
is_protocol=$net
is_anytls_domain=anytls.example.com
url_qr url
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        direct, hy2, domain = result.stdout.split("SECTION")
        self.assertIn("AnyTLS 自签名分享链接跳过证书验证，未固定证书", direct)
        self.assertIn("insecure=1&allowInsecure=1", direct)
        self.assertIn("证书指纹 (pinSHA256)", hy2)
        self.assertIn("pinSHA256=" + "2".zfill(64), hy2)
        self.assertIn("qr.html#hysteria2://", hy2)
        for output in (hy2, domain):
            self.assertNotIn("insecure", output.lower())
            self.assertNotIn("WARN", output)
        self.assertIn("anytls://test@anytls.example.com:30251#", domain)

    def test_bad_hy2_certificate_cannot_reuse_a_previous_url(self):
        result, _ = self.run_shell(r'''
source "$is_sh_dir/src/core.sh"
warn() { echo "$*"; }
openssl() { echo 'invalid certificate'; }
net=hysteria2
is_protocol=$net
is_url='stale'
info && exit 2
[[ -z $is_url ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("未生成分享链接", result.stdout)

    def test_random_listener_excludes_stopped_nodes_and_hopping_ranges(self):
        result, _ = self.run_shell('''
mkdir -p "${is_hy2_hopping_state%/*}"
echo '{"version":1,"applied":false,"nodes":{"existing.json:0":{"file":"existing.json","index":0,"port":30251,"start":42000,"end":44999,"enabled":true}}}' >"$is_hy2_hopping_state"
printf '30251\n42000\n42001\n44999\n45000\n45001\n45002\n45002\n45003\n' >"$is_core_dir/candidates"
shuf() {
    head -1 "$is_core_dir/candidates"
    tail -n +2 "$is_core_dir/candidates" >"$is_core_dir/rest"
    mv "$is_core_dir/rest" "$is_core_dir/candidates"
}
is_used_port=$'45000\\n14500'
port=45001
get_port || exit 2
echo "LISTEN $tmp_port"
echo '{"inbounds":[{"type":"trojan","listen_port":45002}]}' >"$is_conf_dir/new.json"
get_port || exit 3
echo "LISTEN $tmp_port"
cat "$is_core_dir/python-calls"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["LISTEN 45002", "LISTEN 45003", "reserved", "reserved"])

    def test_selection_stops_on_invalid_state_before_attempting_a_port(self):
        result, files = self.run_shell('''
mkdir -p "${is_hy2_hopping_state%/*}"
echo '{invalid' >"$is_hy2_hopping_state"
err() { echo "$*" >&2; exit 1; }
shuf() { echo UNEXPECTED >&2; echo 45000; }
get_port
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("UNEXPECTED", result.stderr)
        self.assertIn("hy2-hop status", result.stderr)
        self.assertEqual(set(files), {"existing.json"})

    def test_manual_checks_and_empty_selection_use_exact_live_ports(self):
        result, _ = self.run_shell('''
is_used_port=$'1445\\n44450'
[[ $(is_test port_used 30251) == ok && $(is_test port_used 1445) == ok ]] || exit 2
[[ ! $(is_test port_used 445) ]] || exit 3
mkdir "$is_core_dir/empty"
is_conf_dir=$is_core_dir/empty
shuf() { echo 445; }
get_port
echo "$tmp_port"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "445")

    def test_builtin_checks_preserve_addresses_prompts_and_key_lengths(self):
        result, _ = self.run_shell('''
get_ip() { :; }
_wget() { echo local; }
for ip in 93.184.216.34 2606:4700::1111; do
    get addr
    get ping
    echo "$is_addr $is_dns_type"
done
is_core_bin=echo
for ss_method in 2022-blake3-aes-128-gcm 2022-blake3-aes-256-gcm; do
    get ss2022
done
ask string y confirm <<< $'no\\nY'
echo "accepted $REPLY"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("93.184.216.34 a\n[2606:4700::1111] aaaa", result.stdout)
        self.assertIn("generate rand 16 --base64\ngenerate rand 32 --base64", result.stdout)
        self.assertIn("请输入 (y)", result.stdout)
        self.assertIn("accepted Y", result.stdout)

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
