# AnyTLS 管理

适用于已经用 `vt deploy` 部署的节点。主菜单选 **10**，也可在仓库目录用 `bash vps.sh anytls` 代替 `vt anytls`。保留原来的四个入站，将 AnyTLS 作为外部订阅追加到对应客户端的通用订阅。

## 首次使用

用 root 在 Linux amd64 / arm64、systemd 247+、Python 3.8+ 的节点上运行。需要使用 SQLite 的原生 3x-ui 服务正常运行、启用 HTTPS 通用订阅，且本机能通过 127.0.0.1 连接其 VLESS WS TLS 入站。直连域名和 WS 域名都需要系统信任的有效证书。

```bash
vt anytls install                 # 默认为 TCP 10443，重复安装保留端口和密码
vt anytls check                   # 核对配置、两端 TLS、WS 和已关联的通用订阅
vt anytls url                     # 显示给 Sub-Store 的 3x-ui 通用订阅地址，含密钥
vt anytls show                    # 打印 anytls:// 链接和 Mihomo 配置，包含密码
```

自选端口可用 `vt anytls install --port 11443`。使用空闲 TCP 端口，避免与 Reality、WS、面板或订阅冲突。安装会尝试在已启用的 UFW、firewalld 或 iptables 中放行该端口。未识别到防火墙时只提示。云安全组和其他防火墙需要单独放行。客户端连接灰云直连域名，开启证书校验。

## 一条订阅获取五个节点

新装自动关联。已装旧版可执行 `vt anytls link`，仅更新订阅服务和面板关联，无需重启 Xray 或 AnyTLS。试点机使用 `vt-anytls link` 和 `vt-anytls url`。

AnyTLS 的订阅节点、单独分享链接和 Mihomo 配置都使用对应 WS 客户端的 `comment`，按面板备注模板的前两段 `{{COMMENT}}|{{INBOUND}}` 命名。例如备注为 `示例-美国-CN2` 时，节点显示为 `示例-美国-CN2|AnyTLS`。备注为空时只显示 `AnyTLS`。外部节点不附加会变化的到期日或流量数字。

在 3x-ui 客户端里修改备注并保存，等约 30 秒，在 Sub-Store 刷新原订阅即可。若 Sub-Store 仍显示旧名称，请刷新远程源缓存。单独导入的静态分享链接不会自动改变，`show` 每次直接读取当前备注。

关联订阅时会启用 `vt-anytls-name.timer` 并设置开机自启。它约每 30 秒只读核对客户端 ID、UUID、订阅 ID 和备注。名称变化时只更新本模块的内部订阅地址与显示名，重启本机订阅服务以加载新名称，验证 3x-ui 返回的结果。3x-ui、sing-box、通用订阅地址、密码、端口和分流保持不变。客户端或外部订阅被停用、删除或替换时跳过。验证失败会尝试恢复原配置，下一轮重试。

旧版升级后首次执行 `vt anytls link` 安装同步任务。`vt anytls status` 可查看自动同步状态。如需排查，运行 `journalctl -u vt-anytls-name.service -n 20 --no-pager` 查看近期结果。`unlink` 和卸载都会移除该定时任务。

1. 用 `url` 获取该客户端的 **3x-ui 通用 Base64 订阅**。已用该地址的用户刷新即可。使用面板专用 Clash/Mihomo YAML 地址的用户，在 Sub-Store 里把远程源替换一次。保留原 Sub-Store 输出地址。
2. 在 Sub-Store 预览中核对 Hysteria2、Reality Vision、Reality XHTTP、WS TLS、AnyTLS。面板可能另加一条本地 SOCKS 信息占位项。若之前单独添加过 AnyTLS，移除重复的本地条目。
3. 若节点缺失，先运行 `check`。新装 3x-ui 时，`vt deploy` 默认关闭 Clash 和 JSON 客户端自动识别。已有面板保留原设置。如果同一条通用链接在不同客户端返回的节点不一致，请检查面板的这两个开关，关闭后刷新 Sub-Store 远程缓存。专用 Clash 路径仍会过滤 AnyTLS。

`vt-anytls-sub.service` 用 systemd 动态用户运行，只在 127.0.0.1 上提供带随机路径的单节点订阅。无需开放端口。工具箱通过 WS UUID 和部署记录中的 `SUB_ID` 核对唯一的启用客户端，在 SQLite 的 `client_external_links` 表内按事务维护一条记录。重复关联不会新增副本。工具箱会从本机校验 HTTPS 通用订阅，检查原有节点及当前 AnyTLS。若面板在多个合法 Reality 短 ID 间轮换，按对应入站的短 ID 列表核对。校验失败时尝试撤销本次关联变更。

