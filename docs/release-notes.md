基于 233boy/sing-box，新增同一台 VPS 本机节点聚合订阅。

- 分别输出 v2rayN、Shadowrocket、Mihomo、sing-box 订阅。
- 增删改节点后自动刷新；保留原节点管理菜单。
- 本机生成，使用独立 HTTPS 域名和随机令牌，支持重置与关闭。
- Caddy 配置验证或启动失败时恢复旧配置。
- 安装与更新使用本仓库的 Release，并检查安装包 SHA256。
- 新增保留现有节点配置的脚本迁移选项。

完整配置与协议限制见 docs/subscription.md。
