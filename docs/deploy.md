# 一键部署 3x-ui 节点

在 3x-ui 中一次生成 4 个入站和分流规则，省去在面板里逐项设置。

| 入站 | 默认端口 | 说明 |
|---|---|---|
| Hysteria2 | UDP 443 | TLS 证书 + salamander 混淆 + 端口跳跃 |
| VLESS + Reality + Vision | TCP 443 | |
| VLESS + Reality + XHTTP | TCP 30115 | 外加 VLESS Encryption（ML-KEM-768） |
| VLESS + WS + TLS | TCP 8443 | 经 Cloudflare CDN |

4 个入站共用一个客户端和订阅 ID，入站备注依次为 `hy2`、`reality`、`xhttp`、`cdn-ws`。

新部署时按提示输入一次客户端备注，格式为 `厂商-地区-其他信息`。例如输入 `云悠-JP-共享`，Reality 的订阅名称就以 `云悠-JP-共享|reality` 开头。线路信息可以包含空格或更多分段，例如 `66cloud-美国-CN2 GIA`、`v.ps-JP-Tokyo-SB`。各段不能为空，备注中不能包含竖线或控制字符。

另行安装并[关联 AnyTLS](anytls.md) 后，同一订阅中会出现 `云悠-JP-共享|AnyTLS`。日常改名只需在 3x-ui 的「客户端」里修改备注，等待约 30 秒再刷新订阅。无需修改入站备注。

完整部署会保存并复用客户端备注。旧部署首次完整重跑时需补填，非交互运行可传 `--client-comment`。如果后来在面板改过名，覆盖入站前请用 `--edit` 或 `--client-comment` 核对并更新保存的备注。仅更新分流（`--config-only`）无需填写备注。

## 快速开始

在 VPS 上以 root 运行。建议先预览，确认无误后再正式部署：

```bash
# 预览：只生成配置，不改动系统
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy --dry-run

# 正式部署
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy
```

也可以用管道方式，参数写在 `--` 后面：

```bash
curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh | bash -s -- deploy
```

两种方式都会下载完整仓库到临时目录运行，结束后自动清理；交互输入会从终端读取。

已经克隆仓库时：`bash vps.sh deploy`。

直接运行时，脚本会逐项询问必填参数，其余参数使用默认值或自动生成，最后显示汇总和部署计划，确认后执行。

## 部署流程

| 步骤 | 内容 |
|---|---|
| 检查环境 | 端口是否被其他程序占用；hy2 域名是否解析到本机（只提醒） |
| 防火墙 | 检测已启用的 ufw / firewalld / iptables，先放行 SSH 端口，再放行面板和节点端口；没有启用防火墙时跳过，不会主动开启 |
| 安装 3x-ui | 未安装时用官方脚本无人值守安装；已安装则沿用现有面板的端口、路径和账号 |
| 生成密钥 | 连同参数保存到 `/root/.vps-toolkit/state.env` |
| 申请证书 | hy2 域名：HTTP 验证（或 `HY2_CERT_MODE=dns`），并设为面板证书；CDN 域名：CF Token DNS 验证，同时申请 `*.域名`；证书仍有效时跳过 |
| 导入入站 | 通过面板 API 导入；同端口已有入站时询问是否覆盖 |
| 更新模板 | 备份当前 Xray 模板到 `/root/.vps-toolkit/backup/`，替换出站、路由规则和 geodata 自动更新，其他字段不变，然后重启 Xray 并检查状态 |
| 端口跳跃 | 调用 `hy2-port-hopping.sh` |
| 订阅设置 | 自动启用 Clash / Mihomo 订阅、独立信息配置 / 提示节点，并写入订阅备注模板；订阅服务使用独立端口（默认 2096） |
| 输出结果 | 面板地址、Clash / Mihomo 订阅地址、账号和分享链接，保存到 `/root/vps-deploy-result.txt`（权限 600） |

脚本通过 `x-ui setting -getApiToken -tokenName vps-toolkit` 获取专用 API Token，每次运行会轮换这个 Token，不影响你在面板中创建的其他 Token。

### 常用选项

| 选项 | 作用 |
|---|---|
| `-y` | 跳过确认（非交互运行时必须加） |
| `--replace` / `--no-replace` | 同端口已有入站时直接覆盖 / 直接跳过（默认询问，非交互时跳过） |
| `--skip-firewall` | 不修改系统防火墙 |
| `--skip-hop` | 不配置端口跳跃 |
| `--edit` | 编号修改参数，完成后预览 / 确认执行 |
| `--config-only` | 只更新已有 3x-ui 的出站、路由和 geodata，见下文「旧机器只更新配置」 |
| `--regen` | 重新生成全部密钥（已导入客户端的节点会失效） |

