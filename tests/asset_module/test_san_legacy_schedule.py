"""2026-12-10 NB 留言：SAN 收集遇 ssh-dss 改走舊版 SSH（D1）、錯誤訊息分清楚（D2）、SAN 排程收集（D3）；
同日 Antigravity 檢核 14 點（標號 #1～#14 對應檢核清單）。

要守的：
- 「主機金鑰類型談不攏」不可再翻成「known_hosts 記錄的不同」；真的記錄不同仍是那句
- 舊版 SSH 要逐台允許（#2）；密碼只走 stdin；known_hosts 路徑不收 stdin（#14）；舊版工具只跑 READONLY_COMMANDS
- known_hosts：同一台有任何型別紀錄（含 ssh-dss）就不算首見（#1）；先鎖再讀再寫、讀寫失敗歸收集端（#8 #12）
- 排程：預設關閉；盤中不連線；背景執行緒（#7）；認證失敗熔斷（#3）；入庫失敗也寫失敗、冷卻（#4）；稽核看結果（#13）
例子 IP 一律 10.99.x／127.0.0.1。
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import known_hosts_guard as khg  # noqa: E402
import onboard_engine as eng  # noqa: E402
import onboard_failures as of  # noqa: E402
import quiet_window as qw  # noqa: E402
import san_collector  # noqa: E402
import san_schedule  # noqa: E402
import ssh_probe  # noqa: E402

SENTINEL = "FAKE-SAN-PW-not-real-9921"
IP = "10.99.1.174"
MISMATCH = ("IncompatiblePeer", "Incompatible ssh peer (no acceptable host key)")


def _exc(name: str, msg: str) -> Exception:
    return type(name, (Exception,), {})(msg)


# ===================================================================== D2 錯誤訊息
def test_金鑰類型談不攏不再說成記錄不同():
    msg = eng._ssh_error_text(IP, _exc(*MISMATCH))
    assert eng.HOSTKEY_TYPE_MISMATCH in msg and "ssh-dss" in msg
    assert "記錄的不同" not in msg and not msg.startswith("Host key verification failed")
    assert eng.needs_legacy_ssh(msg)
    assert of.short_reason("connect", msg) == of.SHORT_CIPHER       # 是協商問題，不是金鑰變了
    ossh = eng._ssh_error_text(IP, RuntimeError("no matching host key type found. Their offer: ssh-dss"))
    assert eng.HOSTKEY_TYPE_MISMATCH in ossh


def test_真的記錄不同仍是那句():
    msg = eng._ssh_error_text(IP, _exc("BadHostKeyException", "Host key for server 10.99.1.174 does not match"))
    assert msg.startswith("Host key verification failed") and "記錄的不同" in msg
    assert not eng.needs_legacy_ssh(msg)
    pol = eng._ssh_error_text(IP, _exc("SSHException", f"Host key verification failed：{IP} 在 known_hosts 已有記錄（ssh-dss），但這次給的主機金鑰不同（ssh-rsa）"))
    assert "記錄的不同" in pol


def test_12_known_hosts讀寫失敗歸收集端_不冠HostKey字樣():
    raw = "收集端 known_hosts 寫不進去（/x/known_hosts：Permission denied），不接受未記錄的主機金鑰"
    msg = eng._ssh_error_text(IP, _exc("SSHException", raw))
    assert raw in msg and "Host key verification failed" not in msg and msg.startswith("SSH 連線失敗")
    assert of.short_reason("connect", msg) == of.SHORT_COLLECTOR
    other = eng._ssh_error_text(IP, _exc("SSHException", "Unknown host key type weird"))
    assert "記錄的不同" not in other and "原始錯誤" in other


def test_金鑰交換談不攏也算需要舊版():
    msg = eng._ssh_error_text(IP, _exc("IncompatiblePeer", "Incompatible ssh peer (no acceptable kex algorithm)"))
    assert "金鑰交換/加密演算法不相容" in msg and eng.needs_legacy_ssh(msg)


# ===================================================================== known_hosts（#1 #8 #12 #14）
paramiko = pytest.importorskip("paramiko")


class _K:
    def __init__(self, name, b64):
        self._n, self._b = name, b64

    def get_name(self):
        return self._n

    def get_base64(self):
        return self._b


def test_01_有ssh_dss舊紀錄_別種金鑰不可當首見(tmp_path):
    kh = tmp_path / "known_hosts"
    kh.write_text(f"{IP} ssh-dss AAAAB3NzaC1kc3MAAACBAP8=\n")
    with pytest.raises(khg.KnownHostsError) as ei:
        khg.check_and_add(str(kh), IP, _K("ssh-ed25519", "AAAAC3NzaC1lZDI1NTE5AAAAIQ=="))
    assert ei.value.kind == "mismatch" and "ssh-dss" in str(ei.value)
    assert khg.check_and_add(str(kh), IP, _K("ssh-dss", "AAAAB3NzaC1kc3MAAACBAP8=")) == "known"
    # 新版主行程的策略（paramiko 讀檔會略過 ssh-dss 那行）也一樣拒絕
    with pytest.raises(paramiko.SSHException, match="已有記錄（ssh-dss）"):
        eng._AcceptNewPolicy(str(kh)).missing_host_key(None, IP, paramiko.RSAKey.generate(1024))
    assert len(kh.read_text().splitlines()) == 1


def test_01_雜湊格式與cert標記也算有紀錄(tmp_path):
    import base64
    import hashlib
    import hmac
    salt = b"0123456789abcdefghij"
    h = hmac.new(salt, IP.encode(), hashlib.sha1).digest()
    kh = tmp_path / "known_hosts"
    kh.write_text(f"|1|{base64.b64encode(salt).decode()}|{base64.b64encode(h).decode()} ssh-rsa AAAA\n")
    with pytest.raises(khg.KnownHostsError):
        khg.check_and_add(str(kh), IP, _K("ssh-ed25519", "BBBB"))
    assert khg.recorded(f"@cert-authority {IP} ssh-rsa CCCC\n", IP) == [("ssh-rsa", "CCCC")]


def test_08_首見寫入一行_讀不到歸收集端(tmp_path):
    kh = tmp_path / "known_hosts"
    assert khg.check_and_add(str(kh), IP, _K("ssh-rsa", "AAAA")) == "added"
    assert khg.check_and_add(str(kh), IP, _K("ssh-rsa", "AAAA")) == "known"
    assert kh.read_text().splitlines() == [f"{IP} ssh-rsa AAAA"]
    with pytest.raises(khg.KnownHostsError) as ei:          # 路徑是資料夾：開不了
        khg.check_and_add(str(tmp_path), IP, _K("ssh-rsa", "AAAA"))
    assert ei.value.kind == "collector" and str(ei.value).startswith("收集端 known_hosts")


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW") or sys.platform.startswith("win"), reason="O_NOFOLLOW 只有 POSIX 有")
def test_14_符號連結不跟(tmp_path):
    target = tmp_path / "victim"
    target.write_text("x\n")
    link = tmp_path / "known_hosts"
    link.symlink_to(target)
    with pytest.raises(khg.KnownHostsError):
        khg.check_and_add(str(link), IP, _K("ssh-rsa", "AAAA"))
    assert target.read_text() == "x\n"


# ===================================================================== D1 改走舊版（#2 #5 #10 #11）
def _first_fails(msg_exc):
    calls = []

    def fake(ip, u, p, cmd, timeout=40, **k):
        calls.append(cmd)
        return eng.SSH_CONNECT_FAILED, eng._ssh_error_text(ip, msg_exc) + "\n"
    return fake, calls


def test_02_沒被允許就不降級_講去哪勾(monkeypatch):
    fake, calls = _first_fails(_exc(*MISMATCH))
    monkeypatch.setattr(eng, "_ssh_exec", fake)
    monkeypatch.setattr(san_collector, "collect_legacy", lambda *a, **k: pytest.fail("沒被允許不可改走舊版"))
    with pytest.raises(RuntimeError) as ei:
        san_collector.collect(IP, "webit3sc", SENTINEL)
    assert "沒有被允許改用舊版 SSH" in str(ei.value) and "允許舊版 SSH" in str(ei.value)
    assert calls == [san_collector.READONLY_COMMANDS[0]]


def test_談不攏而舊版沒裝要講清楚(monkeypatch):
    fake, _ = _first_fails(_exc(*MISMATCH))
    monkeypatch.setattr(eng, "_ssh_exec", fake)
    monkeypatch.setattr(ssh_probe, "legacy_available", lambda: False)
    with pytest.raises(RuntimeError) as ei:
        san_collector.collect(IP, "webit3sc", SENTINEL, allow_legacy=True)
    assert "還沒安裝" in str(ei.value) and "離線匯入" in str(ei.value) and SENTINEL not in str(ei.value)


def test_連不到不走舊版(monkeypatch):
    fake, _ = _first_fails(ConnectionRefusedError())
    monkeypatch.setattr(eng, "_ssh_exec", fake)
    monkeypatch.setattr(san_collector, "collect_legacy", lambda *a, **k: pytest.fail("連不到不該改走舊版"))
    with pytest.raises(RuntimeError, match="Connection refused"):
        san_collector.collect(IP, "u", SENTINEL, allow_legacy=True)


def test_05_改走舊版前再查一次gate(monkeypatch):
    fake, _ = _first_fails(_exc(*MISMATCH))
    monkeypatch.setattr(eng, "_ssh_exec", fake)
    n = {"gate": 0}

    def gate():
        n["gate"] += 1
        if n["gate"] == 2:
            raise qw.QuietWindowBlocked("進盤中")
    monkeypatch.setattr(san_collector, "collect_legacy", lambda *a, **k: pytest.fail("盤中不可再開舊版連線"))
    with pytest.raises(qw.QuietWindowBlocked):
        san_collector.collect(IP, "u", SENTINEL, gate=gate, allow_legacy=True)


def _outputs_ok():
    return {c.split()[0]: "" for c in san_collector.READONLY_COMMANDS}


def _fake_run(res: dict, seen: dict | None = None):
    def run(args, input=None, env=None, **k):
        if seen is not None:
            seen.update(args=args, input=input, env=env, kw=k)
        return subprocess.CompletedProcess(args, 0, json.dumps(res), "")
    return run


def test_舊版子行程_密碼只走stdin_known_hosts不經stdin(monkeypatch):
    fake, _ = _first_fails(_exc(*MISMATCH))
    monkeypatch.setattr(eng, "_ssh_exec", fake)
    monkeypatch.setattr(ssh_probe, "legacy_available", lambda: True)
    seen: dict = {}
    out = {"ok": True, "outputs": _outputs_ok(), "rcs": {b: 0 for b in _outputs_ok()}, "lib": "paramiko 3.5.1", "host_key": "ssh-dss"}
    monkeypatch.setattr(subprocess, "run", _fake_run(out, seen))
    inv = san_collector.collect(IP, "webit3sc", SENTINEL, allow_legacy=True, stop_at=12345.0)
    assert "舊版 SSH" in inv["ssh_lib"] and "ssh-dss" in inv["ssh_lib"]
    assert SENTINEL not in " ".join(map(str, seen["args"]))
    assert all(SENTINEL not in str(v) for v in seen["env"].values())
    assert seen["env"]["PYTHONPATH"] == str(ssh_probe.LEGACY_LIB)
    assert seen["env"]["WEBIT3_KNOWN_HOSTS"] == eng.SSH_KNOWN_HOSTS
    req = json.loads(seen["input"])
    assert req["password"] == SENTINEL and "known_hosts" not in req and "commands" not in req
    assert req["stop_at"] == 12345.0
    assert req["total_s"] < san_collector.LEGACY_TOTAL_TIMEOUT == seen["kw"]["timeout"]          # 10：子行程先收尾
    assert seen["kw"].get("shell") in (None, False)


def test_10_11_舊版失敗翻成人話_保留型別資訊_追蹤換成舊版的(monkeypatch):
    monkeypatch.setattr(ssh_probe, "legacy_available", lambda: True)
    eng._LAST_CONNECT_TRACE[IP] = "新版握手 IncompatiblePeer 舊堆疊"
    bad = {"ok": False, "stage": "auth", "error_type": "BadAuthenticationType", "error": "Bad authentication type",
           "allowed_types": ["publickey", "keyboard-interactive"], "trace": "Traceback ... legacy"}
    monkeypatch.setattr(subprocess, "run", _fake_run(bad))
    with pytest.raises(RuntimeError) as ei:
        san_collector.collect_legacy(IP, "u", SENTINEL)
    assert "舊版 SSH" in str(ei.value) and "publickey, keyboard-interactive" in str(ei.value)
    assert eng.last_connect_trace(IP).startswith("（舊版 SSH 子行程）") and "新版握手" not in eng.last_connect_trace(IP)
    imp = {"ok": False, "stage": "import", "error_type": "ModuleNotFoundError", "error": "No module named 'paramiko'"}
    monkeypatch.setattr(subprocess, "run", _fake_run(imp))
    with pytest.raises(RuntimeError, match="舊版 SSH 函式庫載入失敗"):
        san_collector.collect_legacy(IP, "u", SENTINEL)
    ref = {"ok": False, "stage": "connect", "error_type": "ConnectionRefusedError", "error": "refused", "errno": 111}
    monkeypatch.setattr(subprocess, "run", _fake_run(ref))
    with pytest.raises(RuntimeError, match="Connection refused"):
        san_collector.collect_legacy(IP, "u", SENTINEL)
    hk = {"ok": False, "stage": "hostkey", "error_type": "KnownHostsError", "error": f"Host key verification failed：{IP} 在 known_hosts 已有記錄（ssh-dss），但這次給的主機金鑰不同（ssh-rsa）"}
    monkeypatch.setattr(subprocess, "run", _fake_run(hk))
    with pytest.raises(RuntimeError, match="已有記錄"):
        san_collector.collect_legacy(IP, "u", SENTINEL)
    col = {"ok": False, "stage": "collector", "error_type": "KnownHostsError", "error": "收集端 known_hosts 讀不到（x：Permission denied）"}
    monkeypatch.setattr(subprocess, "run", _fake_run(col))
    with pytest.raises(RuntimeError) as ei:
        san_collector.collect_legacy(IP, "u", SENTINEL)
    assert of.short_reason("connect", str(ei.value)) == of.SHORT_COLLECTOR


def test_10_逾時與中途停止的訊息(monkeypatch):
    monkeypatch.setattr(ssh_probe, "legacy_available", lambda: True)

    def slow(args, **k):
        raise subprocess.TimeoutExpired(args, k.get("timeout"))
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(RuntimeError) as ei:
        san_collector.collect_legacy(IP, "u", SENTINEL)
    assert "舊版 SSH 收集逾時" in str(ei.value) and "connect to host" not in str(ei.value)
    for stopped, exc in (("quiet", qw.QuietWindowBlocked), ("deadline", RuntimeError), ("disconnected", RuntimeError)):
        monkeypatch.setattr(subprocess, "run", _fake_run({"ok": True, "outputs": {}, "rcs": {}, "stopped": stopped}))
        with pytest.raises(exc):
            san_collector.collect_legacy(IP, "u", SENTINEL)


# ===================================================================== 舊版工具本體（真的 paramiko 伺服器）
TOOL = BACKEND / "tools" / "ssh_legacy_exec.py"


def _tool():
    spec = importlib.util.spec_from_file_location("ssh_legacy_exec_t", TOOL)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _server(host_key, cmds: list, auth_users: list, auth: str = "password", prompts=(("Enter password> ", False),),
            exit_delay: float = 0.0, answers: list | None = None):
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)

    class Srv(paramiko.ServerInterface):
        def check_auth_password(self, u, p):
            auth_users.append((u, p))
            if "password" not in auth.split(","):
                return paramiko.AUTH_FAILED      # paramiko 伺服器端不會自己照 get_allowed_auths 擋，要自己擋
            return paramiko.AUTH_SUCCESSFUL if p == SENTINEL else paramiko.AUTH_FAILED

        def check_auth_interactive(self, u, submethods):
            q = paramiko.InteractiveQuery("", "")
            for text, echo in prompts:
                q.add_prompt(text, echo)
            return q

        def check_auth_interactive_response(self, responses):
            if answers is not None:
                answers.extend(responses)
            return paramiko.AUTH_SUCCESSFUL if list(responses) == [SENTINEL] else paramiko.AUTH_FAILED

        def get_allowed_auths(self, u):
            return auth

        def check_channel_request(self, kind, chanid):
            return paramiko.OPEN_SUCCEEDED

        def check_channel_exec_request(self, ch, command):
            c = command.decode()
            cmds.append(c)

            def reply():
                # check_channel_exec_request 回 True 之後伺服器才送「exec 成功」；回覆執行緒稍等，不要搶在它前面送資料＋關通道
                time.sleep(0.1)
                try:
                    ch.sendall(f"out of {c}\n".encode())
                    if exit_delay:
                        ch.shutdown_write()          # 先送 EOF，exit-status 晚一點才到（#9）
                        time.sleep(exit_delay)
                    ch.send_exit_status(0)
                    ch.close()
                except OSError:
                    pass                             # 用戶端已截斷關掉（輸出上限測試）：伺服器端照常結束
            threading.Thread(target=reply, daemon=True).start()
            return True

    def serve():
        c, _ = lsock.accept()
        t = paramiko.Transport(c)
        t.add_server_key(host_key)
        keep = []      # ⚠ accept() 回來的 Channel 一定要留著：paramiko Channel.__del__ 會 close()，丟掉就被回收關掉（12-10 假紅的根因）
        try:
            t.start_server(server=Srv())
            while t.is_active():
                ch = t.accept(1)
                if ch is not None:
                    keep.append(ch)
        except Exception:  # noqa: BLE001 - 用戶端斷線時伺服器端丟例外是正常的
            pass
        finally:
            t.close()
            lsock.close()
    threading.Thread(target=serve, daemon=True).start()
    return lsock.getsockname()[1]


@pytest.fixture()
def kh(tmp_path, monkeypatch):
    p = tmp_path / "known_hosts"
    monkeypatch.setenv("WEBIT3_KNOWN_HOSTS", str(p))
    return p


def _req(port, **k):
    return {"host": "127.0.0.1", "port": port, "username": "webit3sc", "password": SENTINEL, "timeout": 10, **k}


def test_舊版工具只跑白名單_首見寫known_hosts_換金鑰拒絕(kh):
    tool = _tool()
    cmds, users = [], []
    port = _server(paramiko.RSAKey.generate(2048), cmds, users)
    r = tool.run(_req(port, known_hosts="/tmp/should-be-ignored"))
    assert r["ok"], r
    assert cmds == san_collector.READONLY_COMMANDS
    assert all(v == 0 for v in r["rcs"].values())
    assert "127.0.0.1" in kh.read_text() and len(kh.read_text().splitlines()) == 1        # 14：寫的是固定路徑，不是 stdin 給的
    assert SENTINEL not in json.dumps(r)
    cmds2, users2 = [], []
    port2 = _server(paramiko.RSAKey.generate(2048), cmds2, users2)
    r2 = tool.run(_req(port2))
    assert r2["ok"] is False and r2["stage"] == "hostkey" and "已有記錄" in r2["error"]
    assert users2 == [] and cmds2 == []


def test_09_EOF後exit_status晚到也要等(kh):
    tool = _tool()
    cmds, users = [], []
    port = _server(paramiko.RSAKey.generate(2048), cmds, users, exit_delay=0.6)
    r = tool.run(_req(port))
    assert r["ok"] and all(v == 0 for v in r["rcs"].values()), r["rcs"]


def test_06_keyboard_interactive只回答密碼提示(kh):
    tool = _tool()
    answers: list = []
    port = _server(paramiko.RSAKey.generate(2048), [], [], auth="keyboard-interactive", answers=answers)
    assert tool.run(_req(port))["ok"]
    assert answers == [SENTINEL]
    kh.unlink()
    answers2: list = []
    cmds: list = []
    port2 = _server(paramiko.RSAKey.generate(2048), cmds, [], auth="keyboard-interactive",
                    prompts=(("User: ", True), ("Enter password> ", False)), answers=answers2)
    r = tool.run(_req(port2))
    assert r["ok"] is False and r["stage"] == "auth" and "不是密碼的提示" in r["error"]
    assert SENTINEL not in answers2 and cmds == []          # 有非密碼提示：整輪都不送密碼


def test_05_10_盤中截止與總截止_輸出上限(kh, monkeypatch):
    tool = _tool()
    cmds: list = []
    port = _server(paramiko.RSAKey.generate(2048), cmds, [])
    r = tool.run(_req(port, stop_at=time.time() - 1))
    assert r["ok"] and r["stopped"] == "quiet" and cmds == []
    monkeypatch.setattr(tool, "MAX_OUT", 4)
    cmds2: list = []
    port2 = _server(paramiko.RSAKey.generate(2048), cmds2, [])
    kh.unlink(missing_ok=True)          # 第一次在連線前就停了，known_hosts 可能根本沒建
    r2 = tool.run(_req(port2))
    assert r2["ok"] and all(v == 125 for v in r2["rcs"].values()) and all("已截斷" in o for o in r2["outputs"].values())


def test_14_輸入驗證_非IP_埠_逾時(monkeypatch, capsys):
    tool = _tool()
    import io
    for bad in ({"host": "evil; rm -rf /", "password": SENTINEL}, {"host": "127.0.0.1", "port": 70000},
                {"host": "127.0.0.1", "timeout": "nan"}, {"host": "127.0.0.1", "timeout": -1}):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(bad)))
        assert tool.main() == 4, bad
        out = capsys.readouterr().out
        assert json.loads(out)["stage"] == "input" and SENTINEL not in out


def test_密碼錯回auth(kh):
    tool = _tool()
    cmds: list = []
    port = _server(paramiko.RSAKey.generate(2048), cmds, [])
    r = tool.run(_req(port, password=SENTINEL + "-x"))          # 跟伺服器接受的不同＝密碼錯
    assert r["ok"] is False and r["stage"] == "auth" and cmds == []


# ===================================================================== D3 排程（#3 #4 #5 #7 #13）
@pytest.fixture()
def conn(monkeypatch):
    tmp = tempfile.mkdtemp()
    p = Path(tmp) / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    import credential_store
    import onboard_eligibility
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, ip, **k: (ip, None))
    monkeypatch.setattr(credential_store, "resolve_storage", lambda conn, name, ip, key_path=None: ("webit3sc", SENTINEL))
    c.execute("INSERT INTO collect_credential (name, kind, username, secret_enc, scope) VALUES ('san-ro','storage','webit3sc','x','10.99.1.')")
    c.commit()
    _AUDITS[:] = []
    monkeypatch.setattr(credential_store, "audit_use", lambda cn, name, ip, ok, msg="": _AUDITS.append((ip, ok, msg)))
    san_schedule._EXC_UNTIL.clear()
    yield c
    c.close()


_AUDITS: list = []
AFTER = datetime(2026, 12, 10, 17, 31)      # 週四收盤後
INSIDE = datetime(2026, 12, 10, 10, 0)      # 週四盤中
IPS = (IP, "10.99.1.173", "10.99.1.172")


def _enable(conn, ips=IPS, legacy=()):
    return san_schedule.save_config(conn, {"enabled": True, "time": "17:30", "credential": "san-ro", "ips": list(ips),
                                           "legacy_ips": list(legacy)}, "admin")


def test_預設關閉_關閉時tick不動(conn, monkeypatch):
    assert san_schedule.get_config(conn)["enabled"] is False
    monkeypatch.setattr(san_collector, "collect", lambda *a, **k: pytest.fail("關閉不可連線"))
    assert san_schedule.tick(conn, now=AFTER) == 0
    assert san_schedule.daily_check_rows(conn, {"code": "SAN", "section": "Storage", "name": "x"}, AFTER) == []


def test_05_設定檢查_含盤中前緩衝(conn):
    with pytest.raises(san_schedule.ConfigError, match="盤中"):
        san_schedule.validate(conn, {"enabled": True, "time": "10:00", "credential": "san-ro", "ips": [IP]})
    with pytest.raises(san_schedule.ConfigError, match="盤中"):          # 08:29 也不行（緩衝至少 30 分）
        san_schedule.validate(conn, {"enabled": True, "time": "08:29", "credential": "san-ro", "ips": [IP]})
    assert san_schedule.validate(conn, {"enabled": True, "time": "07:59", "credential": "san-ro", "ips": [IP]})["time"] == "07:59"
    with pytest.raises(san_schedule.ConfigError, match="盤中"):          # 10 台＝60 分緩衝：07:45 也不行
        san_schedule.validate(conn, {"enabled": True, "time": "07:45", "credential": "san-ro", "ips": [f"10.99.1.{i}" for i in range(10)]})
    with pytest.raises(san_schedule.ConfigError, match="不含"):
        san_schedule.validate(conn, {"enabled": True, "time": "17:30", "credential": "san-ro", "ips": ["10.99.2.1"]})
    with pytest.raises(san_schedule.ConfigError, match="storage"):
        san_schedule.validate(conn, {"enabled": True, "time": "17:30", "credential": "nope", "ips": [IP]})
    with pytest.raises(san_schedule.ConfigError, match="IPv4"):
        san_schedule.validate(conn, {"enabled": False, "time": "17:30", "credential": "", "ips": ["abc"]})


def test_02_允許舊版清單存得進去_留稽核_帶進收集(conn, monkeypatch):
    import activity
    acts: list = []
    monkeypatch.setattr(activity, "log", lambda *a, **k: acts.append(k.get("action")))
    cfg = _enable(conn, ips=(IP,), legacy=(IP,))
    assert cfg["legacy_ips"] == [IP] and san_collector.legacy_allowed_ips(conn) == [IP]
    assert acts and "允許舊版 SSH 新增 10.99.1.174" in acts[-1]
    seen = {}

    def fake(ip, u, pw, gate=None, allow_legacy=False, stop_at=None, **k):
        seen.update(allow_legacy=allow_legacy, stop_at=stop_at)
        return {"rows": [], "_raw": {}}
    monkeypatch.setattr(san_collector, "collect", fake)
    assert san_schedule.tick(conn, now=AFTER) == 1
    assert seen["allow_legacy"] is True and seen["stop_at"] is None          # 收盤後：今天沒有盤中截止


def test_05_盤中截止時間(conn):
    morning = datetime(2026, 12, 10, 7, 0)
    sa = san_schedule.stop_at_for(conn, morning)
    assert sa is not None and abs(sa - (time.time() + 90 * 60 - san_schedule.STOP_MARGIN_S)) < 5
    assert san_schedule.stop_at_for(conn, datetime(2026, 12, 12, 7, 0)) is None          # 週六


def test_盤中不連線並記延後(conn, monkeypatch):
    conn.execute("INSERT INTO app_settings (key, value) VALUES ('san_collect_schedule', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (json.dumps({"enabled": True, "time": "07:00", "credential": "san-ro", "ips": [IP]}),))
    conn.commit()
    monkeypatch.setattr(san_collector, "collect", lambda *a, **k: pytest.fail("盤中不可連線"))
    assert san_schedule.tick(conn, now=INSIDE) == 0
    assert qw.was_deferred_on(conn, "san_schedule_tick", "2026-12-10")


def test_窗外一次一台_成功失敗都留紀錄_每日檢查異常_13稽核看結果(conn, monkeypatch):
    _enable(conn, ips=(IP, "10.99.1.173"))
    got = []

    def fake_collect(ip, u, pw, gate=None, **k):
        got.append(ip)
        assert pw == SENTINEL and gate is qw.network_gate
        assert not any(a[0] == ip for a in _AUDITS), "還沒有結果就記了稽核"
        if ip == "10.99.1.173":
            raise RuntimeError(f"SSH 連線失敗：主機金鑰類型談不攏｜{SENTINEL}")
        return {"rows": [{"wwpn": "aa", "port": 1, "zones": []}], "_raw": {"switchshow": "x"}, "ssh_lib": "舊版 SSH（paramiko 3.5.1，主機金鑰 ssh-dss）"}
    monkeypatch.setattr(san_collector, "collect", fake_collect)
    assert san_schedule.tick(conn, now=AFTER) == 1
    assert san_schedule.tick(conn, now=AFTER) == 1
    assert san_schedule.tick(conn, now=AFTER) == 0              # 今天兩台都試過了，失敗也不重試
    assert got == [IP, "10.99.1.173"]
    assert [(a[0], a[1]) for a in _AUDITS] == [(IP, True), ("10.99.1.173", False)]
    st = san_schedule.status(conn, now=AFTER)
    by = {r["ip"]: r for r in st["rows"]}
    assert by[IP]["ok"] is True and "舊版 SSH" in by[IP]["message"]
    assert by["10.99.1.173"]["ok"] is False and SENTINEL not in by["10.99.1.173"]["message"]
    assert st["breaker"] is None                               # 不是認證失敗，不熔斷
    logs = conn.execute("SELECT target, ok, message, actor FROM collect_attempt_log WHERE kind='san_collect' ORDER BY id").fetchall()
    assert [(r["target"], r["ok"], r["actor"]) for r in logs] == [(IP, 1, "排程"), ("10.99.1.173", 0, "排程")]
    assert all(SENTINEL not in (r["message"] or "") for r in logs)
    rows = san_schedule.daily_check_rows(conn, {"code": "SAN", "section": "Storage", "name": "SAN 交換器排程收集"}, AFTER)
    assert len(rows) == 1 and rows[0]["verdict"] == "bad" and "失敗 1" in rows[0]["value_text"]


def test_03_認證失敗熔斷_其餘停跑_每日檢查與紀錄_手動重啟(conn, monkeypatch):
    _enable(conn)
    got = []

    def fake_collect(ip, u, pw, **k):
        got.append(ip)
        if len(got) == 1:
            raise RuntimeError("Permission denied（帳號或密碼不對，或該帳號不允許 SSH 登入）｜原始錯誤：AuthenticationException")
        return {"rows": [], "_raw": {}}
    monkeypatch.setattr(san_collector, "collect", fake_collect)
    assert san_schedule.tick(conn, now=AFTER) == 1
    for _ in range(3):
        assert san_schedule.tick(conn, now=AFTER) == 0
    assert got == [IP]                                          # 其餘兩台沒有再連
    st = san_schedule.status(conn, now=AFTER)
    assert st["breaker"]["credential"] == "san-ro" and st["breaker"]["ip"] == IP
    codes = {r["ip"]: r["code"] for r in st["rows"]}
    assert codes == {IP: "auth", "10.99.1.173": "breaker", "10.99.1.172": "breaker"}
    assert conn.execute("SELECT COUNT(*) FROM collect_attempt_log WHERE message LIKE '%熔斷%'").fetchone()[0] == 1
    row = san_schedule.daily_check_rows(conn, {"code": "SAN", "section": "Storage", "name": "x"}, AFTER)[0]
    assert row["verdict"] == "bad" and "熔斷" in row["reason"]
    assert san_schedule.resume(conn, "admin") is True and san_schedule.resume(conn, "admin") is False
    assert san_schedule.tick(conn, now=AFTER) == 1 and san_schedule.tick(conn, now=AFTER) == 1
    assert got == [IP, "10.99.1.173", "10.99.1.172"]
    assert san_schedule.tick(conn, now=AFTER) == 0              # 已失敗那台今天不重試


def test_03_收集端known_hosts的Permission_denied不算認證失敗():
    assert not san_schedule.is_auth_failure("SSH 連線失敗：收集端 known_hosts 讀不到（x：Permission denied）")
    assert san_schedule.is_auth_failure("（舊版 SSH）Permission denied（帳號或密碼不對）")
    assert san_schedule.is_auth_failure("對方問了不是密碼的提示（User: ），已中止，不回答")


def test_04_入庫失敗也寫失敗_當天不再重連(conn, monkeypatch):
    _enable(conn, ips=(IP,))
    n = {"c": 0}

    def fake_collect(*a, **k):
        n["c"] += 1
        return {"rows": [], "_raw": {}}
    monkeypatch.setattr(san_collector, "collect", fake_collect)
    monkeypatch.setattr(san_collector, "store", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database is locked")))
    assert san_schedule.tick(conn, now=AFTER) == 1
    assert san_schedule.tick(conn, now=AFTER) == 0
    assert n["c"] == 1
    r = san_schedule.status(conn, now=AFTER)["rows"][0]
    assert r["ok"] is False and "入庫失敗" in r["message"]


def test_04_連紀錄都寫不進去_記憶體冷卻(conn, monkeypatch):
    _enable(conn, ips=(IP,))
    n = {"c": 0}

    def boom(*a, **k):
        n["c"] += 1
        raise RuntimeError("database is locked")
    monkeypatch.setattr(san_schedule, "run_one", boom)
    assert san_schedule.tick(conn, now=AFTER) == 0
    assert san_schedule.tick(conn, now=AFTER) == 0
    assert n["c"] == 1 and IP in san_schedule._EXC_UNTIL


def test_07_主迴圈不同步跑_背景同時只一條(conn, monkeypatch):
    _enable(conn, ips=(IP,))
    monkeypatch.setattr(qw, "local_now", lambda: AFTER)
    started, release = threading.Event(), threading.Event()

    def slow_tick(c, now=None):
        started.set()
        release.wait(5)
        return 1
    monkeypatch.setattr(san_schedule, "tick", slow_tick)
    t0 = time.monotonic()
    assert san_schedule.tick_in_background(conn) is True
    assert time.monotonic() - t0 < 2                            # 主迴圈立刻返回
    assert started.wait(5)
    assert san_schedule.tick_in_background(conn) is False       # 前一條還在跑：不開第二條
    release.set()
    for _ in range(50):
        if not san_schedule._BG_LOCK.locked():
            break
        time.sleep(0.1)
    assert not san_schedule._BG_LOCK.locked()
    san_schedule.save_config(conn, {"enabled": False, "time": "17:30", "credential": "", "ips": []}, "admin")
    assert san_schedule.tick_in_background(conn) is False       # 沒事做：不開執行緒


def test_每日檢查_沒有新資料是無資料不是正常(conn):
    _enable(conn, ips=(IP,))
    rows = san_schedule.daily_check_rows(conn, {"code": "SAN", "section": "Storage", "name": "x"}, AFTER)
    assert rows[0]["verdict"] == "nodata"


def test_每日檢查build_rows帶得出SAN列(conn):
    import daily_check as dc
    _enable(conn, ips=(IP,))
    rows, _ = dc.build_rows(conn, dc.effective(conn, dc.settings(conn)), AFTER)
    assert any(r["code"] == "SAN" and r["rule"] == "san_schedule" for r in rows)


def test_入口登記():
    assert qw.ENTRIES["san_schedule_tick"]["cls"] == "A"
    assert qw.TICK_SITES["san_schedule.py:tick"] == "san_schedule_tick"
    assert qw.SCHEDULER_CALLS["_san_schedule_tick"] == "san_schedule_tick"
    assert qw.THREAD_SITES["san_schedule.py:tick_in_background"] == "san_schedule_tick"
    src = (BACKEND / "scan_service.py").read_text(encoding="utf-8")
    assert 'ready("san")' in src and "san_schedule.tick_in_background(conn)" in src
