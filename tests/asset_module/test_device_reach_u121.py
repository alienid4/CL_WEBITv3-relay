"""U121（2026-12-17）6.2 設備收集：測連線、連線分段上限、蒐證連線、上次嘗試、同一台不重複收集。

⚠ 不對任何真實主機連線：TCP 只連 127.0.0.1 上自己開的埠，或用假 socket／假 SSH 用戶端；名稱解析用假的 getaddrinfo。
位址例子一律 10.99.x（只當資料庫的值，不會真的連出去——會連的地方都換成假的或 127.0.0.1）。
"""
import errno
import json
import socket
import sys
import threading
import time
from pathlib import Path

import paramiko
import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import device_reach  # noqa: E402
import onboard_engine as eng  # noqa: E402

FIXTURE = ROOT / "APP" / "asset-module" / "frontend" / "tests" / "fixtures" / "ssh_fail_kinds.json"
SENTINEL = "SENTINEL-NOT-A-PASSWORD"


# ============================================================ (1) 測連線：埠與 TCP 檢查
def test_1_四種設備收集實際連的埠都是SSH_PORT():
    for k in ("san", "flash", "hmc", "vios"):
        assert device_reach.port_for(k) == eng.SSH_PORT == 22
    with pytest.raises(ValueError):
        device_reach.port_for("fabric")          # SAN Fabric 只讀資料、沒有連線，不在測連線範圍


def test_1_四支收集程式只走onboard_engine的SSH():
    """埠的出處：四支收集程式連線只透過 onboard_engine（_ssh_exec／open_ssh_session）或 SAN 舊版子行程（傳 SSH_PORT）。"""
    for f in ("san_collector.py", "hmc_collector.py", "flash_collector.py", "vios_collector.py"):
        src = (BACKEND / f).read_text(encoding="utf-8")
        assert "socket.create_connection" not in src and "requests." not in src and "urllib" not in src, f
    assert '"port": onboard_engine.SSH_PORT' in (BACKEND / "san_collector.py").read_text(encoding="utf-8")


@pytest.fixture()
def listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(5)
    yield s
    s.close()


def test_1_本機迴路_可連_而且不送任何資料(listener):
    port = listener.getsockname()[1]
    r = device_reach.tcp_check("127.0.0.1", port, 3)
    assert r["status"] == "ok" and r["elapsed_s"] < 3
    listener.settimeout(2)
    conn, _ = listener.accept()
    conn.settimeout(2)
    assert conn.recv(100) == b"", "測連線送了資料（不可以：不登入、不送指令、不做 SSH 交握）"
    conn.close()


def test_1_本機迴路_回拒絕():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                     # 埠關著
    r = device_reach.tcp_check("127.0.0.1", port, 5)
    assert r["status"] == "refused" and "Refused" in r["detail"]


class _SilentSock:
    """假 socket：connect 等到 settimeout 的秒數才丟逾時（＝封包被丟、對方完全沒回應）。"""

    def __init__(self, *a):
        self.t = None

    def settimeout(self, t):
        self.t = t

    def connect(self, addr):
        time.sleep(self.t)
        raise socket.timeout("timed out")

    def close(self):
        pass


def test_1_沒回應_等滿上限才回(monkeypatch):
    monkeypatch.setattr(device_reach.socket, "socket", _SilentSock)
    r = device_reach.tcp_check("127.0.0.1", 22, 0.5)
    assert r["status"] == "timeout" and 0.4 <= r["elapsed_s"] <= 1.5


@pytest.mark.skipif(sys.platform.startswith("win"), reason="Windows 迴路佇列滿會回拒絕，做不出不回應；221（Linux）會跑")
def test_1_本機迴路_佇列塞滿_真的不回應():
    q = socket.socket()
    q.bind(("127.0.0.1", 0))
    q.listen(0)
    port = q.getsockname()[1]
    fill = []
    for _ in range(64):
        s = socket.socket()
        s.setblocking(False)
        try:
            s.connect(("127.0.0.1", port))
        except (BlockingIOError, OSError):
            pass
        fill.append(s)
    time.sleep(0.3)
    try:
        r = device_reach.tcp_check("127.0.0.1", port, 1.5)
        assert r["status"] == "timeout", r
    finally:
        for s in fill:
            s.close()
        q.close()


def test_1_名稱解析不到與路由不通(monkeypatch):
    def gai(*a, **k):
        raise socket.gaierror(-2, "Name or service not known")
    monkeypatch.setattr(device_reach.socket, "getaddrinfo", gai)
    assert device_reach.tcp_check("no-such-host.invalid", 22, 1)["status"] == "dns"
    monkeypatch.undo()

    class _Unreach(_SilentSock):
        def connect(self, addr):
            raise OSError(errno.EHOSTUNREACH, "No route to host")
    monkeypatch.setattr(device_reach.socket, "socket", _Unreach)
    assert device_reach.tcp_check("127.0.0.1", 22, 1)["status"] == "unreach"