### 从菜单修改已有参数

进入 **主菜单 1 → 节点部署与更新**：

- **1 修改参数并预览**：只生成预览文件，不保存本次修改到状态文件。
- **2 编辑参数并部署节点**：修改后显示计划，再确认执行。
- **3 修改出站 / AI 分流参数**：只显示 AI 开关、SS 地址、端口、加密方式、服务端密码、客户端密码和 geodata；不改入站、域名和证书。
- **4 编辑参数并重部署**：修改域名、入站端口、路径或客户端参数后重新部署，覆盖同端口入站。换端口会新增对应入站，原端口入站仍需在面板中按需删除。

编号编辑器保留上次值，只需选中要改的一项。也可直接输入参数名，例如 `CF_TOKEN`、`CDN_DOMAIN` 或 `SS_ISP_PORT`，或命令行参数名 `--cf-token`。密码和 Token 隐藏输入，回车保留；`:clear` 清空允许为空的参数，必填项拒绝清空。输入 `0` 后校验并显示计划，输入 `q` 取消；校验失败可继续修改，不必重填全部参数。

更改 Reality SNI 时，如果原 target 是原 SNI 的 `:443`，会询问是否同步 target；不会静默改变另一个目标。启用 AI 分流后需补齐 SS 参数。已有 3x-ui 面板的端口、账号和访问路径明确标为只读：本部署流程沿用实际面板配置，这些值应在 3x-ui 管理中修改。

命令行也可打开同一编辑器：

```bash
vt deploy --edit --replace            # 编辑后确认重部署，保留已有密钥
vt deploy --edit --config-only        # 只修改出站和路由参数
vt deploy --edit --dry-run            # 编辑后生成预览，不应用修改
```

正式部署沿用 `state.env` 中已有 UUID、Reality 密钥等值，不需要删除状态文件或使用 `--regen`。只更新配置时，成功应用后会保存相关参数，并保留原来的密钥、面板参数和其他状态；应用失败不写入新参数。部署过程中若后续证书申请失败，已保存的参数和密钥仍保留，修正 Token 或域名后可重试。

编辑器修改的是本次生效值。以后重跑仍遵循命令行、环境变量、配置文件高于 `state.env` 的优先级；若使用了 `deploy.env` 等固定配置，请同步修改其中的旧值。编辑器和 `--ask-all` 需要交互终端；原来的非交互参数用法保持不变。

### 重新运行

参数和密钥都保存在 `/root/.vps-toolkit/state.env`，重跑时不用再输入，生成的密钥也保持不变。比如只想重新导入入站：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy --replace
```

重装系统后 `state.env` 会丢失。想让节点保持不变，重装前把它备份出来，重装后放回 `/root/.vps-toolkit/` 再运行。

### 部署后

- 云厂商安全组需要手动放行：TCP 面板端口、`SUB_PORT`（默认 2096）、443、30115、8443（HTTP 验证时还有 80，续期也要用）；UDP 443、20000-20100
- Cloudflare 中 CDN 域名开启小黄云，SSL/TLS 模式选"完全（严格）"；hy2 域名保持灰云

## 提供参数的方式

读取优先级：**命令行 > 环境变量 > 配置文件 > 上次部署 > 交互输入 / 默认值**。

可以混用，例如把固定不变的参数写进配置文件，每台机器不同的参数在命令行里传入。

### 1. 交互输入

```bash
bash vps.sh deploy --dry-run          # 只询问缺少的必填项
bash vps.sh deploy --dry-run -i       # 逐项询问全部参数，回车使用默认值
```

### 2. 命令行参数

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy --dry-run \
  --reality-domain myweb.example.com \
  --hy2-domain vps01.example.com \
  --cdn-domain cdn01.example.com \
  --client-comment '云悠-JP-共享' \
  --cf-token xxxx \
  --ss-addr isp.example.com --ss-port 8388 --ss-pass xxxx
```

运行 `bash vps.sh deploy --help` 查看全部参数。

### 3. 环境变量

```bash
REALITY_DOMAIN=myweb.example.com CDN_PORT=2053 bash vps.sh deploy --dry-run
```

### 4. 配置文件

默认读取 `/root/.vps-toolkit/deploy.env`，也可以用 `-c 文件` 指定。格式参考 [deploy.env.example](deploy.env.example)：

```bash
mkdir -p /root/.vps-toolkit
cp docs/deploy.env.example /root/.vps-toolkit/deploy.env
chmod 600 /root/.vps-toolkit/deploy.env
```

配置文件按 `KEY=VALUE` 逐行读取，**不会作为脚本执行**。值可以加引号，但不支持行尾注释。

