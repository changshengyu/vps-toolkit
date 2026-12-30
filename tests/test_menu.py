"""Run menus with harmless child scripts; never contact services or install to /usr."""
import json
import os
import pty
import select
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
ONLINE = "bash <(curl -fsSL https://raw.githubusercontent.com/changshengyu/vps-toolkit/main/vps.sh)"


class MenuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.repo = self.path / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "lib").mkdir()
        shutil.copyfile(ROOT / "vps.sh", self.repo / "vps.sh")
        shutil.copyfile(ROOT / "lib/vt.sh", self.repo / "lib/vt.sh")
        (self.repo / "templates").mkdir()
        (self.repo / "templates/xray-routing.jq").write_text("{}")
        # Limit the root override to this disposable fixture and shortcut path.
        (self.repo / "lib/common.sh").write_text((ROOT / "lib/common.sh").read_text() + '\nrequire_root() { return 0; }\n')
        stub = '''#!/usr/bin/env bash
python3 - "$MENU_CALLS" "${0##*/}" "$@" <<'CODE'
import json, os, sys
with open(sys.argv[1], "a") as stream:
    stream.write(json.dumps({"script": sys.argv[2], "args": sys.argv[3:],
        "port": os.environ.get("HY2_PORT"), "range": os.environ.get("HOP_RANGE")}) + "\\n")
CODE
exit "${MENU_ACTION_EXIT:-0}"
'''
        for name in ("deploy.sh", "monitor.sh", "3x-ui.sh", "xui-routing.sh", "xui-geodata.sh", "xui-ss-repair.sh",
                     "hy2-port-hopping.sh", "ipv6.sh", "vps-tools.sh", "sni-site.sh", "komari.sh", "1panel.sh", "anytls.sh"):
            (self.repo / "scripts" / name).write_text(stub)
        denied = self.path / "bin"
        denied.mkdir()
        for name in ("curl", "docker", "ssh"):
            target = denied / name
            target.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >> "$MENU_NETWORK_CALLS"\nexit 91\n')
            target.chmod(0o755)
        self.monitor = self.path / "monitor"
        self.monitor.mkdir()
        self.calls = self.path / "calls.jsonl"
        self.shortcut = self.path / "vt"
        self.env = {**os.environ, "MONITOR_DIR": str(self.monitor), "RESULT_FILE": str(self.path / "result"),
                    "VPS_TOOLKIT_SHORTCUT": str(self.shortcut), "MENU_CALLS": str(self.calls),
                    "MENU_NETWORK_CALLS": str(self.path / "network"), "PATH": str(denied) + os.pathsep + os.environ["PATH"]}

    def run_menu(self, stdin, *args, extra=None):
        result = subprocess.run(["bash", str(self.repo / "vps.sh"), *args], input=stdin,
            capture_output=True, text=True, env={**self.env, **(extra or {})}, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.path / "network").exists(), "menu contacted an external service")
        return result

    def records(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def test_main_information_is_local_and_never_sources_or_prints_secrets(self):
        (self.monitor / ".vps-toolkit-managed").touch()
        (self.monitor / "tunnel").mkdir()
        (self.monitor / "tunnel/state.json").write_text(json.dumps({"domain": "monitor.example.com", "configured": True,
                                                                "secret": "must-not-be-rendered"}))
        (self.monitor / "compose.tunnel.yaml").touch()
        (self.monitor / ".env").write_text('GRAFANA_ADMIN_PASSWORD=must-not-be-rendered\ntouch "$MONITOR_DIR/should-not-exist"\n')
        result = self.run_menu("q\n")
        self.assertIn(ONLINE, result.stdout)
        self.assertIn("主机：", result.stdout)
        self.assertNotIn("监控角色：监控机", result.stdout)
        self.assertIn("未安装（6 → 1）", result.stdout)
        self.assertNotIn("https://monitor.example.com/", result.stdout)
        self.assertNotIn("must-not-be-rendered", result.stdout + result.stderr)
        self.assertFalse((self.monitor / "should-not-exist").exists())
        self.assertEqual(self.records(), [])

    def test_existing_proxy_and_network_actions_keep_correct_arguments(self):
        routes = [
            ("1\n1\n", "deploy.sh", ["--dry-run", "--edit"]), ("1\n2\n", "deploy.sh", ["--edit"]),
            ("1\n3\n", "deploy.sh", ["--config-only", "--edit"]), ("1\n4\n", "deploy.sh", ["--replace", "--edit"]),
            ("2\n1\n", "3x-ui.sh", ["install"]), ("2\n2\n", "3x-ui.sh", ["status"]),
            ("2\n3\n", "xui-routing.sh", ["IPIfNonMatch"]), ("2\n4\n1\n", "xui-geodata.sh", []),
            ("2\n4\n2\n0 3 * * 1\n", "xui-geodata.sh", ["0 3 * * 1"]),
            ("2\n4\n3\n", "xui-geodata.sh", ["off"]),
            ("2\n5\n", "xui-ss-repair.sh", []),
            ("3\n1\n8443\n10000:20000\neth0\n", "hy2-port-hopping.sh", ["install"]),
            ("3\n2\n", "hy2-port-hopping.sh", ["status"]), ("3\n3\ny\n", "hy2-port-hopping.sh", ["uninstall"]),
            ("4\n1\n", "ipv6.sh", ["status"]), ("4\n2\n", "ipv6.sh", ["enable"]),
            ("4\n3\ny\n", "ipv6.sh", ["disable"]), ("5\n", "vps-tools.sh", []),
        ]
        for input_path, script, args in routes:
            with self.subTest(path=input_path):
                self.calls.unlink(missing_ok=True)
                self.run_menu(input_path + "\nq\n")
                self.assertEqual([(r["script"], r["args"]) for r in self.records()], [(script, args)])
                if script == "hy2-port-hopping.sh" and args == ["install"]:
                    self.assertEqual((self.records()[0]["port"], self.records()[0]["range"]), ("8443", "10000:20000"))

    def test_ss2022_repair_cli_dispatch(self):
        self.run_menu("", "ss2022-repair", "--help")
        self.assertEqual([(r["script"], r["args"]) for r in self.records()], [("xui-ss-repair.sh", ["--help"])])

    def test_anytls_menu_and_cli(self):
        for i, action in enumerate(("install", "show", "port", "passwd", "update", "status",
                                    "logs", "restart", "sync", "check", "start", "stop", "uninstall", "link", "url", "unlink"), 1):
            self.calls.unlink(missing_ok=True)
            result = self.run_menu(f"10\n{i}\n\nq\n")
            self.assertIn("10. AnyTLS", result.stdout)
            self.assertEqual([(r["script"], r["args"]) for r in self.records()], [("anytls.sh", [action])])
        self.calls.unlink()
        self.run_menu("", "anytls", "install", "--port", "11443")
        self.assertEqual(self.records()[0]["args"], ["install", "--port", "11443"])

    def test_1panel_menu_and_cli_dispatch(self):
        routes = {(1,): ['install'], (2,): ['status'], (3,): ['access'], (4,): ['restart'], (5,): ['uninstall'], (6,): ['docker-proxy']}
        for path, args in routes.items():
            self.calls.unlink(missing_ok=True)
            out = self.run_menu('9\n' + '\n'.join(map(str, path)) + '\n\nq\n')
            self.assertEqual([(v['script'], v['args']) for v in self.records()], [('1panel.sh', args)])
            self.assertIn('1Panel', out.stdout)
        self.calls.unlink()
        self.run_menu('', '1panel', 'status')
        self.assertEqual(self.records()[0]['args'], ['status'])

    def test_sni_site_menu_dispatch_and_cli_preserve_existing_main_numbers(self):
        routes = {(1,): 'install', (2,): 'access', (3,): 'check', (4,): 'page', (5,): 'logs',
                  (6, 1): 'start', (6, 2): 'stop', (6, 3): 'restart', (6, 4): 'uninstall'}
        for path, action in routes.items():
            self.calls.unlink(missing_ok=True)
            result = self.run_menu('8\n' + '\n'.join(map(str, path)) + '\n\nq\n')
            self.assertEqual([(r['script'], r['args']) for r in self.records()], [('sni-site.sh', [action])])
            self.assertIn('7. Komari', result.stdout)
        self.calls.unlink()
        self.run_menu('', 'sni-site', 'check')
        self.assertEqual(self.records()[0]['args'], ['check'])

    def test_komari_menu_and_cli_keep_existing_main_numbers(self):
        routes = {(1,): ['setup-install'], (2,): ['agent-install'],
                  (3,): ['server-update'], (4,): ['access'], (5,): ['status']}
        for role_index, role in ((1, 'server'), (2, 'agent'), (3, 'tunnel')):
            for action_index, action in enumerate(('start', 'stop', 'restart', 'logs', 'uninstall'), 1):
                routes[(6, role_index, action_index)] = [action, role]
        for path, args in routes.items():
            with self.subTest(path=path):
                self.calls.unlink(missing_ok=True)
                out = self.run_menu('7\n' + '\n'.join(map(str, path)) + '\n\nq\n')
                self.assertEqual([(v['script'], v['args']) for v in self.records()], [('komari.sh', args)])
                self.assertIn('7. Komari', out.stdout)
                self.assertIn('8. ISP HTTPS', out.stdout)
        self.calls.unlink()
        self.run_menu('', 'komari', 'status')
        self.assertEqual(self.records()[0]['args'], ['status'])
        self.calls.unlink()
        self.run_menu('6\n2\nm\nq\n', 'komari')
        self.assertEqual(self.records(), [])

    def test_home_unwinds_nested_menus_without_running_commands(self):
        result = self.run_menu("2\n4\nm\nq\n")
        self.assertEqual(result.stdout.count("  主菜单\n"), 2)
        self.assertEqual(result.stdout.count("  3x-ui 面板\n"), 1)
        self.assertEqual(self.records(), [])
        result = self.run_menu("m\nq\n")
        self.assertEqual(result.stdout.count("  主菜单\n"), 2)

    def test_failed_actions_stay_on_their_page_and_pause_supports_home(self):
        result = self.run_menu("7\n4\n\nq\n", extra={"MENU_ACTION_EXIT": "42"})
        self.assertIn("退出码 42", result.stderr)
        self.assertEqual(result.stdout.count("当前位置：主菜单 / Komari 监控"), 2)
        self.calls.unlink()
        result = self.run_menu("7\n4\nm\nq\n")
        self.assertEqual(result.stdout.count("  主菜单\n"), 2)
        self.assertEqual(len(self.records()), 1)

    def test_help_installs_only_the_fixture_shortcut_and_preserves_unrelated_files(self):
        result = self.run_menu("6\n1\n\nq\n")
        self.assertIn("已安装", result.stdout)
        self.assertTrue(os.access(self.shortcut, os.X_OK))
        text = self.shortcut.read_text()
        self.assertIn('"$@"', text)
        self.assertIn("codeload.github.com/changshengyu/vps-toolkit", text)
        self.assertNotIn("raw.githubusercontent.com", text)
        self.shortcut.write_text("unrelated program")
        result = self.run_menu("6\n1\n\nq\n")
        self.assertIn("未覆盖", result.stderr)
        self.assertEqual(self.shortcut.read_text(), "unrelated program")
        self.assertGreaterEqual(result.stdout.count("当前位置：主菜单 / 使用帮助与快捷命令"), 2)

    def run_vt(self, *args, stdin="", code=0, **env):
        result = subprocess.run([str(self.shortcut), *args], cwd=self.path, input=stdin,
                                env={**self.env, **env}, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def test_shortcut_first_run_offline_after_temporary_install_is_removed(self):
        (self.repo / "state.env").write_text("private")
        self.run_menu("", "shortcut")
        shutil.rmtree(self.repo)
        result = self.run_vt(stdin="q\n")
        self.assertIn("本地副本", result.stderr)
        self.assertIn("主菜单", result.stdout)
        self.run_vt("deploy", "two words", "*", MENU_ACTION_EXIT="42", code=42)
        self.assertEqual([r["args"] for r in self.records()], [["two words", "*"]])
        cache = self.path / "vt.cache.tar.gz"
        with tarfile.open(cache) as archive:
            self.assertIn("templates/xray-routing.jq", archive.getnames())
            self.assertNotIn("state.env", archive.getnames())
        cache.write_bytes(b"broken")
        self.assertIn("重新安装", self.run_vt("help", code=1).stderr)

    def test_shortcut_refresh_and_failed_download_never_replay_a_command(self):
        self.shortcut.write_text("# vps-toolkit old shortcut")
        self.run_menu("", "shortcut")
        curl = self.path / "bin/curl"
        curl.write_text("""#!/bin/sh
while [ "$#" -gt 0 ] && [ "$1" != -o ]; do shift; done
cp "$MENU_ARCHIVE" "$2"
""")
        package = self.path / "main.tar.gz"
        entry = self.repo / "vps.sh"
        entry.write_text('echo online-version\n' + entry.read_text())
        with tarfile.open(package, "w:gz") as archive:
            archive.add(self.repo, arcname="vps-toolkit-main")
        self.env["MENU_ARCHIVE"] = str(package)
        self.assertIn("online-version", self.run_vt("help").stdout)
        result = self.run_vt("deploy", "once", MENU_ACTION_EXIT="42", code=42)
        self.assertNotIn("本地副本", result.stderr)
        self.assertEqual(len(self.records()), 1)
        for fault in ("html", "missing", "syntax"):
            with self.subTest(fault=fault):
                if fault == "html":
                    package.write_text("<html>503</html>")
                else:
                    entry.write_text("echo incomplete" if fault == "missing" else "if (")
                    with tarfile.open(package, "w:gz") as archive:
                        if fault == "missing":
                            archive.add(entry, arcname="repo/vps.sh")
                        else:
                            archive.add(self.repo, arcname="repo")
                result = self.run_vt("help")
                self.assertIn("本地副本", result.stderr)
                self.assertIn("online-version", result.stdout)
                self.assertNotIn("incomplete", result.stdout)

    def test_eof_or_quit_never_starts_an_action_and_invalid_choice_can_recover(self):
        for input_path in ("", "7\n", "7\n6\nq\n", "2\n4\nq\n", "999\n7\n6\n0\n0\nq\n"):
            with self.subTest(input=input_path):
                self.run_menu(input_path)
                self.assertEqual(self.records(), [])
        # EOF during these prompts cancels rather than installing with defaults.
        self.run_menu("3\n1\n")
        self.assertEqual(self.records(), [])

    def test_cli_passthrough_retains_literal_arguments(self):
        self.run_menu("", "deploy", "--config-only", "--example", "two words")
        self.assertEqual(self.records()[0]["args"], ["--config-only", "--example", "two words"])
        self.calls.unlink()
        self.run_menu("", "monitor", "cert-renew", "client")
        self.assertEqual(self.records()[0]["args"], ["cert-renew", "client"])

    def terminal(self, extra=None, args=()):
        master, slave = pty.openpty()
        process = subprocess.Popen(['bash', str(self.repo / 'vps.sh'), *args], stdin=slave, stdout=slave,
            stderr=slave, env={**self.env, 'TERM': 'xterm-256color', **(extra or {})})
        os.close(slave)
        os.write(master, b'q\n')
        data = b''
        deadline = time.monotonic() + 8
        try:
            while time.monotonic() < deadline:
                if select.select([master], [], [], .1)[0]:
                    try:
                        block = os.read(master, 65536)
                    except OSError:
                        break
                    if not block:
                        break
                    data += block
            process.wait(timeout=2)
            self.assertEqual(process.returncode, 0)
        finally:
            if process.poll() is None:
                process.kill()
            os.close(master)
        return data

    def test_real_terminal_clear_colors_and_accessibility_switches(self):
        self.env.pop('NO_COLOR', None)
        self.env.pop('VPS_TOOLKIT_CLEAR', None)
        output = self.terminal()
        self.assertIn(b'\x1b[H\x1b[2J', output)
        self.assertIn(b'\x1b[32m', output)
        self.assertNotIn(b'\x1b[3J', output)  # Never erase scrollback.
        self.assertNotIn(b'\x1b[32m', self.terminal({'NO_COLOR': '1'}))
        self.assertNotIn(b'\x1b[2J', self.terminal({'VPS_TOOLKIT_CLEAR': '0'}))
        self.assertNotIn(b'\x1b[', self.terminal({'TERM': 'dumb'}))
        self.assertNotIn(b'\x1b[', self.terminal(args=('help',)))
        redirected = self.run_menu('q\n', extra={'TERM': 'xterm-256color'})
        self.assertNotIn('\x1b[', redirected.stdout)

if __name__ == "__main__":
    unittest.main()
