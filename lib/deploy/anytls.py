"""Manage a dedicated sing-box listener. Xray remains the sole routing engine."""
from __future__ import annotations

import argparse
import base64
import fcntl
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

import anytls_subscription as subscription

from ss_repair import Panel, RepairError

HOME = Path("/opt/vps-toolkit-anytls")
UNIT = Path("/etc/systemd/system/vt-anytls.service")
STATE = Path(os.environ.get("DEPLOY_HOME", "/root/.vps-toolkit")) / "state.env"
CERTS = Path("/root/cert")
REPO = "SagerNet/sing-box"
MARK = "# Managed by vps-toolkit anytls"
SERVICE = f"""{MARK}
[Unit]
Description=AnyTLS via local 3x-ui
After=network-online.target x-ui.service
Wants=network-online.target

[Service]
ExecStart={HOME}/sing-box run -c {HOME}/config.json
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=true
PrivateDevices=true
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
"""


class Error(Exception):
    pass


def deployment():
    # Never source state.env or forward panel / Cloudflare / ISP credentials.
    if not STATE.exists():
        return {}
    pairs = (line.partition("=") for line in STATE.read_text().splitlines())
    return {k: v for k, sep, v in pairs if sep and k in
            ("HY2_DOMAIN", "NODE_NAME", "CLIENT_UUID", "CDN_PORT", "SUB_ID")}


def domain(value):
    if not isinstance(value, str) or len(value) > 253 or not re.fullmatch(
            r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}", value):
        raise Error("请检查部署记录和面板中的 TLS 域名。")
    return value


def port_number(value):
    if not re.fullmatch(r"[0-9]{1,5}", str(value)) or not 1 <= int(value) <= 65535:
        raise Error("端口必须在 1–65535 之间。")
    return int(value)


def unique(items, label):
    if len(items) != 1:
        raise Error(f"无法唯一确定{label}，请核对 3x-ui 运行配置和 state.env。")
    return items[0]


def ws_inbounds(xray, state):
    for inbound in xray["inbounds"]:
        stream = inbound.get("streamSettings") or {}
        if (inbound.get("protocol") == "vless" and stream.get("network") == "ws"
                and stream.get("security") == "tls"
                and (not state.get("CDN_PORT") or str(inbound["port"]) == state["CDN_PORT"])):
            yield inbound


def runtime_client(panel, xray, tag, client_id):
    api = xray.get("api") or {}
    if not tag or not api.get("tag") or "HandlerService" not in (api.get("services") or []):
        raise Error("WS 客户端列表为空，无法确认本机 Xray 用户查询接口。")
    listener = unique([i for i in xray["inbounds"] if i.get("tag") == api["tag"]], "Xray API 入站")
    core = panel.core()
    if listener.get("listen") != "127.0.0.1" or not core:
        raise Error("无法确认本机 Xray 进程或回环 API 监听地址。")
    port = port_number(listener.get("port"))
    try:
        result = subprocess.run(
            [str(core[1]), "api", "inbounduser", f"--server=127.0.0.1:{port}", "-tag=" + tag],
            capture_output=True, check=True, timeout=6,
        )
        users = json.loads(result.stdout)["users"]
        accounts = [user["account"] for user in users]
        matches = [account for account in accounts if account.get("id") == client_id]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        # The API response and command output may contain credentials.
        raise Error("无法读取本机 Xray 的 WS 客户端，请检查 API 和内核状态。") from None
    return unique(matches, "运行中的 WS TLS 客户端")


