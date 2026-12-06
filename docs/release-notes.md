v1.22：订阅下载升级为自动识别公网 IP，保留 HTTPS，无需域名。

- 全新安装默认检测公网 IPv4/IPv6，启用四类客户端订阅。
- 使用 Let's Encrypt shortlived IP 证书，由 Caddy 自动续期。
- 验证证书链及 IP 地址后才返回下载链接；失败时恢复旧订阅和 Caddy 配置。
- 支持旧域名订阅迁移，保留现有节点与密钥。
- 修正无 SNI / NAT 场景的 IP 证书选择，支持 IPv6 URL。
- README 顶部改为不含域名或固定 IP 的一键安装和升级命令。
- 新增公网 IP 探测、迁移、证书信任与 IPv4/IPv6 HTTPS 验证。

需 Caddy 2.11.1+、Python 3.9+，并保持公网证书验证端口可达。详见 docs/subscription.md。