`vt anytls unlink` 删除本模块的关联和本地订阅服务，保留 AnyTLS。下次安装、更新、修改端口或密码、同步配置时会重新关联。若只想暂时停止转发，可以用 `stop`，节点仍会出现在订阅中。

## 分流和依赖

```text
客户端 → 直连域名:10443 → sing-box AnyTLS → 127.0.0.1:WS端口 → 本机 Xray 分流
```

最后一段使用现有客户端 UUID、WS 路径、Host 和 TLS SNI，连接留在本机，不经过 Cloudflare。TCP 和 UDP 都交给 Xray。工具箱默认规则会把 AI 域名的 TCP 流量交给 ISP，拦截其 UDP 443，其他规则也由同一套 Xray 配置执行。关闭面板 AI 分流后，AnyTLS 跟随生效。无需另存 SS2022 密码或维护第二份域名列表。

**依赖现有 WS 入站和对应的面板客户端**。流量计入该客户端，受其额度和有效期约束。面板按入站区分的自定义规则会匹配 WS 入站。Xray 或此入站不可用时，AnyTLS 无法转发，不会自动直连。Xray 26.12.22 仍支持 WS，但已给出弃用提示，升级前需检查 WS 支持。

## 日常操作

| 命令 | 用途 |
|---|---|
| `vt anytls status` | 查看域名、端口、内核和服务状态 |
| `vt anytls logs` | 最近 80 行服务日志 |
| `vt anytls start` / `stop` / `restart` | 只控制 vt-anytls.service |
| `vt anytls port 11443` | 改端口，成功后清理本模块记录的旧规则 |
| `vt anytls passwd` | 隐藏输入新密码，留空随机生成，确认后生效 |
| `vt anytls sync` | 保留密码和端口，按当前部署记录和面板运行配置重新生成配置 |
| `vt anytls update` | 更新独立内核并重新应用配置 |
| `vt anytls uninstall` | 确认后删除专用服务、配置、密码、内核及本模块记录的防火墙规则 |

安装、同步、改端口、改密码、更新会启动或重启 AnyTLS 并设为开机启动。更换 AnyTLS 端口或密码后，工具箱切换内部订阅地址以避免面板缓存旧凭据。原通用地址仍然有效，刷新 Sub-Store 即可。单独导入的客户端仍需更新分享链接。不要公开链接、配置和日志。

## 证书和配置来源

- 读取 `/root/.vps-toolkit/state.env` 中的 `HY2_DOMAIN`、`NODE_NAME`、`CDN_PORT` 和 `CLIENT_UUID`，再从 3x-ui 的 Xray 运行配置中匹配 WS TLS 客户端。缺少部署记录时尝试从唯一的 Hysteria TLS 入站和唯一的 WS TLS 客户端识别。匹配失败或不唯一时停止，避免用错账户。
- 在 3x-ui 中重新启用客户端后，Xray 可能已经加载用户，但磁盘上的 `config.json` 仍显示空列表。若部署记录中有 `CDN_PORT` 和 `CLIENT_UUID`，且对应的 WS TLS 入站唯一、客户端列表为空，工具箱会调用当前 Xray 内核的 `api inbounduser`，按入站标签和 UUID 核对用户。只查询配置中监听 `127.0.0.1` 的本机 API，无需开放新端口或重启 Xray。若查询失败、用户不唯一或 UUID 不符，操作会停止。可运行 `vt anytls check` 复核。
- 直接引用 `/root/cert/<HY2_DOMAIN>/fullchain.pem` 和 `privkey.pem`。沿用现有 acme.sh 续期，sing-box 监看证书文件变化。无需再申请证书或修改续期命令。
- 修改 AI 规则、SS 凭据或更新 geodata 后无需同步。重建入站、更换域名、路径或 UUID 后，先确认部署记录与面板一致，再运行 `vt anytls sync`。
- 独立内核和配置位于 `/opt/vps-toolkit-anytls/`。安装和更新从 [sing-box 官方发布页](https://github.com/SagerNet/sing-box/releases) 下载稳定版，核对 GitHub 发布资产 SHA-256。配置权限为 600，含 AnyTLS 密码与本机 WS 客户端 UUID。保留这份配置才能恢复原 AnyTLS 密码。
- 先检查证书与 WS 握手，再执行 `sing-box check`。切换后检查监听和证书，失败时尝试恢复原文件和服务状态。保留原来的 Xray 配置和证书。

`check` 只在本机检查，不验证公网可达性、账户额度或最终出口。在客户端对比同一台 VPS 的 Reality 和 AnyTLS 时，可分别检查普通网站和 AI 网站的出口。只测延迟无法判断两条线路是否走了相同的出口。