def render(xray, state, port, password):
    inbounds = xray["inbounds"]
    host = state.get("HY2_DOMAIN") or unique([
        i["streamSettings"]["tlsSettings"].get("serverName")
        for i in inbounds if i.get("protocol") in ("hysteria", "hysteria2")
        and i.get("streamSettings", {}).get("security") == "tls"
    ], "直连域名")
    cert = CERTS / domain(host)
    matches = []
    for inbound in ws_inbounds(xray, state):
        for user in inbound["settings"].get("clients") or []:
            if state.get("CLIENT_UUID") and state["CLIENT_UUID"] != user.get("id"):
                continue
            matches.append((inbound, user))
    inbound, user = unique(matches, "本机 VLESS WS TLS 客户端")
    stream = inbound["streamSettings"]
    ws = stream["wsSettings"]
    sni = domain(stream["tlsSettings"].get("serverName") or ws.get("host"))
    ws_host = domain(ws.get("host") or sni)
    path = ws.get("path") or "/"
    if (not path.startswith("/") or not re.fullmatch(r"[!-~]+", path) or ws.get("acceptProxyProtocol")
            or user.get("flow") or inbound["settings"].get("decryption", "none") != "none"):
        raise Error("仅支持工具箱标准 VLESS WS TLS 入站。")
    return {
        "log": {"level": "warn"},
        "inbounds": [{
            "type": "anytls", "tag": "anytls-in",
            "listen": "::" if socket.has_dualstack_ipv6() else "0.0.0.0", "listen_port": port,
            "users": [{"name": state.get("NODE_NAME") or host.split(".")[0], "password": password}],
            "tls": {"enabled": True, "server_name": host, "certificate_path": str(cert / "fullchain.pem"),
                    "key_path": str(cert / "privkey.pem")},
        }],
        # No direct fallback. The panel applies its active AI, QUIC, geoip and BT policies.
        "outbounds": [{
            "type": "vless", "tag": "x-ui", "server": "127.0.0.1", "server_port": port_number(inbound["port"]),
            "uuid": str(uuid.UUID(user["id"])), "packet_encoding": "xudp",
            "tls": {"enabled": True, "server_name": sni, "alpn": ["http/1.1"]},
            "transport": {"type": "ws", "path": path, "headers": {"Host": ws_host}},
        }],
        "route": {"final": "x-ui"},
    }


def show(config):
    listener = config["inbounds"][0]
    host, port = listener["tls"]["server_name"], listener["listen_port"]
    user = listener["users"][0]
    name = subscription.manage(HOME, config, deployment(), "name")
    password = user["password"]
    print(subscription.share(config, name))
    node = {"name": name, "type": "anytls", "server": host, "port": port,
            "password": password, "sni": host, "skip-cert-verify": False, "udp": True}
    print("proxies:\n  - " + json.dumps(node, ensure_ascii=False))


def probe(port, tls, ws=None):
    # Connect only via loopback, even when the WS domain uses a CDN.
    with socket.create_connection(("127.0.0.1", port), timeout=4) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=tls["server_name"]) as conn:
            if ws:
                key = base64.b64encode(os.urandom(16)).decode()
                request = (f"GET {ws['path']} HTTP/1.1\r\nHost: {ws['headers']['Host']}\r\n"
                           f"Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n")
                conn.sendall(request.encode("ascii"))
                if not conn.makefile("rb").readline(512).startswith(b"HTTP/1.1 101 "):
                    raise Error("3x-ui 本机 WS 握手失败，请检查路径和 Host。")


def check_backend(config):
    outbound = config["outbounds"][0]
    try:
        probe(outbound["server_port"], outbound["tls"], outbound["transport"])
    except OSError:
        raise Error("无法连接本机 3x-ui WS 入站或证书校验失败。") from None


def check_listener(config):
    listener = config["inbounds"][0]
    for attempt in range(20):
        try:
            probe(listener["listen_port"], listener["tls"])
            return
        except ConnectionRefusedError:
            time.sleep(0.2)
        except OSError:
            break
    raise Error("AnyTLS 监听或证书校验失败，请检查直连域名、证书链和端口。")


def fetch(url, dest):
    subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--retry", "2", "--max-time", "120",
                    "-o", str(dest), url], check=True)


def download(tmp):
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if not arch:
        raise Error("当前仅支持 Linux amd64 和 arm64。")
    fetch(f"https://api.github.com/repos/{REPO}/releases/latest", tmp / "release")
    release = json.loads((tmp / "release").read_text())
    tag = release["tag_name"]
    if not re.fullmatch(r"v1\.\d+\.\d+", tag) or int(tag.split(".")[1]) < 12:
        raise Error("未找到兼容的 sing-box 稳定版。")
    name = f"sing-box-{tag[1:]}-linux-{arch}"
    asset = unique([a for a in release["assets"] if a["name"] == name + ".tar.gz"], "官方发布包")
    archive = tmp / "release.tar.gz"
    fetch(f"https://github.com/{REPO}/releases/download/{tag}/{name}.tar.gz", archive)
    if asset.get("digest") != "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest():
        raise Error("官方发布包缺少 SHA-256 或校验失败。")
    with tarfile.open(archive) as tar:
        member = tar.getmember(name + "/sing-box")
        if not member.isfile():
            raise Error("发布包格式错误。")
        with tar.extractfile(member) as src, (tmp / "sing-box").open("wb") as dst:
            shutil.copyfileobj(src, dst)
    (tmp / "sing-box").chmod(0o700)
    print(f"已校验 sing-box {tag}")


def systemctl(action, *, required=True):
    return subprocess.run(["systemctl", action, UNIT.name], check=required,
                          stdout=subprocess.DEVNULL, timeout=60).returncode == 0


def reload_units():
    subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=60)


