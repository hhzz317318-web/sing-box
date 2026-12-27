# Hy2 IPv4 端口跳跃

实现路径为：`外部 UDP 范围 → IPv4 PREROUTING REDIRECT → 原监听端口 → UFW 过滤 → 同一个 Hy2 进程`。默认范围包含连续 **3000 个端口**，在 `10000–65535` 中随机选择；例如 `20000–22999` 正好是 3000 个，`20000–23000` 则是 3001 个。

新建 Hy2 时默认随机选择一个可用监听端口并写入节点 JSON；显式指定监听端口仍然有效。范围避开已有节点监听端口、当前 UDP 占用、其他节点范围及可识别的其他 UDP DNAT/REDIRECT 规则。后续创建节点也避开已分配范围。已有节点不重新分配监听端口，不修改密码、UUID、证书或密钥。

## 升级与启用

以下命令仅用于升级并首次启用跳跃。已启用跳跃时使用 README 顶部的升级命令即可。使用直连自签名节点的 sing-box 客户端请先升级至 1.13+。升级保留节点和订阅设置；`setup` 会写入 NAT 规则并在 UFW 已启用时重载，已开启的本机订阅随后刷新：

```bash
(
  f=$(mktemp) || exit 1
  trap 'rm -f -- "$f"' EXIT
  wget -qO "$f" https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.29/install.sh &&
  printf '%s  %s\n' 22978441f97742d1218ac2a3d739b25839ada027b488e2309d65d4caf1a9b95f "$f" | sha256sum -c - &&
  bash "$f" --upgrade-script --no-subscription
) && sb hy2-hop setup
```

升级本身不会自动为旧节点开启跳跃。新建 Hy2 节点会自动尝试配置跳跃。用户仍须自行配置目标 UDP 监听端口的 UFW 入站放行；脚本不会增加、删除或调整 UFW 放行清单，不执行 `ufw allow/deny/enable/disable`。云安全组或上游防火墙若过滤外部范围，需要由用户允许该 UDP 范围到达 VPS。

需要已安装并启用的 UFW、`/etc/ufw/before.rules`、IPv4 `iptables` 和 `iptables-restore`。未启用 UFW 或没有该文件时，不自动安装、启用防火墙，只保存分配为待应用；此时订阅继续导出原单端口。准备好后再次执行 `sb hy2-hop setup`，沿用原分配。

## 编辑节点与故障处理

- 用脚本修改 Hy2 监听端口时，跳跃范围和启停状态会随节点文件名一起迁移。请手动核对新监听端口的 UFW 放行规则。只改密码时保留原范围，之前已关闭的跳跃不会被重新开启。
- UFW 明确返回未启用时保留待应用的分配。若查询超时、命令失败、输出无法识别或已应用的规则文件丢失，停止同步并保留现有端口分配与运行规则。状态查询无法确认 UFW 时，`ufw_active` 显示为 `null`。
- 先用 `sb hy2-hop status` 查看记录。修复 UFW 后可用 `sb hy2-hop sync` 按原分配重新同步。启用订阅时可用 `sb sub health` 只读核对跳跃状态与实际运行规则。

## 查看、指定节点与关闭

查看保存的目标端口、范围、启用状态及当前 UFW 状态：

```bash
sb hy2-hop status
```

`nodes` 内的 `port` 为监听端口，`start` / `end` 为外部范围，`enabled` 为节点是否启用跳跃。`applied` 表示上次应用时核验通过，`ufw_active` 是本次查看的 UFW 状态；手工改动防火墙后，用 `sync` 重新核验。

只为指定节点分配或重新启用时，参数是 `/etc/sing-box/conf` 中的完整文件名。以下文件名仅为示例，实际以服务器现有文件为准：

```bash
sb hy2-hop setup Hysteria2-30251.json
```

手工改动节点或防火墙后，同步已有分配，不为其他旧节点额外分配：

```bash
sb hy2-hop sync
```

UFW 默认重载可能保留内置 NAT 链里的旧条目。`setup` / `sync` 会通过只针对 `sb-hy2-` 标记规则的 NAT 事务去重、清理失效项，不清空 NAT 表或过滤链。手工运行 `ufw reload` 后可再执行一次 `sb hy2-hop sync`；关闭跳跃时，即使 UFW 已停用，也会清理本脚本遗留的运行规则。

关闭全部节点的跳跃，移除本脚本的 NAT 规则并刷新订阅，节点继续使用原监听端口：

```bash
sb hy2-hop disable
```

也可以在 `disable` 后指定节点文件名。关闭后保留范围记录，再次 `setup` 沿用同一范围；已删除节点的分配和规则会在节点变更后的同步中清理。脚本菜单或命令实际改变节点后会先同步 NAT，再刷新订阅；查看信息、状态、链接或帮助不触发这些写入。

## 持久保存与规则边界

分配记录位于 `/etc/sing-box/hy2-hopping/state.json`，目录权限 `700`、文件 `600`；只保存节点文件名、索引、目标端口和范围，不保存节点密码或密钥。升级保留该目录。不要删除或手工重写它，否则会失去既有范围记录。

每个启用的节点只增加一条带 `sb-hy2-` 标记的 NAT 规则：

```text
-A PREROUTING -p udp -m addrtype --dst-type LOCAL --dport START:END -m comment --comment sb-hy2-ID -j REDIRECT --to-ports LISTEN_PORT
```

该规则仅匹配发往本机的 IPv4 UDP。脚本只改 `before.rules` 中自己标记的 NAT 部分，保留其他 NAT 和过滤规则；不写 `user.rules`、`before6.rules` 或 sing-box 节点配置。应用前验证 NAT 语法，重载后核验运行规则；失败时恢复此前的规则文件和分配，重载回滚失败会明确报错并把状态标为未应用。

## 客户端

只有 **IPv4 字面地址**且跳跃已应用的 Hy2 节点才导出范围。IPv6 和域名地址继续导出原单端口，避免 IPv6 连接误用仅有 IPv4 的重定向。

| 输出 | 范围字段 | 跳跃间隔 |
| --- | --- | --- |
| sing-box JSON | `server_ports: ["START:END"]` | `hop_interval: "30s"` |
| Mihomo / Clash Verge | `ports: "START-END"` | `hop-interval: 30` |
| v2rayN / Shadowrocket 订阅与直接分享链接 | 原监听端口 + `mport=START-END` | 由兼容客户端按其默认值处理 |

URI 保留数字监听端口，避免部分 GUI 无法解析范围端口。客户端及所选内核必须支持 `mport` / Hy2 跳跃；旧版本可能忽略参数而继续单端口连接，可改用兼容的 sing-box 或 Mihomo 配置。该项目验证了导出格式和官方内核，未自动操控 v2rayN 或 Shadowrocket 应用。

## 验证

自动测试涵盖随机范围冲突、持久保存、保留旧节点、多个节点、只改 NAT、UFW 未启用、重复执行、删除与关闭、校验/重载失败回滚、四类订阅和脚本钩子。Linux CI 使用两个临时网络命名空间运行真实 sing-box Hy2 客户端和服务端：过滤表仅允许原 UDP 监听端口，保持十条 INPUT 规则不变，抓取跳跃前的外部 UDP 目的端口并验证隧道持续收发。测试不连接生产 VPS。

实际服务器应在 `setup` 后查看范围，再用支持 Hy2 跳跃的客户端更新订阅并连接。UFW 的 `status` 清单不会显示这些 NAT 规则；查看运行规则可用：

```bash
iptables -t nat -S PREROUTING
```