def test_1_字樣固定():
    assert device_reach.STATUS_LABEL["ok"] == "可連"
    assert device_reach.STATUS_LABEL["timeout"] == "目的埠沒回應"
    assert device_reach.STATUS_LABEL["refused"] == "目的埠回拒絕"
    assert device_reach.STATUS_LABEL["unreach"] == "路由不通"
    assert device_reach.STATUS_LABEL["dns"] == "名稱解析不到"
    assert device_reach.NOT_TESTED_LABEL == "尚未測"
    assert all("防火牆" not in v for v in device_reach.STATUS_LABEL.values()), "畫面只寫觀測到的事實，不下結論"


def test_1_一批平行測_上限用設備常數():
    seen = []
    rows = device_reach.check_many("san", ["10.99.0.1", "10.99.0.2"],
                                   checker=lambda ip, port, t: seen.append((ip, port, t)) or {"status": "timeout", "elapsed_s": t, "detail": ""})
    assert sorted(seen) == [("10.99.0.1", 22, 10), ("10.99.0.2", 22, 10)]
    assert [r["label"] for r in rows] == ["目的埠沒回應"] * 2 and device_reach.DEVICE_CONNECT_TIMEOUT_S == 10


# ============================================================ API 共用
@pytest.fixture()
def dbp(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, device_model) VALUES ('S-SAN1', 'sw-demo-1', '10.99.0.11', 'Brocade 6510')")
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, device_model) VALUES ('S-HMC1', 'hmc-demo-1', '10.99.0.21', 'HMC 7063')")
    c.commit()
    c.close()
    return p


@pytest.fixture()
def client(dbp, monkeypatch):
    import api
    import onboard_eligibility
    import quiet_window
    from fastapi.testclient import TestClient

    def _get_db():
        c = db.get_connection(dbp)
        try:
            yield c
        finally:
            c.close()
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: False)
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (raw, None))
    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}
    try:
        yield TestClient(api.app, raise_server_exceptions=False)
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


def _row(client, url, ip):
    return next(i for i in client.get(url).json()["items"] if i["ip"] == ip)


@pytest.fixture()
def fake_tcp(monkeypatch):
    """假的 TCP 檢查：記下 (host, port, timeout)，不發任何封包。"""
    calls = []
    monkeypatch.setattr(device_reach, "tcp_check", lambda h, p, t: calls.append((h, p, t)) or {"status": "ok", "elapsed_s": 0.0, "detail": ""})
    return calls


def test_1_API_測連線結果存下來_重新整理還在(client, fake_tcp, monkeypatch):
    import onboard_eligibility

    monkeypatch.setattr(onboard_eligibility, "login_target_refusal",
                        lambda conn, raw, **k: (raw, None) if raw == "10.99.0.11" else (None, "VMware 設備不可納管，沒有登入：x"))
    r = client.post("/api/device-reach/test", json={"kind": "hmc", "ips": ["10.99.0.21"]})
    assert r.status_code == 200 and r.json()["skipped"] == [{"ip": "10.99.0.21", "reason": "VMware 設備不可納管，沒有登入：x"}]
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.0.11"]})
    assert r.status_code == 200, r.text
    assert [i["ip"] for i in r.json()["items"]] == ["10.99.0.11"] and r.json()["items"][0]["label"] == "可連"
    row = _row(client, "/api/san/switches", "10.99.0.11")
    assert row["reach_label"] == "可連" and row["reach_status"] == "ok" and row["reach_at"] and row["reach_port"] == 22
    assert fake_tcp == [("10.99.0.11", 22, 10)]


# ============================================================ R1（2026-12-17 複審後補）
def test_R1_M1_不在清單的位址_整批不測_零次連線(client, fake_tcp):
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.0.11", "10.99.0.99"]})
    assert r.status_code == 400 and "10.99.0.99" in r.json()["detail"] and "10.99.0.11" not in r.json()["detail"]
    r = client.post("/api/device-reach/test", json={"kind": "hmc", "ips": ["10.99.0.11"]})        # SAN 的位址不能拿 HMC 名義測
    assert r.status_code == 400
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["010.99.0.11"]})        # 八進位寫法不是 IP，不在範圍
    assert r.status_code == 400
    assert fake_tcp == []


def test_R1_M1_埠固定22_請求帶port被忽略(client, fake_tcp):
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.0.11"], "port": 2222, "timeout": 99})
    assert r.status_code == 200 and r.json()["port"] == 22
    assert fake_tcp == [("10.99.0.11", 22, device_reach.DEVICE_CONNECT_TIMEOUT_S)]


def test_R1_M1_曾嘗試收集過的未登記位址可以測(client, fake_tcp, monkeypatch):
    import hmc_collector

    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Permission denied")))
    assert client.post("/api/device-reach/test", json={"kind": "hmc", "ips": ["10.99.0.77"]}).status_code == 400
    assert client.post("/api/hmc/collect", json={"ip": "10.99.0.77", "username": "u", "password": SENTINEL}).status_code == 502
    assert client.post("/api/device-reach/test", json={"kind": "hmc", "ips": ["10.99.0.77"]}).status_code == 200
    assert fake_tcp == [("10.99.0.77", 22, 10)]


