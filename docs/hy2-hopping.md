# Hy2 IPv4 / IPv6 端口跳跃

IPv4 与 IPv6 共用相同的外部 UDP 范围。两个地址族分别在 PREROUTING 链用 REDIRECT 转到原监听端口，再经过 UFW 过滤，最后交给同一个 Hy2 进程。默认范围包含连续 **3000 个端口**，在 `10000–65535` 中随机选择；例如 `20000–22999` 正好是 3000 个，`20000–23000` 则是 3001 个。

新建 Hy2 时默认随机选择一个可用监听端口并写入节点 JSON；显式指定监听端口仍然有效。范围避开已有节点监听端口、当前 UDP 占用、其他节点范围及可识别的其他 UDP DNAT/REDIRECT 规则。后续创建节点也避开已分配范围。已有节点不重新分配监听端口，不修改密码、UUID、证书或密钥。

## 升级与启用

以下命令在 v1.30 正式发布后用于升级并首次启用跳跃。请先通过可信渠道核对安装器 SHA-256。已启用 IPv4 跳跃时请使用 README 顶部的升级命令，再按本节下方说明补齐 IPv6 规则。使用直连自签名节点的 sing-box 客户端请先升级至 1.13+。升级保留节点和订阅设置；`setup` 会写入 NAT 规则并在 UFW 已启用时重载，已开启的本机订阅随后刷新：

```bash
(
  f=$(mktemp) || exit 1
  trap 'rm -f -- "$f"' EXIT
  wget -qO "$f" https://raw.githubusercontent.com/hhzz317318-web/sing-box/v1.30/install.sh &&
  printf '%s  %s\n' ce53f2f3035b3ea58754cba8b1b6e9a0c30ecb9d37741affbd05c55966a15b14 "$f" | sha256sum -c - &&
  bash "$f" --upgrade-script --no-subscription
) && sb hy2-hop setup
```

升级本身不会自动为旧节点开启跳跃。新建 Hy2 节点会自动尝试配置跳跃。用户仍须自行配置目标 UDP 监听端口的 UFW 入站放行；脚本不会增加、删除或调整 UFW 放行清单，不执行 `ufw allow/deny/enable/disable`。云安全组或上游防火墙若过滤外部范围，需要由用户允许该 UDP 范围到达 VPS。

### 旧节点补齐 IPv6

已有 IPv4 分配的服务器升级时不改防火墙。升级到 v1.30 后，使用下面的命令让双栈节点沿用旧范围，关闭的跳跃保持关闭。同步会按需重载 UFW 并刷新已开启的订阅。请在客户端更新原订阅。已启用订阅时可用 `sb sub health` 复核。

```bash
sb hy2-hop sync && sb hy2-hop status
```

| 条件 | IPv4 | IPv6 |
| --- | --- | --- |
| 节点通配监听地址 | `::` 或 `0.0.0.0` | `::` |
| UFW 规则文件 | `/etc/ufw/before.rules` | `/etc/ufw/before6.rules` |
| NAT 工具 | `iptables` 和 `iptables-restore` | `ip6tables` 和 `ip6tables-restore` |
| 上次应用状态 | `applied` | `applied6` |

UFW 需要已启用。IPv6 还需内核支持 IPv6 NAT、`/etc/default/ufw` 设置 `IPV6=yes`。脚本不会改这个开关。未启用 UFW 时只保存待应用的分配。首次同步若缺少 IPv6 条件，IPv4 仍可使用原范围，IPv6 不导出跳跃参数。准备好后再次运行 `sb hy2-hop sync`。若已管理的 IPv6 规则文件丢失或相关工具不可用，同步会停止并保留原记录，请先修复环境。

云防火墙的 IPv4 和 IPv6 规则可能相互独立。请分别确认外部 UDP 跳跃范围可达，且 UFW 允许重定向后的 UDP 监听端口。脚本不修改放行清单。

## 编辑节点与故障处理

