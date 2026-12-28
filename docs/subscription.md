# 本机聚合订阅：公网 IP + HTTPS

基于 233boy/sing-box，保留原作者署名和 GPL-3.0 许可证。
脚本安装、更新和迁移使用本 fork 的 Release；sing-box 内核与 Caddy 使用各自官方发布。
从 v1.22 起，订阅下载自动使用公网 IP，不需要域名、DNS 解析或手工导入证书。

以下命令仅适用于 v1.30 正式发布后。此前请用 [v1.29 说明](https://github.com/hhzz317318-web/sing-box/blob/v1.29/docs/subscription.md)。

## 运行要求

- 原脚本所在的同一台 Linux VPS，仅收集 `/etc/sing-box/conf/*.json`。
- Python 3.9+、系统 CA 根证书、Caddy 2.11.1+，不使用第三方订阅转换服务。
- 建议 Debian 11+ 或 Ubuntu 22.04+，沿用原脚本的 systemd / OpenRC 接口。
- VPS 必须有可从公网访问的 IPv4 或 IPv6。安装时优先检测 IPv4，再尝试 IPv6；私网、回环、组播和文档保留地址不会被接受。
- 默认 TCP 80 用于证书验证，TCP 443 用于 HTTPS 订阅，需在 VPS 防火墙及云平台安全组放行；节点端口另按安装输出放行。
- 使用其他 HTTPS 端口时仍需让证书验证访问公网 TCP 80，或将公网 TCP 443 正确转发给 Caddy；证书验证不能改成任意公网端口。
- 已有其他 Web 服务占用端口时会报错，不会接管其配置。已有 Caddy 需要导入 `/etc/caddy/sites/*.conf`。

## 全新安装

日常安装可以直接复制 [README 的单行命令](../README.md#一键安装无需域名)。需要传入额外参数或当前终端未运行 Bash 时，可用下面的完整命令。它会以 root 安装节点、依赖和 Caddy，并默认开启公网 IP HTTPS 订阅。

```bash
(
  f=$(mktemp) || exit 1
  trap 'rm -f -- "$f"' EXIT
  wget -qO "$f" https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh &&
  printf '%s  %s\n' ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14 "$f" | sha256sum -c - &&
  bash "$f"
)
```

默认无需填写域名或 IP。以下参数都加在上方 `bash "$f"` 之后、右括号之前。检测失败或 NAT 出口特殊时，可以增加 `--subscription-address` 并在后面填写实际公网 IP。
只安装节点、不配置订阅时，增加 `--no-subscription`。
`--subscription` 可显式开启订阅，行为与默认相同。

IP 探测通过 HTTPS 查询公网地址，不会上传节点内容、密码或私钥。
节点自身原有的域名、SNI、传输和 TLS 配置不会被订阅下载地址强制替换。

## 迁移已有的 233boy 脚本

这条命令备份并更新脚本，保留现有节点、密钥和服务配置，自动识别公网 IP 并启用 HTTPS 订阅：

```bash
(
  f=$(mktemp) || exit 1
  trap 'rm -f -- "$f"' EXIT
  wget -qO "$f" https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh &&
  printf '%s  %s\n' ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14 "$f" | sha256sum -c - &&
  bash "$f" --upgrade-script
)
```

仅在从未配置过订阅时，迁移命令才会在脚本升级完成后另行执行首次订阅设置。首次设置失败时可单独运行 `sb sub setup` 重试。已配置或已关闭的订阅沿用原设置，升级不会重置令牌、地址或开启状态。
仅升级管理脚本时，增加 `--no-subscription`。此选项阻止首次配置，已开启的订阅仍会自动刷新并复检。

已使用本项目 v1.29 或更早版本时，请先用上面的安装器迁移。旧版 `sb update sh` 无法验签。已安装 v1.30 或更高版本时，后续更新可直接用 `sb update sh`。仅在需要首次启用或主动更改订阅时运行 `sb sub setup`。
仅更新脚本不会自动更换旧版正在工作的域名路由；运行 setup 才会申请 IP 证书、切换下载入口。
旧版 `--subscription-domain` 参数会明确报错，避免继续依赖域名。

Caddy 太旧时，先运行 `sb update caddy`，再运行 `sb sub setup`。
健康门回滚无需关闭订阅。主动运行 `sb sub disable` 会撤销下载地址。

### 保持现有节点和订阅入口升级

从 v1.29 及更早版本升级时，请用 [README 的单行升级命令](../README.md)或下面的完整命令。两种方式都先校验 v1.30 安装器、签名、摘要及不可变发布状态，再执行健康门，保留节点配置、密钥、订阅令牌和 Caddy 路由。不重新申请证书。

```bash
(
  f=$(mktemp) || exit 1
  trap 'rm -f -- "$f"' EXIT
  wget -qO "$f" https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh &&
  printf '%s  %s\n' ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14 "$f" | sha256sum -c - &&
  bash "$f" --upgrade-script --no-subscription
)
```

成功后只需在客户端更新原订阅。已关闭订阅的服务器可单独运行 `sb sub setup` 主动开启订阅。

## 内核升级与回滚

安装 v1.30 管理脚本后，用 `sb update core` 更新到上游最新正式版，或用 `sb update core v1.14.11` 指定版本。若版本相同，直接退出。更新会重启 sing-box，现有连接可能中断。请暂停其他配置和防火墙操作。

1. **预检**　下载到临时目录，核对官方 SHA-256。与脚本升级共用同一组锁，依次核对服务、实际入站、Hy2 跳跃和 UFW。订阅已开启时还按下方健康门标准核对 Caddy、证书、凭据、导出和四类 HTTPS 下载。原有故障未通过复查时，保留正在运行的内核。
2. **切换**　备份配置和已启用的订阅，核对候选内核版本，用它检查现有配置。在同一目录保留旧内核，原子替换程序并重启 sing-box。备份或配置检查失败会在替换前停止。
3. **复检**　核对新程序实际持有的 TCP/UDP 入站，复用 `sb sub health` 的升级检查，比较前后状态。不会刷新订阅或改变地址，订阅关闭时跳过订阅下载，仍检查入站、Hy2 和 UFW。关键检查失败会等待 2 秒复查一次。
4. **回滚**　重启失败或复查仍有异常时，自动换回旧内核，重启并复检。即使恢复成功，更新命令也会返回失败。脚本不会覆盖外部修改的配置或重载 UFW。若提示回滚或复检失败，请保留备份，核对 `sb v`、服务状态、`sb hy2-hop status` 和已开启订阅的 `sb sub health`。断电或强制终止进程后也需人工复核。

升级成功后，旧程序保留在 `/etc/sing-box/bin/.program-previous.*`。配置及已启用的订阅备份在 `/etc/sing-box/upgrade-data-*`，含敏感信息，请勿分享。用 `sb backups` 查看占用。

## 脚本升级与备份

`sb update sh` 由已安装版本执行。**从 v1.29 及更早版本首次升级须用上方安装器才能启用验签**。从 v1.30 起，后续升级管理脚本直接运行 `sb update sh`，无需追加 `sb sub refresh`。`sb update caddy` 仍单独检查配置和服务，启动失败时恢复原程序。

从 v1.28 起，安装器和脚本更新命令先在原目录旁准备完整副本，保留自定义文件，校验代码后通过 Linux 目录交换整体切换。切换后复核失败会尝试换回旧目录。如果文件系统不支持目录交换，升级会停止，原脚本目录保持可用。节点、订阅设置与 UFW 配置位于脚本目录之外。

1. **预检。** 请暂停其他管理操作。核对 sing-box 服务、实际由该程序持有的 TCP/UDP 监听、节点及凭据文件、Hy2 跳跃状态、受管 NAT 规则和 UFW 放行清单。已开启订阅时，用原版生成逻辑核对旧文件，检查 Caddy、凭据权限与四类 HTTPS 下载。已有关键故障会阻止切换。
2. **备份与切换。** 旧脚本保留在 `/etc/sing-box/sh-backup-*`，配置、证书、规则文件、已开启订阅的导出及报告另存到仅 root 可访问的 `/etc/sing-box/upgrade-data-*`。备份含敏感信息，请勿分享。用 `sb backups` 查看占用，不会自动删除备份。
3. **刷新和复检。** 仅刷新原先已开启的订阅。复用 `sb sub health`，核对四种导出内容、证书链、地址、节点数和运行状态，再对比入站、配置及 UFW。关键检查失败时等待 2 秒再查一次。出口 IP 探测失败或不一致、有效证书不足 24 小时到期只告警。手动健康检查仍会报告这些异常。
4. **失败处理。** 无法刷新、关键检查复查仍失败或发现配置变化时，撤销本次订阅发布和脚本切换，复检旧版本并返回失败。只回滚本次写入，不覆盖外部修改的节点、密钥、订阅设置或防火墙，不重载 UFW。若仍异常，保留备份，检查 `sb v`、`sb sub health`、`sb hy2-hop status` 及服务状态后再重试。断电或进程被强制终止后需要人工复核。

## v1.30 安全说明

**发布签名。** 首次运行前，通过独立渠道核对一键命令里的安装器 SHA-256。固定摘要的安装器和随后的管理脚本均内置 Minisign Ed25519 公钥，不从下载位置获取新公钥。`code.tar.gz.minisig` 签署整个压缩包，包含安装器、版本和代码校验器。先验签再读取包内文件。缺少签名、密钥不符、摘要或版本不匹配均停止。在线安装还会核对 GitHub API 中不可变的正式版本和三个已上传附件的摘要。网络失败或 API 限流时请稍后重试。自动回滚直接恢复本机原目录，允许还原升级前的 v1.29。

优先使用系统 `minisign`。在线缺少时，临时下载官方 Minisign 2.0.1 的 Linux 压缩包，验证固定 SHA-256 后使用对应架构的程序。若临时目录不允许执行，请先通过系统包管理器安装 `minisign`。脚本不处理维护者的私钥。

**安装与更新。** README 单行安装命令和本页完整命令都固定下载 `v1.30/install.sh`，先核对 SHA-256 再执行。单行安装命令在 Bash 变量中保存待执行的脚本，完整命令使用临时文件。安装器只下载同版本脚本包，校验压缩包和内置检查器，再由检查器核对版本、文件类型和执行代码的摘要。首次安装默认使用 sing-box 1.14.11、Caddy 2.11.9 和 jq 1.8.2。仅在需要下载安装时核对相应的 amd64 或 arm64 摘要，已有 jq 和通过系统包管理器安装的依赖沿用系统管理方式。

- `sb update sh` 可以指定更高的已签名版本，拒绝下载降级。原有 `sb update core`、`sb update sh` 和 `sb update caddy` 不指定版本时仍查询最新正式版，再按确定的标签下载。升级管理脚本不会自动替换已安装的内核或 Caddy。
- 其他版本使用 GitHub 官方仓库该标签下的精确文件名和 SHA-256 摘要。旧版本缺少摘要、API 限流或校验不一致时会停止。请勿通过关闭 HTTPS 验证绕过检查。`-l` 和 `-f` 使用操作者提供的本地文件，请先独立核实来源。
- 安装器中的固定摘要能检测下载文件被替换。若复制命令的页面本身被篡改，攻击者也可能替换命令中的摘要。请从可信渠道核对入口和摘要。这里没有假设每个上游都提供可独立验证的签名。

### 节点证书与分享链接

订阅下载的 HTTPS 证书只保护下载过程。下表说明客户端连接节点时如何验证服务端身份。直连自签名节点沿用原有 `bin/tls.cer` 和私钥。

| 导入方式 | 直连自签名节点的验证方式 |
| --- | --- |
| Hy2 分享链接、二维码、v2rayN 和 Shadowrocket 订阅 | 用 `pinSHA256` 指定服务端证书的 SHA-256 指纹。从 v1.29 起不再发送 `insecure` 或 `allowInsecure`，保留原有的 SNI、ALPN、混淆和跳跃参数（如有）。 |
| AnyTLS 分享链接、二维码、v2rayN 和 Shadowrocket 订阅 | **未固定证书**。链接包含 `insecure=1` 和 `allowInsecure=1`，允许客户端跳过证书验证。需要校验身份时请用下列完整配置，或给 AnyTLS 节点配置受信任的域名证书。 |
| sing-box 1.13+ 完整配置 | 使用 `certificate_public_key_sha256` 固定公钥，适用于 Hy2 和 AnyTLS 等直连自签名节点。 |
| Mihomo 完整配置 | 使用 `fingerprint` 固定整张证书，保持 `skip-cert-verify: false`。 |

[Hy2 URI 规范](https://v2.hysteria.network/docs/developers/URI-Scheme/)定义了 `pinSHA256`。具体执行方式取决于客户端版本和内核。例如 [v2rayN 7.25.6](https://github.com/2dust/v2rayN/blob/7.25.6/v2rayN/ServiceLib/Handler/Fmt/Hysteria2Fmt.cs#L154-L174) 读到指纹后仍可能在内部开启跳过常规验证。请在临时副本中只改动一位指纹，断开旧连接并重新连接同一节点。正确指纹能连、错误指纹被拒绝才能确认当前组合有效。若仅带指纹的自签名链接无法连接，优先改用完整配置。

[AnyTLS URI 规范](https://github.com/anytls/anytls-go/blob/main/docs/uri_scheme.md)没有定义通用的证书固定参数。v2rayN 7.25.6 的[通用解析器](https://github.com/2dust/v2rayN/blob/7.25.6/v2rayN/ServiceLib/Handler/Fmt/BaseFmt.cs#L185-L199)可读取 `pcs`，但其 [sing-box 配置生成器](https://github.com/2dust/v2rayN/blob/7.25.6/v2rayN/ServiceLib/Services/CoreConfig/Singbox/SingboxOutboundService.cs#L433-L477)未把这个字段转换为证书校验配置。此处不向 AnyTLS 链接添加未经验证的指纹参数。使用受信任域名证书的 AnyTLS 节点保留常规验证，不加跳过验证参数。REALITY 和反向代理节点维持原有验证方式。

更换节点证书后执行 `sb sub refresh`，并更新客户端订阅。证书缺失、无效或无法提取公钥时保留上一批订阅，避免下发缺少固定值的配置。此时旧凭据未被撤销。若因节点证书异常无法重置令牌，可用 `sb sub disable` 紧急停用订阅下载。

### 按需检查

运行 `sb sub health` 或在订阅菜单选择 7。它检查 Caddy 服务状态、证书链和订阅地址，核对本机 HTTPS 返回的四份文件与磁盘内容，并按当前节点和证书在内存中重新生成订阅进行比对。剩余时间不足 24 小时会提示检查续期。命令不修改节点、令牌、跳跃范围或 UFW，不启动守护进程，也不会自动修复。

文件核对 4/4 仅表示四份下载内容与本机文件一致。健康检查还会显示四个客户端各自能导入多少节点，以及是否有跳过记录。任一客户端为零时，检查会返回非零，详情可用 `sb sub status` 查看。删除最后一个节点后仍会清空导出内容，不会恢复已经删除的节点。

有跳跃记录时还会核对监听端口和当前内核中的受管 NAT 规则。双栈节点分别核对 IPv4 和 IPv6。旧版 IPv4 跳跃升级后需运行 `sb hy2-hop sync` 才会补齐 IPv6，沿用原范围。同步会按需重载 UFW，并刷新已启用的订阅。详情见 [Hy2 双栈跳跃](hy2-hopping.md)。健康检查发现规则缺失、重复、分配未应用或状态无法确认时只提示检查，不会重载 UFW。未配置过跳跃时跳过这一步。

Linux 下还会检查设置、IP 订阅的 Caddy 站点配置及四份导出文件的所有者与权限。设置仅允许 root 读写，站点配置和导出文件可额外授权配置的 Caddy 服务组读取。健康检查不会改动文件权限或撤销节点凭据。显示链接时会单独提示泄露风险。已启用 Hy2 跳跃的节点会在兼容性报告中提示外部 UDP 范围和单端口回退风险。

公网 IP 订阅会按原地址族查询 Cloudflare 或 ipify 的出口 IP，不携带令牌。多地址或 NAT 环境下出口 IP 不同不一定表示故障。旧域名订阅跳过此项。订阅关闭、未配置、发现异常或无法完成检查时返回非零。回环校验无法证明外部安全组放行或公网续期成功。

## 使用 Release 安装包

从 [v1.30 Release](https://github.com/hhzz317318-web/sing-box/releases/tag/v1.30) 下载 `code.tar.gz`、`code.tar.gz.minisig`、`code.tar.gz.sha256`，并放到同一新目录。另取 v1.30 的 `install.sh`，把下方摘要与独立可信渠道核对。请先安装系统 `minisign`。保留原订阅升级时，在该目录执行以下命令。

```bash
printf '%s  %s\n' ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14 install.sh | sha256sum -c - &&
bash install.sh --upgrade-script --no-subscription -l
```

已有节点且首次开启 HTTPS 订阅时，校验安装器后执行 `bash install.sh --upgrade-script -l`。全新安装使用 `bash install.sh -l`。本地模式只接收签名包，不再复制当前目录的源码。此路径不会查询线上锁定状态，仍需验签、匹配安装器固定版本和摘要。安装依赖与内核可能需要联网。

## 日常使用

原菜单第 11 项为“本机聚合订阅”。直接运行：

```bash
sb sub setup
sb sub urls
sb sub refresh
sb sub status
sb sub health
sb sub reset-token
sb sub disable
```

`setup` 自动识别公网 IP；也可按 `sb sub setup 公网IP HTTPS端口` 的顺序显式指定，两项均可省略。
公网 IP 改变后重新运行 setup，客户端也需要导入新地址。
重置令牌或关闭订阅只撤销订阅下载链接，已导入的节点凭据仍有效；要撤销节点访问，需要更改节点密码或 UUID。
客户端自己设置订阅更新周期，服务端不会主动推送。

## HTTPS 与自动续期

IP 证书由 Let's Encrypt 的 `shortlived` ACME 配置签发，证书有效期约 160 小时。
Caddy 持续运行时会自动管理续期，不需要额外的 cron 任务；请保留 Caddy 的证书存储目录并保持验证端口可达。
参考 [Let's Encrypt IP 证书说明](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability/) 和 [Caddy ACME 配置](https://caddyserver.com/docs/caddyfile/directives/tls#acme)。

首次 setup 会等待证书，校验证书链及 IP 地址均正确后才打印新的订阅链接。
不会降级为 HTTP，也不会把不受信任的自签名证书视为签发成功。
检测通过的节点连接参数仍可能有原脚本的自签名 TLS 设置，这与订阅下载的 HTTPS 证书用途不同。

为兼容 IP 连接通常不发送 SNI 的客户端和 NAT 网络，脚本会在 Caddy 全局配置里添加带标记的 `default_sni 公网IP`。
原全局选项会保留；如果用户已手动设置其他 default_sni，setup 会报错而不覆盖。
关闭订阅时移除本模块管理的 default_sni，其他站点配置保留。

如果证书未就绪或 Caddy 验证、启动失败，脚本会恢复旧订阅配置、令牌和 Caddyfile，并报告失败。
节点安装已完成时仍保留节点；修复端口或证书问题后运行 `sb sub setup` 重试。
可用 `journalctl -u caddy`（systemd）或对应 OpenRC 日志排查证书签发失败。

## 安装时报“订阅依赖检查失败”

旧版可能在 `python3` 和 `ca-certificates` 已安装时仍报告失败：Python 的默认 CA 路径可能与系统证书包不同，也可能使用按需加载的 CA 目录。
从 v1.23 起，预检会尝试显式加载系统证书包，兼容 CA 目录延迟加载；依赖安装后会运行系统 CA 更新工具。
证书链和 IP 地址仍须在实际 HTTPS 握手中通过校验。

已有节点时，在 VPS 的 root 终端执行以下命令。它会备份并更新脚本、保留节点，然后重新配置订阅；该过程会安装依赖并可能重启 Caddy：

```bash
(
  f=$(mktemp) || exit 1
  trap 'rm -f -- "$f"' EXIT
  wget -qO "$f" https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh &&
  printf '%s  %s\n' ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14 "$f" | sha256sum -c - &&
  bash "$f" --upgrade-script
)
```

仍失败时，查看错误中的 CA 路径，并执行下面的只读检查；请保留完整输出供排查：

```bash
python3 -c 'import ssl,sys; print(sys.version); print(ssl.get_default_verify_paths()); print("loaded_ca =", len(ssl.create_default_context().get_ca_certs()))'
python3 /etc/sing-box/sh/src/subscription.py check-ca
```

`loaded_ca = 0` 单独不能证明系统缺少根证书；`check-ca` 使用订阅模块的实际加载逻辑。
系统证书包损坏时，需要先用系统包管理器修复 `ca-certificates`。无需关闭 TLS 验证或改用 HTTP。

## 四类客户端

| 客户端 | 链接结尾 | 内容 |
| --- | --- | --- |
| v2rayN | `v2rayn.txt` | Base64 节点 URI 列表 |
| Shadowrocket | `shadowrocket.txt` | Base64 节点 URI 列表 |
| Clash Verge / Mihomo | `mihomo.yaml` | 节点、选择组和路由的完整配置 |
| sing-box | `sing-box.json` | sing-box 1.12+ 完整 TUN 配置 |

在客户端添加对应的远程订阅 URL。IPv6 地址会自动加方括号。
Mihomo 文件使用合法 YAML 的 JSON 语法，无需 PyYAML。
完整配置默认使用 PROXY 选择组，不含按地区或站点分流规则；桌面运行 TUN 配置需要相应的管理员权限。

支持原脚本创建的 VLESS-REALITY、VMess、Shadowsocks/2022、Trojan、Hysteria2、TUIC、AnyTLS、带认证 SOCKS。
HTTP/H2 只导出到能完整表达它的 Mihomo、sing-box 配置；V2Ray QUIC 仅导出到 sing-box。
回环监听的 WS 等节点需要能找到原脚本管理的 Caddy 公开入口，手工 no-auto-tls 入口不会被猜测导出。
Direct 转发不作为节点导出；相同连接配置去重，不同凭据保留。
删除最后一个节点后 URI 订阅为空，完整配置只剩 DIRECT，客户端可能保留上次更新的节点。

## 安全与维护

订阅 URL 含访问令牌，持有链接即可下载节点凭据，请按密码保管。设置、令牌和报告在 `/etc/sing-box/subscription/`，不在 Web 根目录。
导出文件在 `/var/lib/sing-box-sub/public/`，默认仅 root 可读；非 root Caddy 仅获其用户组读取权限。
只响应四个精确令牌路径，其他路径返回 404，不提供目录列表，响应使用 `Cache-Control: private, no-store`。
服务端私钥、证书私钥和其他本机配置不会进入订阅。

节点或反向代理配置实际变化后自动刷新；查看状态、链接、版本和帮助不会刷新，取消修改也不会刷新。直接编辑配置后运行 `sb sub refresh`。
订阅先在私有目录中生成完整的一批文件；Linux 使用原子目录链接切换，写入或切换失败时保留旧的一批文件及报告。旧版普通导出目录在首次刷新时迁移，无需重置订阅 URL。
节点 JSON 损坏时保留旧订阅；兼容性报告可用 `sb sub status` 查看。
刷新静态文件不重启 Caddy；setup、重置令牌和关闭订阅会重启 Caddy，可能短暂中断其现有连接。
手工重建 Caddyfile 或运行 fix-caddyfile 后，请重新运行 setup，以恢复 IP 连接所需的默认 SNI 配置。
卸载脚本前先关闭订阅路由并删除导出凭据。

## 开发验证

```bash
python3 -m unittest discover -s tests -v
python3 tests/verify_native.py --download-tools
```

单元与 Linux Bash 测试覆盖 IP 检测回退、迁移、凭据隔离、CA 路径异常及延迟加载、依赖修复、证书就绪检查和配置回滚。
官方内核验证包括真实 Caddy 配置中的 ACME IP/shortlived 策略、IPv4/IPv6 HTTPS、正确证书信任、错误 IP/不受信任证书拒绝、路径隔离和令牌撤销。
回环 HTTPS 使用只存在于临时目录的测试 CA，不安装到系统信任库，也不向公共 CA 申请测试证书。
可通过 `--sing-box`、`--mihomo`、`--caddy` 指定已有二进制。
真实公网 IP 证书签发、Linux 服务生命周期及四端实际连接仍需要在目标 VPS 和客户端验收。