def test_R1_小1_存正規化後的登入位址_一定掛得回清單(client, fake_tcp, dbp, monkeypatch):
    import onboard_eligibility

    # 登入前關卡回的是正規化後的 IPv4（真的 login_target_refusal 也是用 onboard_ipv4）
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (onboard_eligibility.onboard_ipv4(raw), None))
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": [" ::ffff:10.99.0.11 ", "10.99.0.11"]})
    assert r.status_code == 200 and [i["ip"] for i in r.json()["items"]] == ["10.99.0.11"]
    assert fake_tcp == [("10.99.0.11", 22, 10)]                                                 # 兩種寫法同一台只連一次
    c = db.get_connection(dbp)
    assert [x[0] for x in c.execute("SELECT ip FROM device_reach WHERE kind='san'")] == ["10.99.0.11"]
    c.close()
    assert _row(client, "/api/san/switches", "10.99.0.11")["reach_label"] == "可連"


def test_R1_小1_清單位址前後有空白也掛得上(client, dbp, fake_tcp):
    c = db.get_connection(dbp)
    c.execute("UPDATE hardware SET ip = ' 10.99.0.11 ' WHERE asset_serial = 'S-SAN1'")
    c.commit()
    c.close()
    assert client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.0.11"]}).status_code == 200
    row = next(i for i in client.get("/api/san/switches").json()["items"] if i["ip"].strip() == "10.99.0.11")
    assert row["reach_label"] == "可連"


def test_R1_小2_測到一半進盤中_不再派新的_回報已測幾台(client, dbp, monkeypatch):
    import quiet_window

    c = db.get_connection(dbp)
    for n in (12, 13):
        c.execute(f"INSERT INTO hardware (asset_serial, hostname, ip, device_model) VALUES ('S-SAN{n}', 'sw-{n}', '10.99.0.{n}', 'Brocade 6510')")
    c.commit()
    c.close()
    state = {"quiet": False}
    calls = []
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: state["quiet"])
    monkeypatch.setattr(device_reach, "REACH_WORKERS", 1)

    def tcp(h, p, t):
        calls.append(h)
        state["quiet"] = True                     # 測完第一台時已進盤中
        return {"status": "ok", "elapsed_s": 0.0, "detail": ""}
    monkeypatch.setattr(device_reach, "tcp_check", tcp)
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.0.11", "10.99.0.12", "10.99.0.13"]})
    assert r.status_code == 200, r.text
    assert len(calls) == 1 and r.json()["stopped"] == {"reason": "盤中靜默時段開始", "tested": 1, "total": 3}
    assert len(r.json()["items"]) == 1


def test_R1_小2_開始就在盤中_人已輸入Y_照跑完(client, monkeypatch, fake_tcp):
    import quiet_window

    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: True)
    r = client.post("/api/device-reach/test?confirm_in_window=true", json={"kind": "san", "ips": ["10.99.0.11"]})
    assert r.status_code == 200 and r.json()["stopped"] is None and len(fake_tcp) == 1


def test_R1_小2_check_many每測完一台問一次():
    asked = []
    rows = device_reach.check_many("san", ["10.99.0.1", "10.99.0.2", "10.99.0.3"],
                                   checker=lambda ip, p, t: {"status": "ok", "elapsed_s": 0, "detail": ""},
                                   stop=lambda: asked.append(1) or len(asked) >= 99)
    assert len(rows) == 3 and len(asked) == 3


def _fail_hmc(client, monkeypatch, ip="10.99.0.77"):
    import hmc_collector

    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Permission denied")))
    assert client.post("/api/hmc/collect", json={"ip": ip, "username": "u", "password": SENTINEL}).status_code == 502


def test_R1_M2_只測過連線的位址不會補成一列(client, dbp):
    c = db.get_connection(dbp)
    device_reach.save_results(c, "hmc", [{"ip": "10.99.0.88", "port": 22, "status": "timeout", "elapsed_s": 10, "at": "2026-12-17 10:00:00"}], "t")
    c.close()
    assert all(i["ip"] != "10.99.0.88" for i in client.get("/api/hmc/consoles").json()["items"])


def test_R1_M2_補出來的列標未登記_不進台數(client, monkeypatch):
    _fail_hmc(client, monkeypatch)
    j = client.get("/api/hmc/consoles").json()
    row = next(i for i in j["items"] if i["ip"] == "10.99.0.77")
    assert row["unlisted"] is True
    assert j["total"] == 1 and j["collected"] == 0 and j["unlisted"] == 1       # 頁頭「已收集 x／total」「N 台未收集」都不含它
    assert not next(i for i in j["items"] if i["ip"] == "10.99.0.21").get("unlisted")


def test_R1_M2_移除_清單沒有這列_稽核有紀錄_設備表不動(client, monkeypatch, dbp):
    import access_policy

    _fail_hmc(client, monkeypatch)
    c = db.get_connection(dbp)
    before = c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0]
    c.close()
    assert client.delete("/api/hmc/consoles/10.99.0.21/attempt").status_code == 400          # 有登記的不能從這裡移除
    r = client.delete("/api/hmc/consoles/10.99.0.77/attempt")
    assert r.status_code == 200, r.text
    assert all(i["ip"] != "10.99.0.77" for i in client.get("/api/hmc/consoles").json()["items"])
    c = db.get_connection(dbp)
    logs = [tuple(x) for x in c.execute("SELECT username, method, path, action FROM activity_log WHERE action LIKE '移除 HMC 未登記列%'")]
    assert logs and logs[0][0] == "tester" and logs[0][1] == "DELETE" and "10.99.0.77" in logs[0][3]
    assert c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0] == before
    c.close()
    assert client.delete("/api/hmc/consoles/10.99.0.77/attempt").status_code == 404
    assert ("DELETE", "/api/hmc/consoles/{ip}/attempt") in access_policy.ADMIN_WRITE


