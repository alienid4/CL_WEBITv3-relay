"""OCP 叢集 API 唯讀收集（2.113.0，U86）：假的叢集 API（換掉 ocp_api.SEND）把整條路走一遍。

示範資料只用 demo-ocp-* 叢集名、*.example.local 網域與 10.99.x IP；不連任何真的叢集。
涵蓋：解析、分頁、逾時／連不上／401／403 → 失敗但不清空舊資料、只用 GET、拒絕 http://、權杖不回顯、
machine_key 對帳（未登記／API 沒有／分群不同）、盤中閘門、預設關時排程不跑、verify_numbers 不變式。
"""
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import arch  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import integration_http as ih  # noqa: E402
import ocp_api as oa  # noqa: E402
import ocp_inventory as oi  # noqa: E402
import quiet_window as qw  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROLE_AWARE_TESTS = True

TOKEN_A = "sha256~demoTokenAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
TOKEN_B = "sha256~demoTokenBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
URL_A = "https://api.demo-ocp-a.example.local:6443"
URL_B = "https://api.demo-ocp-b.example.local:6443"


def node(name, ip, role="worker", ready=True, osi="Red Hat Enterprise Linux CoreOS 416.94.202410211619-0"):
    return {"metadata": {"name": name, "labels": {f"node-role.kubernetes.io/{role}": ""}},
            "status": {"addresses": [{"type": "Hostname", "address": name}, {"type": "InternalIP", "address": ip}],
                       "conditions": [{"type": "MemoryPressure", "status": "False"}, {"type": "Ready", "status": "True" if ready else "False"}],
                       "nodeInfo": {"osImage": osi, "kernelVersion": "5.14.0-427.40.1.el9_4.x86_64", "kubeletVersion": "v1.29.9",
                                    "systemUUID": "4c4c4544-0000-0000-0000-000000000001"},
                       "capacity": {"cpu": "16", "memory": "65826900Ki"}}}


CV = {"status": {"desired": {"version": "4.16.21"}, "history": [{"state": "Completed", "version": "4.16.21"}],
                 "conditions": [{"type": "Available", "status": "True"}, {"type": "Progressing", "status": "False"},
                                {"type": "Failing", "status": "False"}]}}
CO = {"items": [
    {"metadata": {"name": "dns"}, "status": {"conditions": [{"type": "Degraded", "status": "False"}, {"type": "Available", "status": "True"}]}},
    {"metadata": {"name": "ingress"}, "status": {"conditions": [{"type": "Degraded", "status": "True"}, {"type": "Available", "status": "True"}]}},
    {"metadata": {"name": "monitoring"}, "status": {"conditions": [{"type": "Degraded", "status": "False"}, {"type": "Available", "status": "False"}]}},
]}


class FakeApi:
    """假的叢集 API：nodes 依 page_size 分頁（continue 是頁碼字串）；mode[host] 可設 down／timeout／401／403／500／cv_404。"""

    def __init__(self, nodes_by_host, page_size=2):
        self.nodes = nodes_by_host
        self.page_size = page_size
        self.mode: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, method, url, *, headers, ca_pem, connect_timeout, read_timeout, deadline=None):
        self.calls.append((method, url, dict(headers)))
        assert method == "GET"
        assert connect_timeout and read_timeout
        u = urlsplit(url)
        host = u.hostname
        m = self.mode.get(host, "")
        if m == "down":
            raise ih.TransportError("連不上叢集 API，請確認網址、6443 埠與防火牆")
        if m == "timeout":
            raise ih.TransportError("連線逾時，請確認網路與防火牆（6443）")
        tok = {"api.demo-ocp-a.example.local": TOKEN_A, "api.demo-ocp-b.example.local": TOKEN_B}[host]
        if headers.get("Authorization") != "Bearer " + tok or m == "401":
            return 401, {"kind": "Status", "message": "Unauthorized"}
        if m == "403":
            return 403, {"kind": "Status"}
        if m == "500":
            return 500, None
        if m == "quiet":
            raise qw.QuietWindowBlocked("ocp_api_tick", "盤中靜默")
        q = parse_qs(u.query)
        if u.path == oa.P_NODES:
            if m == "loop":
                return 200, {"items": self.nodes[host][:1], "metadata": {"continue": "same"}}
            start = int((q.get("continue") or ["0"])[0])
            lim = min(int((q.get("limit") or ["500"])[0]), self.page_size)
            items = self.nodes[host][start:start + lim]
            nxt = start + lim
            return 200, {"items": items, "metadata": {"continue": str(nxt) if nxt < len(self.nodes[host]) else ""}}
        if u.path == oa.P_VERSION:
            if m == "cv_404":
                return 404, None
            return 200, CV
        if u.path == oa.P_OPERATORS:
            return 200, CO
        # 2.116.0（U89）叢集層盤點十項：這支測試不測盤點內容，給空的（讀得到＝正常）；內容另見 test_ocp_inventory.py
        if u.path == oi.P_OAUTH:
            return 200, {"spec": {}}
        if u.path in oi.INV_PATHS.values():
            return 200, {"items": [], "metadata": {"continue": ""}}
        return 404, None


A_NODES = [node("master-0.demo-ocp-a.example.local", "10.99.70.1", "master"), node("master-1", "10.99.70.2", "master"),
           node("worker-0", "10.99.70.11", ready=False), node("worker-9", "10.99.70.19")]