def firewall(action, port):
    script = Path(__file__).with_name("anytls-firewall.sh")
    subprocess.run(["bash", str(script), action, str(port_number(port))], check=True)


def remove_old_rules(keep=None):
    for entry in HOME.glob("firewall-*"):
        port = port_number(entry.name.split("-")[-1])
        if port != keep:
            firewall("close", port)


def managed():
    if HOME.is_symlink() or UNIT.is_symlink():
        raise Error("安装路径或服务文件为符号链接，已停止。")
    if UNIT.exists() and not UNIT.read_text().startswith(MARK + "\n"):
        raise Error("同名 systemd 服务不属于工具箱。")
    if HOME.exists() and not (HOME / ".managed").is_file():
        raise Error("安装目录不属于工具箱。")
    if UNIT.exists() and not HOME.exists():
        raise Error("服务目录缺失，请核对 vt-anytls.service。")
    return (HOME / "config.json").is_file()


def panel_config(port, password):
    panel = Panel()
    xray, state = panel.read_config(), deployment()
    # 3x-ui can enable a client through the Xray API without rewriting config.json.
    if state.get("CDN_PORT") and state.get("CLIENT_UUID"):
        candidates = list(ws_inbounds(xray, state))
        if len(candidates) == 1 and candidates[0]["settings"].get("clients") in (None, []):
            inbound = candidates[0]
            client = runtime_client(panel, xray, inbound.get("tag"), state["CLIENT_UUID"])
            inbound["settings"]["clients"] = [client]
    return render(xray, state, port, password)


def check_certificate(tls):
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tls["certificate_path"], tls["key_path"], password="")
    except OSError:
        raise Error("直连域名证书或私钥缺失、不可读或不匹配，请检查 /root/cert。") from None