def test_R1_小3_蒐證連線_start_client丟例外也會關(monkeypatch):
    closed = []

    class _Sock:
        def close(self):
            closed.append("sock")

    class _T:
        def __init__(self, sock):
            self.sock = sock

        def start_client(self, timeout=None):
            raise paramiko.SSHException("Error reading SSH protocol banner")

        def close(self):
            closed.append("transport")
    monkeypatch.setattr(eng.socket, "create_connection", lambda addr, timeout=None: _Sock())
    monkeypatch.setattr(paramiko, "Transport", _T)

    class _NoT:
        def get_transport(self):
            return None
    assert eng._transport_facts(_NoT(), "10.99.0.5", "u") == {}
    assert closed == ["transport"]


def test_1_API_沒測過寫尚未測_被擋的不連(client, monkeypatch):
    called = []
    monkeypatch.setattr(device_reach, "tcp_check", lambda *a, **k: called.append(a) or {"status": "ok", "elapsed_s": 0, "detail": ""})
    import onboard_eligibility

    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (None, "退役"))
    r = client.post("/api/device-reach/test", json={"kind": "hmc", "ips": ["10.99.0.21"]})
    assert r.status_code == 200 and r.json()["items"] == [] and called == []
    assert _row(client, "/api/hmc/consoles", "10.99.0.21")["reach_label"] == "尚未測"


def test_1_API_參數檢查(client):
    assert client.post("/api/device-reach/test", json={"kind": "fabric", "ips": ["10.99.0.1"]}).status_code == 400
    assert client.post("/api/device-reach/test", json={"kind": "san", "ips": []}).status_code == 400
    many = [f"10.99.{i // 250}.{i % 250 + 1}" for i in range(device_reach.REACH_MAX_TARGETS + 1)]
    assert client.post("/api/device-reach/test", json={"kind": "san", "ips": many}).status_code == 400


def test_1_清單帶連線上限給前端計時(client):
    for url in ("/api/san/switches", "/api/hmc/consoles", "/api/flash/systems", "/api/vios/hosts"):
        j = client.get(url).json()
        assert j["connect_timeout_s"] == device_reach.DEVICE_CONNECT_TIMEOUT_S and j["port"] == 22, url


def test_1_舊庫沒有這張表_清單照樣讀得到(client, dbp):
    c = db.get_connection(dbp)
    c.execute("DROP TABLE device_reach")
    c.commit()
    c.close()
    assert _row(client, "/api/san/switches", "10.99.0.11")["reach_label"] == "尚未測"


def test_1_遷移可重跑_只加新表(tmp_path):
    p = tmp_path / "m.db"
    db.init_db(p)
    db.init_db(p)
    c = db.get_connection(p)
    cols = [r[1] for r in c.execute("PRAGMA table_info(device_reach)")]
    assert cols == ["kind", "ip", "reach_status", "reach_port", "reach_elapsed_s", "reach_detail", "reach_at", "reach_by",
                    "attempt_at", "attempt_kind", "attempt_message", "attempt_by", "alive_at", "alive_src"]   # U139 加兩欄
    # schema.sql 與 device_reach.DDL 同一份欄位（任一邊改了沒改另一邊就紅）
    c.execute("DROP TABLE device_reach")
    device_reach.ensure(c)
    assert [r[1] for r in c.execute("PRAGMA table_info(device_reach)")] == cols
    for t in ("san_switch", "hmc_console", "flash_system", "vios_host"):
        assert "reach_status" not in [r[1] for r in c.execute(f"PRAGMA table_info({t})")], t
    c.close()


# ============================================================ (2) 盤中規則與權限
def test_2_測連線跟收集同一個盤中確認入口_而且限管理員():
    import access_policy

    src = (BACKEND / "routers" / "flash.py").read_text(encoding="utf-8")
    assert '@router.post("/api/device-reach/test", dependencies=[Depends(__import__("quiet_deps").gate("manual_diag"))])' in src
    assert ("POST", "/api/device-reach/test") in access_policy.ADMIN_WRITE


def test_2_盤中沒輸入Y_不連(client, monkeypatch):
    import quiet_window

    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: True)
    called = []
    monkeypatch.setattr(device_reach, "tcp_check", lambda *a, **k: called.append(a) or {"status": "ok", "elapsed_s": 0, "detail": ""})
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.0.11"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "quiet_window_confirm" and called == []
    assert "設備測連線" in r.json()["detail"]["message"]
    r = client.post("/api/device-reach/test?confirm_in_window=true", json={"kind": "san", "ips": ["10.99.0.11"]})
    assert r.status_code == 200 and len(called) == 1


# ============================================================ (3) 連線分段上限
class _RecClient:
    rec: dict = {}

    def load_host_keys(self, p): pass
    def set_missing_host_key_policy(self, p): pass
    def connect(self, host, **kw): _RecClient.rec = kw
    def close(self): pass