B_NODES = [node("b-worker-0", "10.99.71.11"), node("b-worker-1", "10.99.71.12")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(oa, "KEY_PATH", str(tmp_path / "cred.key"))
    fake = FakeApi({"api.demo-ocp-a.example.local": A_NODES, "api.demo-ocp-b.example.local": B_NODES})
    monkeypatch.setattr(oa, "SEND", fake)
    c.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='ocp_api'")
    c.commit()
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": "demo-ocp-a", "api_url": URL_A, "token": TOKEN_A, "token_expires": "2026-11-15"},
        {"name": "demo-ocp-b", "api_url": URL_B, "token": TOKEN_B, "cia_name": "demo-ocp-bb"},
    ]}, "admin")
    yield c, fake
    c.close()


def _snap(c, name):
    r = c.execute("SELECT * FROM ocp_api_snapshot WHERE cluster=?", (name,)).fetchone()
    return dict(r) if r else None


# ======================================================================== 解析
def test_解析節點_角色_Ready_版本_記憶體():
    n = oa.parse_node(node("m0", "10.99.70.1", "master"))
    assert n["name"] == "m0" and n["ip"] == "10.99.70.1" and n["roles"] == ["Master"] and n["ready"] is True
    assert n["os_image"].startswith("Red Hat Enterprise Linux CoreOS") and n["kubelet"] == "v1.29.9" and n["cpu"] == "16"
    assert n["memory_gib"] == pytest.approx(62.8, abs=0.1)
    x = oa.parse_node({"metadata": {"name": "z", "labels": {"node-role.kubernetes.io/infra": "", "node-role.kubernetes.io/worker": ""}},
                       "status": {}})
    assert x["roles"] == ["Infra", "Worker"] and x["ready"] is None and x["ip"] == ""
    cv = oa.parse_clusterversion(CV)
    assert cv == {"version": "4.16.21", "cv_state": "Completed", "progressing": False, "available": True, "failing": False}
    assert oa.parse_operators(CO) == [{"name": "ingress", "why": "Degraded"}, {"name": "monitoring", "why": "不可用"}]


# ======================================================================== 收集：分頁、只用 GET、權杖
def test_收集_分頁讀到底_只用GET_每次都帶逾時(env):
    c, fake = env
    out = oa.run_collect(c, "manual", "admin")
    assert out["status"] == "ok", out
    s = _snap(c, "demo-ocp-a")
    assert s["status"] == "正常" and s["nodes_ok"] == 1 and len(json.loads(s["nodes"])) == 4
    node_calls = [u for m, u, h in fake.calls if "/api/v1/nodes" in u and "demo-ocp-a" in u]
    assert len(node_calls) == 2 and "continue=2" in node_calls[1]          # 4 個節點、每頁 2 → 兩頁
    assert {m for m, u, h in fake.calls} == {"GET"}
    assert json.loads(s["degraded_operators"]) == [{"name": "ingress", "why": "Degraded"}, {"name": "monitoring", "why": "不可用"}]
    assert s["version"] == "4.16.21" and s["upgrading"] == 0
    blob = json.dumps([dict(r) for r in c.execute("SELECT * FROM ocp_api_snapshot")]) + \
        json.dumps([dict(r) for r in c.execute("SELECT * FROM ocp_api_runs")]) + \
        json.dumps([dict(r) for r in c.execute("SELECT * FROM credential_use_audit")]) + \
        json.dumps([dict(r) for r in c.execute("SELECT * FROM ocp_api_config_audit")]) + \
        json.dumps([dict(r) for r in c.execute("SELECT * FROM activity_log")])
    assert TOKEN_A not in blob and TOKEN_B not in blob
    enc = c.execute("SELECT token_enc FROM ocp_api_cluster WHERE name='demo-ocp-a'").fetchone()[0]
    assert enc and TOKEN_A not in enc
    assert c.execute("SELECT count(*) FROM credential_use_audit WHERE credential_name='ocp:demo-ocp-a'").fetchone()[0] == 1


def test_送出點_非GET一律拒絕_就算SEND被換掉(monkeypatch):
    seen = []
    monkeypatch.setattr(oa, "SEND", lambda *a, **k: seen.append(a) or (200, {}))
    for m in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(ValueError):
            oa._send(m, URL_A + "/api/v1/nodes", headers={}, ca_pem="", connect_timeout=1, read_timeout=1)
    with pytest.raises(ValueError):
        oa._httpx_send("POST", URL_A, headers={}, ca_pem="", connect_timeout=1, read_timeout=1)
    assert seen == []


def test_原始碼沒有任何非GET的送出():
    src = (ROOT / "APP" / "asset-module" / "backend" / "ocp_api.py").read_text(encoding="utf-8")
    import re
    assert not re.search(r"""request\(\s*["'](POST|PUT|PATCH|DELETE)""", src)
    assert not re.search(r"\.(post|put|patch|delete)\(", src)
    assert "verify=False" not in src and "CERT_NONE" not in src and "check_hostname = False" not in src


