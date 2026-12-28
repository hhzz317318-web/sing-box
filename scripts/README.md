# v1.30 签名发布维护说明

普通推送和 PR 只运行测试。发布需要维护者离线签名和在受控的主分支手动触发。安装包和升级包使用同一个分离签名。正式私钥、口令和备份不得放入仓库、CI、构建目录或 VPS。

## 首次建立信任

1. 在独立离线环境中为本项目创建一对专用 Minisign Ed25519 密钥。使用强口令保护私钥，保留加密离线备份。Minisign 2.x 使用 `minisign -G -E`，0.12 使用 `minisign -G`。勿把测试夹具的无口令参数用于正式密钥。
2. 只将公钥文件带到代码工作区。在独立渠道核对公钥后，用下面的工具同时更新安装器、更新器、校验器和文档中的摘要。此命令会改写本地文件，先检查工作区差异。`UNCONFIGURED` 表示没有正式公钥，在此状态下打包、安装和升级均会停止。
3. 在 GitHub 仓库安全设置启用 [不可变发布](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases)。为仓库配置 `IMMUTABILITY_READ_TOKEN`，仅授予本仓库 Administration 读取权限，用于[查询锁定开关](https://docs.github.com/en/rest/repos/repos#check-if-immutable-releases-are-enabled-for-a-repository)。默认工作流令牌负责写入 Release。只读凭据不用于发布。
4. 保护主分支和工作流修改权限。另行保存并通过独立可信渠道公布公钥及安装器的 SHA-256，特别是首次安装和旧版迁移时。公钥变更须重新核对并通过可信的新安装器迁移。旧更新器不会接受包内自行更换的公钥。

```bash
python3 -B scripts/release_tool.py configure /path/to/minisign.pub
```

## 准备待签内容

只签署已经审查且通过测试的同一版本。修改代码后运行 `python3 -B scripts/release_tool.py refresh` 更新校验链。确认安装命令、版本、文档与最终提交一致。检查工作区只含公开文件，不要提交交接文档、临时密钥、测试产物或本地的 README 交接段。

本地测试依赖 Python 3.9+、Linux、Bash、jq、OpenSSL 和 Minisign。测试会在临时目录用一次性密钥对副本重新绑定公钥，不读取正式私钥。使用新的空目录打包，工具不会覆盖现有包。

```bash
python3 -B -m unittest discover -s tests -v
python3 -B scripts/release_tool.py pack .test-output/to-sign
```

在离线环境核实待签的 `code.tar.gz` 与审查过的源码一致，确认版本号、公钥、安装器和摘要。签名涵盖整个归档，包括版本、安装器、更新器和校验器。在离线设备的包目录中执行签名命令。私钥文件路径仅为示例。

```bash
minisign -S -s /secure/offline/minisign.key -m code.tar.gz -x code.tar.gz.minisig
```

带回的文件仅需 `code.tar.gz.minisig`，与包和校验文件放在同一目录。以下两条命令验证签名、精确版本和源码，再输出分离签名的单行 Base64。切勿提交私钥文件的 Base64。

```bash
python3 -B scripts/release_tool.py verify .test-output/to-sign
python3 -c "import base64,pathlib; print(base64.b64encode(pathlib.Path('.test-output/to-sign/code.tar.gz.minisig').read_bytes()).decode())"
```

## 正式发布与恢复

只有明确决定正式发布时，才在 GitHub Actions 的 Verify and release 工作流选择 main 并把上一步输出填入 `signature_b64`。工作流在测试通过后重新打包，校验离线签名与源码，核对仓库开关和同名标签，创建含三个附件的草稿，重新核对开关及附件后再发布。最后确认返回的 `immutable`、标签提交及三份摘要。签名不一致时核对提交、压缩工具版本和文件内容，禁止改用未签名发布。

发布前出错时先检查是否已有草稿，不要复用不明草稿。发出发布请求后若核对失败，应立即核实线上状态，已发布的版本不可覆盖。发布后另行核对 GitHub 版本、附件、安装器和文档。发现问题时暂停推广，修正后使用新版本发布。原版本的本机健康门仍可回滚上次切换的脚本和订阅。

[Minisign 官方说明](https://jedisct1.github.io/minisign/) · [GitHub 发布完整性验证](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/verify-release-integrity)
