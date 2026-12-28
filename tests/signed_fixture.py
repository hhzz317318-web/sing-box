"""Use the installed Minisign only with temporary, disposable fixtures."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def keypair(directory, name="test"):
    if not shutil.which("minisign"):
        raise RuntimeError("Install minisign to run the signed release tests")
    usage = subprocess.run(["minisign", "-h"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
    ed = ["-E"] if b"-G [-E]" in usage else []
    public, secret = directory / (name + ".pub"), directory / (name + ".key")
    subprocess.run(["minisign", "-G", *ed, "-W", "-s", secret, "-p", public],
                   check=True, capture_output=True, timeout=15)
    return public, secret


def sign(archive, secret):
    signature = Path(str(archive) + ".minisig")
    subprocess.run(["minisign", "-S", "-s", secret, "-m", archive, "-x", signature],
                   check=True, capture_output=True, timeout=15)
    return signature


def tool(source, *args, check=True):
    return subprocess.run([sys.executable, "-I", "-B", source / "scripts/release_tool.py", *args],
                          capture_output=True, check=check, timeout=45)


def configured_source(directory):
    public, secret = keypair(directory)
    source = directory / "signed-src"
    source.mkdir()
    for name in ("src", "docs", "scripts"):
        shutil.copytree(ROOT / name, source / name, ignore=shutil.ignore_patterns("__pycache__", "subscription-handoff.md"))
    for filename in ("install.sh", "sing-box.sh", "README.md", "LICENSE"):
        shutil.copy2(ROOT / filename, source / filename)
    tool(source, "configure", public)
    return source, secret


def metadata(version, archive):
    assets = []
    for suffix in ("", ".sha256", ".minisig"):
        path = Path(str(archive) + suffix)
        assets.append(dict(name="code.tar.gz" + suffix, state="uploaded",
                           digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()))
    return dict(tag_name=version, immutable=True, draft=False, prerelease=False, assets=assets)