## 参数

| 参数 | 必填 | 默认值 |
|---|---|---|
| `REALITY_DOMAIN` | 是 | |
| `REALITY_TARGET` | | `REALITY_DOMAIN:443` |
| `HY2_DOMAIN` | 是 | 证书同时用作面板证书 |
| `CDN_DOMAIN` | 是 | |
| `CF_TOKEN` | 是 | 权限 Zone:DNS:Edit |
| `HY2_CERT_MODE` | | `http`（HTTP 验证，需要 TCP 80）；`dns` 用 CF Token |
| `ACME_EMAIL` | | 空 |
| `NODE_NAME` | | `HY2_DOMAIN` 的第一段，作为节点内部标识 |
| `ENABLE_AI_ROUTE` | | `y`，AI 网站走六六云 SS |
| `SS_ISP_ADDR` / `SS_ISP_PORT` / `SS_ISP_PASS` | 启用 AI 分流时 | |
| `SS_ISP_CLIENT_PASS` | SS2022 AES 默认必填 | 已在服务端字段拼接双密钥时可省略（`--ss-client-pass`） |
| `SS_ISP_METHOD` | | `2022-blake3-aes-256-gcm` |
| `PANEL_PORT` / `PANEL_USER` / `PANEL_PASS` / `PANEL_PATH` | | 随机生成 |
| `SUB_PORT` | | `2096`，Clash / Mihomo 订阅服务端口 |
| `HY2_PORT` / `HOP_RANGE` | | `443` / `20000-20100` |
| `REALITY_PORT` / `XHTTP_PORT` / `CDN_PORT` | | `443` / `30115` / `8443` |
| `CDN_WS_PATH` / `XHTTP_PATH` | | 随机路径 |
| `CLIENT_EMAIL` | | 随机生成 |
| `CLIENT_COMMENT` | 完整部署必填 | 客户端备注，格式为 `厂商-地区-其他信息` |
| `GEODATA_CRON` | | `0 20 * * *`（UTC 20:00，即北京时间 04:00）；`off` 关闭 geodata 自动更新 |

新装 3x-ui 时，脚本默认关闭 Clash 和 JSON 客户端自动识别（`subClashAutoDetect` 和 `subJsonAutoDetect`），并在面板重启后回读确认。这样同一条通用订阅链接可以向不同客户端提供相同的节点列表，避免自动切换格式时漏掉外部关联的 AnyTLS。重跑部署和 `--config-only` 会保留已有面板的这两个开关。

Clash / Mihomo 专用订阅地址仍可用。需要在 Sub-Store 中获取 AnyTLS 时，请使用 `vt anytls url` 显示的通用订阅地址。该地址含有订阅凭据，请妥善保管。

部署完成后，脚本通过 `POST /panel/api/setting/all` 读取现有设置，只修改订阅相关字段，再通过 `POST /panel/api/setting/update` 保存。Clash / Mihomo 输出路径沿用已有 `subClashPath`，新面板没有设置时使用 `/mihomo`。备注模板为：

```text
{{COMMENT}}|{{INBOUND}}|📅到期:{{EXPIRE_DATE}}|📊已用:{{TRAFFIC_USED}}|📦总量:{{TRAFFIC_TOTAL}}
```

面板证书存在且可读时，订阅服务复用该证书并输出 `https` 地址。没有证书时仍会配置订阅服务，但结果文件会输出 `http` 地址，建议先为面板配置证书再向公网提供订阅。已有 3x-ui 面板的管理员账号不会被脚本猜测或覆盖。新安装面板使用部署参数中的 `PANEL_USER` 和 `PANEL_PASS`，并写入权限为 `600` 的状态和结果文件。

## 自动生成的密钥

UUID、订阅 ID、两套 Reality 密钥对和 shortIds、VLESS Encryption 密钥、hy2 认证串、salamander 密码。

- 优先使用面板自带的 xray 生成（`/usr/local/x-ui/bin/xray-linux-*`），也可以用 `XRAY_BIN` 指定
- 没有 xray 时，预览用 openssl 生成 Reality 密钥，VLESS Encryption 用占位符代替
- 正式部署时连同参数保存到 `/root/.vps-toolkit/state.env`（权限 600），重跑时复用，已导入客户端的节点不会失效；用 `--regen` 可全部重新生成

## 预览输出

默认输出到 `./deploy-preview/`，可以用 `--out 目录` 修改：

| 文件 | 内容 |
|---|---|
| `readable/` | 展开后的入站和路由，便于和备份对比 |
| `payload/` | 实际提交给面板 API 的内容（settings 等字段为 JSON 字符串） |
| `plan.txt` | 第二阶段将执行的操作 |

