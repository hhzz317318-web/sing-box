"""Check the tagged script archive before installing any of its executable files."""
import hashlib
from pathlib import Path
import re
import sys
import tarfile


VERSION = "v1.27"
# install.sh pins this verifier in turn. Exclude only that literal in install.sh.
CODE_SHA256 = "6a4a94e8e5ca67038c47faf9ac6229f0e2a28cb52e5ba40d0b74adc53edab204"
REQUIRED = {"install.sh", "sing-box.sh", "src/init.sh", "src/core.sh", "src/download.sh",
            "src/subscription.sh", "src/subscription.py"}


def code_digest(files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        if name == "src/release.py" or not (name.startswith("src/") or name.endswith(".sh")):
            continue
        if name == "install.sh":
            data = re.sub(rb"(?m)^verifier_sha256=[0-9a-f]{64}$", b"verifier_sha256=", data, count=1)
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def read_package(path, version):
    files = {}
    total = 0
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = member.name[2:] if member.name.startswith("./") else member.name
            if name in ("src", "docs") and member.isdir():
                continue
            allowed = name in ("install.sh", "sing-box.sh", "README.md", "LICENSE") or re.fullmatch(
                r"(?:src/[A-Za-z0-9_-]+\.(?:py|sh)|docs/[A-Za-z0-9_.-]+\.md)", name)
            total += member.size
            if not allowed or not member.isfile() or name in files or member.size < 0 or total > 8 * 1024 * 1024:
                raise ValueError("invalid archive entry")
            files[name] = archive.extractfile(member).read()
    if not REQUIRED.issubset(files) or re.findall(rb"(?m)^is_sh_ver=(.*)$", files["sing-box.sh"]) != [version.encode()]:
        raise ValueError("wrong script version")
    if version == VERSION:
        verifier = Path(__file__).read_bytes()
        pin = hashlib.sha256(verifier).hexdigest().encode()
        if (files.get("src/release.py") != verifier or code_digest(files) != CODE_SHA256 or
                re.findall(rb"(?m)^verifier_sha256=(.*)$", files["install.sh"]) != [pin]):
            raise ValueError("script payload changed")
    return files


def main():
    if sys.argv[1:] == ["digest"]:
        root = Path(__file__).resolve().parents[1]
        paths = [root / "install.sh", root / "sing-box.sh", *root.glob("src/*.sh"), *root.glob("src/*.py")]
        print(code_digest({path.relative_to(root).as_posix(): path.read_bytes() for path in paths}))
        return
    archive, version, destination = sys.argv[1:]
    files = read_package(archive, version)
    for name, data in files.items():
        path = Path(destination) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(data)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, tarfile.TarError, EOFError):
        sys.exit("脚本包内容、版本或文件校验失败，已停止安装。")
