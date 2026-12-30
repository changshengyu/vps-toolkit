import base64
from contextlib import ExitStack
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from urllib.parse import unquote
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib/deploy"))
import anytls_feed
import anytls_subscription as sub
sys.path.pop(0)


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.home = root / "anytls"
        self.home.mkdir()
        stack.enter_context(patch.object(sub, "UNIT", self.home / "test.service"))
        stack.enter_context(patch.object(sub, "ctl", return_value=True))
        self.db = sqlite3.connect(root / "panel.db")
        stack.callback(self.db.close)
        self.db.executescript("""
            CREATE TABLE clients (id,uuid,enable,sub_id,comment);
            INSERT INTO clients VALUES(7,'user1',1,'sub1','示例-美国-CN2'),(8,'user2',1,'sub2','other');
            CREATE TABLE settings (key,value);
            INSERT INTO settings VALUES('subPath','/random/'),('subPort','2096'),
                ('subEnable','true'),('subCertFile','test.pem');
            CREATE TABLE client_external_links (id INTEGER PRIMARY KEY,client_id,kind,value,remark,enable,
                expiry_time,name_prefix,sort_index,created_at,last_fetch_at,last_fetch_error);
            INSERT INTO client_external_links VALUES(1,7,'subscription','https://other.test','other',1,0,'',1,0,0,'');
        """)
        self.config = {"inbounds": [{"tls": {"server_name": "host.example.test"}, "listen_port": 10443,
                                    "users": [{"name": "Node", "password": "test@secret"}]}],
                       "outbounds": [{"uuid": "user1"}]}
        self.data = self.home / "feed.json"
        self.state = {"SUB_ID": "sub1"}
        (self.home / "config.json").write_text(json.dumps(self.config))

    def get(self, url):
        if url.startswith("http://127.0.0.1:"):
            return json.loads(self.data.read_bytes())["uri"].encode()
        self.assertEqual(url, "https://host.example.test:2096/random/sub1")
        lines = ["socks://127.0.0.1:1080#status", "vless://first#usage", "hysteria2://second"]
        for row in self.db.execute("select value from client_external_links where remark=?", (sub.MARK,)):
            lines.append(self.get(row[0]).decode())
        return base64.b64encode("\n".join(lines).encode())

    def apply(self, action="link"):
        with patch.object(sub, "fetch", side_effect=self.get), patch.object(sub.socket, "socket") as sock:
            sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 12345)
            sub.apply(self.db, self.home, self.config, self.state, action)

    def rows(self):
        return self.db.execute("select client_id,value from client_external_links order by id").fetchall()

    def test_idempotent_rotate_and_remove(self):
        original = self.rows()
        self.apply()
        current = self.rows()
        self.assertEqual(current[:-1], original)
        self.assertEqual(current[-1][0], 7)
        self.assertTrue(current[-1][1].startswith("http://127.0.0.1:12345/"))
        self.assertNotIn("secret", current[-1][1])
        self.assertEqual(self.data.stat().st_mode & 0o777, 0o600)
        self.apply()
        self.assertEqual(current, self.rows())
        self.config["inbounds"][0]["listen_port"] = 11443
        self.apply()
        self.assertNotEqual(current, self.rows())
        self.apply("check")
        self.apply("remove")
        self.assertEqual(self.rows(), original)
        self.assertFalse(self.data.exists())

    def test_rename_uses_client_comment_and_only_changes_fragment(self):
        self.apply()
        original = json.loads(self.data.read_bytes())
        self.assertEqual(unquote(original["uri"].split("#")[1]), "示例-美国-CN2|AnyTLS")
        self.db.execute("UPDATE clients SET comment=? WHERE id=7", ("日本 DC3 + #/%",))
        self.db.commit()
        with self.assertRaises(sub.SubscriptionError):
            self.apply("check")
        self.apply()
        new = json.loads(self.data.read_bytes())
        self.assertEqual(unquote(new["uri"].split("#")[1]), "日本 DC3 + #/%|AnyTLS")
        self.assertEqual(new["uri"].split("#")[0], original["uri"].split("#")[0])
        self.assertNotEqual(original["token"], new["token"])
        self.assertEqual(len(self.rows()), 2)
        self.apply("check")

    def test_empty_comment_never_exposes_hostname(self):
        for value in (None, "", "  "):
            self.assertEqual(sub.display_name(value), "AnyTLS")

    def test_timer_tracks_comment_and_keeps_connection(self):
        self.apply()
        timer = self.home / "vt-anytls-name.timer"
        self.assertIn("OnUnitInactiveSec=30s", timer.read_text())
        self.assertEqual((self.home / "sync-name.json").stat().st_mode & 0o777, 0o600)
        original = json.loads(self.data.read_bytes())
        with patch.object(sub, "fetch", side_effect=self.get) as fetch:
            sub.refresh(self.home)
            fetch.assert_not_called()
            self.db.execute("UPDATE clients SET comment='東京 + #2' WHERE id=7")
            self.db.commit()
            sub.refresh(self.home)
            self.assertTrue(fetch.called)
            updated = json.loads(self.data.read_bytes())
            self.assertNotEqual(original["token"], updated["token"])
            self.assertEqual(original["uri"].partition("#")[0], updated["uri"].partition("#")[0])
            self.assertEqual(unquote(updated["uri"].partition("#")[2]), "東京 + #2|AnyTLS")
            fetch.reset_mock()
            sub.refresh(self.home)
            fetch.assert_not_called()
        self.apply("remove")
        for f in (timer, timer.with_suffix(".service"), self.home / "sync-name.json", self.home / "sync-name.py"):
            self.assertFalse(f.exists())

    def test_timer_respects_disabled_or_removed_links_and_account_changes(self):
        self.apply()
        before = self.data.read_bytes()
        self.db.execute("UPDATE clients SET comment='new',sub_id='changed' WHERE id=7")
        for change in ["SELECT 1", "UPDATE clients SET enable=0,sub_id='sub1' WHERE id=7",
                       "UPDATE client_external_links SET enable=0",
                       "UPDATE clients SET enable=1 WHERE id=7", "DELETE FROM client_external_links"]:
            self.db.execute(change)
            self.db.commit()
            rows = self.rows()
            with patch.object(sub, "fetch") as fetch:
                sub.refresh(self.home)
                fetch.assert_not_called()
            self.assertEqual(rows, self.rows())
            self.assertEqual(before, self.data.read_bytes())

    def test_timer_rollback_on_verification_failure_and_retry(self):
        self.apply()
        before, rows = self.data.read_bytes(), self.rows()
        self.db.execute("UPDATE clients SET comment='renamed' WHERE id=7")
        self.db.commit()
        with patch.object(sub, "fetch", side_effect=self.get):
            with patch.object(sub, "verify", side_effect=sub.SubscriptionError("unavailable")), self.assertRaises(sub.SubscriptionError):
                sub.refresh(self.home)
            self.assertEqual(before, self.data.read_bytes())
            self.assertEqual(rows, self.rows())
            sub.refresh(self.home)
            self.assertNotEqual(before, self.data.read_bytes())

    def test_reject_cached_old_fragment(self):
        uri = sub.share(self.config, "New|AnyTLS")
        with patch.object(sub, "fetch", return_value=sub.share(self.config, "Old|AnyTLS").encode()):
            with self.assertRaises(sub.SubscriptionError):
                sub.links("https://example.test", expected_uri=uri)

    def test_restore_on_failed_initial_or_repeat_verification(self):
        for attempt in ("initial", "unchanged", "rotation"):
            if attempt == "unchanged":
                self.apply()
            if attempt == "rotation":
                self.config["inbounds"][0]["users"][0]["password"] = "a-new-password"
            before = self.rows()
            files = {p: p.read_bytes() for p in self.home.iterdir()}
            with patch.object(sub, "verify", side_effect=sub.SubscriptionError("bad")), self.assertRaises(sub.SubscriptionError):
                self.apply()
            self.assertEqual(before, self.rows())
            self.assertEqual(files, {p: p.read_bytes() for p in self.home.iterdir()})

    def test_refuse_ambiguous_client_and_foreign_changes(self):
        self.apply()
        self.db.execute("update client_external_links set value='manual' where remark=?", (sub.MARK,))
        self.db.commit()
        with self.assertRaises(sub.SubscriptionError):
            self.apply("remove")
        self.assertEqual(self.rows()[-1][1], "manual")
        self.db.execute("update clients set sub_id='sub1'")
        with self.assertRaises(sub.SubscriptionError):
            self.apply()

    def test_only_known_reality_short_ids_are_equivalent(self):
        known = {443: ["aa", "bb"]}
        uri = "vless://user@example.test:443?security=reality&sid=aa&pbk=example"
        key = sub.identity(uri, known)
        self.assertEqual(key, sub.identity(uri.replace("aa", "bb"), known))
        for changed in ("aa", "443", "user", "pbk=example"):
            self.assertNotEqual(key, sub.identity(uri.replace(changed, "1234"), known))

    def test_real_loopback(self):
        feed = {"port": 0, "token": "private", "uri": sub.share(self.config, "Node|AnyTLS")}
        with anytls_feed.server(feed) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            feed["port"] = server.server_port
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = sub.local_url(feed)
                self.assertEqual(sub.fetch(url), feed["uri"].encode())
                with self.assertRaises(sub.SubscriptionError):
                    sub.fetch(url + "-wrong")
            finally:
                server.shutdown()
                thread.join()