# ======================================================================== 失敗不清空舊資料
@pytest.mark.parametrize("mode,expect_calls", [("down", 2), ("timeout", 2), ("401", 1), ("403", 1)])
def test_連不上_逾時_401_403_標失敗_保留上次資料_停這座不拖別座(env, mode, expect_calls):
    c, fake = env
    oa.run_collect(c, "manual", "admin")
    first = _snap(c, "demo-ocp-a")
    fake.mode["api.demo-ocp-a.example.local"] = mode
    fake.calls.clear()
    out = oa.run_collect(c, "manual", "admin")
    s = _snap(c, "demo-ocp-a")
    assert s["status"] == "失敗" and s["nodes_ok"] == 0
    assert s["nodes"] == first["nodes"] and s["version"] == first["version"] and s["ok_at"] == first["ok_at"]
    assert "保留" in s["message"]
    a_calls = [u for m, u, h in fake.calls if "demo-ocp-a" in u]
    assert len(a_calls) == expect_calls, a_calls                          # 401／403 立刻停；連不上連續 2 次停
    assert _snap(c, "demo-ocp-b")["status"] == "正常"                      # 別座照跑
    assert out["status"] == "partial"
    assert TOKEN_A not in s["message"]


def test_只收到一半_寫缺哪一部分_那部分沿用上次(env):
    c, fake = env
    oa.run_collect(c, "manual", "admin")
    fake.mode["api.demo-ocp-a.example.local"] = "cv_404"
    oa.run_collect(c, "manual", "admin")
    s = _snap(c, "demo-ocp-a")
    assert s["status"] == "只收到一半" and s["nodes_ok"] == 1 and s["version"] == "4.16.21"
    assert "叢集版本" in s["message"] and json.loads(s["missing"]) == ["version"]
    lt = {x["name"]: x for x in oa.latest(c)["clusters"]}
    assert lt["demo-ocp-a"]["status"] == "只收到一半" and lt["demo-ocp-a"]["missing"] == [oa.PART_LABELS["version"]]


def test_從沒收過是沒收到_沒權杖是待設定_超過48小時是過期(env, monkeypatch):
    c, fake = env
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": "demo-ocp-a", "api_url": URL_A}, {"name": "demo-ocp-b", "api_url": URL_B, "clear_token": True}]}, "admin")
    lt = {x["name"]: x for x in oa.latest(c)["clusters"]}
    assert lt["demo-ocp-a"]["status"] == "沒收到" and lt["demo-ocp-b"]["status"] == "待設定"
    oa.run_collect(c, "manual", "admin")
    assert _snap(c, "demo-ocp-b") is None                                   # 待設定的不連
    import datetime as _dt
    qw.set_clock(lambda: _dt.datetime(2026, 11, 10, 10, 0))
    try:
        lt = {x["name"]: x for x in oa.latest(c)["clusters"]}
        assert lt["demo-ocp-a"]["status"] == "過期"
    finally:
        qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 10, 0))


# ======================================================================== 設定驗證、權杖不回顯、稽核
def test_拒絕http_拒絕路徑_拒絕壞CA_錯誤不帶權杖(env):
    c, _ = env
    bad = [({"name": "x1", "api_url": "http://api.demo.example.local:6443"}, "https://"),
           ({"name": "x1", "api_url": "https://api.demo.example.local:6443/apis"}, "路徑"),
           ({"name": "x1", "api_url": URL_A, "ca_pem": "not a pem"}, "PEM"),
           ({"name": "X 1", "api_url": URL_A}, "小寫"),
           ({"name": "x1", "api_url": URL_A, "token": "short " + TOKEN_A}, "權杖格式"),
           ({"name": "x1", "api_url": URL_A, "token_expires": "2026/12/31"}, "YYYY-MM-DD"),
           ({"name": "x1", "api_url": URL_A, "insecure": True}, "欄位")]
    for cl, frag in bad:
        with pytest.raises(ih.ConfigError) as ei:
            oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [cl]}, "admin")
        assert frag in str(ei.value) and TOKEN_A not in str(ei.value), (cl, str(ei.value))
    with pytest.raises(ih.ConfigError):
        oa.save_config(c, {"enabled": False, "run_at": "10:00", "clusters": []}, "admin")        # 盤中時段
    with pytest.raises(ih.ConfigError):
        oa.save_config(c, {"enabled": True, "run_at": "18:30", "clusters": []}, "admin")         # 沒叢集不能開排程
    assert len(oa.get_config(c)["clusters"]) == 2                                                 # 驗證失敗不動資料


def test_權杖留空不變_填了換新_作廢清掉_到期前14天提醒(env):
    c, _ = env
    cfg = {x["name"]: x for x in oa.get_config(c)["clusters"]}
    assert cfg["demo-ocp-a"]["has_token"] and cfg["demo-ocp-a"]["token_warn"].startswith("權杖 8 天後到期")
    assert "token" not in cfg["demo-ocp-a"] and "token_enc" not in cfg["demo-ocp-a"]
    assert TOKEN_A not in json.dumps(oa.get_config(c))
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": "demo-ocp-a", "api_url": URL_A, "token_expires": "2026-11-01"}, {"name": "demo-ocp-b", "api_url": URL_B, "clear_token": True}]}, "admin")
    cfg = {x["name"]: x for x in oa.get_config(c)["clusters"]}
    assert cfg["demo-ocp-a"]["has_token"] and "已過期" in cfg["demo-ocp-a"]["token_warn"]
    assert not cfg["demo-ocp-b"]["has_token"]
    acts = [a["action"] for a in oa.config_audit(c)]
    assert any("權杖作廢" in a for a in acts) and any("新增 demo-ocp-a" in a for a in acts)
    assert all(TOKEN_A not in a and TOKEN_B not in a for a in acts)