预览文件包含私钥和密码，核对后请删除。

## 路由规则

`domainStrategy` 为 `IPIfNonMatch`：一轮匹配没有命中时，把域名解析成 IP 再匹配一次。

1. api → api
2. AI 网站 UDP 443 → 屏蔽（迫使客户端改用 TCP）
3. AI 网站 TCP → 六六云 SS
4. `geoip:private`、`geoip:cn` → 屏蔽（防止回国流量）
5. BT → 屏蔽

未启用 AI 分流时，去掉第 2、3 条和 SS 出站。

对于 SS2022 AES 多用户入站，先在落地机的 3X-UI 添加并启用一个客户端。在线路机部署时，把落地机入站的服务端密码填入 `SS_ISP_PASS`，把该客户端的密码填入 `SS_ISP_CLIENT_PASS`。出站密码将保存为 `serverPSK:clientPSK`。预览、完整部署和仅更新配置时都会检查两段密钥，旧状态中的空客户端字段也会触发检查。确实使用单用户入站时，每次运行显式传入 `--ss-single-user`，同时保持客户端字段为空。此选项不写入部署状态。服务端字段已含双密钥时，单独输入客户端密码只会替换冒号后的部分。

只迁移现有线路机的出站时，使用 [SS2022 出站修复](3x-ui.md#修复-ss2022-出站认证)。之后若重新运行部署或更新 AI 分流配置，也请在部署参数里填入客户端密码。

### 为什么按 IP 而不是按域名屏蔽回国流量

第 4 条参考 Xray 官方服务端教程，按 `geoip:cn` 屏蔽。配合 `IPIfNonMatch`，访问国内网站（域名解析到国内 IP）会被屏蔽，代价是未命中规则的域名需要在服务器上多解析一次。

**不要按域名屏蔽 `geosite:cn`**：这个列表包含 `www.gstatic.com`、`connectivitycheck.gstatic.com`，而 mihomo 默认用 `https://www.gstatic.com/generate_204` 测速，屏蔽后所有节点都会显示不可用（Xray 客户端不受影响）。这些域名在海外服务器上解析到的是海外 IP，按 IP 屏蔽不会误伤。

### 旧机器只更新配置

之前手动配置、或用旧版脚本部署的机器，可以只把配置统一到当前版本，入站、证书和面板设置都不动：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) deploy --config-only
```

只需要提供 AI 分流用的 SS 参数（或 `--ai-route n` 不启用）。会替换 Xray 模板中的：

- 出站：direct、blocked、六六云 SS（**其他出站会被移除**，如 WARP）
- 路由：`IPIfNonMatch` + 本文「路由规则」中的规则（**原有规则会被替换**）
- geodata 自动更新

修改前会备份当前模板到 `/root/.vps-toolkit/backup/`，需要时可在面板「Xray 配置 → 高级配置」中粘贴恢复。

如果只想改其中一项、保留其他自定义配置，用下面的单项命令。

### 旧机器修改路由域策略

一键部署的机器已经是 `IPIfNonMatch`。之前手动配置的 3x-ui，可以只修改这一项，入站和路由规则保持不变：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) routing
```

修改前会备份当前 Xray 模板到 `/root/.vps-toolkit/backup/`。在面板中对应「Xray 配置 → 基础配置 → 配置路由域策略」。

## geodata 自动更新

路由规则依赖 `geoip.dat` 和 `geosite.dat`。3x-ui 默认模板不会自动更新它们，一键部署会在 Xray 模板中加入 `geodata` 配置：Xray 按 cron 定时从 [Loyalsoldier/v2ray-rules-dat](https://github.com/Loyalsoldier/v2ray-rules-dat) 下载这两个文件并热加载，无需重启。

- 默认 `0 20 * * *`，按服务器时区解析。VPS 通常是 UTC，即北京时间每天 04:00
- 部署时用 `--geodata-cron "表达式"` 修改，`--geodata-cron off` 关闭

旧机器单独开启或关闭，入站和路由规则保持不变：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) geodata              # 开启，默认每天 UTC 20:00
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) geodata "0 3 * * 1"  # 自定义时间
bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh) geodata off          # 关闭
```

## SS 密码校验

`2022-blake3-*` 加密方式的密码是 base64 编码的固定长度密钥（`aes-128` 为 24 个字符，`aes-256` 和 `chacha20` 为 44 个字符，均以 `=` 结尾）。部署时会检查长度，复制不完整时交互输入会提示重新输入，命令行或配置文件传入时会直接报错。参数摘要中会显示密码的首尾几位和长度，方便核对。

