"""Update one native 3X-UI SS2022 outbound in the panel's SQLite database."""
from __future__ import annotations

import argparse
import base64
import binascii
from contextlib import closing
from dataclasses import dataclass
import fcntl
import getpass
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import warnings

METHODS = {"2022-blake3-aes-128-gcm": 16, "2022-blake3-aes-256-gcm": 32}
TEMPLATE_KEY = "xrayTemplateConfig"
SYSTEM_ERRORS = (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError, KeyboardInterrupt)


class RepairError(Exception):
    pass


class TemplateChanged(RepairError):
    pass


APPLY_ERRORS = (RepairError, *SYSTEM_ERRORS)


def valid_key(value, size):
    try:
        return len(value) == ((size + 2) // 3) * 4 and len(base64.b64decode(value, validate=True)) == size
    except (binascii.Error, ValueError):
        return False


def outbounds(config):
    if not isinstance(config, dict) or not isinstance(config.get("outbounds"), list):
        raise RepairError("找不到面板 Xray 模板的出站列表。")
    return config["outbounds"]


def servers(outbound):
    settings = outbound.get("settings")
    if not isinstance(settings, dict):
        return
    # Xray uses the flat settings when address is present, otherwise settings.servers.
    if settings.get("address") is not None:
        yield None, settings
    elif isinstance(settings.get("servers"), list):
        for index, server in enumerate(settings["servers"]):
            if isinstance(server, dict):
                yield index, server


@dataclass(frozen=True)
class Target:
    outbound: int
    server: int | None
    tag: str | None
    method: str
    address: str
    port: int

    @property
    def password_path(self):
        prefix = f"$.outbounds[{self.outbound}].settings"
        if self.server is not None:
            prefix += f".servers[{self.server}]"
        return prefix + ".password"

    def current(self, config):
        matches = [item for item in outbounds(config) if isinstance(item, dict) and item.get("tag") == self.tag]
        if len(matches) != 1 or matches[0].get("protocol") != "shadowsocks":
            raise RepairError("该出站 tag 为空、不唯一或已变化，无法安全定位。")
        for index, server in servers(matches[0]):
            if index == self.server and (server.get("method"), server.get("address"), server.get("port")) == (
                self.method, self.address, self.port
            ):
                return server
        raise RepairError("该出站的设置已变化，无法安全定位。")


def choose_target(config):
    targets = []
    for index, outbound in enumerate(outbounds(config)):
        if not isinstance(outbound, dict) or outbound.get("protocol") != "shadowsocks":
            continue
        tag = outbound.get("tag")
        if not isinstance(tag, str):
            tag = None
        for server_index, server in servers(outbound):
            method, address, port = (server.get(key) for key in ("method", "address", "port"))
            if isinstance(method, str) and method in METHODS and isinstance(address, str) and type(port) is int:
                targets.append(Target(index, server_index, tag, method, address, port))
    if not targets:
        raise RepairError("未找到可编辑的 SS2022 AES 出站。")

    print("可修复的出站")
    for number, target in enumerate(targets, 1):
        label = json.dumps(target.tag, ensure_ascii=False) if target.tag else "（缺少 tag）"
        address = json.dumps(target.address, ensure_ascii=False)
        print(f"  {number}. {label}  {address}:{target.port}  {target.method}")
    if len(targets) == 1:
        return targets[0]

    while True:
        choice = input("选择出站编号（回车取消）：").strip()
        if not choice:
            return None
        if choice.isascii() and choice.isdecimal() and len(choice) <= len(str(len(targets))):
            number = int(choice)
            if 1 <= number <= len(targets):
                return targets[number - 1]
        print("请输入列表中的编号。")


class TemplateStore:
    def __init__(self, path):
        self.uri = path.resolve(strict=True).as_uri() + "?mode=rw"

    def connect(self):
        return closing(sqlite3.connect(self.uri, uri=True, timeout=10))

    def read(self):
        with self.connect() as conn:
            rows = conn.execute("SELECT id, value FROM settings WHERE key = ?", (TEMPLATE_KEY,)).fetchall()
        if len(rows) != 1 or not isinstance(rows[0][1], str):
            raise RepairError("数据库没有唯一的 Xray 模板记录。")
        return rows[0]

    def candidate(self, original, target, password):
        with self.connect() as conn:
            return conn.execute("SELECT json_set(?, ?, ?)", (original, target.password_path, password)).fetchone()[0]

    def replace(self, row_id, old, new):
        with self.connect() as conn, conn:
            result = conn.execute(
                """
                UPDATE settings SET value = ?
                WHERE id = ? AND key = ? AND value = ?
                AND (SELECT count(*) FROM settings WHERE key = ?) = 1
                """,
                (new, row_id, TEMPLATE_KEY, old, TEMPLATE_KEY),
            )
            if result.rowcount != 1:
                raise TemplateChanged("模板已被其他操作更新，修复未写入数据库。")


def process_env(process):
    return dict(entry.split(b"=", 1) for entry in (process / "environ").read_bytes().split(b"\0") if b"=" in entry)


class Panel:
    def __init__(self):
        panel_pid = self.main_pid()
        if not panel_pid:
            raise RepairError("x-ui.service 未运行。")
        process = Path("/proc") / panel_pid
        env = process_env(process)
        if env.get(b"XUI_DB_TYPE", b"").strip().lower() not in (b"", b"sqlite"):
            raise RepairError("此修复入口适用于使用 SQLite 的 3X-UI。")
        self.cwd = (process / "cwd").resolve(strict=True)
        self.database = self.cwd / os.fsdecode(env.get(b"XUI_DB_FOLDER") or b"/etc/x-ui") / "x-ui.db"
        self.bin_dir = (self.cwd / os.fsdecode(env.get(b"XUI_BIN_FOLDER") or b"bin")).resolve(strict=True)
        self.config = self.bin_dir / "config.json"

    @staticmethod
    def systemctl(*args):
        return subprocess.run(
            ["systemctl", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True
        ).stdout.decode().strip()

    def main_pid(self):
        pid = self.systemctl("show", "--property=MainPID", "--value", "x-ui.service")
        return pid if pid.isdecimal() and int(pid) > 0 else None

    def core(self):
        panel_pid = self.main_pid()
        if not panel_pid:
            return None
        children = set()
        for task in (Path("/proc") / panel_pid / "task").glob("*/children"):
            try:
                children.update(task.read_text().split())
            except (FileNotFoundError, ProcessLookupError):
                continue
        for pid in sorted(children):
            proc = Path("/proc") / pid
            try:
                binary = (proc / "exe").resolve(strict=True)
                if binary.parent == self.bin_dir and binary.name.startswith("xray-linux-"):
                    args = (proc / "cmdline").read_bytes().split(b"\0")
                    if len(args) == 4 and args[1] == b"-c":
                        config = self.cwd / os.fsdecode(args[2])
                        if config.resolve() == self.config:
                            return proc, binary
            except (FileNotFoundError, ProcessLookupError):
                continue
        return None

    def validate(self, core, config, target, password):
        proc, binary = core
        target.current(config)["password"] = password
        config["log"] = {"loglevel": "none"}
        with tempfile.TemporaryDirectory(prefix="vps-ss2022-") as temp:
            path = Path(temp) / "config.json"
            path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
            subprocess.run(
                [str(binary), "run", "-test", "-c", str(path)], cwd=self.cwd, env=process_env(proc),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True,
            )

    def read_config(self):
        return json.loads(self.config.read_text(encoding="utf-8"))

    def apply(self, target, expected):
        previous = self.core()
        can_reload = self.systemctl("show", "--property=CanReload", "--value", "x-ui.service") == "yes"
        self.systemctl("reload" if can_reload and self.main_pid() else "restart", "x-ui.service")
        deadline = time.monotonic() + 30
        verified = None
        while time.monotonic() < deadline:
            current = self.core()
            if current and current != previous:
                try:
                    matches = target.current(self.read_config()).get("password") == expected
                except (OSError, ValueError, RepairError):
                    matches = False
                if matches:
                    if current == verified:
                        return
                    verified = current
                else:
                    verified = None
            else:
                verified = None
            time.sleep(1)
        raise RepairError("等候 Xray 应用配置超时。")


def backup_template(directory, original):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix="xray-template-ss2022-", suffix=".json",
        dir=directory, delete=False,
    ) as backup:
        backup.write(original)
        backup.flush()
        os.fsync(backup.fileno())
    return backup.name


def rollback(panel, store, row_id, original, updated, target, old_password, applying):
    current = store.read()
    if current == (row_id, updated):
        store.replace(row_id, updated, original)
    elif current != (row_id, original):
        raise RepairError("模板在修复过程中被其他操作更新。")
    elif not applying:
        return
    panel.apply(target, old_password)
    if store.read() != (row_id, original):
        raise RepairError("回读模板未通过。")


def repair(panel, store, directory):
    row_id, original = store.read()
    config = json.loads(original)
    target = choose_target(config)
    if target is None:
        print("已取消。")
        return
    if not target.tag:
        raise RepairError("所选出站缺少 tag，无法安全定位。")
    old_password = target.current(config).get("password")
    if not isinstance(old_password, str):
        raise RepairError("所选出站没有可用的服务端密钥。")
    keys = old_password.split(":")
    size = METHODS[target.method]
    if len(keys) > 2 or not all(valid_key(key, size) for key in keys):
        raise RepairError("现有出站密码须为一段或两段有效的 SS2022 密钥。")

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            client = getpass.getpass("SS2022 客户端密码（回车取消）：").strip()
        except getpass.GetPassWarning:
            raise RepairError("无法关闭终端回显，已取消密码输入。") from None
    if not client:
        print("已取消。")
        return
    if not valid_key(client, size):
        raise RepairError(f"客户端密钥须为 {size} 字节的标准 Base64（含末尾的 =）。")
    password = f"{keys[0]}:{client}"

    core = panel.core()
    if not core:
        raise RepairError("没有找到正在运行的 3X-UI Xray 核心。")
    runtime = panel.read_config()
    if target.current(runtime).get("password") != old_password:
        raise RepairError("数据库与当前 Xray 出站密码不一致，请先在面板中应用现有配置。")
    if password == old_password:
        print("该出站已使用这个客户端密码。")
        return

    target.current(config)["password"] = password
    updated = store.candidate(original, target, password)
    if json.loads(updated) != config:
        raise RepairError("无法只更新所选出站的密码。")
    try:
        panel.validate(core, runtime, target, password)
    except (OSError, subprocess.SubprocessError):
        raise RepairError("Xray 配置预检失败，面板数据库未修改。") from None

    backup = backup_template(directory, original)
    print(f"已备份 Xray 模板：{backup}", flush=True)
    print("正在应用配置，Xray 连接可能短暂中断。", flush=True)

    applying = False
    try:
        store.replace(row_id, original, updated)
        applying = True
        panel.apply(target, password)
        if store.read() != (row_id, updated):
            raise RepairError("面板模板回读未通过。")
    except TemplateChanged:
        raise
    except APPLY_ERRORS:
        try:
            rollback(panel, store, row_id, original, updated, target, old_password, applying)
        except APPLY_ERRORS:
            raise RepairError(f"自动回滚未能确认，请检查面板并使用备份：{backup}") from None
        raise RepairError("应用失败，已确认数据库恢复到修改前的模板。") from None
    print("SS2022 出站已更新，数据库和运行中的 Xray 配置均通过回读验证。")


def main():
    parser = argparse.ArgumentParser(
        prog="bash vps.sh ss2022-repair", description="用客户端密码修复本机 3X-UI 的 SS2022 AES 出站。"
    )
    parser.parse_args()
    if os.geteuid() != 0 or not sys.stdin.isatty():
        raise RepairError("请用 root 在终端中运行。")

    os.umask(0o077)
    directory = Path(os.environ.get("DEPLOY_HOME", "/root/.vps-toolkit")) / "backup"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    with (directory / ".ss2022-repair.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RepairError("另一个 SS2022 修复正在运行。") from None
        panel = Panel()
        repair(panel, TemplateStore(panel.database), directory)


def interrupt(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit("已取消。")
    except RepairError as error:
        sys.exit(f"错误：{error}")
    except SYSTEM_ERRORS:
        sys.exit("错误：无法读取或操作 3X-UI 服务、数据库或配置。")