def test_3_不傳connect_timeout_三段都跟以前一樣(monkeypatch, tmp_path):
    monkeypatch.setattr(eng, "SSH_KNOWN_HOSTS", str(tmp_path / "kh"))
    monkeypatch.setattr(paramiko, "SSHClient", _RecClient)
    eng._ssh_connect("10.99.0.5", "u", SENTINEL, 40)
    kw = _RecClient.rec
    assert (kw["timeout"], kw["banner_timeout"], kw["auth_timeout"]) == (40, 40, 40)


def test_3_設備傳10_只有TCP連上那段變_其他兩段不動(monkeypatch, tmp_path):
    monkeypatch.setattr(eng, "SSH_KNOWN_HOSTS", str(tmp_path / "kh"))
    monkeypatch.setattr(paramiko, "SSHClient", _RecClient)
    eng._ssh_connect("10.99.0.5", "u", SENTINEL, 40, connect_timeout=10)
    kw = _RecClient.rec
    assert (kw["timeout"], kw["banner_timeout"], kw["auth_timeout"]) == (10, 40, 40)
    eng._ssh_connect("10.99.0.5", "u", SENTINEL, 5, connect_timeout=10)      # 指令上限比較小時不會反而等更久
    assert _RecClient.rec["timeout"] == 5


def test_3_納管與一般主機收集的呼叫端不傳新參數(monkeypatch):
    calls = []

    def rec(*a, **k):
        calls.append((len(a), dict(k)))
        raise ConnectionRefusedError()
    monkeypatch.setattr(eng, "_ssh_connect", rec)
    eng._ssh_executor("10.99.0.5", "root", SENTINEL, "linux", "echo 完成。\n", "10.99.0.1", as_root=True)
    eng.probe_target("10.99.0.5", "root", SENTINEL)
    eng._ssh_exec("10.99.0.5", "u", SENTINEL, "uname")
    eng.SshSession("10.99.0.5", "u", SENTINEL).exec("uname")
    assert calls and all(c == (4, {}) for c in calls), calls


def test_3_SshSession與open_ssh_session把設備上限傳到底(monkeypatch):
    calls = []
    monkeypatch.setattr(eng, "_ssh_connect", lambda *a, **k: calls.append(k) or (_ for _ in ()).throw(ConnectionRefusedError()))
    eng.open_ssh_session("10.99.0.5", "u", SENTINEL, 40, connect_timeout=10).exec("x")
    eng._ssh_exec("10.99.0.5", "u", SENTINEL, "x", connect_timeout=10)
    assert calls == [{"connect_timeout": 10}, {"connect_timeout": 10}]


def test_3_四種設備收集都傳設備上限(monkeypatch):
    import flash_collector
    import hmc_collector
    import san_collector
    import vios_collector

    got = []

    def fake_exec(ip, u, p, cmd, timeout=40, **k):
        got.append(("exec", k.get("connect_timeout")))
        return eng.SSH_CONNECT_FAILED, "ssh: connect to host 10.99.0.5 port 22: Connection timed out\n"

    def fake_open(h, u, p, timeout=40, **k):
        got.append(("session", k.get("connect_timeout")))

        class _S:
            def exec(self, cmd, timeout=None):
                return eng.SSH_CONNECT_FAILED, "ssh: connect to host 10.99.0.5 port 22: Connection timed out\n"

            def close(self):
                pass
        return _S()
    monkeypatch.setattr(eng, "_ssh_exec", fake_exec)
    monkeypatch.setattr(eng, "open_ssh_session", fake_open)
    for fn in (san_collector.collect, hmc_collector.collect, flash_collector.collect, vios_collector.collect):
        with pytest.raises(Exception):
            fn("10.99.0.5", "u", SENTINEL)
    assert [g[0] for g in got] == ["exec", "exec", "session", "session"]
    assert all(g[1] == device_reach.DEVICE_CONNECT_TIMEOUT_S == 10 for g in got), got


def test_3_只有6點2設備收集程式用到設備上限():
    """設備上限只給 6.2 四種設備收集（與顯示用的路由）；onboard_engine 自己只轉傳、不自己設值（納管路徑不受影響）。"""
    import re

    allowed = {"device_reach.py", "san_collector.py", "hmc_collector.py", "flash_collector.py", "vios_collector.py",
               "assets.py", "system.py", "flash.py", "vios.py"}
    users = {p.name for p in BACKEND.rglob("*.py") if "DEVICE_CONNECT_TIMEOUT_S" in p.read_text(encoding="utf-8", errors="ignore")}
    assert users <= allowed | {"onboard_engine.py"}, f"這些檔案也用了設備連線上限（納管／一般主機收集不可以）：{users - allowed}"
    eng_src = (BACKEND / "onboard_engine.py").read_text(encoding="utf-8")
    assert set(re.findall(r"connect_timeout=([\w.]+)", eng_src)) == {"connect_timeout"}, "onboard_engine 內部不可自己給連線上限"
    # 其他會呼叫 onboard_engine SSH 的模組不可以帶 connect_timeout
    for p in BACKEND.rglob("*.py"):
        if p.name in allowed or p.name == "onboard_engine.py":
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        for call in re.findall(r"(?:_ssh_exec|open_ssh_session|SshSession|_ssh_connect)\([^)]*\)", t):
            assert "connect_timeout" not in call, f"{p.name}：{call}"


