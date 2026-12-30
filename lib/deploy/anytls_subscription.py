"""Attach one loopback-only AnyTLS feed to the existing native 3x-ui client."""
from __future__ import annotations

import base64
from collections import Counter
from contextlib import closing
import fcntl
import http.client
import json
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit

UNIT = Path("/etc/systemd/system/vt-anytls-sub.service")
MARK = "vps-toolkit-anytls"
SERVICE = b"""# Managed by vps-toolkit anytls
[Unit]
Description=Local AnyTLS subscription for 3x-ui
After=network.target

[Service]
DynamicUser=yes
LoadCredential=app:/opt/vps-toolkit-anytls/feed.py
LoadCredential=feed:/opt/vps-toolkit-anytls/feed.json
ExecStart=/usr/bin/python3 -I ${CREDENTIALS_DIRECTORY}/app
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
ProtectHome=yes
ProtectSystem=strict
PrivateDevices=yes
RestrictAddressFamilies=AF_INET
CapabilityBoundingSet=
UMask=0077

[Install]
WantedBy=multi-user.target
"""
NAME_SERVICE = b"""# Managed by vps-toolkit anytls
[Unit]
Description=Synchronize AnyTLS subscription name from 3x-ui
ConditionPathExists=/opt/vps-toolkit-anytls/feed.json

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I /opt/vps-toolkit-anytls/sync-name.py
UMask=0077
NoNewPrivileges=yes
PrivateDevices=yes
ProtectSystem=yes
ProtectHome=read-only
RestrictAddressFamilies=AF_UNIX AF_INET
TimeoutStartSec=180
"""
NAME_TIMER = b"""# Managed by vps-toolkit anytls
[Unit]
Description=Check the 3x-ui client comment for AnyTLS

[Timer]
OnActiveSec=10s
OnUnitInactiveSec=30s
AccuracySec=1s

[Install]
WantedBy=timers.target
"""


class SubscriptionError(Exception):
    pass


def display_name(comment):
    prefix = " ".join((comment or "").splitlines()).strip()
    return f"{prefix}|AnyTLS" if prefix else "AnyTLS"


def share(config, name):
    listener = config["inbounds"][0]
    host, port = listener["tls"]["server_name"], listener["listen_port"]
    user = listener["users"][0]
    name = quote(name, safe="")
    return f"anytls://{quote(user['password'], safe='')}@{host}:{port}/?sni={host}&insecure=0#{name}"


def local_url(feed):
    return f"http://127.0.0.1:{feed['port']}/{feed['token']}"


def fetch(url):
    # Always dial loopback. Preserve the real TLS server name and reject redirects.
    dest = urlsplit(url)
    cls = http.client.HTTPSConnection if dest.scheme == "https" else http.client.HTTPConnection
    with closing(cls(dest.hostname, dest.port, timeout=12)) as conn:
        conn._create_connection = lambda addr, *args: socket.create_connection(("127.0.0.1", addr[1]), 5)
        conn.request("GET", dest.path, headers={"User-Agent": "Sub-Store", "Accept": "text/plain"})
        response = conn.getresponse()
        body = response.read(2**21 + 1)
        if response.status != 200 or len(body) > 2**21:
            raise SubscriptionError(f"订阅读取失败（HTTP {response.status}）。")
        return body.strip()


def identity(uri, short_ids):
    # 3x-ui picks a fresh short ID from the inbound on each subscription fetch.
    raw = uri.split("#", 1)[0]
    if raw.startswith("vless://") and short_ids:
        node = urlsplit(raw)
        fields = parse_qs(node.query, keep_blank_values=True)
        if fields.get("security") == ["reality"] and len(fields.get("sid", [])) == 1:
            if fields["sid"][0] in short_ids.get(node.port, ()):
                query = "&".join(p for p in node.query.split("&") if not p.startswith("sid="))
                return node._replace(query=query).geturl()
    return raw


def links(url, short_ids=None, expected_uri=None):
    body = fetch(url)
    if b"://" not in body:
        body = base64.b64decode(b"".join(body.split()), validate=True)
    items = [s.strip() for s in body.decode().splitlines() if s.strip()]
    if not items or not all("://" in s for s in items):
        raise SubscriptionError("面板未返回通用 URI 订阅，请检查路径及 UA 自动识别。")
    if expected_uri:
        target, _, name = expected_uri.partition("#")
        names = [unquote(s.partition("#")[2]) for s in items if s.partition("#")[0] == target]
        if names != [unquote(name)]:
            raise SubscriptionError("通用订阅中的 AnyTLS 节点缺失、重复或备注不一致。")
    # Discard mutable display names, including traffic counters.
    return Counter(identity(s, short_ids) for s in items)


def verify(url, feed, before=None, old=None, short_ids=None):
    if fetch(local_url(feed)) != feed["uri"].encode():
        raise SubscriptionError("回环订阅与 AnyTLS 配置不一致。")
    after = links(url, short_ids, feed["uri"])
    target = feed["uri"].split("#", 1)[0]
    if before is not None:
        required = before.copy()
        if old:
            previous = old["uri"].split("#", 1)[0]
            required.pop(previous, None)
            if previous != target and after[previous]:
                raise SubscriptionError("旧的 AnyTLS 节点仍在订阅中。")
        if required - after:
            raise SubscriptionError("原有节点发生变化，请核对 3x-ui 订阅。")