# ======================================================================== 排程：預設關、到點跑一次、盤中延後
def test_預設關時排程不跑_開了到點才跑_一天一次(env):
    c, fake = env
    import datetime as _dt
    qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 19, 0))
    try:
        assert oa.tick(c)["status"] == "disabled" and not fake.calls
        oa.save_config(c, {"enabled": True, "run_at": "18:30", "clusters": [
            {"name": "demo-ocp-a", "api_url": URL_A}, {"name": "demo-ocp-b", "api_url": URL_B}]}, "admin")
        c.execute("UPDATE feature_flags SET enabled=0 WHERE module_key='ocp_api'")
        c.commit()
        assert oa.tick(c)["status"] == "disabled" and not fake.calls          # 模組關著也不跑
        c.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='ocp_api'")
        c.commit()
        assert oa.tick(c)["status"] == "ok" and fake.calls
        n = len(fake.calls)
        assert oa.tick(c)["status"] == "done_today" and len(fake.calls) == n
        qw.set_clock(lambda: _dt.datetime(2026, 11, 8, 18, 0))
        assert oa.tick(c)["status"] == "not_due"
    finally:
        qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 10, 0))


def test_盤中_手動收集沒確認被拒_帶票證才跑(env):
    c, fake = env
    import datetime as _dt
    qw.set_clock(lambda: _dt.datetime(2026, 11, 9, 10, 0))      # 週一 10:00
    try:
        out = oa.run_collect(c, "manual", "admin")
        assert out.get("refused") and not fake.calls
        tk = qw.issue_ticket("ocp_api_tick", "admin")
        out = oa.run_collect(c, "manual", "admin", quiet_ticket=tk)
        assert out["status"] == "ok" and fake.calls
    finally:
        qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 10, 0))


# ======================================================================== 對帳：同一把尺 machine_key
def _seed_ocp_assets(c):
    """CIA 登記：demo-ocp-a 三台（master-0 用 FQDN、master-1、worker-0），另一台 worker-5（API 沒有）；
    worker-9 只登記在資產但不是 OCP（OS 是 RHEL）→ 已登記但未判為 OCP 節點；b-worker-1 登記在 demo-ocp-a（分群不同）。"""
    rows = [("S-A1", "master-0.demo-ocp-a.ocp.example.local", "10.99.70.1", "CoreOS 4.16"),
            ("S-A2", "master-1.demo-ocp-a.ocp.example.local", "10.99.70.2", "CoreOS 4.16"),
            ("S-A3", "worker-0.demo-ocp-a.ocp.example.local", "10.99.70.11", "CoreOS 4.16"),
            ("S-A5", "worker-5.demo-ocp-a.ocp.example.local", "10.99.70.15", "CoreOS 4.16"),
            ("S-B1", "b-worker-0.demo-ocp-bb.ocp.example.local", "10.99.71.11", "CoreOS 4.16"),
            ("S-B9", "b-worker-1.demo-ocp-a.ocp.example.local", "10.99.71.12", "CoreOS 4.16"),
            ("S-X9", "worker-9", "10.99.70.19", "Red Hat Enterprise Linux 9")]
    for sn, h, ip, os_ in rows:
        db.insert_hardware(c, asset_serial=sn, hostname=h, ip=ip, os=os_, asset_status="使用中")
    c.commit()


def test_對帳_未登記_API沒有_分群不同_已登記未判OCP_並列不互蓋(env):
    c, fake = env
    _seed_ocp_assets(c)
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    api_ = topo["api"]
    assert api_["enabled"] is True
    kinds = {(p["kind"], p["hostname"]) for p in api_["pending"]}
    assert (oa.PEND_MISSING, "worker-5.demo-ocp-a.ocp.example.local") in kinds
    assert (oa.PEND_NOTOCP, "worker-9") in kinds
    assert (oa.PEND_MOVED, "b-worker-1") in kinds
    assert not any(k == oa.PEND_UNREG for k, _ in kinds)
    ca = next(x for x in topo["clusters"] if x["cluster"] == "demo-ocp-a")
    assert ca["measured"]["version"] == "4.16.21" and ca["measured"]["nodes_ready"] == 3 and ca["measured"]["nodes_total"] == 4
    m1 = next(n for n in ca["nodes"] if n["asset_serial"] == "S-A2")
    assert m1["os"] == "CoreOS 4.16" and m1["measured"]["os_image"].startswith("Red Hat Enterprise Linux CoreOS")   # 人填與實測並列
    w0 = next(n for n in ca["nodes"] if n["asset_serial"] == "S-A3")
    assert w0["measured"]["ready"] is False
    assert next(x for x in topo["clusters"] if x["cluster"] == "demo-ocp-bb")["measured"]["name"] == "demo-ocp-b"    # CIA 分群名對應
    assert api_["unmatched_clusters"] == []
    assert sum(api_["pending_by_kind"].values()) == len(api_["pending"])
    assert [p["__no"] for p in api_["pending"]] == list(range(1, len(api_["pending"]) + 1))


def test_對帳_叢集失敗或過期不判API沒有_對不到CIA的叢集要列出(env):
    c, fake = env
    _seed_ocp_assets(c)
    oa.run_collect(c, "manual", "admin")
    fake.mode["api.demo-ocp-a.example.local"] = "down"
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    assert not any(p["kind"] == oa.PEND_MISSING and p["api_cluster"] == "demo-ocp-a" for p in topo["api"]["pending"])
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": "demo-ocp-a", "api_url": URL_A}, {"name": "demo-ocp-b", "api_url": URL_B, "cia_name": "demo-ocp-zz"}]}, "admin")
    topo = arch.ocp_topology(c)
    assert [u["name"] for u in topo["api"]["unmatched_clusters"]] == ["demo-ocp-b"]
    assert "demo-ocp-bb" in topo["api"]["cia_without_api"]
    assert any(p["kind"] == oa.PEND_UNREG and p["hostname"] == "b-worker-0" for p in topo["api"]["pending"]) is False   # b-worker-0 有登記（在 bb）→ 不是未登記