# ============================================================ (4) 蒐證連線
_TCP_FAILS = [
    socket.timeout("timed out"), ConnectionRefusedError(), socket.gaierror(-2, "x"),
    OSError(errno.EHOSTUNREACH, "No route to host"), OSError(errno.ENETUNREACH, "Network is unreachable"),
    paramiko.ssh_exception.NoValidConnectionsError({("10.99.0.5", 22): ConnectionRefusedError()}),
]


@pytest.mark.parametrize("exc", _TCP_FAILS, ids=[type(e).__name__ + str(getattr(e, "errno", "")) for e in _TCP_FAILS])
def test_4_TCP就連不上_不開蒐證連線(monkeypatch, tmp_path, exc):
    monkeypatch.setattr(eng, "SSH_KNOWN_HOSTS", str(tmp_path / "kh"))
    opened = []
    monkeypatch.setattr(eng, "_transport_facts", lambda *a: opened.append(a) or {})

    class _C(_RecClient):
        def connect(self, host, **kw):
            raise exc
    monkeypatch.setattr(paramiko, "SSHClient", _C)
    with pytest.raises(type(exc)):
        eng._ssh_connect("10.99.0.5", "u", SENTINEL, 40)
    assert opened == []


@pytest.mark.parametrize("exc", [paramiko.AuthenticationException("Authentication failed."),
                                 paramiko.SSHException("Error reading SSH protocol banner"),
                                 paramiko.BadAuthenticationType("Bad authentication type", ["publickey"])])
def test_4_TCP連上但SSH談不攏_照樣開蒐證連線(monkeypatch, tmp_path, exc):
    monkeypatch.setattr(eng, "SSH_KNOWN_HOSTS", str(tmp_path / "kh"))
    opened = []
    monkeypatch.setattr(eng, "_transport_facts", lambda *a: opened.append(a) or {"remote_version": "SSH-2.0-X"})

    class _C(_RecClient):
        def connect(self, host, **kw):
            raise exc
    monkeypatch.setattr(paramiko, "SSHClient", _C)
    with pytest.raises(type(exc)) as ei:
        eng._ssh_connect("10.99.0.5", "u", SENTINEL, 40)
    assert len(opened) == 1 and ei.value._ssh_facts == {"remote_version": "SSH-2.0-X"}


def test_4_蒐證連線的TCP連線有上限(monkeypatch):
    seen = []

    def cc(addr, timeout=None):
        seen.append((addr, timeout))
        raise socket.timeout("timed out")
    monkeypatch.setattr(eng.socket, "create_connection", cc)
    monkeypatch.setattr(paramiko, "Transport", lambda *a, **k: pytest.fail("不可以把 (host, port) 直接交給 Transport（它自己連、沒有上限）"))

    class _NoT:
        def get_transport(self):
            return None
    facts = eng._transport_facts(_NoT(), "10.99.0.5", "u")
    assert seen == [(("10.99.0.5", eng.SSH_PORT), eng.FACTS_CONNECT_TIMEOUT_S)] and facts == {}


class _AuthServer(paramiko.ServerInterface):
    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        return paramiko.AUTH_FAILED

    def check_auth_none(self, username):
        return paramiko.AUTH_FAILED


def _serve(sock, hostkey, n, stop):
    sock.settimeout(1)
    served = 0
    while served < n and not stop.is_set():
        try:
            c, _ = sock.accept()
        except OSError:
            continue
        served += 1
        t = paramiko.Transport(c)
        t.add_server_key(hostkey)
        try:
            t.start_server(server=_AuthServer())
            time.sleep(1.5)
        except Exception:  # noqa: BLE001 - 測試伺服器：對方斷線就結束這條
            pass
        finally:
            t.close()


