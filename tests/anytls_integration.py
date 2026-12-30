"""Run with sing-box, xray and OpenSSL on PATH. All test traffic stays on loopback."""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
from socketserver import BaseRequestHandler, UDPServer
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib/deploy"))
import anytls


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.server.tag.encode())


class DatagramEcho(BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        sock.sendto(data, self.client_address)


@contextmanager
def process(name, binary, config, port):
    path = Path(name + ".json")
    path.write_text(json.dumps(config))
    if binary == "sing-box":
        subprocess.run([binary, "check", "-c", str(path)], check=True)
    child = subprocess.Popen([binary, "run", "-c", str(path)])
    try:
        for _ in range(100):
            if child.poll() is not None:
                raise RuntimeError(name + " stopped")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError(name + " did not listen")
        yield child
    finally:
        child.terminate()
        child.wait(timeout=5)


def test(tmp):
    os.chdir(tmp)
    anytls.CERTS = Path(tmp)
    domain, cdn = "node.example.test", "cdn.example.test"
    Path(domain).mkdir()
    cert, key = str(Path(tmp) / domain / "fullchain.pem"), str(Path(tmp) / domain / "privkey.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=" + domain, "-addext", f"subjectAltName=DNS:{domain},DNS:{cdn}",
                    "-keyout", key, "-out", cert], check=True, stderr=subprocess.DEVNULL)
    os.environ["SSL_CERT_FILE"] = cert
    ws_port, port, local = free_port(), free_port(), free_port()
    identity = str(uuid.uuid4())
    xray = {"log": {"loglevel": "warning"}, "api": {"tag": "api", "services": ["HandlerService"]},
            "inbounds": [{
        "listen": "127.0.0.1", "port": ws_port, "protocol": "vless", "tag": "ws",
        "settings": {"clients": [{"id": identity, "email": "test@example.test"}], "decryption": "none"},
        "streamSettings": {"network": "ws", "security": "tls", "wsSettings": {"path": "/ws", "host": cdn},
                           "tlsSettings": {"serverName": cdn, "alpn": ["http/1.1"], "rejectUnknownSni": True,
                                           "certificates": [{"certificateFile": cert, "keyFile": key}]}}
    }, {"tag": "api", "protocol": "tunnel", "listen": "127.0.0.1", "port": free_port(),
        "settings": {"address": "127.0.0.1"}}], "outbounds": [], "routing": {"rules": [
        {"inboundTag": ["api"], "outboundTag": "api"},
        {"domain": ["full:ai.example.test"], "network": "udp", "port": "443", "outboundTag": "blocked"},
        {"domain": ["full:ai.example.test"], "network": "tcp", "outboundTag": "isp"}
    ]}}
    config = anytls.render(xray, {"HY2_DOMAIN": domain, "CLIENT_UUID": identity}, port, "test-password")
    anytls.check_certificate(config["inbounds"][0]["tls"])
    if sys.platform == "darwin" or os.environ.get("VT_TEST_ISOLATED") != "1":
        config["inbounds"][0]["listen"] = "127.0.0.1"
    client = {"log": {"level": "error"},
              "inbounds": [{"type": "mixed", "listen": "127.0.0.1", "listen_port": local}],
              "outbounds": [{"type": "anytls", "server": "127.0.0.1", "server_port": port,
                             "password": "test-password", "tls": {"enabled": True, "server_name": domain}}]}

    client["outbounds"][0]["tag"] = "proxy"
    client["route"] = {"rules": []}
    udp_ports = {}
    for host in ("normal.example.test", "ai.example.test"):
        udp_ports[host] = free_port()
        client["inbounds"].append({"type": "direct", "network": "udp", "tag": host,
                                   "listen": "127.0.0.1", "listen_port": udp_ports[host]})
        client["route"]["rules"].append({"inbound": host, "action": "route", "outbound": "proxy",
                                        "override_address": host, "override_port": 443})

    def request(host):
        proxy = HTTPConnection("127.0.0.1", local, timeout=4)
        try:
            proxy.request("GET", f"http://{host}/")
            response = proxy.getresponse()
            return response.read().decode() if response.status == 200 else None
        except (OSError, HTTPException):
            return None
        finally:
            proxy.close()

    # macOS trusts the Keychain by default. Scope our ephemeral CA to these test clients.
    if sys.platform == "darwin":
        config["outbounds"][0]["tls"]["certificate_path"] = cert
    client["outbounds"][0]["tls"]["certificate_path"] = cert
    context = ssl.create_default_context(cafile=cert)
    with ExitStack() as stack:
        stack.enter_context(patch("ssl.create_default_context", return_value=context))
        for tag in ("direct", "isp"):
            http = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Echo))
            http.tag = tag
            threading.Thread(target=http.serve_forever, daemon=True).start()
            stack.callback(http.shutdown)
            udp = stack.enter_context(UDPServer(("127.0.0.1", http.server_port), DatagramEcho))
            threading.Thread(target=udp.serve_forever, daemon=True).start()
            stack.callback(udp.shutdown)
            xray["outbounds"].append({
                "tag": tag, "protocol": "freedom",
                "settings": {"finalRules": [{"action": "allow", "ip": ["127.0.0.1"]}],
                             "redirect": f"127.0.0.1:{http.server_port}"}})
        xray["outbounds"].append({"tag": "blocked", "protocol": "blackhole"})
        backend = stack.enter_context(process("backend", "xray", xray, ws_port))
        # Simulate a stale disk snapshot, keeping the actual Xray CLI and API in the test.
        disk = deepcopy(xray)
        disk["inbounds"][0]["settings"]["clients"] = []
        state = {"HY2_DOMAIN": domain, "CLIENT_UUID": identity, "CDN_PORT": str(ws_port)}
        with patch.object(anytls, "Panel") as panel, patch.object(anytls, "deployment", return_value=state):
            panel.return_value.read_config.return_value = disk
            panel.return_value.core.return_value = (None, "xray")
            recovered = anytls.panel_config(port, "test-password")
            assert recovered == anytls.render(xray, state, port, "test-password")
            print("Empty WS client list → live Xray API → matching AnyTLS config OK")
        anytls.check_backend(config)
        stack.enter_context(process("server", "sing-box", config, port))
        anytls.check_listener(config)
        stack.enter_context(process("client", "sing-box", client, local))
        for host, tag in (("normal.example.test", "direct"), ("ai.example.test", "isp")):
            result = request(host)
            assert result == tag, (host, result)
        for host, target in udp_ports.items():
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(2)
                sock.sendto(b"udp-probe", ("127.0.0.1", target))
                try:
                    data, _ = sock.recvfrom(128)
                except socket.timeout:
                    data = None
                assert data == (None if host == "ai.example.test" else b"udp-probe"), (host, data)
        backend.terminate()
        backend.wait(timeout=5)
        assert request("ai.example.test") is None
        assert request(f"127.0.0.1:{http.server_port}") is None
        print("AnyTLS → WS TLS → Xray: TCP direct + ISP / UDP echo + AI block / backend unavailable OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        test(temp)