def test_對帳_API有但完全沒登記的節點是未登記(env):
    c, fake = env
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    assert {p["hostname"] for p in topo["api"]["pending"] if p["kind"] == oa.PEND_UNREG} == {n["metadata"]["name"] for n in A_NODES + B_NODES}


def test_模組關閉時架構頁不掛實測(env):
    c, _ = env
    c.execute("UPDATE feature_flags SET enabled=0 WHERE module_key='ocp_api'")
    c.commit()
    assert arch.ocp_topology(c)["api"] == {"enabled": False}


def test_verify_numbers_OCP不變式全過(env, capsys):
    c, _ = env
    _seed_ocp_assets(c)
    oa.run_collect(c, "manual", "admin")
    import verify_numbers as vn
    before = vn.FAILS
    vn.check_ocp_api(c)
    assert vn.FAILS == before, capsys.readouterr().out


# ======================================================================== 路由
def _client(tmp):
    db_path = Path(tmp) / "test.db"
    db.init_db(db_path)

    def _dep():
        c = db.get_connection(db_path)
        try:
            yield c
        finally:
            c.close()
    api.app.dependency_overrides[api.get_db] = _dep
    return TestClient(api.app, raise_server_exceptions=False), db_path


def _login(client, db_path, username, role=None):
    conn = db.get_connection(db_path)
    try:
        if not conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            db.create_user(conn, username, auth.hash_password("test-password-123"), role)
    finally:
        conn.close()
    assert client.post("/api/auth/login", json={"username": username, "password": "test-password-123"}).status_code == 200


def test_路由_模組關403_非admin設定403_admin可用_權杖不回顯_422不回顯(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        monkeypatch.setattr(oa, "KEY_PATH", str(Path(tmp) / "cred.key"))
        fake = FakeApi({"api.demo-ocp-a.example.local": A_NODES, "api.demo-ocp-b.example.local": B_NODES})
        monkeypatch.setattr(oa, "SEND", fake)
        try:
            assert client.get("/api/integrations/ocp").status_code == 401
            _login(client, db_path, "admin")
            for m, path in (("get", "/api/integrations/ocp"), ("put", "/api/integrations/ocp"), ("post", "/api/integrations/ocp/test"),
                            ("post", "/api/integrations/ocp/run"), ("get", "/api/integrations/ocp/latest")):
                assert getattr(client, m)(path, **({"json": {}} if m != "get" else {})).status_code == 403, path
            c = db.get_connection(db_path)
            c.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='ocp_api'")
            c.commit()
            c.close()
            body = {"enabled": False, "run_at": "18:30", "clusters": [{"name": "demo-ocp-a", "api_url": URL_A, "token": TOKEN_A}]}
            r = client.put("/api/integrations/ocp", json=body)
            assert r.status_code == 200, r.text
            assert TOKEN_A not in r.text and r.json()["clusters"][0]["has_token"] is True
            bad = client.put("/api/integrations/ocp", json={**body, "clusters": [{**body["clusters"][0], "api_url": "http://x.example.local"}]})
            assert bad.status_code == 400 and TOKEN_A not in bad.text
            bad2 = client.put("/api/integrations/ocp", json={**body, "clusters": [{**body["clusters"][0], "enabled": TOKEN_A}]})
            assert bad2.status_code == 400 and TOKEN_A not in bad2.text
            bad3 = client.put("/api/integrations/ocp", content=('{"clusters": [{"token": "' + TOKEN_A + '"').encode(),
                              headers={"Content-Type": "application/json"})
            assert bad3.status_code == 400 and TOKEN_A not in bad3.text and "JSON" in bad3.text
            t = client.post("/api/integrations/ocp/test", json={"name": "demo-ocp-a"})
            assert t.status_code == 200 and t.json()["ok"] is True and "4.16.21" in t.json()["message"]
            assert _count_snap(db_path) == 0                                   # 測試連線不寫快照
            run = client.post("/api/integrations/ocp/run")
            assert run.status_code == 200 and run.json()["status"] == "ok" and TOKEN_A not in run.text
            lt = client.get("/api/integrations/ocp/latest").json()
            assert lt["clusters"][0]["status"] == "正常" and "nodes" not in lt["clusters"][0] and lt["runs"][0]["__no"] == lt["runs"][0]["id"]
            g = client.get("/api/integrations/ocp").json()
            assert TOKEN_A not in json.dumps(g) and g["config_audit"][0]["username"] == "admin"
            arch_r = client.get("/api/arch/ocp")
            assert arch_r.status_code == 200 and arch_r.json()["api"]["enabled"] is True and TOKEN_A not in arch_r.text
            client.post("/api/auth/logout")
            _login(client, db_path, "viewer1", "viewer")
            assert client.get("/api/integrations/ocp").status_code == 403
            assert client.put("/api/integrations/ocp", json=body).status_code == 403
            assert client.post("/api/integrations/ocp/run").status_code == 403
            lv = client.get("/api/integrations/ocp/latest")
            assert lv.status_code == 200
            j = lv.json()
            assert j["clusters"][0]["message"] == oa.PUBLIC_MSG["正常"]
            assert set(j["runs"][0]) == {"id", "started_at", "finished_at", "trigger", "status", "__no"}       # 沒有操作者與每座原因
            c = db.get_connection(db_path)
            c.execute("UPDATE ocp_api_cluster SET token_expires='2026-11-10'")
            c.commit()
            c.close()
            j = client.get("/api/integrations/ocp/latest").json()
            assert j["clusters"][0]["token_warn"] == "權杖快到期" and "2026" not in json.dumps(j["clusters"][0]["token_warn"])
            assert client.post("/api/integrations/ocp/test", json={"name": "demo-ocp-a"}).status_code == 403
        finally:
            api.app.dependency_overrides.clear()


def _count_snap(db_path):
    c = db.get_connection(db_path)
    try:
        return c.execute("SELECT count(*) FROM ocp_api_snapshot").fetchone()[0]
    finally:
        c.close()


def test_路由_盤中手動收集要確認_測試連線走manual_diag(monkeypatch):
    import datetime as _dt
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        monkeypatch.setattr(oa, "KEY_PATH", str(Path(tmp) / "cred.key"))
        fake = FakeApi({"api.demo-ocp-a.example.local": A_NODES})
        monkeypatch.setattr(oa, "SEND", fake)
        try:
            _login(client, db_path, "admin")
            c = db.get_connection(db_path)
            c.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='ocp_api'")
            c.commit()
            oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [{"name": "demo-ocp-a", "api_url": URL_A, "token": TOKEN_A}]}, "admin")
            c.close()
            qw.set_clock(lambda: _dt.datetime(2026, 11, 9, 10, 0))
            r = client.post("/api/integrations/ocp/run")
            assert r.status_code == 409 and not fake.calls
            t = client.post("/api/integrations/ocp/test", json={"name": "demo-ocp-a"})
            assert t.status_code == 409 and not fake.calls
            client.post("/api/auth/logout")
            _login(client, db_path, "viewer2", "viewer")
            t = client.post("/api/integrations/ocp/test", json={"name": "demo-ocp-a"})
            assert t.status_code == 403                                    # 先權限、後盤中閘門：非 admin 探不到靜默窗
            client.post("/api/auth/logout")
            _login(client, db_path, "admin")
            r = client.post("/api/integrations/ocp/run?confirm_in_window=true")
            assert r.status_code == 200 and r.json()["status"] == "ok" and fake.calls
        finally:
            qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 10, 0))
            api.app.dependency_overrides.clear()


