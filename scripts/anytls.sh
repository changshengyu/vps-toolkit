#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT_DIR/lib/common.sh"
case "${1:-help}" in
    help|-h|--help)
        cat <<'HELP'
用法：vt anytls [操作]
  install [--port 10443]   复用本机证书及 3x-ui 的 VLESS WS TLS 入站
  sync                     重新读取域名、证书路径和 WS 参数
  link | unlink            关联或解除 3x-ui 通用订阅和备注自动同步（不重启节点）
  url                      验证并显示 3x-ui 通用订阅地址（含密钥）
  show                     显示分享链接和 Mihomo 配置（含密码）
  port [端口]              修改监听端口
  passwd                   交互修改或随机生成密码
  update                   更新专用 sing-box 内核
  status | check | logs    查看状态、检查两端 TLS、查看日志
  start | stop | restart   控制独立服务
  uninstall                卸载并删除独立配置，保留 3x-ui 和证书
HELP
        exit 0 ;;
esac
require_root
[ "$(uname -s)" = Linux ] || die "仅支持 Linux + systemd VPS。"
require_command systemctl
ensure_packages python3
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "需要 Python 3.8 或更新版本。"
case "$1" in
    install|update) ensure_packages curl ;;
esac
exec python3 "$ROOT_DIR/lib/deploy/anytls.py" "$@"