def client(db, config, state):
    uuid = config["outbounds"][0]["uuid"]
    rows = db.execute("SELECT id,sub_id,comment FROM clients WHERE uuid=? AND enable=1", (uuid,)).fetchall()
    if len(rows) != 1 or not rows[0][1]:
        raise SubscriptionError("未找到唯一启用且有订阅 ID 的 WS 客户端。")
    owner, sub, comment = rows[0]
    if (state.get("SUB_ID") and state["SUB_ID"] != sub) or db.execute(
            "SELECT count(*) FROM clients WHERE sub_id=?", (sub,)).fetchone()[0] != 1:
        raise SubscriptionError("订阅 ID 与部署记录不符或由多个账户共享，未关联。")
    settings = dict(db.execute("SELECT key,value FROM settings WHERE key IN "
                               "('subPath','subPort','subEnable','subCertFile')"))
    if (settings.get("subEnable") != "true" or not settings.get("subPath")
            or not settings.get("subCertFile")):
        raise SubscriptionError("需要已启用且配置 TLS 的 3x-ui 通用订阅。")
    host = config["inbounds"][0]["tls"]["server_name"]
    path = settings["subPath"].strip("/")
    url = f"https://{host}:{int(settings.get('subPort') or 2096)}/{path}/{quote(sub, safe='')}"
    return owner, url, display_name(comment)


