#!/usr/bin/env python3
"""Validate synthetic profiles with official cores; test Caddy on loopback only."""
import argparse
import contextlib
import gzip
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen

from fixtures import fixture
from test_subscription import sub


def download_tools(directory):
    if not sys.platform.startswith("linux"):
        raise RuntimeError("--download-tools supports Linux amd64; otherwise provide explicit binary paths")
    packages = (("SagerNet/sing-box", "sing-box-{version}-linux-amd64.tar.gz", "sing-box"),
                ("MetaCubeX/mihomo", "mihomo-linux-amd64-compatible-{tag}.gz", "mihomo"),
                ("caddyserver/caddy", "caddy_{version}_linux_amd64.tar.gz", "caddy"))
    api_headers = {"User-Agent": "local-subscription-tests"}
    if os.environ.get("GH_TOKEN"):
        api_headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    binaries = []
    for repo, pattern, name in packages:
        with urlopen(Request("https://api.github.com/repos/" + repo + "/releases/latest",
                             headers=api_headers), timeout=30) as response:
            release = json.load(response)
        filename = pattern.format(version=release["tag_name"].lstrip("v"), tag=release["tag_name"])
        asset = next(a for a in release["assets"] if a["name"] == filename)
        target = directory / name
        target.mkdir(parents=True, exist_ok=True)
        archive = target / filename
        with urlopen(asset["browser_download_url"], timeout=120) as response, archive.open("wb") as stream:
            shutil.copyfileobj(response, stream)
        digest = asset.get("digest") or ""
        if digest.startswith("sha256:"):
            if hashlib.sha256(archive.read_bytes()).hexdigest() != digest.split(":", 1)[1]:
                raise RuntimeError("Official asset digest mismatch")
        if filename.endswith(".tar.gz"):
            with tarfile.open(archive) as bundle:
                bundle.extractall(target, filter="data")
            binary = next(path for path in target.rglob(name) if path.is_file())
        else:
            binary = target / name
            with gzip.open(archive, "rb") as source, binary.open("wb") as destination:
                shutil.copyfileobj(source, destination)
        binary.chmod(0o755)
        binaries.append(binary.resolve())
    return binaries


def run(command, environment):
    result = subprocess.run([str(x) for x in command], env=environment, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=90)
    if result.returncode:
        raise RuntimeError("Command failed: " + str(command[0]) + "\n" + result.stdout + result.stderr)
    return result.stdout.strip()


class LoopbackHTTPSConnection(http.client.HTTPSConnection):
    """Use a local socket while validating the certificate against the public IP."""
    def connect(self):
        connection = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        self.sock = self._context.wrap_socket(connection, server_hostname=self.host)