# ======================================================================== 真的 TLS：自訂 CA 驗證、錯的 CA 一定失敗（不提供略過）
def test_真TLS_錯的CA一定失敗_沒有略過驗證的路(tmp_path):
    import datetime as _dt
    import socket
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    def mk(tag):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = _dt.datetime.now(_dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - _dt.timedelta(days=1))
                .not_valid_after(now + _dt.timedelta(days=2))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
        (tmp_path / f"{tag}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (tmp_path / f"{tag}.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                                serialization.NoEncryption()))
        return (tmp_path / f"{tag}.pem").read_text()

    good = mk("srv")
    other = mk("other")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(tmp_path / "srv.pem"), str(tmp_path / "srv.key"))
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def loop():
        srv.settimeout(0.3)
        while not stop.is_set():
            try:
                s, _ = srv.accept()
            except OSError:
                continue
            try:
                t = ctx.wrap_socket(s, server_side=True)
                t.recv(4096)
                body = b'{"status":{"desired":{"version":"4.16.0"}}}'
                t.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode()
                          + b"\r\nConnection: close\r\n\r\n" + body)
                t.close()
            except (ssl.SSLError, OSError):
                s.close()

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    try:
        url = f"https://localhost:{port}{oa.P_VERSION}"
        code, body = oa._httpx_send("GET", url, headers={"Authorization": "Bearer " + TOKEN_A}, ca_pem=good,
                                    connect_timeout=3, read_timeout=3)
        assert code == 200 and body["status"]["desired"]["version"] == "4.16.0"
        with pytest.raises(ih.TransportError) as ei:
            oa._httpx_send("GET", url, headers={}, ca_pem=other, connect_timeout=3, read_timeout=3)
        assert "TLS" in str(ei.value) or "連不上" in str(ei.value)
        old = oa.MAX_BODY_BYTES
        oa.MAX_BODY_BYTES = 10
        try:
            with pytest.raises(ih.TransportError) as ei:
                oa._httpx_send("GET", url, headers={}, ca_pem=good, connect_timeout=3, read_timeout=3)
            assert "上限" in str(ei.value)
        finally:
            oa.MAX_BODY_BYTES = old
        import time as _t
        with pytest.raises(ih.TransportError) as ei:
            oa._httpx_send("GET", url, headers={}, ca_pem=good, connect_timeout=3, read_timeout=3, deadline=_t.monotonic() - 1)
        assert "總時限" in str(ei.value)
    finally:
        stop.set()
        srv.close()


