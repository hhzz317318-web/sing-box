# 一键升级至 v1.30（保留现有节点和 UFW 放行规则）

> 以下命令仅适用于已签名并锁定的 [v1.30 正式包](https://github.com/hhzz317318-web/sing-box/releases/tag/v1.30)。发布前请使用 [v1.29 说明](https://github.com/hhzz317318-web/sing-box/blob/v1.29/README.md)。

**从 v1.29 及更早版本首次升级**，请通过可信渠道核对下方安装器的 SHA-256 后，在 VPS 的 root Bash 终端执行这一行。安装器用内置公钥验证 Minisign 签名，核对包摘要及 GitHub 不可变发布状态，再预检、备份、升级、刷新已启用的订阅并复检。若有直连自签名节点，请先确认 sing-box 客户端为 1.13+。

```bash
(s=$(wget -O- https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh) && sha256sum -c <(echo 'ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14  -') <<<"$s" && bash -c "$s" sb-install --upgrade-script --no-subscription)
```

保留节点配置、密钥、订阅地址和 Hy2 跳跃范围。不会更新内核、修改 UFW 放行规则或重载 UFW。升级后在客户端刷新原订阅即可，无需重新导入。要为已有 IPv4 跳跃节点补齐 IPv6 规则，见下方 [Hy2 端口跳跃](docs/hy2-hopping.md)。

- v1.29 的 `sb update sh` 无法验证新签名。首次使用上面的命令，后续用 `sb update sh` 即可，无需额外刷新。
- 升级中请暂停其他节点和防火墙操作。关键检查复查仍失败时，脚本会自动回滚并复检。若提示复检失败，请保留备份并按[健康门说明](docs/subscription.md#脚本升级与备份)排查。

# 一键安装（无需域名）

**全新 VPS** 先在防火墙和安全组放行 **TCP 80、443**，再在 root 的 **Bash** 终端执行下面一行。需有 `wget` 和 `sha256sum`，请完整复制，保留校验值后的两个空格。

```bash
(s=$(wget -O- https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh) && sha256sum -c <(echo 'ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14  -') <<<"$s" && bash -c "$s")
```

校验通过后安装依赖、sing-box 和 Caddy，自动识别公网 IP，申请并续期 HTTPS 证书。首次签发最多等待 180 秒。按输出放行节点端口，用 `sb sub urls` 查看四类客户端的订阅链接。

- 已有 233boy 脚本、旧域名订阅或首次开启 HTTPS 订阅，请用[保留节点的迁移命令](docs/subscription.md#迁移已有的-233boy-脚本)。
- 需要指定 IP、跳过订阅或使用非 Bash 终端时，见[完整安装命令](docs/subscription.md#全新安装)。依赖检查报错时，见[排查步骤](docs/subscription.md#安装时报订阅依赖检查失败)。

## v1.30 内核更新

安装 v1.30 管理脚本后，运行 `sb update core` 可单独更新到上游最新正式版。更新会短暂中断连接，请避开业务高峰。脚本先检查现有服务和新内核的配置兼容性，切换后重启 sing-box，核对实际 TCP/UDP 入站和已启用的订阅。关键检查复查仍失败时，自动换回旧内核并复检。

更新内核不会重新发布订阅、改动节点、调整 Hy2 跳跃范围或重载 UFW。[查看检查项目和备份位置](docs/subscription.md#内核升级与回滚)

## v1.30 发布签名

- 管理脚本包由维护者离线签名。安装与升级先验签，缺少签名、公钥不匹配、版本不符均停止。在线还会检查发布已锁定，遇到 GitHub API 限流可稍后重试。核对完成后沿用 v1.29 健康门及自动回滚。
- 首次安装或从旧版迁移，安装器摘要是信任起点。可通过独立渠道核对摘要及发布公钥。没有系统 Minisign 时，在线命令临时使用固定摘要的官方验证工具。[使用本地签名包](docs/subscription.md#使用-release-安装包)

## v1.29 升级健康门与证书校验

- 核对 sing-box 的实际 TCP/UDP 入站、节点配置、Hy2 跳跃、UFW 规则以及已启用的四类 HTTPS 订阅。预检异常时停止升级，切换后关键检查失败时恢复旧脚本和旧订阅。不会自动改写 UFW。

- 自签名 Hy2 的订阅、单节点链接和二维码只用 `pinSHA256` 指定证书指纹，移除 `insecure` 和 `allowInsecure`。端口跳跃参数保持不变。更新后请确认客户端能用正确指纹连接，并拒绝错误指纹。
- **自签名 AnyTLS 分享链接会跳过证书验证，未固定证书。** 可改用 sing-box 或 Mihomo 完整订阅，也可为 AnyTLS 配置受信任的域名证书。[查看各类链接的验证方式](docs/subscription.md#节点证书与分享链接)

## v1.28 稳定性增强

- 编辑已有 Hy2 节点时，改端口沿用原跳跃范围，改密码保留跳跃的启停状态。未启用过跳跃的旧节点不会因编辑而自动分配范围。
- 无法确认 UFW 状态时，停止同步并保留已有跳跃规则及记录。修改监听端口后，请自行检查新端口的 UFW 放行情况。
- v1.28 安装器和更新命令在同一文件系统准备完整脚本，检查通过后整体切换。使用 `sb backups` 查看备份文件大小，脚本不会自动删除备份。
- `sb sub health` 分别显示四种客户端的可导入节点数，并只读核对 Hy2 监听端口与运行中的 NAT 规则。任一客户端没有可用节点时会提示并返回非零。

## 安装与订阅安全

- 安装入口和脚本包固定为 `v1.30`。复制时请保留整个命令块，安装器和下载的程序均先校验再执行。校验失败会停止，原管理脚本和节点配置保持不变。
- 直连自签名 TLS 节点在 sing-box 订阅中固定证书公钥，在 Mihomo 订阅中固定证书指纹。**使用此类节点的 sing-box 客户端请先升级至 1.13 或更高版本。** 分享链接能否执行指纹校验取决于客户端和内核，详见[证书与下载校验说明](docs/subscription.md#v130-安全说明)。
- 请把订阅链接当作全部节点的密码保管。链接泄露时，先用 `sb sub reset-token` 撤销旧链接，再更换已泄露的节点密码或 UUID。升级不会自动重置这些凭据。
- 运行 `sb sub health` 可检查 Caddy、凭据文件权限、HTTPS 证书剩余时间、出口 IP 和四类订阅内容。检查只在调用时运行，不写配置、不重启服务、不输出链接或令牌。出口 IP 查询会访问 Cloudflare 或 ipify，订阅检查只连接本机。

使用本 fork 的固定版本升级时，先核对仓库地址和版本。校验值只有在来源可信时才有意义。

## v1.26 脚本优化

保留 Shell 菜单和原有命令。Python 只在处理相关任务时运行，没有新增常驻进程。

- 每次随机选端口只读取一次节点和跳跃范围，重试时复用结果。下次选端口会重新读取配置。
- 每轮刷新订阅只计算一次共享自签名证书的指纹。更换证书后，下次刷新即可生效。
- 订阅和 Hy2 跳跃共用带注释的 JSON 解析逻辑。同步与回滚共用 NAT 规则应用和核验流程，仍只管理脚本标记的规则。
- 简单条件判断改用 Bash 内置功能，减少外部命令调用。修复系统缺少 `shuf` 时脚本可能卡住的问题。

# Hy2 端口跳跃（IPv4 / IPv6）

新建 Hy2 节点时，脚本为节点分配一个监听端口和连续 **3000 个外部 UDP 端口**。双栈节点的 IPv4 和 IPv6 共用一个范围，各用一条 NAT 规则转到同一监听端口。

**已启用 IPv4 跳跃的旧节点**升级后仍保留原配置。要让 IPv6 也使用原范围，请在 v1.30 上执行以下命令。同步会更新受管 NAT 规则，按需重载 UFW 并刷新已开启的订阅。关闭过的节点保持关闭。

```bash
sb hy2-hop sync && sb hy2-hop status
```

首次分配或重新启用跳跃时，运行 `sb hy2-hop setup`。IPv6 需要节点监听 `::`，UFW 开启 IPv6 并支持 `ip6tables` NAT。状态中的 `applied` 对应 IPv4，`applied6` 对应 IPv6。IPv6 未应用时，IPv6 订阅仍用单端口。客户端更新原订阅即可，无需重新导入。

脚本只管理 `/etc/ufw/before.rules` 和 `/etc/ufw/before6.rules` 中带标记的 NAT 规则，不改 UFW 放行清单，不启用防火墙。请分别核对两种地址的 UDP 监听端口放行和云安全组范围。详见 [Hy2 端口跳跃说明](docs/hy2-hopping.md)。

# 本仓库扩展

基于 233boy/sing-box，增加同一台 VPS 的本机节点聚合订阅，面向 v2rayN、Shadowrocket、Clash Verge/Mihomo 和 sing-box。

支持原节点菜单、本机生成、HTTPS 令牌链接、节点变更刷新、保留现有节点的脚本迁移，以及 Hy2 IPv4/IPv6 端口跳跃。
安装、使用、协议限制和验证方式见 [本机订阅说明](docs/subscription.md)。原作者署名与 GPL-3.0 许可证保留。

# 介绍

最好用的 sing-box 一键安装脚本 & 管理脚本

# 特点

- 快速安装
- 无敌好用
- 零学习成本
- 自动化 TLS
- 简化所有流程
- 兼容 sing-box 命令
- 强大的快捷参数
- 支持所有常用协议
- 一键添加 VLESS-REALITY (默认)
- 一键添加 TUIC
- 一键添加 Trojan
- 一键添加 Hysteria2
- 一键添加 AnyTLS
- 一键添加 Shadowsocks 2022
- 一键添加 VMess-(TCP/HTTP/QUIC)
- 一键添加 VMess-(WS/H2/HTTPUpgrade)-TLS
- 一键添加 VLESS-(WS/H2/HTTPUpgrade)-TLS
- 一键添加 Trojan-(WS/H2/HTTPUpgrade)-TLS
- 一键启用 BBR
- 一键更改伪装网站
- 一键更改 (端口/UUID/密码/域名/路径/加密方式/SNI/等...)
- 还有更多...

# 设计理念

设计理念为：**高效率，超快速，极易用**

脚本基于作者的自身使用需求，以 **多配置同时运行** 为核心设计

并且专门优化了，添加、更改、查看、删除、这四项常用功能

你只需要一条命令即可完成 添加、更改、查看、删除、等操作

例如，添加一个配置仅需不到 1 秒！瞬间完成添加！其他操作亦是如此！

脚本的参数非常高效率并且超级易用，请掌握参数的使用

# 文档

本 fork 的安装和升级命令见本页顶部。原项目的通用操作可参考 [233boy 使用文档](https://233boy.com/sing-box/sing-box-script/)。

# 帮助

运行 `sing-box help` 查看当前版本的命令。下方保留上游 v1.0 的帮助示例。反馈问题时，请勿附上订阅链接或节点凭据。

```
sing-box script v1.0 by 233boy
Usage: sing-box [options]... [args]...

基本:
   v, version                                      显示当前版本
   ip                                              返回当前主机的 IP
   pbk                                             同等于 sing-box generate reality-keypair
   get-port                                        返回一个可用的端口
   ss2022                                          返回一个可用于 Shadowsocks 2022 的密码

一般:
   a, add [protocol] [args... | auto]              添加配置
   c, change [name] [option] [args... | auto]      更改配置
   d, del [name]                                   删除配置**
   i, info [name]                                  查看配置
   qr [name]                                       二维码信息
   url [name]                                      URL 信息
   log                                             查看日志
更改:
   full [name] [...]                               更改多个参数
   id [name] [uuid | auto]                         更改 UUID
   host [name] [domain]                            更改域名
   port [name] [port | auto]                       更改端口
   path [name] [path | auto]                       更改路径
   passwd [name] [password | auto]                 更改密码
   key [name] [Private key | auto] [Public key]    更改密钥
   method [name] [method | auto]                   更改加密方式
   sni [name] [ ip | domain]                       更改 serverName
   new [name] [...]                                更改协议
   web [name] [domain]                             更改伪装网站

进阶:
   dns [...]                                       设置 DNS
   dd, ddel [name...]                              删除多个配置**
   fix [name]                                      修复一个配置
   fix-all                                         修复全部配置
   fix-caddyfile                                   修复 Caddyfile
   fix-config.json                                 修复 config.json
   import                                          导入 sing-box/v2ray 脚本配置

管理:
   un, uninstall                                   卸载
   u, update [core | sh | caddy] [ver]             更新
   U, update.sh                                    更新脚本
   s, status                                       运行状态
   start, stop, restart [caddy]                    启动, 停止, 重启
   t, test                                         测试运行
   reinstall                                       重装脚本

测试:
   debug [name]                                    显示一些 debug 信息, 仅供参考
   gen [...]                                       同等于 add, 但只显示 JSON 内容, 不创建文件, 测试使用
   no-auto-tls [...]                               同等于 add, 但禁止自动配置 TLS, 可用于 *TLS 相关协议
其他:
   bbr                                             启用 BBR, 如果支持
   bin [...]                                       运行 sing-box 命令, 例如: sing-box bin help
   [...] [...]                                     兼容绝大多数的 sing-box 命令, 例如: sing-box generate uuid
   h, help                                         显示此帮助界面

谨慎使用 del, ddel, 此选项会直接删除配置; 无需确认
反馈问题) https://github.com/233boy/sing-box/issues
文档(doc) https://233boy.com/sing-box/sing-box-script/
```
