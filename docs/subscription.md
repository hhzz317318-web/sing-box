# 本机聚合订阅

基于 233boy/sing-box，保留原作者署名和 GPL-3.0 许可证。
脚本安装、更新与迁移使用 `hhzz317318-web/sing-box` 的 Release；内核继续使用 SagerNet 官方发布。
应先合并代码并等待验证、发布工作流成功，首次生成 `code.tar.gz` 与校验文件后再使用在线安装命令。

## 运行要求

- 原脚本所在的同一台 Linux VPS，仅收集 `/etc/sing-box/conf/*.json`。
- 订阅模块需要 Python 3.9+，无需第三方 Python 包，不使用外部订阅转换服务。
- 建议 Debian 11+ 或 Ubuntu 22.04+；沿用原脚本的 systemd / OpenRC 接口，其他发行版应先在测试 VPS 验证。
- 一个独立域名，例如 `sub.example.com`，A/AAAA 记录指向 VPS。
- 默认 HTTP 80 用于 ACME 验证，HTTPS 443 用于订阅。现有 Caddy 使用其他全局端口时沿用其设置，防火墙与安全组需允许对应端口。
- 端口被其他服务占用时会报错。已有 Caddy 需要导入 `/etc/caddy/sites/*.conf`；原脚本生成的 Caddyfile 已包含该入口，不会覆盖手工维护的配置。

## 全新安装

这条命令会以 root 安装节点管理功能，并配置本机订阅。执行前替换订阅域名。

```bash
bash <(wget -qO- https://raw.githubusercontent.com/hhzz317318-web/sing-box/main/install.sh) --subscription-domain sub.example.com
```

增加 `--subscription-address 203.0.113.10` 可指定节点公网地址，否则自动检测。
订阅域名用于下载订阅，不会强制替换节点原有的 TLS 域名。
暂不配置域名时，按原方式安装，之后运行 `sb sub setup`。

## 迁移已有的 233boy 脚本

这条命令仅备份并更新脚本文件，保留节点、密钥、日志和服务配置，不重装内核。

```bash
bash <(wget -qO- https://raw.githubusercontent.com/hhzz317318-web/sing-box/main/install.sh) --upgrade-script
sb sub setup sub.example.com
```

备份位于 `/etc/sing-box/sh-backup-时间-随机数`。上游脚本原有的 `sb update sh` 仍从上游更新，所以首次迁移需使用上面的入口。
切换后，`sb update sh` 使用本仓库已发布的新版本。
回滚前先运行 `sb sub disable`，然后把对应备份目录的内容复制回 `/etc/sing-box/sh/`。

## 使用本地安装包

仓库尚未发布 Release 时，也可把本次提供的安装包与校验文件上传到 VPS。
先检查 SHA256，再解压到独立目录，使用本地脚本入口。
这里的“本地安装”指从当前目录读取脚本源码，Python 和官方 sing-box 内核等依赖仍可能需要联网下载。

```bash
sha256sum -c sing-box-v1.21-code.tar.gz.sha256
mkdir -p sing-box-v1.21
tar -xzf sing-box-v1.21-code.tar.gz -C sing-box-v1.21
cd sing-box-v1.21
bash install.sh -l --subscription-domain sub.example.com
```

已有节点时，将最后一条替换为以下迁移命令，保留节点和服务配置：

```bash
bash install.sh --upgrade-script -l --subscription-domain sub.example.com
```

## 日常使用

原菜单新增第 11 项“本机聚合订阅”，也可直接运行：

```bash
sb sub setup sub.example.com 203.0.113.10 443
sb sub urls
sb sub refresh
sb sub status
sb sub reset-token
sb sub disable
```

`setup` 的节点地址与 HTTPS 端口可省略，缺少域名时交互输入。
重置令牌或关闭订阅会撤销旧下载链接，已导入客户端的节点凭据仍有效；要撤销节点访问，需要修改节点密码或 UUID。
客户端自行设置订阅更新周期，服务端刷新不会主动推送。

## 客户端与协议范围

| 客户端 | 链接结尾 | 内容 |
| --- | --- | --- |
| v2rayN | `v2rayn.txt` | Base64 节点 URI 列表 |
| Shadowrocket | `shadowrocket.txt` | Base64 节点 URI 列表 |
| Clash Verge / Mihomo | `mihomo.yaml` | 节点、选择组与路由的完整配置 |
| sing-box | `sing-box.json` | sing-box 1.12+ 的完整 TUN 配置 |

在客户端添加对应远程订阅 URL。Mihomo 文件使用合法 YAML 的 JSON 语法，无需 PyYAML。
完整配置默认通过 PROXY 选择组转发，不包含按地区或站点分流规则，可选择节点或 DIRECT。
sing-box 配置启用 TUN，桌面运行需要管理员权限，官方移动端由应用处理 VPN 权限。

支持原脚本创建的 VLESS-REALITY、VMess、Shadowsocks/2022、Trojan、Hysteria2、TUIC、AnyTLS、带认证 SOCKS。
客户端仍需支持相应协议，建议更新客户端及内核。不兼容节点会跳过并在报告中说明。

- HTTP/H2 和 V2Ray QUIC 难以在所有客户端的 URI 中准确表达，因此只导出到完整配置：HTTP/H2 用于 Mihomo、sing-box，V2Ray QUIC 仅用于 sing-box。
- WS、HTTPUpgrade 等回环节点需能找到原脚本管理的 Caddy 入口；导出使用公开域名和端口，不使用后端端口。
- `no-auto-tls` 的手工代理入口无法自动推断，不会猜测后导出。
- Direct 转发规则不作为节点导出；相同连接配置去重，不同凭据保留。
- 直连 TLS 节点沿用原脚本的自签名证书设置并提示；订阅下载的 HTTPS 证书独立。
- 删除最后一个节点后，URI 订阅为空，完整配置仅剩 DIRECT。客户端可能保留上次节点，需要查看其更新结果。

## 安全与维护

订阅链接包含节点凭据，请按密码保管。设置、令牌和报告位于 `/etc/sing-box/subscription/`，不在 Web 根目录。
导出文件在 `/var/lib/sing-box-sub/public/`，默认仅 root 可读；非 root Caddy 仅获其用户组读取权限。
Caddy 只响应四个精确令牌路径，其他路径返回 404，不提供目录列表，响应使用 `Cache-Control: private, no-store`。
服务端私钥、证书私钥与其他本机配置不会进入订阅。

脚本操作结束后自动刷新；直接编辑配置文件后运行 `sb sub refresh`。
节点 JSON 损坏时保留旧订阅，修复后再刷新。用 `sb sub status` 查看兼容性报告。
刷新静态文件不重启 Caddy；开启、重新配置、重置令牌和关闭需要重启 Caddy，可能短暂中断现有连接。
重启前验证完整配置，失败时恢复旧文件和令牌。证书签发、DNS 与公网可达性仍需在 VPS 验证。
卸载脚本前关闭订阅路由并删除导出凭据。

## 开发验证

```bash
python3 -m unittest discover -s tests -v
python3 tests/verify_native.py --download-tools
```

第一条检查协议映射、私钥隔离、特殊字符、IPv6、删除、配置损坏与回滚。
第二条在 Linux 使用官方 sing-box、Mihomo、Caddy 验证配置，并在回环 HTTP 服务上验证令牌与路径隔离。
也可通过 `--sing-box`、`--mihomo`、`--caddy` 指定已有二进制。
测试使用合成凭据和文档保留地址，不连接生产节点。
真实 v2rayN、Shadowrocket 导入和四端连接仍需在目标设备及测试 VPS 验收。
