"""No network or root required. Exercise the panel boundary and deployment rollback."""
import argparse
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, call

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib/deploy"))
import anytls as m
sys.path.pop(0)

ID = "d94030c8-1af7-44ab-9b85-9d08d08e3fac"
HOST = "node.example.test"


def panel():
    return {"inbounds": [
        {"protocol": "hysteria", "streamSettings": {"security": "tls", "tlsSettings": {"serverName": HOST}}},
        {"protocol": "vless", "port": 8443, "settings": {"clients": [{"id": ID}], "decryption": "none"},
         "streamSettings": {"network": "ws", "security": "tls",
                            "tlsSettings": {"serverName": "cdn.example.test"},
                            "wsSettings": {"path": "/secret-path", "host": "cdn.example.test"}}}],
        "outbounds": [{"tag": "isp", "settings": {"password": "ss-do-not-copy"}}]}


class AnyTLSTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.home = self.root / "anytls"
        self.unit = self.root / "vt-anytls.service"
        stack.enter_context(patch.multiple(m, HOME=self.home, UNIT=self.unit, STATE=self.root / "state.env"))
        self.out = stack.enter_context(redirect_stdout(io.StringIO()))
        self.cfg = m.render(panel(), {}, 10443, "a@b:c?x#y/z")

    def test_reuses_tls_and_only_routes_to_loopback(self):
        m.STATE.write_text(f"HY2_DOMAIN={HOST}\nCLIENT_UUID={ID}\nCDN_PORT=8443\n"
                           "CF_TOKEN=never-copy\nSS_ISP_PASS=never-copy\nNODE_NAME=node\n")
        live = panel()
        live["inbounds"][1]["settings"]["clients"].append({"id": "other"})
        cfg = m.render(live, m.deployment(), 10443, "long-password")
        self.assertNotIn("never-copy", json.dumps(cfg))
        self.assertNotIn("ss-do-not-copy", json.dumps(cfg))
        tls = cfg["inbounds"][0]["tls"]
        self.assertEqual(tls["certificate_path"], f"/root/cert/{HOST}/fullchain.pem")
        self.assertEqual(tls["key_path"], f"/root/cert/{HOST}/privkey.pem")
        out, = cfg["outbounds"]
        self.assertEqual((out["server"], out["server_port"], out["uuid"]), ("127.0.0.1", 8443, ID))
        self.assertEqual(out["tls"]["server_name"], "cdn.example.test")
        self.assertEqual(out["transport"]["path"], "/secret-path")
        self.assertEqual(cfg["route"], {"final": out["tag"]})
        self.assertFalse(out["tls"].get("insecure"))

    def test_fail_closed_on_ambiguity_missing_client_or_unsafe_domain(self):
        live = panel()
        live["inbounds"][1]["settings"]["clients"].append({"id": "other"})
        for state in ({}, {"CLIENT_UUID": "missing"}, {"CDN_PORT": "443"}, {"HY2_DOMAIN": "../foo"}):
            with self.assertRaises(m.Error):
                m.render(live, state, 10443, "test")
        for value in ("", "0", "-1", "65536", "1; exit"):
            with self.assertRaises(m.Error):
                m.port_number(value)

    def test_export_never_exposes_xray_credentials(self):
        with patch.object(m.subscription, "manage", return_value="DC3 日本|AnyTLS"):
            m.show(self.cfg)
        output = self.out.getvalue()
        self.assertIn("#DC3%20%E6%97%A5%E6%9C%AC%7CAnyTLS", output)
        self.assertEqual(json.loads(output.split("  - ")[1])["name"], "DC3 日本|AnyTLS")
        self.assertIn("anytls://a%40b%3Ac%3Fx%23y%2Fz@node.example.test:10443/", output)
        self.assertNotIn(ID, output)
        self.assertNotIn("secret-path", output)
        self.assertFalse(json.loads(output.split("  - ")[1])["skip-cert-verify"])

    def runtime_fixture(self):
        m.STATE.write_text(f"CLIENT_UUID={ID}\nCDN_PORT=8443\n")
        disk = panel()
        ws = disk["inbounds"][1]
        ws["tag"] = "ws-test"
        ws["settings"]["clients"] = []
        disk["api"] = {"tag": "control", "services": ["HandlerService"]}
        disk["inbounds"].append({"tag": "control", "listen": "127.0.0.1", "port": 50123})
        stack = ExitStack()
        self.addCleanup(stack.close)
        service = stack.enter_context(patch.object(m, "Panel")).return_value
        service.read_config.return_value = disk
        service.core.return_value = (Path("/proc/123"), Path("/custom/bin/xray-linux-arm64"))
        run = stack.enter_context(patch.object(m.subprocess, "run"))
        return disk, service, run

    def test_runtime_ws_uses_deployed_uuid_and_local_panel_core(self):
        disk, _, run = self.runtime_fixture()
        run.return_value.stdout = json.dumps({"users": [
            {"account": {"id": "other"}}, {"account": {"id": ID, "extra": "private"}}]})
        self.assertEqual(m.panel_config(10443, "test"), m.render(panel(), {}, 10443, "test"))
        run.assert_called_once_with(
            ["/custom/bin/xray-linux-arm64", "api", "inbounduser", "--server=127.0.0.1:50123",
             "-tag=ws-test"], capture_output=True, check=True, timeout=6)

    def test_no_query_for_static_users_or_missing_deployment_identity(self):
        disk, service, run = self.runtime_fixture()
        settings = disk["inbounds"][1]["settings"]
        settings["clients"] = [{"id": ID}]
        self.assertEqual(m.panel_config(10443, "test"), m.render(panel(), {}, 10443, "test"))
        settings["clients"] = [{"id": "other"}]
        with self.assertRaises(m.Error):
            m.panel_config(10443, "test")
        settings["clients"] = []
        for state in ("CDN_PORT=8443", f"CLIENT_UUID={ID}", f"CLIENT_UUID={ID}\nCDN_PORT=443"):
            m.STATE.write_text(state)
            with self.assertRaises(m.Error):
                m.panel_config(10443, "test")
        service.core.assert_not_called()
        run.assert_not_called()

    def test_runtime_rejects_unverified_endpoint_or_ambiguous_ws(self):
        disk, service, run = self.runtime_fixture()
        for obj, changes in ((disk["inbounds"][-1], {"listen": "0.0.0.0"}),
                             (disk["inbounds"][-1], {"port": 65536}),
                             (disk["api"], {"services": []}), (disk["inbounds"][1], {"tag": ""}),
                             (disk, {"inbounds": disk["inbounds"] + [disk["inbounds"][1]]})):
            with patch.dict(obj, changes), self.assertRaises(m.Error):
                m.panel_config(10443, "test")
        service.core.return_value = None
        with self.assertRaises(m.Error):
            m.panel_config(10443, "test")
        run.assert_not_called()

    def test_runtime_rejects_malformed_ambiguous_or_failed_queries_without_leaks(self):
        _, _, run = self.runtime_fixture()
        for accounts in ([], [{"id": "other"}], [{"id": ID}] * 2, [{"id": ID, "flow": "vision"}]):
            run.return_value.stdout = json.dumps({"users": [{"account": a} for a in accounts]})
            with self.assertRaises(m.Error):
                m.panel_config(10443, "test")
        run.return_value.stdout = "private"
        for failure in (None, subprocess.TimeoutExpired("cmd", 6),
                        subprocess.CalledProcessError(1, "cmd", stderr=b"private")):
            run.side_effect = failure
            with self.assertRaises(m.Error) as caught:
                m.panel_config(10443, "test")
            self.assertNotIn("private", str(caught.exception) + self.out.getvalue())

    def test_no_overwriting_other_services(self):
        self.home.mkdir()
        with self.assertRaises(m.Error):
            m.managed()
        (self.home / ".managed").touch()
        self.unit.write_text("[Unit]\n")
        with self.assertRaises(m.Error):
            m.managed()

    def test_download_refuses_invalid_digest(self):
        def fetch(url, dest):
            if dest.name == "release":
                dest.write_text(json.dumps({"tag_name": "v1.14.1", "assets": [
                    {"name": "sing-box-1.14.1-linux-amd64.tar.gz", "digest": "sha256:wrong"}]}))
            else:
                dest.write_bytes(b"invalid")
        with patch.object(m.platform, "machine", return_value="x86_64"), patch.object(m, "fetch", fetch):
            with self.assertRaisesRegex(m.Error, "SHA-256"):
                m.download(self.root)
        self.assertFalse((self.root / "sing-box").exists())

    def test_install_reapply_port_update_rollback_and_uninstall(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(m.subscription, "manage"))
            for name in ("check_certificate", "check_backend", "check_core", "reload_units"):
                stack.enter_context(patch.object(m, name))
            stack.enter_context(patch.object(m.socket, "socket"))
            stack.enter_context(patch.object(m, "Panel")).return_value.read_config.return_value = panel()
            ctl = stack.enter_context(patch.object(m, "systemctl", return_value=True))
            probe = stack.enter_context(patch.object(m, "check_listener"))
            download = stack.enter_context(patch.object(m, "download"))
            download.side_effect = lambda tmp: (tmp / "sing-box").write_bytes(b"old")
            fw = stack.enter_context(patch.object(m, "firewall"))
            m.main(argparse.Namespace(action="install", port="11443"))
            cfg = self.home / "config.json"
            self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
            original = cfg.read_bytes()
            m.main(argparse.Namespace(action="install", port=None))
            self.assertEqual(cfg.read_bytes(), original)
            self.assertEqual(download.call_count, 1)
            self.assertNotIn(json.loads(original)["inbounds"][0]["users"][0]["password"], self.out.getvalue())
            (self.home / "firewall-11443").touch()
            m.main(argparse.Namespace(action="port", port="12443"))
            self.assertEqual(fw.call_args_list[-2:], [call("open", 12443), call("close", 11443)])
            before = cfg.read_bytes()
            probe.side_effect = m.Error("failed")
            download.side_effect = lambda tmp: (tmp / "sing-box").write_bytes(b"new")
            with self.assertRaises(m.Error):
                m.main(argparse.Namespace(action="update"))
            self.assertEqual((self.home / "sing-box").read_bytes(), b"old")
            self.assertEqual(cfg.read_bytes(), before)
            self.assertEqual(ctl.call_args, call("start"))
            (self.home / "firewall-11443").unlink()
            with patch("builtins.input", return_value="yes"):
                m.main(argparse.Namespace(action="uninstall"))
            self.assertFalse(self.home.exists())
            self.assertFalse(self.unit.exists())

    def test_ufw_preserves_existing_allow_and_removes_only_own(self):
        source = ROOT / "lib/deploy/anytls-firewall.sh"
        script = self.root / "fw.sh"
        script.write_text(source.read_text().replace('/opt/vps-toolkit-anytls/', '$TEMP_FW/')
                          .replace('here="$(cd "$(dirname "$0")" && pwd)"', f'here="{source.parent}"'))
        tool = self.root / "ufw"
        tool.write_text("""#!/bin/bash
case "$1" in
    status) echo 'Status: active' ;;
    show) cat "$TEMP_FW/added" ;;
    allow) echo "ufw $*" >>"$TEMP_FW/added" ;;
    --force) echo "$*" >>"$TEMP_FW/deleted" ;;
    *) exit 9 ;;
esac
""")
        tool.chmod(0o755)
        env = dict(os.environ, PATH=f"{self.root}:/usr/bin:/bin", TEMP_FW=str(self.root))
        (self.root / "added").write_text("ufw allow 10443/tcp comment existing\n")
        for port in ("10443", "11443"):
            for action in ("open", "open", "close"):
                subprocess.run(["bash", str(script), action, port], env=env, check=True)
        self.assertEqual((self.root / "deleted").read_text(), "--force delete allow 11443/tcp\n")
        self.assertEqual((self.root / "added").read_text().count("11443/tcp"), 1)
