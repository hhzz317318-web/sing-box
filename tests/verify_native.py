#!/usr/bin/env python3
"""Validate synthetic profiles with official cores; test Caddy on loopback only."""
import argparse
import contextlib
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request, urlopen

from fixtures import fixture
from test_subscription import sub


def download_tools(directory):
    if not sys.platform.startswith("linux"):
        raise RuntimeError("--download-tools supports Linux amd64; otherwise provide explicit binary paths")
    packages = (("SagerNet/sing-box", "sing-box-{version}-linux-amd64.tar.gz", "sing-box"),
                ("MetaCubeX/mihomo", "mihomo-linux-amd64-compatible-{tag}.gz", "mihomo"),
                ("caddyserver/caddy", "caddy_{version}_linux_amd64.tar.gz", "caddy"))
    binaries = []
    for repo, pattern, name in packages:
        with urlopen(Request("https://api.github.com/repos/" + repo + "/releases/latest",
                             headers={"User-Agent": "local-subscription-tests"}), timeout=30) as response:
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


OPENER = build_opener(ProxyHandler({}))


def get(url):
    try:
        with OPENER.open(url, timeout=2) as response:
            return response.status, response.read(), response.headers
    except HTTPError as response:
        return response.code, response.read(), response.headers


@contextlib.contextmanager
def running_caddy(binary, directory, body, environment):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = directory / "Caddyfile.test"
    config.write_text("{\n admin off\n auto_https off\n}\nhttp://127.0.0.1:" + str(port) + " " + body,
                      encoding="utf-8")
    log_path = directory / "caddy-test.log"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen([str(binary), "run", "--config", str(config), "--adapter", "caddyfile"],
                                   env=environment, stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            for _ in range(80):
                if process.poll() is not None:
                    raise RuntimeError(log_path.read_text(encoding="utf-8"))
                try:
                    get("http://127.0.0.1:" + str(port) + "/")
                    break
                except (URLError, ConnectionError, TimeoutError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("Loopback Caddy did not become ready")
            yield "http://127.0.0.1:" + str(port)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def verify(binaries, root):
    sing_box, mihomo, caddy = binaries
    args, settings = fixture(root / "fixture")
    outputs, report = sub.render(args, settings)
    sub.write_outputs(args, settings, outputs, report)
    environment = dict(os.environ, XDG_DATA_HOME=str(root / "data"), XDG_CONFIG_HOME=str(root / "config"))
    for command in ([sing_box, "check", "-c", args.output_dir / "sing-box.json"],
                    [mihomo, "-t", "-d", root / "mihomo-data", "-f", args.output_dir / "mihomo.yaml"]):
        run(command, environment)
    site = args.caddy_dir / "sites" / "sing-box-subscription.conf"
    site.write_text(sub.caddy_site(args, settings), encoding="utf-8")
    # Adapt validates the production HTTPS routing without starting a TLS service.
    run([caddy, "adapt", "--config", site, "--adapter", "caddyfile", "--validate"], environment)
    body = sub.caddy_site(args, settings).split(" {", 1)[1]
    body = "{" + body
    with running_caddy(caddy, root, body, environment) as base:
        for filename in sub.FILES:
            status, content, headers = get(base + "/sub/" + settings["token"] + "/" + filename)
            assert status == 200, (filename, status)
            assert content == outputs[filename].encode("utf-8"), filename
            assert "no-store" in headers["Cache-Control"]
        for path in ("/", "/settings.json", "/report.json", "/sub/" + settings["token"] + "/",
                     "/sub/wrong/v2rayn.txt", "/sub/" + settings["token"] + "/../settings.json"):
            assert get(base + path)[0] == 404, path
    rotated = dict(settings, token="b" * 64)
    body = "{" + sub.caddy_site(args, rotated).split(" {", 1)[1]
    with running_caddy(caddy, root, body, environment) as base:
        assert get(base + "/sub/" + settings["token"] + "/v2rayn.txt")[0] == 404
        assert get(base + "/sub/" + rotated["token"] + "/v2rayn.txt")[0] == 200
    return {"sing-box": run([sing_box, "version"], environment).splitlines()[0],
            "mihomo": run([mihomo, "-v"], environment).splitlines()[0],
            "caddy": run([caddy, "version"], environment).splitlines()[0],
            "checks": "profile validation, exact HTTP routes, credential isolation, token rotation"}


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
