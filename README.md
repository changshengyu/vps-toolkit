# vps-toolkit

个人 VPS 配置工具集。一条命令把一台新 VPS 部署成可用的 3x-ui 节点：安装面板、申请证书、放行端口、导入入站和分流规则，最后输出分享链接。

## 功能

| 功能 | 命令 | 说明 |
|---|---|---|
| 一键部署节点 | `deploy` | 安装 3x-ui，生成 4 个入站和分流规则，详见[文档](docs/deploy.md) |
| 旧机器更新配置 | `deploy --config-only` | 把已有 3x-ui 的出站、路由和 geodata 统一到当前版本，不动入站 |
| 修复 SS2022 出站 | `ss2022-repair` | 在线路机复用原服务端密钥，只输入落地机客户端密码 |
| 路由域策略 | `routing` | 只把已有 3x-ui 的路由域策略改为 `IPIfNonMatch` |
| geodata 自动更新 | `geodata` | 只为已有 3x-ui 开启 / 关闭 geoip、geosite 自动更新 |
| AnyTLS | `anytls` | 可选的 sing-box 服务，复用证书和本机 3x-ui 分流，自动加入通用订阅，详见[文档](docs/anytls.md) |
| Hysteria2 端口跳跃 | `hy2` | 用 nftables 重定向端口，重启后自动恢复，详见[文档](docs/hy2-port-hopping.md) |
| 3x-ui 面板 | `3x-ui` | 运行 [3x-ui](https://github.com/MHSanaei/3x-ui) 官方安装脚本，详见[文档](docs/3x-ui.md) |
| 多 VPS 监控 | `monitor` | 集中端 Prometheus + Grafana、节点端 Node Exporter，HTTPS 双向证书认证、源 IP 限制，详见[文档](docs/monitoring.md) |
| 监控备份与恢复 | `monitor backup-setup` | 加密后自动发送配置和 Grafana 数据到 Telegram，支持全新监控机恢复，详见[文档](docs/monitoring-backup.md) |
| ISP HTTPS 静态站点 | `sni-site` | 用 Caddy 部署 Reality target/SNI 静态页，可独占 443，也可作为 1Panel 的本机后端，详见[文档](docs/sni-site.md) |
| 1Panel 可视化面板 | `1panel` | 安装 / 管理 1Panel，使用其 Docker、反向代理和证书界面 |
| IPv6 开关 | `ipv6` | 查看 / 开启 / 关闭系统 IPv6，重启后保持；纯 IPv6 机器不允许关闭 |
| VPS 多功能工具箱 | `tools` | 运行 [vps_scripts](https://github.com/everett7623/vps_scripts) |

一键部署生成的入站：

| 入站 | 默认端口 | 说明 |
|---|---|---|
| Hysteria2 | UDP 443 | TLS 证书 + salamander 混淆 + 端口跳跃 20000-20100 |
| VLESS + Reality + Vision | TCP 443 | |
| VLESS + Reality + XHTTP | TCP 30115 | 外加 VLESS Encryption（ML-KEM-768） |
| VLESS + WS + TLS | TCP 8443 | 经 Cloudflare CDN |

4 个入站共用一个客户端和订阅 ID。新部署时按提示输入一次客户端备注，例如 `云悠-JP-共享`。入站备注固定为 `hy2`、`reality`、`xhttp`、`cdn-ws`。另行安装并关联 AnyTLS 后，它会跟随客户端备注命名，例如 `云悠-JP-共享|AnyTLS`。

新装 3x-ui 默认关闭通用订阅的 Clash 和 JSON 客户端自动识别，已有面板保留原设置。Sub-Store 请使用 `vt anytls url` 提供的通用链接，以便获取 AnyTLS。

分流规则：AI 网站走 ISP 出站，屏蔽回国流量（`geoip:cn`）、内网地址和 BT。geoip、geosite 每天北京时间 04:00 自动更新。

## 快速开始

以 root 在 VPS 上运行，支持 Debian / Ubuntu / RHEL 系等使用 systemd 的系统。

### 部署前准备

1. **域名解析**
   - hy2 域名：解析到本机，**灰云**（证书和面板都用它）
   - CDN 域名：解析到本机，**开启小黄云**，SSL/TLS 模式选"完全（严格）"
2. **云厂商安全组放行**
   - TCP：80（证书验证和续期）、443、30115、8443、面板端口
   - UDP：443、20000-20100
3. **准备好**：Cloudflare API Token（权限 Zone:DNS:Edit），以及 ISP 出站的 SS 地址、端口和密码

面板端口默认随机生成，想提前在安全组放行，可以加 `--panel-port 端口号` 指定。

### 部署

```bash
# 预览：只生成配置，不改动系统
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy --dry-run

# 正式部署
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy
```

脚本会询问必填参数，显示部署计划，确认后执行。完成后面板地址、账号和分享链接保存在 `/root/vps-deploy-result.txt`。

参数也可以通过命令行、环境变量或配置文件提供，详见[部署文档](docs/deploy.md#提供参数的方式)。

### 打开菜单

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh)
```

主菜单显示主机、系统、架构、可用内存、运行时长、监控角色与服务概况，并提供完整在线打开命令、`vt` 安装状态和常用命令。这些信息只读取本地状态，不请求外网、不读取 `.env` 或密码。交互终端打开和切换菜单时清屏（保留滚动历史），使用青色页头、绿色编号和分组导航。操作结果在按回车前保留。重定向输出、`TERM=dumb` 不输出颜色或清屏序列；`NO_COLOR=1` 关闭颜色，`VPS_TOOLKIT_CLEAR=0 vt` 关闭清屏。

```text
主菜单
├─ 1. 节点部署 >        1 编辑并预览 → 2 编辑并部署；3 修改分流；4 编辑并重部署；5 查看结果
├─ 2. 3x-ui 面板 >      安装 / 状态 / 路由 / geodata 更新 / SS2022 出站修复
├─ 3. Hysteria2 端口跳跃 >  安装或更新 / 状态 / 卸载
├─ 4. 系统设置（IPv6）>    查看状态 / 开启 / 关闭
├─ 5. VPS 多功能工具箱
├─ 6. 使用帮助 / 快捷命令 >  安装 vt / 命令帮助 / 常见操作路径
├─ 7. Komari 监控 >       安装 / 更新服务端和 Agent
├─ 8. ISP HTTPS 静态站点（Reality SNI）>
├─ 9. 1Panel 可视化面板 >
├─ 10. AnyTLS（sing-box）>  安装 / 导出 / 改端口和密码 / 同步 / 检查 / 服务管理 / 通用订阅
└─ 0. 退出
```

所有菜单统一支持：**0 返回上级、m 回主菜单、q 退出**（主菜单 0 退出）。操作结束的提示也可输入 m / q。Komari 监控机选 **7 → 1**，被监控机选 **7 → 2**，更新服务端选 **7 → 3**。

Docker 容器访问宿主机代理时，选 **9 → 6**，按提示选择容器、网桥网络和宿主机 TCP 代理端口（默认 10809）。放行范围可选「仅此容器当前 IP」或「整个 IPv4 子网」。选择整个子网后，同网络内已有和以后加入的容器都可以连接该网关的指定端口。应用仍需自行选择代理。工具显示代理地址与撤销命令。容器级规则在容器换 IP 后需要更新，网段级规则在网桥、网段或网关变化时需要更新。

旧监控退役：在监控机和各旧节点分别执行 `vt monitor uninstall`。如需删除旧 Grafana 的专属 Tunnel 和 CNAME，先在监控机运行 `vt monitor tunnel-remove`。卸载保留数据和配置，不影响 Komari。

### 安装或更新 `vt`

用 root 打开最新版菜单，选择 **6 → 1**。旧版 `vt` 也要更新一次才能自动回退。安装后可直接输入 `vt` 打开菜单，或运行 `vt komari`、`vt help`、`vt deploy --config-only`。已经打开的菜单需退出重开才会切换版本。

安装时会把入口、脚本、库和模板保存到 `/usr/local/share/vps-toolkit/vt.tar.gz`。每次启动优先从 GitHub 官方 codeload 下载 `main`，下载限时 8 秒。解压并检查关键文件和入口语法后更新本地副本。下载、解压或检查失败时会提示并自动使用本地副本，首次启动就断网也能打开菜单。需要联网的操作仍需网络。命令执行失败时保留原退出码，不会回退重试。

如果首次安装或升级时 GitHub Raw 返回 503，可直接从官方压缩包安装，无需访问 Raw。

```bash
(
  set -e
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  curl -fsS https://codeload.github.com/changshengyu/vps-toolkit/tar.gz/refs/heads/main -o "$work/main.tar.gz"
  tar -xzf "$work/main.tar.gz" -C "$work"
  bash "$work/vps-toolkit-main/vps.sh" shortcut
)
```

也可以克隆仓库后运行：

```bash
git clone https://github.com/changshengyu/vps-toolkit.git
cd vps-toolkit
bash vps.sh
```

## 命令行用法

```bash
bash vps.sh deploy              # 一键部署节点
bash vps.sh deploy --dry-run    # 只预览，不改动系统
bash vps.sh deploy --replace    # 重新部署，覆盖已有的同端口入站
bash vps.sh deploy --config-only  # 旧机器只更新出站、路由和 geodata，不动入站
bash vps.sh deploy --help       # 查看全部参数和选项
bash vps.sh routing             # 已有 3x-ui 的路由域策略改为 IPIfNonMatch
bash vps.sh geodata             # 已有 3x-ui 开启 geodata 自动更新（off 关闭）
bash vps.sh anytls install      # 已部署的节点可选装 AnyTLS，默认 TCP 10443
bash vps.sh anytls link         # 旧版升级后关联订阅，启用客户端备注自动同步
bash vps.sh anytls url          # 查看给 Sub-Store 使用的通用订阅地址（含密钥）
bash vps.sh anytls check        # 检查两端证书、本机 WS 和已关联的通用订阅
bash vps.sh anytls show         # 显示独立分享链接和 Mihomo 配置（含密码）
bash vps.sh hy2 install         # 安装或更新端口跳跃规则
bash vps.sh hy2 status          # 查看端口跳跃状态
bash vps.sh hy2 uninstall       # 卸载端口跳跃规则
bash vps.sh 3x-ui install       # 只安装 3x-ui
bash vps.sh 3x-ui status        # 查看 3x-ui 状态
bash vps.sh result              # 查看上次部署结果
bash vps.sh shortcut            # 安装快捷命令 vt
bash vps.sh ipv6 disable        # 关闭 IPv6（enable 开启，status 查看）
bash vps.sh komari              # 打开独立 Komari 监控菜单
bash vps.sh 1panel install        # 安装 1Panel 可视化面板
bash vps.sh 1panel docker-proxy   # 选择容器、网络和代理端口，按容器或网络添加 UFW 入站规则
bash vps.sh 1panel access         # 查看面板地址与账号信息
bash vps.sh sni-site install --behind-1panel --port 18080
                                 # Caddy 在本机 18080 提供 Reality SNI 静态页，交给 1Panel 反代
bash vps.sh tools               # 打开工具箱
```

用 `curl` 一行运行时，把 `bash vps.sh` 换成 `bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh)` 即可。

## 重装系统前

参数和密钥保存在 `/root/.vps-toolkit/state.env`（权限 600，包含 Reality 私钥、CF Token 和 SS 密码，请妥善保管），重跑脚本时直接复用，客户端里的节点保持可用。重装系统前把它备份出来，重装后放回原处再运行 `deploy`，就不用重新导入节点。

修改域名、CF Token、端口或出站参数，选择主菜单 **1 → 1/2/3/4**，都可先按编号编辑，再预览或确认执行。回车保留其他参数；无需删除状态文件或重新生成已有密钥。也可运行 `vt deploy --edit --replace`。

想更换全部密钥（例如链接泄露后），运行 `deploy --regen --replace`。

## 目录结构

```
vps.sh                  入口和菜单
scripts/                各功能脚本
lib/common.sh           公共函数
lib/deploy/             一键部署的各模块：参数、密钥、证书、防火墙、面板 API、渲染
templates/              入站和路由模板（jq，只含占位符）
docs/                   文档和配置示例
```

## 文档

- [一键部署节点](docs/deploy.md)：部署流程、参数、路由规则说明
- [Hysteria2 端口跳跃](docs/hy2-port-hopping.md)
- [3x-ui 面板](docs/3x-ui.md)
- [Komari 监控](docs/komari.md)：原生服务端、终端初始化管理员、独立 Cloudflare Tunnel、Agent 接入和服务管理；保留旧监控
- [多 VPS 监控](docs/monitoring.md)：安装角色、1 GB 试运行参数、域名接入、SSH 自动部署、HTTPS mTLS、自动续签及旧版本迁移

## 注意事项

- **第三方脚本：** 3x-ui、acme.sh 和工具箱的代码由上游维护，每次运行最新版，本仓库不包含它们的代码。
- **系统改动：** 一键部署会安装软件包、修改防火墙（仅在已启用时）和 nftables 规则；工具箱的部分功能会修改 SSH、BBR、swap 等配置。建议先创建快照。
- **敏感信息：** 这是公开仓库，不要提交密码、节点配置、证书、IP 或域名。本地文件 `deploy.env`、`state.env` 和预览目录已加入 `.gitignore`。
