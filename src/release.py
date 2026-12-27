"""Check the tagged script archive before installing any of its executable files."""
import hashlib
import os
import shutil
from pathlib import Path
import re
import sys
import tarfile


VERSION = "v1.28"
# install.sh pins this verifier in turn. Exclude only that literal in install.sh.
CODE_SHA256 = "e8fcb0e805069ee3599549dc141a11b467bfd1c0be2da25269aea84dac99f59c"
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


def exchange_dirs(left, right):
    """RENAME_EXCHANGE on Linux. Both names always refer to complete directories."""
    import ctypes
    if not sys.platform.startswith("linux"):
        raise OSError("Linux required")
    libc = ctypes.CDLL(None, use_errno=True)
    args = (-100, os.fsencode(left), -100, os.fsencode(right), 2)
    if hasattr(libc, "renameat2"):
        result = libc.renameat2(*args)
    else:
        # musl may lack the wrapper. Only use the two supported Linux ABIs.
        number = {"x86_64": 316, "aarch64": 276}.get(os.uname().machine)
        if number is None or ctypes.sizeof(ctypes.c_void_p) != 8:
            raise OSError("unsupported ABI")
        result = libc.syscall(number, *args)
    if result != 0:
        raise OSError(ctypes.get_errno(), "directory exchange failed")


def check_copy(directory, files):
    for name, content in files.items():
        path = directory / name
        if path.is_symlink() or path.read_bytes() != content:
            raise ValueError("staged file mismatch")
    if not os.access(directory / "sing-box.sh", os.X_OK):
        raise ValueError("entry point is not executable")


def switch_scripts(source, target):
    """Install a verified or explicitly local source, preserving operator files."""
    import fcntl
    import tempfile
    import time
    if target.is_symlink() or not target.is_dir():
        raise ValueError("invalid script directory")
    paths = [source / n for n in ("install.sh", "sing-box.sh", "README.md", "LICENSE")]
    paths += [p for pattern in ("src/*.sh", "src/*.py", "docs/*.md") for p in source.glob(pattern)]
    files = {p.relative_to(source).as_posix(): p.read_bytes() for p in paths if p.is_file()}
    if not REQUIRED.issubset(files):
        raise ValueError("incomplete script directory")
    for name, data in files.items():
        if name.endswith(".py"):
            compile(data, name, "exec")
    parent_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(parent_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prefix = time.strftime("sh-backup-%Y%m%d%H%M%S-")
        stage = Path(tempfile.mkdtemp(prefix=prefix, dir=target.parent))
        stage_stat = stage.stat()
        try:
            shutil.copytree(target, stage, symlinks=True, dirs_exist_ok=True)
            for name, data in files.items():
                path = stage / name
                if path.parent.is_symlink() or path.is_symlink():
                    raise ValueError("symlink in target")
                path.parent.mkdir(exist_ok=True)
                path.unlink(missing_ok=True)
                with path.open("xb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
            (stage / "sing-box.sh").chmod(0o755)
            check_copy(stage, files)
            exchange_dirs(stage, target)
            try:
                check_copy(target, files)
                os.fsync(parent_fd)
            except (OSError, ValueError, KeyboardInterrupt):
                try:
                    exchange_dirs(stage, target)
                except OSError:
                    sys.exit("自动回滚失败，旧版脚本仍在 " + str(stage))
                raise
            return stage
        finally:
            # The old installation is never eligible for temporary cleanup.
            if os.path.samestat(stage_stat, stage.lstat()):
                shutil.rmtree(stage)
    finally:
        os.close(parent_fd)


def list_backups(core_dir, caddy_bin):
    """Report logical file sizes without following links or removing backups."""
    candidates = [*core_dir.glob("sh-backup-*"), *core_dir.glob(".sh-previous.*"),
                  *(core_dir / "bin").glob(".program-previous.*"),
                  *caddy_bin.parent.glob(".program-previous.*")]
    count = total = 0
    for path in sorted(set(candidates)):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        if path.is_dir() and not path.name.startswith(".program-previous."):
            files = (p for p in path.rglob("*") if not p.is_symlink() and p.is_file())
        elif path.is_file() and path.name.startswith(".program-previous."):
            files = [path]
        else:
            continue
        size = sum(f.stat().st_size for f in files)
        count += 1
        total += size
        print(f"{size / 1048576:.2f} MiB  {path}")
    print(f"共 {count} 份备份，文件大小合计 {total / 1048576:.2f} MiB。未删除任何文件。")


def main():
    if sys.argv[1:2] == ["switch"]:
        try:
            print(switch_scripts(Path(sys.argv[2]), Path(sys.argv[3])))
        except (OSError, SyntaxError, ValueError, KeyboardInterrupt):
            sys.exit("脚本升级失败，已保留原版本。请检查磁盘空间、权限和文件系统的目录交换支持。")
        return
    if sys.argv[1:2] == ["backups"]:
        try:
            list_backups(Path(sys.argv[2]), Path(sys.argv[3]))
        except OSError:
            sys.exit("无法统计备份，请检查目录和权限。")
        return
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
