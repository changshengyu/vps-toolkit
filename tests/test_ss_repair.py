"""Exercise the SS2022 repair against a real WAL-backed SQLite template."""
import base64
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ss_repair", ROOT / "lib/deploy/ss_repair.py")
repair = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = repair
SPEC.loader.exec_module(repair)

SERVER = base64.b64encode(b"s" * 32).decode()
OLD_CLIENT = base64.b64encode(b"o" * 32).decode()
CLIENT = base64.b64encode(b"c" * 32).decode()


def outbound(tag, password=SERVER, *, flat=False, method="2022-blake3-aes-256-gcm"):
    server = {"address": "isp.example.test", "port": 8388, "method": method, "password": password}
    settings = server if flat else {"servers": [server]}
    return {"protocol": "shadowsocks", "tag": tag, "settings": settings, "streamSettings": {"network": "tcp"}}


class SSRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.db = self.directory / "x-ui.db"
        with sqlite3.connect(self.db) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY, key TEXT, value TEXT)")
            conn.execute("INSERT INTO settings VALUES (1, ?, ?)", (repair.TEMPLATE_KEY, ""))
            conn.execute("INSERT INTO settings VALUES (2, 'outboundTestUrl', 'https://probe.example.test')")
        self.store = repair.TemplateStore(self.db)
        self.panel = Mock()
        self.panel.core.return_value = ("running-process", "xray-bin")
        self.output = io.StringIO()

    def configure(self, *outbounds):
        self.config = {"outbounds": list(outbounds), "routing": {"rules": [{"outboundTag": outbounds[0]["tag"]}]},
                       "policy": {"levels": {"0": {"handshake": 4}}}}
        self.raw = json.dumps(self.config, indent=2, ensure_ascii=False)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE settings SET value = ? WHERE id = 1", (self.raw,))
        self.panel.read_config.return_value = json.loads(self.raw)

    def run_repair(self, client=CLIENT, choice=""):
        with patch.object(repair.getpass, "getpass", return_value=client) as prompt, \
                patch("builtins.input", return_value=choice), redirect_stdout(self.output):
            repair.repair(self.panel, self.store, self.directory)
        if client:
            self.assertNotIn(client, self.output.getvalue())
        self.assertNotIn(SERVER, self.output.getvalue())
        return prompt

    def test_single_key_migration_preserves_template_and_saves_private_backup(self):
        self.configure(outbound("六六云-ISP"), outbound("ss-classic", "old-style-pass", method="aes-256-gcm"))
        self.run_repair()
        expected = json.loads(self.raw)
        expected["outbounds"][0]["settings"]["servers"][0]["password"] = f"{SERVER}:{CLIENT}"
        self.assertEqual(json.loads(self.store.read()[1]), expected)
        target = self.panel.apply.call_args.args[0]
        self.panel.apply.assert_called_once_with(target, f"{SERVER}:{CLIENT}")
        self.panel.validate.assert_called_once()
        backup, = self.directory.glob("*.json")
        self.assertEqual(backup.read_text(), self.raw)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT value FROM settings WHERE id = 2").fetchone(),
                             ("https://probe.example.test",))

    def test_multiple_outbounds_require_selection_and_replace_only_the_selected_flat_client(self):
        self.configure(outbound("六六云-ISP"), outbound("test-route", f"{SERVER}:{OLD_CLIENT}", flat=True))
        self.run_repair(choice="2")
        expected = json.loads(self.raw)
        expected["outbounds"][1]["settings"]["password"] = f"{SERVER}:{CLIENT}"
        self.assertEqual(json.loads(self.store.read()[1]), expected)

    def test_cancel_and_already_correct_skip_write_backup_and_restart(self):
        self.configure(outbound("one"), outbound("two", f"{SERVER}:{CLIENT}", flat=True))
        self.run_repair(choice="").assert_not_called()
        self.run_repair(choice="2").assert_called_once()
        self.assertEqual(self.store.read()[1], self.raw)
        self.panel.apply.assert_not_called()
        self.assertFalse(list(self.directory.glob("*.json")))

    def test_rejects_unapplied_panel_config_and_invalid_passwords(self):
        self.configure(outbound("target"))
        self.panel.read_config.return_value["outbounds"][0]["settings"]["servers"][0]["password"] = OLD_CLIENT
        with self.assertRaisesRegex(repair.RepairError, "不一致"):
            self.run_repair()
        with self.assertRaisesRegex(repair.RepairError, "标准 Base64") as error:
            self.run_repair(f"{SERVER}:{CLIENT}")
        self.assertNotIn(CLIENT, str(error.exception))
        self.assertEqual(self.store.read()[1], self.raw)
        self.panel.apply.assert_not_called()

    def test_xray_preflight_failure_cannot_write_and_does_not_print_core_diagnostics(self):
        self.configure(outbound("target"))
        self.panel.validate.side_effect = subprocess.CalledProcessError(23, "xray", output=CLIENT)
        with self.assertRaisesRegex(repair.RepairError, "预检失败") as error:
            self.run_repair()
        self.assertNotIn(CLIENT, str(error.exception))
        self.assertEqual(self.store.read()[1], self.raw)
        self.panel.apply.assert_not_called()

    def test_restart_failure_rolls_back_exact_template_and_reloads_old_password(self):
        self.configure(outbound("target"))
        self.panel.apply.side_effect = [repair.RepairError("simulated failure"), None]
        with self.assertRaisesRegex(repair.RepairError, "恢复到修改前"):
            self.run_repair()
        self.assertEqual(self.store.read()[1], self.raw)
        self.assertEqual([call.args[1] for call in self.panel.apply.call_args_list], [f"{SERVER}:{CLIENT}", SERVER])

    def test_compare_and_swap_does_not_overwrite_a_concurrent_edit(self):
        self.configure(outbound("target"))
        changed = self.raw.replace('"handshake": 4', '"handshake": 5')

        def change_template(*_):
            self.store.replace(1, self.raw, changed)

        self.panel.validate.side_effect = change_template
        with self.assertRaisesRegex(repair.RepairError, "修复未写入数据库"):
            self.run_repair()
        self.assertEqual(self.store.read()[1], changed)
        self.panel.apply.assert_not_called()

    def test_duplicate_tag_is_refused_before_reading_any_secret(self):
        self.configure(outbound("duplicate"), outbound("duplicate"))
        with patch.object(repair.getpass, "getpass") as prompt, \
                patch("builtins.input", return_value="1"), redirect_stdout(self.output):
            with self.assertRaisesRegex(repair.RepairError, "不唯一"):
                repair.repair(self.panel, self.store, self.directory)
        prompt.assert_not_called()
        self.panel.apply.assert_not_called()