def test_4_端到端_密碼錯_失敗訊息仍有對方版本與接受的認證方式(monkeypatch, tmp_path):
    """納管流程的失敗訊息沒有變少：TCP 連得上時，蒐證連線照開，對方版本與認證方法仍在輸出裡。"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    monkeypatch.setattr(eng, "SSH_PORT", srv.getsockname()[1])
    monkeypatch.setattr(eng, "SSH_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    stop = threading.Event()
    th = threading.Thread(target=_serve, args=(srv, paramiko.RSAKey.generate(2048), 2, stop), daemon=True)
    th.start()
    try:
        r = eng._ssh_executor("127.0.0.1", "sysinfra", SENTINEL, "linux", "echo 完成。\n", "127.0.0.1", timeout=5, as_root=True)
    finally:
        stop.set()
        th.join(5)
        srv.close()
    assert not r.ok and r.stage == "connect"
    assert "對方接受的認證方法=password" in r.output and "對方 SSH=SSH-2.0-" in r.output, r.output
    assert SENTINEL not in r.output


def test_4_端到端_埠關著_不開第二條連線(monkeypatch, tmp_path):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setattr(eng, "SSH_PORT", port)
    monkeypatch.setattr(eng, "SSH_KNOWN_HOSTS", str(tmp_path / "known_hosts"))
    probes = []
    real = eng._transport_facts
    monkeypatch.setattr(eng, "_transport_facts", lambda *a: probes.append(a) or real(*a))
    rc, out = eng._ssh_exec("127.0.0.1", "u", SENTINEL, "uname", timeout=5)
    assert rc == eng.SSH_CONNECT_FAILED and "Connection refused" in out
    assert probes == [], "連不上還開了蒐證連線"


# ============================================================ (6) 失敗分類：前後端同一份規則
def test_6_失敗分類跟前端同一份樣本():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    bad = [(m, want, device_reach.fail_kind(m)) for m, want in cases if device_reach.fail_kind(m) != want]
    assert bad == []
    assert device_reach.FAIL_LABEL["timeout"] == "連不到（逾時）" and device_reach.FAIL_LABEL["cipher"] == "加密方式不相容"


# ============================================================ (7) SAN／HMC 失敗寫進「上次嘗試」
def test_7_SAN手動收集失敗_清單看得到上次嘗試(client, monkeypatch):
    import san_collector

    monkeypatch.setattr(san_collector, "collect", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("ssh: connect to host 10.99.0.11 port 22: Connection timed out")))
    r = client.post("/api/san/collect", json={"ip": "10.99.0.11", "username": "u", "password": SENTINEL})
    assert r.status_code == 502
    row = _row(client, "/api/san/switches", "10.99.0.11")
    assert row["collected"] is False and row["last_failed"] is True and row["last_kind"] == "timeout"
    assert row["last_kind_label"] == "連不到（逾時）" and "Connection timed out" in row["last_message"] and row["last_attempt_at"]
    assert SENTINEL not in json.dumps(row)


def test_7_HMC失敗也記_手動輸入沒登記的IP也補一列(client, monkeypatch):
    import hmc_collector

    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("Permission denied（帳號或密碼不對）｜原始錯誤：AuthenticationException: x")))
    for ip in ("10.99.0.21", "10.99.0.77"):
        assert client.post("/api/hmc/collect", json={"ip": ip, "username": "u", "password": SENTINEL}).status_code == 502
    for ip in ("10.99.0.21", "10.99.0.77"):
        row = _row(client, "/api/hmc/consoles", ip)
        assert row["last_failed"] and row["last_kind_label"] == "帳號或密碼不對", ip
        assert row["collected"] is False


def test_7_成功也記_進盤中停止不記(client, monkeypatch):
    import quiet_window
    import san_collector

    monkeypatch.setattr(san_collector, "collect", lambda *a, **k: (_ for _ in ()).throw(quiet_window.QuietWindowBlocked("盤中")))
    assert client.post("/api/san/collect", json={"ip": "10.99.0.11", "username": "u", "password": "p"}).status_code == 409
    assert _row(client, "/api/san/switches", "10.99.0.11")["last_attempt_at"] is None
    monkeypatch.setattr(san_collector, "collect", lambda *a, **k: {"rows": [], "_raw": {}})
    monkeypatch.setattr(san_collector, "store", lambda conn, ip, inv, by: {"wwpn_count": 0})
    monkeypatch.setattr(san_collector, "reconcile_hba_san", lambda conn: None)
    monkeypatch.setattr(san_collector, "archive", lambda *a, **k: None)
    assert client.post("/api/san/collect", json={"ip": "10.99.0.11", "username": "u", "password": "p"}).status_code == 200
    row = _row(client, "/api/san/switches", "10.99.0.11")
    assert row["last_kind"] == "ok" and row["last_failed"] is False


# ============================================================ (9) 同一台同時只收一次
_COLLECT = {"san": ("san_collector", "/api/san/collect", "10.99.0.11"), "hmc": ("hmc_collector", "/api/hmc/collect", "10.99.0.21"),
            "flash": ("flash_collector", "/api/flash/collect", "10.99.0.31"), "vios": ("vios_collector", "/api/vios/collect", "10.99.0.41")}


@pytest.mark.parametrize("kind", list(_COLLECT))
def test_9_同一台正在收集_再按一次回409_跑完就放(client, monkeypatch, kind):
    import importlib

    mod_name, url, ip = _COLLECT[kind]
    mod = importlib.import_module(mod_name)
    entered, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        entered.set()
        release.wait(10)
        raise RuntimeError("ssh: connect to host 10.99.0.5 port 22: Connection timed out")
    monkeypatch.setattr(mod, "collect", slow)
    first = {}
    th = threading.Thread(target=lambda: first.setdefault("r", client.post(url, json={"ip": ip, "username": "u", "password": "p"})))
    th.start()
    assert entered.wait(10)
    assert device_reach.is_busy(kind, ip)
    r2 = client.post(url, json={"ip": ip, "username": "u", "password": "p"})
    release.set()
    th.join(10)
    assert r2.status_code == 409 and "正在收集中" in r2.json()["detail"], r2.text
    assert first["r"].status_code != 409
    assert not device_reach.is_busy(kind, ip), "跑完（含失敗）要放掉"


def test_9_例外也放鎖_鎖只在記憶體():
    with pytest.raises(ZeroDivisionError):
        with device_reach.busy("san", "10.99.0.9"):
            1 / 0
    assert not device_reach.is_busy("san", "10.99.0.9")
    with device_reach.busy("san", "10.99.0.9"):
        with pytest.raises(device_reach.DeviceBusy):
            with device_reach.busy("san", "10.99.0.9"):
                pass
        assert device_reach.is_busy("hmc", "10.99.0.9") is False         # 不同種類互不影響
    src = (BACKEND / "device_reach.py").read_text(encoding="utf-8")
    assert "busy" not in device_reach.DDL and "_BUSY: set" in src, "鎖不可以落庫（重啟後會留下永遠鎖住的狀態）"


# ============================================================ 2.123.0 審查補的測試缺口（T1、T2、T3、F4）
def test_T1_多個位址_只有一個是TCP連不上_不算TCP失敗():
    """onboard_engine.is_tcp_connect_failure 對 NoValidConnectionsError 要求「每一個」位址都是 TCP 層失敗（all）；
    改成 any 這裡要紅：有一個位址已經連上、是 SSH 層出錯，就不是「TCP 就沒連上」。"""
    from paramiko.ssh_exception import NoValidConnectionsError

    mixed = NoValidConnectionsError({("10.99.0.1", 22): ConnectionRefusedError(),
                                     ("10.99.0.2", 22): paramiko.SSHException("Error reading SSH protocol banner")})
    assert eng.is_tcp_connect_failure(mixed) is False
    mixed2 = NoValidConnectionsError({("10.99.0.1", 22): socket.timeout("timed out"),
                                      ("10.99.0.2", 22): paramiko.AuthenticationException("Authentication failed")})
    assert eng.is_tcp_connect_failure(mixed2) is False
    allbad = NoValidConnectionsError({("10.99.0.1", 22): ConnectionRefusedError(),
                                      ("10.99.0.2", 22): socket.timeout("timed out")})
    assert eng.is_tcp_connect_failure(allbad) is True



def test_T2_HMC收集進盤中停止_不記成設備失敗(client, monkeypatch):
    """routers/system.py HMC 收集的 QuietWindowBlocked 分支 record=False：改成 True 這裡要紅。"""
    import hmc_collector
    import quiet_window

    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: (_ for _ in ()).throw(quiet_window.QuietWindowBlocked("盤中")))
    r = client.post("/api/hmc/collect", json={"ip": "10.99.0.21", "username": "u", "password": SENTINEL})
    assert r.status_code == 409, r.text
    row = _row(client, "/api/hmc/consoles", "10.99.0.21")
    assert row["last_attempt_at"] is None and row["last_failed"] is False and row["last_kind"] is None
    # 手動輸入、沒登記的位址進盤中停止：也不可以補出一列「未登記」失敗
    assert client.post("/api/hmc/collect", json={"ip": "10.99.0.78", "username": "u", "password": SENTINEL}).status_code == 409
    assert all(i["ip"] != "10.99.0.78" for i in client.get("/api/hmc/consoles").json()["items"])


def test_T3_之後成功收集過_不再顯示舊的失敗(dbp, monkeypatch):
    """device_reach.attach：失敗嘗試早於 collected_at＝已經被之後的成功蓋過，last_failed 要是 False。"""
    c = db.get_connection(dbp)
    try:
        monkeypatch.setattr(device_reach, "_now", lambda: "2026-12-17 09:00:00")
        device_reach.record_attempt(c, "hmc", "10.99.0.21", False, "Permission denied", "t")
        later = device_reach.attach(c, "hmc", [{"ip": "10.99.0.21", "collected_at": "2026-12-17 10:00:00"}], with_attempt=True)
        assert later[0]["last_failed"] is False                         # 之後成功收過：舊失敗不顯示
        same = device_reach.attach(c, "hmc", [{"ip": "10.99.0.21", "collected_at": "2026-12-17 09:00:00"}], with_attempt=True)
        assert same[0]["last_failed"] is True                           # 同一刻：照算失敗（>=）
        earlier = device_reach.attach(c, "hmc", [{"ip": "10.99.0.21", "collected_at": "2026-12-16 18:00:00"}], with_attempt=True)
        assert earlier[0]["last_failed"] is True                        # 失敗在上次成功之後：要顯示
        never = device_reach.attach(c, "hmc", [{"ip": "10.99.0.21", "collected_at": None}], with_attempt=True)
        assert never[0]["last_failed"] is True
    finally:
        c.close()


def test_F4_verify_numbers_HMC清單不變式(client, monkeypatch, dbp):
    import verify_numbers as vn

    _fail_hmc(client, monkeypatch)                                       # 補出一列未登記
    c = db.get_connection(dbp)
    try:
        vn.RESULTS.clear()
        vn.check_hmc_consoles(c)
        mine = [x for x in vn.RESULTS if x["name"].startswith("HMC 清單")]
        assert len(mine) == 4 and all(x["ok"] for x in mine), mine
        # 壞掉的樣子：端點把未登記列也算進 total → 要紅
        from routers import system as system_router
        real = system_router.hmc_consoles_endpoint

        def bad(session=None, conn=None):
            out = real(session=session, conn=conn)
            return {**out, "total": len(out["items"])}
        monkeypatch.setattr(system_router, "hmc_consoles_endpoint", bad)
        vn.RESULTS.clear()
        vn.check_hmc_consoles(c)
        assert any(x["ok"] is False for x in vn.RESULTS if x["name"].startswith("HMC 清單")), vn.RESULTS
    finally:
        c.close()
