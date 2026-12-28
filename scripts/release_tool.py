"""Build the public archive locally or in CI. No private key or network access."""
import argparse
import base64
import gzip
import hashlib
import io
from pathlib import Path
import re
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import release

KEY_FILES = ("install.sh", "src/download.sh")
DOCS = ("README.md", "docs/subscription.md", "docs/hy2-hopping.md")
ARCHIVE = "code.tar.gz"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require_key(value):
    if (not re.fullmatch(r"RW[A-Za-z0-9+/]{54}", value)
            or base64.b64decode(value, validate=True)[:2] != b"Ed"):
        raise ValueError("需要已通过独立渠道核对的 Minisign Ed25519 公钥")
    return value


def public_key():
    keys = []
    for name in KEY_FILES:
        key, = re.findall(r"(?m)^release_pubkey=(.*)$", (ROOT / name).read_text(encoding="utf8"))
        keys.append(require_key(key))
    if keys[0] != keys[1]:
        raise ValueError("安装器和更新器使用的公钥不一致")
    return keys[0]


def sources():
    # Explicit allowlist. Never package local handoff notes or a key directory.
    names = ["install.sh", "sing-box.sh", "README.md", "LICENSE",
             "docs/release-notes.md", "docs/subscription.md", "docs/hy2-hopping.md"]
    names.extend(p.relative_to(ROOT).as_posix() for pattern in ("src/*.sh", "src/*.py")
                 for p in ROOT.glob(pattern))
    files = {}
    for name in sorted(names):
        path = ROOT / name
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("拒绝打包符号链接")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        if name == "README.md":
            data = re.sub(r"(?ms)^# 项目交接\n.*?(?=^# 介绍\n)", "", data.decode()).encode()
        if b"subscription-handoff" in data or b"untrusted comment: minisign encrypted secret key" in data:
            raise ValueError("发现本地交接信息或密钥")
        files[name] = data
    return files


def refresh(pub=None):
    files = sources()
    if pub is not None:
        comment, key = pub.read_text(encoding="ascii").splitlines()
        if not comment.startswith("untrusted comment:"):
            raise ValueError("需要 Minisign .pub 文件")
        key = require_key(key)
        for name in KEY_FILES:
            files[name], count = re.subn(rb"(?m)^release_pubkey=.*$", b"release_pubkey=" + key.encode(), files[name])
            if count != 1:
                raise ValueError("公钥位置异常")
    verifier = "src/release.py"
    files[verifier], count = re.subn(rb'(?m)^CODE_SHA256 = "[0-9a-f]{64}"$',
        b'CODE_SHA256 = "' + release.code_digest(files).encode() + b'"', files[verifier])
    if count != 1:
        raise ValueError("代码摘要位置异常")
    files["install.sh"], count = re.subn(rb"(?m)^verifier_sha256=[0-9a-f]{64}$",
        b"verifier_sha256=" + digest(files[verifier]).encode(), files["install.sh"])
    if count != 1:
        raise ValueError("校验器摘要位置异常")
    installer_pin = digest(files["install.sh"])
    for name in DOCS:
        text = (ROOT / name).read_text(encoding="utf8")
        text, count = re.subn(r"(?<=echo ')[a-f0-9]{64}(?=  -')|(?<=%s\\n' )[a-f0-9]{64}(?= )", installer_pin, text)
        if count == 0:
            raise ValueError("文档未包含安装器校验值")
        files[name] = text.encode()
    for name in (*KEY_FILES, verifier, *DOCS):
        if (ROOT / name).read_bytes() != files[name]:
            (ROOT / name).write_bytes(files[name])
    print("install.sh SHA256", installer_pin)


def pack(directory):
    key = public_key()
    files = sources()
    if any(digest(files["install.sh"]).encode() not in files[name] for name in DOCS):
        raise ValueError("文档中的安装器校验值已失效")
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / ARCHIVE
    # Identical paths, order, timestamps, ownership, modes and compression inputs.
    with archive.open("xb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0, compresslevel=9) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for name, data in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                member.mode = 0o755 if name.endswith(".sh") else 0o644
                tar.addfile(member, io.BytesIO(data))
    if release.read_package(archive, release.VERSION, key) != files:
        raise ValueError("归档与源码不一致")
    checksum = digest(archive.read_bytes())
    with (directory / (ARCHIVE + ".sha256")).open("xb") as out:
        out.write((checksum + "  " + ARCHIVE + "\n").encode())
    print(release.VERSION, checksum, archive)


def verify(directory):
    key = public_key()
    path = directory / ARCHIVE
    subprocess.run(["minisign", "-V", "-q", "-P", key, "-m", str(path),
                    "-x", str(path) + ".minisig"], check=True)
    release.verify_download(path, release.VERSION, "--offline")
    if release.read_package(path, release.VERSION, key) != sources():
        raise ValueError("已签名的包与此版本源码不同")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("refresh")
    commands.add_parser("configure").add_argument("pub", type=Path)
    for action in ("pack", "verify"):
        commands.add_parser(action).add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.action in ("configure", "refresh"):
            refresh(getattr(args, "pub", None))
        elif args.action == "pack":
            pack(args.directory)
        else:
            verify(args.directory)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as exc:
        sys.exit("发布准备失败 " + str(exc))