def switch(db, owner, old, new, expected=None, *, existing_only=False):
    """Compare-and-swap only our exact URL. Never replace a user's other links."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if expected:
            config, state, url, name = expected
            if client(db, config, state) != (owner, url, name):
                raise SubscriptionError("面板客户端、备注或订阅地址已变化。")
        rows = db.execute("SELECT id,value,enable FROM client_external_links "
                          "WHERE client_id=? AND kind='subscription' AND remark=?", (owner, MARK)).fetchall()
        if (rows or existing_only) and (len(rows) != 1 or not old or rows[0][1] != local_url(old)):
            raise SubscriptionError("外部订阅已被其他操作改动，未覆盖。")
        if rows:
            if not new:
                db.execute("DELETE FROM client_external_links WHERE id=?", (rows[0][0],))
            elif not rows[0][2]:
                raise SubscriptionError("面板中此外部订阅已停用，请先确认客户端设置。")
            elif local_url(new) != rows[0][1]:
                db.execute("UPDATE client_external_links SET value=?,last_fetch_at=0,last_fetch_error='' "
                           "WHERE id=?", (local_url(new), rows[0][0]))
        elif new:
            db.execute("""INSERT INTO client_external_links
                (client_id,kind,value,remark,enable,expiry_time,name_prefix,sort_index,created_at)
                SELECT ?, 'subscription', ?, ?, 1, 0, '', COALESCE(MAX(sort_index),-1)+1, ?
                FROM client_external_links WHERE client_id=?""",
                       (owner, local_url(new), MARK, int(time.time()*1000), owner))
        return bool(rows)


def ctl(*args, required=True):
    return subprocess.run(["systemctl", *args], check=required, stdout=subprocess.DEVNULL,
                          timeout=45).returncode == 0


def put(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            tmp.chmod(0o644 if path.suffix in (".service", ".timer") else 0o600)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def apply(db, home, config, state, action, short_ids=None):
    data, script = home / "feed.json", home / "feed.py"
    timer = UNIT.with_name("vt-anytls-name.timer")
    job = timer.with_suffix(".service")
    helper, binding = home / "sync-name.py", home / "sync-name.json"
    auto = action == "refresh"
    if any(p.is_symlink() for p in (UNIT, data, script, timer, job, helper, binding)):
        raise SubscriptionError("拒绝操作符号链接。")
    old = json.loads(data.read_bytes()) if data.exists() else None
    for unit in (UNIT, timer, job):
        if unit.exists() and (not old or not unit.read_bytes().startswith(SERVICE.splitlines()[0] + b"\n")):
            raise SubscriptionError("已有同名服务，未接管。")
    if action == "remove":
        if old:
            switch(db, old["owner"], old, None)
            if timer.exists():
                ctl("disable", "--now", timer.name)
            for path in (timer, job, helper, binding):
                path.unlink(missing_ok=True)
            if UNIT.exists():
                ctl("disable", "--now", UNIT.name)
                UNIT.unlink()
            ctl("daemon-reload")
            script.unlink(missing_ok=True)
            data.unlink()
        return

    owner, url, name = client(db, config, state)
    if action == "name":
        return name
    if old and old["owner"] != owner:
        raise SubscriptionError("面板客户端已更换，请先解除原关联。")
    uri = share(config, name)
    if auto:
        if not old or old["uri"] == uri:
            return
        if old["uri"].partition("#")[0] != uri.partition("#")[0]:
            raise SubscriptionError("连接参数已变化，跳过自动改名。")
        # Do not revive a disabled, removed or replaced external subscription.
        rows = db.execute("SELECT value,enable,name_prefix FROM client_external_links "
                          "WHERE client_id=? AND kind='subscription' AND remark=?", (owner, MARK)).fetchall()
        if rows != [(local_url(old), 1, "")]:
            return
    if action in ("url", "check"):
        if not old or old["uri"] != uri:
            raise SubscriptionError("订阅未同步。刚改过备注时请稍等约 30 秒，仍未更新可执行 anytls link。")
        verify(url, old)
        if action == "url":
            print(url)
        return

    before = None if auto else links(url, short_ids)
    if old:
        port = old["port"]
    else:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    # Rotate the private URL for name-only edits too, bypassing 3x-ui's cache.
    token = old["token"] if old and old["uri"] == uri else secrets.token_urlsafe(32)
    feed = {"port": port, "owner": owner, "token": token, "uri": uri}
    files = {data: json.dumps(feed).encode()}
    if not auto:
        # Keep a standalone copy. The toolkit checkout may disappear after installation.
        settings = {"db": db.execute("PRAGMA database_list").fetchone()[2],
                    "SUB_ID": db.execute("SELECT sub_id FROM clients WHERE id=?", (owner,)).fetchone()[0]}
        files.update({script: Path(__file__).with_name("anytls_feed.py").read_bytes(),
                      UNIT: SERVICE, timer: NAME_TIMER, job: NAME_SERVICE,
                      helper: Path(__file__).read_bytes(), binding: json.dumps(settings).encode()})
    saved = {p: p.read_bytes() if p.exists() else None for p in files}
    active = UNIT.exists() and ctl("is-active", UNIT.name, required=False)
    if auto and not active:
        return
    enabled = UNIT.exists() and ctl("is-enabled", UNIT.name, required=False)
    scheduled = not auto and timer.exists() and ctl("is-enabled", timer.name, required=False)
    running = not auto and timer.exists() and ctl("is-active", timer.name, required=False)
    changed = saved != files or not active
    switched = False
    try:
        if changed:
            for path, payload in files.items():
                put(path, payload)
            if not auto:
                ctl("daemon-reload")
            ctl("restart", UNIT.name)
        if not auto and not enabled:
            ctl("enable", UNIT.name)
        for _ in range(30):
            try:
                if fetch(local_url(feed)) == uri.encode():
                    break
            except ConnectionRefusedError:
                pass
            time.sleep(.1)
        else:
            raise SubscriptionError("本机订阅服务未就绪。")
        existed = switch(db, owner, old, feed, (config, state, url, name), existing_only=auto)
        switched = True
        verify(url, feed, before, old, short_ids)
        if not auto and (not scheduled or not running):
            ctl("enable", "--now", timer.name)
    except BaseException:
        if switched:
            switch(db, owner, feed, old if existed else None, existing_only=True)
        if not auto and not running:
            ctl("stop", timer.name, required=False)
        if not auto and not scheduled:
            ctl("disable", timer.name, required=False)
        if not auto and not enabled:
            ctl("disable", UNIT.name, required=False)
        if changed:
            ctl("stop", UNIT.name, required=False)
            for path, payload in saved.items():
                put(path, payload)
            if not auto:
                ctl("daemon-reload")
            if active:
                ctl("start", UNIT.name)
        raise
    if auto:
        print("已根据 3x-ui 客户端备注更新并验证 AnyTLS 名称。")
    else:
        print("3x-ui 通用订阅已验证，原有节点保留。已启用备注自动同步。")


def manage(home, config, state, action):
    from ss_repair import Panel
    if action == "remove" and not (home / "feed.json").exists():
        return
    panel = Panel()
    path = panel.database.resolve(strict=True)
    mode = "ro" if action in ("check", "url", "name") else "rw"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=10)) as db:
        short_ids = {}
        if action == "link":
            for inbound in panel.read_config()["inbounds"]:
                stream = inbound.get("streamSettings") or {}
                if stream.get("security") == "reality":
                    short_ids[int(inbound["port"])] = stream["realitySettings"]["shortIds"]
        return apply(db, home, config, state, action, short_ids)


def refresh(home):
    """Cheap read-only poll. Open for writing only after detecting a name change."""
    state = json.loads((home / "sync-name.json").read_bytes())
    config = json.loads((home / "config.json").read_bytes())
    feed = json.loads((home / "feed.json").read_bytes())
    uri = Path(state["db"]).as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=5)) as db:
        row = db.execute("SELECT comment FROM clients WHERE id=? AND uuid=? AND sub_id=? AND enable=1",
                         (feed["owner"], config["outbounds"][0]["uuid"], state["SUB_ID"])).fetchone()
        if not row or unquote(feed["uri"].partition("#")[2]) == display_name(row[0]):
            return
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=10)) as db:
        apply(db, home, config, state, "refresh")


if __name__ == "__main__":
    try:
        with open("/run/vt-anytls.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                sys.exit(0)
            refresh(Path(__file__).resolve().parent)
    except Exception as exc:
        sys.exit(f"AnyTLS 备注同步失败（{type(exc).__name__}），下次自动重试。")