- 用脚本修改 Hy2 监听端口时，跳跃范围和启停状态会随节点文件名一起迁移。请手动核对新监听端口的 UFW 放行规则。只改密码时保留原范围，之前已关闭的跳跃不会被重新开启。
- UFW 明确返回未启用时保留待应用的分配。若查询超时、命令失败、输出无法识别或已应用的规则文件丢失，停止同步并保留现有端口分配与运行规则。状态查询无法确认 UFW 时，`ufw_active` 显示为 `null`。
- 先用 `sb hy2-hop status` 查看记录。修复 UFW 后可用 `sb hy2-hop sync` 按原分配重新同步。启用订阅时可用 `sb sub health` 只读核对跳跃状态与实际运行规则。

## 查看、指定节点与关闭

查看保存的目标端口、范围、启用状态及当前 UFW 状态：

```bash
sb hy2-hop status
```

`nodes` 内的 `port` 为监听端口，`start` / `end` 为外部范围，`enabled` 为节点是否启用跳跃。`ipv6` 表示该节点的监听地址支持 IPv6。只有节点启用跳跃且 `applied6` 为真时，IPv6 地址才使用范围。旧记录没有 IPv6 字段时沿用单端口。`ufw_active` 是本次查看的 UFW 状态。手工改动防火墙后，用 `sync` 重新核验。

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

每个启用的节点在每种已应用的地址族中各使用一条带 `sb-hy2-` 标记的 NAT 规则。两条规则使用同一个范围和监听端口。

```text
-A PREROUTING -p udp -m addrtype --dst-type LOCAL --dport START:END -m comment --comment sb-hy2-ID -j REDIRECT --to-ports LISTEN_PORT
```

规则仅匹配发往本机的 UDP。脚本只改 `before.rules` 和 `before6.rules` 中有管理标记的 NAT 部分，保留其他 NAT 和过滤规则，不改 `user.rules`、`user6.rules` 或节点配置。UFW 已启用时，两张表均先做语法检查，写入后统一重载一次，再逐一核对。若写入或核验失败，会恢复此前的文件、分配和运行规则。回滚无法核实时会报错并标记为未应用。

## 客户端

订阅沿用已配置的地址。IPv4 和 IPv6 字面地址各自按应用状态导出范围，域名保留原单端口。IPv6 分享链接使用 `[IPv6地址]:监听端口`，自签名节点保留 `pinSHA256`。双栈机器不会自动增加另一套订阅或更换订阅地址。

| 输出 | 范围字段 | 跳跃间隔 |
| --- | --- | --- |
| sing-box JSON | `server_ports: ["START:END"]` | `hop_interval: "30s"` |
| Mihomo / Clash Verge | `ports: "START-END"` | `hop-interval: 30` |
| v2rayN / Shadowrocket 订阅与直接分享链接 | 原监听端口 + `mport=START-END` | 由兼容客户端按其默认值处理 |

URI 保留数字监听端口，避免部分 GUI 无法解析范围端口。客户端及所选内核必须支持 `mport` / Hy2 跳跃；旧版本可能忽略参数而继续单端口连接，可改用兼容的 sing-box 或 Mihomo 配置。该项目验证了导出格式和官方内核，未自动操控 v2rayN 或 Shadowrocket 应用。

## 验证

自动测试涵盖随机范围冲突、持久保存、保留旧节点、多个节点、只改 NAT、UFW 未启用、重复执行、删除与关闭、校验/重载失败回滚、四类订阅和脚本钩子。Linux CI 使用两个临时网络命名空间运行真实 sing-box Hy2 客户端和服务端。IPv4 和 IPv6 分别实测，过滤表只放行原 UDP 监听端口，保持十条 INPUT 规则不变，抓取重定向前的外部 UDP 目的端口并验证隧道持续收发。测试不连接生产 VPS。

实际服务器应在 `setup` 后查看范围，再用支持 Hy2 跳跃的客户端更新订阅并连接。UFW 的 `status` 清单不会显示这些 NAT 规则；查看运行规则可用：

```bash
iptables -t nat -S PREROUTING
ip6tables -t nat -S PREROUTING
```