# ======================================================================== 檢核修正（2026-12-15 Antigravity）
def test_網址_拒絕linklocal_multicast_送出前也擋():
    for u in ("https://169.254.169.254", "https://[fe80::1]:6443", "https://224.0.0.1:6443"):
        with pytest.raises(ih.ConfigError):
            oa.check_url(u)
        with pytest.raises(ih.TransportError):
            oa._httpx_send("GET", u + oa.P_VERSION, headers={}, ca_pem="", connect_timeout=1, read_timeout=1)
    with pytest.raises(ih.TransportError):
        oa._httpx_send("GET", "http://api.demo.example.local:6443" + oa.P_VERSION, headers={}, ca_pem="", connect_timeout=1, read_timeout=1)
    assert oa.check_url("https://127.0.0.1:16443") == "https://127.0.0.1:16443"      # 測試機假叢集在本機：不擋
    src = (ROOT / "APP" / "asset-module" / "backend" / "ocp_api.py").read_text(encoding="utf-8")
    assert "trust_env=False" in src


def test_每座總時限_用完就停這座(env, monkeypatch):
    c, fake = env
    monkeypatch.setattr(oa, "CLUSTER_BUDGET", 0.0)
    oa.run_collect(c, "manual", "admin")
    s = _snap(c, "demo-ocp-a")
    assert s["status"] == "失敗" and "總時限" in s["message"] and not fake.calls


def test_分頁continue重複_當沒讀完整_不標正常(env):
    c, fake = env
    fake.mode["api.demo-ocp-a.example.local"] = "loop"
    oa.run_collect(c, "manual", "admin")
    s = _snap(c, "demo-ocp-a")
    assert s["status"] == "只收到一半" and s["nodes_ok"] == 0 and "continue 重複" in s["message"]
    assert len([u for m, u, h in fake.calls if "/api/v1/nodes" in u and "demo-ocp-a" in u]) == 2


def test_只收到一半不刷新ok_at_節點舊了判過期_畫面帶節點時間(env):
    c, fake = env
    import datetime as _dt
    oa.run_collect(c, "manual", "admin")
    first_ok = _snap(c, "demo-ocp-a")["ok_at"]
    qw.set_clock(lambda: _dt.datetime(2026, 11, 8, 12, 0))
    try:
        fake.mode["api.demo-ocp-a.example.local"] = "cv_404"
        oa.run_collect(c, "manual", "admin")
        s = _snap(c, "demo-ocp-a")
        assert s["ok_at"] == first_ok and s["nodes_at"] == "2026-11-08 12:00:00"
        fake.mode["api.demo-ocp-a.example.local"] = "down"
        qw.set_clock(lambda: _dt.datetime(2026, 11, 9, 15, 30))
        oa.run_collect(c, "manual", "admin")
        lt = {x["name"]: x for x in oa.latest(c)["clusters"]}
        assert lt["demo-ocp-a"]["status"] == "失敗"
        qw.set_clock(lambda: _dt.datetime(2026, 11, 9, 15, 0))
        c.execute("UPDATE ocp_api_snapshot SET status='只收到一半' WHERE cluster='demo-ocp-a'")
        qw.set_clock(lambda: _dt.datetime(2026, 11, 9, 15, 1))
        lt = {x["name"]: x for x in oa.latest(c)["clusters"]}
        assert lt["demo-ocp-a"]["status"] == "過期" and "節點清單是 2026-11-08 12:00:00" in lt["demo-ocp-a"]["message"]
        assert lt["demo-ocp-a"]["nodes_fresh"] is False
        _seed_ocp_assets(c)
        topo = arch.ocp_topology(c)
        ca = next(x for x in topo["clusters"] if x["cluster"] == "demo-ocp-a")
        assert ca["measured"]["nodes_at"] == "2026-11-08 12:00:00" and ca["measured"]["nodes_fresh"] is False
        assert next(n for n in ca["nodes"] if n["asset_serial"] == "S-A2")["measured"]["nodes_fresh"] is False
        assert not any(p["kind"] == oa.PEND_MISSING and p["api_cluster"] == "demo-ocp-a" for p in topo["api"]["pending"])
    finally:
        qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 10, 0))


def test_架構頁給一般版說明_不帶權杖日期與底層錯誤(env):
    c, fake = env
    fake.mode["api.demo-ocp-a.example.local"] = "403"
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    m = next(x for x in topo["api"]["clusters"] if x["name"] == "demo-ocp-a")
    assert m["message"] == oa.PUBLIC_MSG["失敗"] and "403" not in json.dumps(topo["api"], ensure_ascii=False)
    assert m["token_warn"] == "權杖快到期"
    assert "2026-11-15" not in json.dumps(topo["api"], ensure_ascii=False)


def test_同一座API撞名_列待確認不掛實測_別座同名不互蓋(env):
    c, fake = env
    fake.nodes["api.demo-ocp-a.example.local"] = A_NODES + [node("worker-0", "10.99.70.11")]
    fake.nodes["api.demo-ocp-b.example.local"] = B_NODES + [node("master-1", "10.99.70.2", "master")]
    _seed_ocp_assets(c)
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    dup = [p for p in topo["api"]["pending"] if p["kind"] == oa.PEND_DUP]
    assert {(p["api_cluster"], p["hostname"]) for p in dup} == {("demo-ocp-a", "worker-0")} and len(dup) == 2
    ca = next(x for x in topo["clusters"] if x["cluster"] == "demo-ocp-a")
    assert "measured" not in next(n for n in ca["nodes"] if n["asset_serial"] == "S-A3")
    m1 = next(n for n in ca["nodes"] if n["asset_serial"] == "S-A2")
    assert m1["measured"]["cluster"] == "demo-ocp-a"                       # B 座的同名節點不會蓋掉 A 座的實測
    assert any(p["kind"] == oa.PEND_MOVED and p["api_cluster"] == "demo-ocp-b" and p["hostname"] == "master-1" for p in topo["api"]["pending"])
    import verify_numbers as vn
    before = vn.FAILS
    vn.check_ocp_api(c)
    assert vn.FAILS == before