def check_core(binary, config):
    result = subprocess.run([str(binary), "check", "-c", str(config)], timeout=30,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise Error("sing-box check 未通过，请核对内核、证书和私钥。")


def replace_file(path, data, mode):
    # The systemd directory can be on a different filesystem from /opt.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            temp.chmod(mode)
            temp.replace(path)
        finally:
            if temp.exists():
                temp.unlink()


def activate(config, old, update):
    listener = config["inbounds"][0]
    port = listener["listen_port"]
    old_port = old["inbounds"][0]["listen_port"] if old else None
    check_certificate(listener["tls"])
    check_backend(config)
    if port != old_port:
        with socket.socket() as sock:
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                raise Error(f"TCP {port} 不可用，请改用其他端口。") from None
    HOME.mkdir(mode=0o700, exist_ok=True)
    (HOME / ".managed").touch()
    binary, cfg = HOME / "sing-box", HOME / "config.json"
    with tempfile.TemporaryDirectory(dir=HOME) as directory:
        tmp = Path(directory)
        if update or not binary.exists():
            download(tmp)
        candidate = tmp / "config.json"
        candidate.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n")
        candidate.chmod(0o600)
        check_core(tmp / "sing-box" if (tmp / "sing-box").exists() else binary, candidate)
        active = UNIT.exists() and systemctl("is-active", required=False)
        enabled = UNIT.exists() and systemctl("is-enabled", required=False)
        original = UNIT.read_bytes() if UNIT.exists() else None
        for item in (binary, cfg):
            if item.exists():
                os.link(item, tmp / ("old-" + item.name))
        try:
            if (tmp / "sing-box").exists():
                (tmp / "sing-box").replace(binary)
            candidate.replace(cfg)
            replace_file(UNIT, SERVICE.encode(), 0o644)
            reload_units()
            systemctl("restart")
            check_listener(config)
            systemctl("is-active")
            systemctl("enable")
            firewall("open", port)
            subscription.manage(HOME, config, deployment(), "link")
        except BaseException:
            print("应用失败，正在恢复原配置和服务状态。", file=sys.stderr)
            systemctl("stop", required=False)
            if not enabled:
                systemctl("disable", required=False)
            for item in (binary, cfg):
                backup = tmp / ("old-" + item.name)
                if backup.exists():
                    backup.replace(item)
                elif item.exists():
                    item.unlink()
            if original is not None:
                replace_file(UNIT, original, 0o644)
            elif UNIT.exists():
                UNIT.unlink()
            reload_units()
            if active:
                systemctl("start")
            if old_port != port:
                firewall("close", port)
            raise
    try:
        remove_old_rules(port)
    except (OSError, subprocess.SubprocessError):
        raise Error("新配置已生效，但旧端口规则未清理完毕。修复防火墙后运行 vt anytls sync。") from None
    print(f"AnyTLS 已启动，TCP {port}。请核对云安全组，使用 vt anytls show 查看节点。")


def uninstall():
    if input("删除 AnyTLS 服务、专用内核和密码？[y/N] ").strip().lower() not in ("y", "yes"):
        return
    subscription.manage(HOME, None, {}, "remove")
    if UNIT.exists():
        systemctl("stop")
        systemctl("disable")
    remove_old_rules()
    if UNIT.exists():
        UNIT.unlink()
        reload_units()
    for name in ("config.json", "sing-box", ".managed"):
        path = HOME / name
        if path.exists():
            path.unlink()
    if not any(HOME.iterdir()):
        HOME.rmdir()
    print("已卸载 AnyTLS，保留 3x-ui、域名和证书。")


def arguments():
    parser = argparse.ArgumentParser(prog="vt anytls")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("install").add_argument("--port")
    actions.add_parser("port").add_argument("port", nargs="?")
    for name in ("url", "link", "unlink", "update", "passwd", "sync", "status", "check", "show", "logs",
                 "start", "stop", "restart", "uninstall"):
        actions.add_parser(name)
    return parser.parse_args()


def main(args):
    action = args.action
    installed = managed()
    if action == "uninstall" and HOME.exists():
        return uninstall()
    if not installed and action != "install":
        raise Error("尚未安装，请执行 vt anytls install。")
    cfg = HOME / "config.json"
    old = json.loads(cfg.read_text()) if installed else None
    if action in ("link", "url", "unlink"):
        if action == "link":
            systemctl("is-active")
            check_backend(old)
            check_listener(old)
        return subscription.manage(HOME, old, deployment(), "remove" if action == "unlink" else action)
    if action == "show":
        return show(old)
    if action == "logs":
        subprocess.run(["journalctl", "-u", UNIT.name, "-n", "80", "--no-pager"], check=True)
        return
    if action in ("start", "stop", "restart"):
        systemctl(action)
        if action != "stop":
            check_listener(old)
        return
    listener = old["inbounds"][0] if installed else {}
    port = listener.get("listen_port", 10443)
    password = listener["users"][0]["password"] if installed else secrets.token_urlsafe(32)
    if action == "status":
        print(f"{listener['tls']['server_name']}:{port} → 本机 3x-ui WS:{old['outbounds'][0]['server_port']}")
        subprocess.run([str(HOME / "sing-box"), "version"], check=True)
        if not systemctl("is-active", required=False):
            raise Error("AnyTLS 服务未运行。")
        print("AnyTLS 服务运行中。")
        if (HOME / "feed.json").exists():
            running = subscription.ctl("is-active", "vt-anytls-name.timer", required=False)
            print("客户端备注自动同步：" + ("已启用（约 30 秒）" if running else "未运行，请执行 anytls link"))
        return
    if action == "port":
        port = port_number(args.port or input("新 TCP 端口：").strip())
    if action == "install" and args.port is not None:
        port = port_number(args.port)
    if action == "passwd":
        if not sys.stdin.isatty():
            raise Error("请在终端中修改密码。")
        first = getpass.getpass("新密码（至少 16 个字符，留空随机生成）：")
        if first and (len(first) < 16 or first != getpass.getpass("再次输入：")):
            raise Error("密码过短或两次输入不一致。")
        if input("原密码将失效，确认修改？[y/N] ").strip().lower() not in ("y", "yes"):
            return
        password = first or secrets.token_urlsafe(32)
    config = panel_config(port, password)
    if action == "check":
        if old != config:
            raise Error("当前配置与面板或部署记录不同，请执行 vt anytls sync。")
        check_core(HOME / "sing-box", cfg)
        systemctl("is-active")
        check_backend(old)
        check_listener(old)
        if (HOME / "feed.json").exists():
            subscription.manage(HOME, old, deployment(), "check")
            print("3x-ui 通用订阅包含当前 AnyTLS 节点。")
        print("配置一致，AnyTLS TLS 和本机 3x-ui WS TLS 握手通过。")
        return
    activate(config, old, action == "update")


def interrupt(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        args = arguments()
        with open("/run/vt-anytls.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            main(args)
    except (EOFError, KeyboardInterrupt):
        sys.exit("已取消。")
    except (Error, RepairError, subscription.SubscriptionError) as exc:
        sys.exit(f"错误：{exc}")
    except BlockingIOError:
        sys.exit("另一个 AnyTLS 操作正在运行。")
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, tarfile.TarError,
            sqlite3.Error, http.client.HTTPException,
            subprocess.SubprocessError) as exc:
        sys.exit(f"错误：操作未完成（{type(exc).__name__}），请检查 3x-ui 运行配置、内核下载及系统服务。")
