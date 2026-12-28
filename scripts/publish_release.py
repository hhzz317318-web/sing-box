"""Manual CI publishing. The signer supplies only a detached public signature."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import release_tool as tool

REPO = "hhzz317318-web/sing-box"
VERSION = tool.release.VERSION


def gh(*args, admin=False):
    env = os.environ.copy()
    read_token = env.pop("IMMUTABILITY_READ_TOKEN", "")
    if admin:
        if not read_token:
            raise ValueError("需要仓库 Administration 只读授权来确认不可变发布设置")
        env["GH_TOKEN"] = read_token
    return subprocess.run(["gh", *args], env=env, stdout=subprocess.PIPE, check=True, timeout=120).stdout


def api(route, *args, admin=False):
    return json.loads(gh("api", "repos/" + REPO + "/" + route, *args, admin=admin))


def check_settings():
    if api("immutable-releases", admin=True).get("enabled") is not True:
        raise ValueError("仓库未启用不可变发布")
    matches = api("git/matching-refs/tags/" + VERSION)
    if not isinstance(matches, list) or any(item["ref"] == "refs/tags/" + VERSION for item in matches):
        raise ValueError("已有同名标签，禁止覆盖")


def check_assets(info, files, sha, draft):
    if (info.get("tag_name") != VERSION or info.get("target_commitish") != sha
            or info.get("draft") is not draft or info.get("prerelease") is not False):
        raise ValueError("发布版本、提交或草稿状态不符")
    assets = info["assets"]
    if len(assets) != len(files) or {a["name"] for a in assets} != {p.name for p in files}:
        raise ValueError("附件清单不完整")
    for path in files:
        asset, = [a for a in assets if a["name"] == path.name]
        if asset["state"] != "uploaded" or asset["digest"] != "sha256:" + tool.digest(path.read_bytes()):
            raise ValueError("远端附件与已核验的签名包不同")


def publish(directory, signature, sha):
    # Verify bytes locally before making any GitHub request, even a draft.
    tool.pack(directory)
    signature_file = directory / (tool.ARCHIVE + ".minisig")
    with signature_file.open("xb") as output:
        output.write(base64.b64decode(signature, validate=True))
    tool.verify(directory)
    files = [directory / (tool.ARCHIVE + suffix) for suffix in ("", ".sha256", ".minisig")]
    check_settings()
    gh("release", "create", VERSION, "--repo", REPO, "--draft", "--target", sha,
       "--title", VERSION, "--notes-file", "docs/release-notes.md", *map(str, files))
    # A draft is editable. Recheck the setting, tag and uploaded bytes before finalizing.
    draft_id = gh("release", "view", VERSION, "--repo", REPO, "--json", "databaseId",
                  "--jq", ".databaseId").decode().strip()
    if not draft_id.isdecimal():
        raise ValueError("无法定位草稿")
    route = "releases/" + draft_id
    check_settings()
    check_assets(api(route), files, sha, True)
    result = api(route, "--method", "PATCH", "-F", "draft=false")
    if result.get("immutable") is not True:
        raise ValueError("已请求发布但未确认锁定，请立即人工核对，勿覆盖版本")
    check_assets(result, files, sha, False)
    if api("git/ref/tags/" + VERSION)["object"]["sha"] != sha:
        raise ValueError("发布标签与签名提交不一致")


if __name__ == "__main__":
    sha = os.environ.get("GITHUB_SHA", "")
    if (os.environ.get("GITHUB_REPOSITORY") != REPO or os.environ.get("GITHUB_REF") != "refs/heads/main"
            or os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch" or not re.fullmatch("[a-f0-9]{40}", sha)):
        sys.exit("只允许从指定仓库的 main 手动发布")
    with tempfile.TemporaryDirectory() as tmp:
        publish(Path(tmp), os.environ.pop("SIGNATURE_B64"), sha)