def test_退役資產不算已登記_停用叢集不出待確認_移除的叢集不顯示(env):
    c, fake = env
    db.insert_hardware(c, asset_serial="S-OLD", hostname="b-worker-0", ip="10.99.71.11", os="RHEL 7", asset_status="報廢")
    c.commit()
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    assert any(p["kind"] == oa.PEND_UNREG and p["hostname"] == "b-worker-0" for p in topo["api"]["pending"])
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": "demo-ocp-a", "api_url": URL_A, "enabled": False}]}, "admin")
    topo = arch.ocp_topology(c)
    assert topo["api"]["pending"] == [] and [x["name"] for x in topo["api"]["clusters"]] == ["demo-ocp-a"]
    lt = oa.latest(c)
    assert [x["name"] for x in lt["clusters"]] == ["demo-ocp-a"] and lt["counts"]["待設定"] == 1 and sum(lt["counts"].values()) == 1
    assert _snap(c, "demo-ocp-b") is not None                               # 資料列保留（不刪），只是不顯示、不計數


def test_CIA分群名可用中文_兩座對到同一分群存檔擋下(env):
    c, _ = env
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": "demo-ocp-a", "api_url": URL_A, "cia_name": " 正式 OCP_A.1 "}, {"name": "demo-ocp-b", "api_url": URL_B}]}, "admin")
    assert {x["name"]: x["cia_name"] for x in oa.get_config(c)["clusters"]}["demo-ocp-a"] == "正式 OCP_A.1"
    with pytest.raises(ih.ConfigError) as ei:
        oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
            {"name": "demo-ocp-a", "api_url": URL_A, "cia_name": "Demo-OCP-B"}, {"name": "demo-ocp-b", "api_url": URL_B}]}, "admin")
    assert "都對到 CIA 分群" in str(ei.value)
    with pytest.raises(ih.ConfigError):
        oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [{"name": "demo-ocp-a", "api_url": URL_A, "cia_name": "x" * 101}]}, "admin")


def test_讀到一半被盤中擋下_記paused_不寫快照_今天還會補跑(env):
    c, fake = env
    import datetime as _dt
    qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 19, 0))
    try:
        oa.save_config(c, {"enabled": True, "run_at": "18:30", "clusters": [
            {"name": "demo-ocp-a", "api_url": URL_A}, {"name": "demo-ocp-b", "api_url": URL_B}]}, "admin")
        fake.mode["api.demo-ocp-a.example.local"] = "quiet"
        out = oa.tick(c)
        assert out["status"] == "paused" and _snap(c, "demo-ocp-a") is None
        assert oa._due(c) == (True, "due")
        fake.mode.clear()
        assert oa.tick(c)["status"] == "ok"
    finally:
        qw.set_clock(lambda: _dt.datetime(2026, 11, 7, 10, 0))


def test_權杖解不開只寫一筆稽核_寫快照失敗只算這座(env, monkeypatch):
    c, fake = env
    c.execute("UPDATE ocp_api_cluster SET token_enc='broken' WHERE name='demo-ocp-a'")
    c.commit()
    oa.run_collect(c, "manual", "admin")
    rows = c.execute("SELECT ok, message FROM credential_use_audit WHERE credential_name='ocp:demo-ocp-a'").fetchall()
    assert len(rows) == 1 and rows[0][0] == 0
    real = oa._save_snapshot

    def boom(conn, name, res, now):
        if name == "demo-ocp-b":
            raise db.sqlite3.OperationalError("database is locked")
        return real(conn, name, res, now)
    monkeypatch.setattr(oa, "_save_snapshot", boom)
    c.execute("UPDATE ocp_api_cluster SET token_enc=? WHERE name='demo-ocp-a'", (oa.credential_store.encrypt_text(TOKEN_A, oa.KEY_PATH),))
    c.commit()
    out = oa.run_collect(c, "manual", "admin")
    st = {d["cluster"]: d["status"] for d in out["clusters"]}
    assert st == {"demo-ocp-a": "正常", "demo-ocp-b": "失敗"}


def test_讀取路徑不建表():
    import sqlite3
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE feature_flags (module_key TEXT, label TEXT, enabled INTEGER)")
    c.execute("INSERT INTO feature_flags VALUES ('ocp_api', 'x', 1)")
    assert oa.latest(c)["clusters"] == [] and oa.list_runs(c) == [] and oa.config_audit(c) == []
    topo = {"clusters": []}
    oa.attach_measured(c, topo)
    assert topo["api"]["clusters"] == []
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'ocp_api%'").fetchone()
    src = (ROOT / "APP" / "asset-module" / "backend" / "routers" / "integrations.py").read_text(encoding="utf-8")
    assert "oa.ensure_tables" not in src


def test_加解密邊界():
    import credential_store as cs
    with tempfile.TemporaryDirectory() as d:
        kp = str(Path(d) / "k.key")
        with pytest.raises(ValueError):
            cs.encrypt_text("", kp)
        assert cs.decrypt_text(cs.encrypt_text("abc", kp), kp) == "abc"
        assert cs.decrypt_text("whatever", str(Path(d) / "no" / "such" / "dir" / "k.key")) is None