@contextlib.contextmanager
def running_caddy(binary, directory, site, settings, environment):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = directory / "Caddyfile.test"
    ca_root = directory / ("test-ca-" + str(port))
    production_issuer = "  tls {\n    issuer acme " + sub.ACME_DIRECTORY + " {\n      profile shortlived\n    }\n  }\n"
    assert site.count(production_issuer) == 1
    # The real ACME policy is validated separately; the loopback test CA never
    # contacts a public CA and skip_install_trust prevents system trust changes.
    site = site.replace(production_issuer, "  tls internal\n")
    site = site.replace("https://" + sub.authority(settings["server"], settings["https_port"]),
                        "https://" + sub.authority(settings["server"], port), 1)
    content = ('{\n admin off\n auto_https disable_redirects\n skip_install_trust\n'
               ' storage file_system {\n  root "' + ca_root.as_posix() + '"\n }\n}\n' + site)
    config.write_text(sub.caddy_ip_defaults(content, settings), encoding="utf-8")
    log_path = directory / "caddy-test.log"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen([str(binary), "run", "--config", str(config), "--adapter", "caddyfile"],
                                   env=environment, stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            certificate = ca_root / "pki/authorities/local/root.crt"
            for _ in range(80):
                if process.poll() is not None:
                    raise RuntimeError(log_path.read_text(encoding="utf-8"))
                if certificate.is_file():
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("Loopback Caddy did not create the test CA")
            context = ssl.create_default_context(cafile=str(certificate))
            local_settings = dict(settings, https_port=port)
            sub.wait_for_https(local_settings, timeout=8, context=context)

            # Reproduce an empty default CA result, including on managed hosts
            # that inject a CA into every new context. Actual file loading and
            # the TLS handshake still use the real SSLContext implementation.
            empty_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            actual_cas = empty_context.get_ca_certs
            initial_check = True
            def ca_result():
                nonlocal initial_check
                if initial_check:
                    initial_check = False
                    return []
                return actual_cas()
            paths = SimpleNamespace(cafile=None, capath=None, openssl_capath_env="SUBSCRIPTION_TEST_CA_DIR")
            with patch.object(empty_context, "get_ca_certs", side_effect=ca_result), \
                 patch.object(sub.ssl, "create_default_context", return_value=empty_context), \
                 patch.object(sub.ssl, "get_default_verify_paths", return_value=paths), \
                 patch.object(sub, "SYSTEM_CA_BUNDLES", (str(certificate),)):
                recovered = sub.create_subscription_context()
                assert recovered.get_ca_certs()
                assert recovered.check_hostname and recovered.verify_mode == ssl.CERT_REQUIRED
                connection = LoopbackHTTPSConnection(settings["server"], port=port, timeout=3, context=recovered)
                try:
                    connection.connect()
                finally:
                    connection.close()
                sub.wait_for_https(local_settings, timeout=3, context=recovered)

            # A self-signed/untrusted chain must never count as production success.
            try:
                sub.wait_for_https(local_settings, timeout=0.2)
            except sub.SubscriptionError:
                pass
            else:
                raise RuntimeError("Untrusted HTTPS certificate was accepted")
            try:
                sub.wait_for_https(dict(local_settings, server="1.1.1.1"), timeout=0.2, context=context)
            except sub.SubscriptionError:
                pass
            else:
                raise RuntimeError("Wrong IP certificate was accepted")

            def get(path):
                connection = LoopbackHTTPSConnection(settings["server"], port=port, timeout=3, context=context)
                try:
                    connection.request("GET", path)
                    response = connection.getresponse()
                    return response.status, response.read(), response.headers
                finally:
                    connection.close()
            yield get
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def verify(binaries, root):
    sing_box, mihomo, caddy = binaries
    args, settings = fixture(root / "中文订阅 fixture")
    hy2_file = args.conf_dir / "Hysteria2.json"
    hy2_port = json.loads(hy2_file.read_text(encoding="utf-8"))["inbounds"][0]["listen_port"]
    state_file = args.conf_dir.parent / "hy2-hopping/state.json"
    state_file.parent.mkdir()
    state_file.write_text(json.dumps({"version": 1, "applied": True, "nodes": {"Hysteria2.json:0": {
        "file": "Hysteria2.json", "index": 0, "port": hy2_port,
        "start": 42000, "end": 44999, "enabled": True}}}), encoding="utf-8")
    outputs, report = sub.render(args, settings)
    sub.write_outputs(args, settings, outputs, report)
    environment = dict(os.environ, XDG_DATA_HOME=str(root / "data"), XDG_CONFIG_HOME=str(root / "config"))
    for command in ([sing_box, "check", "-c", args.output_dir / "sing-box.json"],
                    [mihomo, "-t", "-d", root / "mihomo-data", "-f", args.output_dir / "mihomo.yaml"]):
        run(command, environment)
    site = args.caddy_dir / "sites" / "sing-box-subscription.conf"
    site.write_text(sub.caddy_site(args, settings), encoding="utf-8")
    # Adapt validates the production HTTPS routing without starting a TLS service.
    adapted = json.loads(run([caddy, "adapt", "--config", site, "--adapter", "caddyfile", "--validate"], environment))
    policies = adapted["apps"]["tls"]["automation"]["policies"]
    assert any(settings["server"] in policy.get("subjects", []) and any(
        issuer.get("module") == "acme" and issuer.get("profile") == "shortlived"
        and issuer.get("ca") == sub.ACME_DIRECTORY for issuer in policy.get("issuers", [])) for policy in policies)
    with running_caddy(caddy, root, sub.caddy_site(args, settings), settings, environment) as get:
        for filename in sub.FILES:
            status, content, headers = get("/sub/" + settings["token"] + "/" + filename)
            assert status == 200, (filename, status)
            assert content == outputs[filename].encode("utf-8"), filename
            assert "no-store" in headers["Cache-Control"]
        for path in ("/", "/settings.json", "/report.json", "/sub/" + settings["token"] + "/",
                     "/sub/wrong/v2rayn.txt", "/sub/" + settings["token"] + "/../settings.json"):
            assert get(path)[0] == 404, path
    rotated = dict(settings, token="b" * 64)
    with running_caddy(caddy, root, sub.caddy_site(args, rotated), rotated, environment) as get:
        assert get("/sub/" + settings["token"] + "/v2rayn.txt")[0] == 404
        assert get("/sub/" + rotated["token"] + "/v2rayn.txt")[0] == 200
    ipv6 = dict(settings, server="2606:4700:4700::1111")
    with running_caddy(caddy, root, sub.caddy_site(args, ipv6), ipv6, environment) as get:
        assert get("/sub/" + ipv6["token"] + "/v2rayn.txt")[0] == 200
    return {"sing-box": run([sing_box, "version"], environment).splitlines()[0],
            "mihomo": run([mihomo, "-v"], environment).splitlines()[0],
            "caddy": run([caddy, "version"], environment).splitlines()[0],
            "checks": "Hy2 hopping client fields, public IP ACME policy, IPv4/IPv6 HTTPS, explicit system CA recovery, certificate trust/IP verification, token routes and rotation"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--download-tools", action="store_true")
    parser.add_argument("--sing-box", type=Path)
    parser.add_argument("--mihomo", type=Path)
    parser.add_argument("--caddy", type=Path)
    args = parser.parse_args()
    output = Path(__file__).resolve().parents[1] / ".test-output"
    output.mkdir(exist_ok=True)
    if args.download_tools:
        binaries = download_tools(output / "tools")
    elif all((args.sing_box, args.mihomo, args.caddy)):
        binaries = [path.resolve() for path in (args.sing_box, args.mihomo, args.caddy)]
    else:
        parser.error("Provide all three binaries or --download-tools")
    with tempfile.TemporaryDirectory(prefix="native-", dir=output) as directory:
        report = verify(binaries, Path(directory))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (output / "native-verification.json").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
