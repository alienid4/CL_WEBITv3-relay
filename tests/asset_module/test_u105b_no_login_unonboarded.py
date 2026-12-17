"""U105b：沒先確認已納管就用收集帳號連線的其餘路徑（2-1 收集那條見 U106）。

使用者 2026-12-14：「22 有通也納管完畢，才能用 webit3scan 試著登入」。
每條路徑都把「會連到目標主機」的入口（probe_collect、probe_uname、健檢的 check_batch）換成計數替身：
未納管＝真連線 0 次；已納管＝照舊連；剛由納管流程本身納管成功的＝照舊試連一次。例子位址一律 10.99.x。
"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import manage_state  # noqa: E402

REAL_SSH_GATE = True  # 驗的就是共用判斷本身，不要被 conftest 打開

LOCAL = "10.99.50.1"
NEW, OLD, FRESH = "10.99.60.1", "10.99.60.2", "10.99.60.3"


@pytest.fixture
def calls(monkeypatch):
    got = []

    def _collect(host, *a, **k):
        got.append(("probe_collect", host))
        return True, None

    def _uname(host, *a, **k):
        got.append(("probe_uname", host))
        return "Linux"

    monkeypatch.setattr(manage_state, "probe_collect", _collect)
    monkeypatch.setattr(manage_state, "probe_uname", _uname)
    monkeypatch.setattr(manage_state, "local_ips", lambda: {"127.0.0.1", "localhost", LOCAL})
    monkeypatch.setattr(manage_state, "_local_runner", lambda timeout=10: (lambda ip, cmd: "collector"))
    return got


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _hw(conn, sn, ip, ok=None, host=None):
    # 作業系統欄不填：判平台會走到 uname 那一步（有沒有實問就看得出來）
    db.insert_hardware(conn, asset_serial=sn, ip=ip, collect_ok=ok, hostname=host or ("h" + sn),
                       environment="正式", asset_status="使用中")
    if ok == 1:
        conn.execute("UPDATE hardware SET collect_checked_at='2026-12-01 00:00:00' WHERE asset_serial=?", (sn,))
    conn.commit()


def _hosts(calls, kind):
    return [h for k, h in calls if k == kind]


# ---------------------------------------------------------------- 共用判斷
def test_共用判斷_未納管不可_已納管可_本機不可(conn, calls):
    _hw(conn, "N-1", NEW)
    _hw(conn, "O-1", OLD, ok=1)
    _hw(conn, "L-1", LOCAL, ok=1)
    assert manage_state.collect_login_allowed(conn, NEW) is False
    assert manage_state.collect_login_allowed(conn, OLD) is True
    assert manage_state.collect_login_allowed(conn, LOCAL) is False
    assert manage_state.collect_login_allowed(conn, "") is False
    assert calls == []


# ---------------------------------------------------------------- refresh_collect_status（排程／手動刷新／納管後）
def test_刷新試連_未納管零連線且不寫回_已納管照連(conn, calls):
    _hw(conn, "N-1", NEW)
    _hw(conn, "O-1", OLD, ok=1)
    out = manage_state.refresh_collect_status(conn)
    assert _hosts(calls, "probe_collect") == [OLD]
    assert _hosts(calls, "probe_uname") == [OLD]          # 已納管照舊可實問
    assert out["skipped_not_onboarded"] == 1 and out["checked"] == 1
    assert out["not_onboarded_note"] == manage_state.NOT_ONBOARDED_NOT_TRIED
    row = conn.execute("SELECT collect_ok, collect_checked_at FROM hardware WHERE asset_serial='N-1'").fetchone()
    assert row["collect_ok"] is None and row["collect_checked_at"] is None, "沒試就不寫回"


def test_刷新試連_剛納管成功的位址照舊試連一次(conn, calls):
    _hw(conn, "F-1", FRESH)
    manage_state.refresh_collect_status(conn, only_ip=FRESH)
    assert calls == []
    manage_state.refresh_collect_status(conn, only_ip=FRESH, trust_ips=(FRESH,))
    assert _hosts(calls, "probe_collect") == [FRESH]
    assert conn.execute("SELECT collect_ok FROM hardware WHERE asset_serial='F-1'").fetchone()[0] == 1


def test_刷新試連_本機不走SSH(conn, calls):
    _hw(conn, "L-1", LOCAL)
    out = manage_state.refresh_collect_status(conn)
    assert calls == [] and out["ok"] == 1


def test_刷新試連_多台歸屬不明_零連線(conn, calls):
    _hw(conn, "A-1", NEW, host="app61")
    _hw(conn, "B-1", NEW, host="app62")
    out = manage_state.refresh_collect_status(conn)
    assert calls == [] and out["skipped_not_onboarded"] == 2


# ---------------------------------------------------------------- 納管後刷新接上 trust_ips
def test_單台納管與批次納管_納管後刷新帶剛納管的位址(conn, calls, monkeypatch):
    import batch_onboard_service as bos
    import post_onboard

    seen = []
    monkeypatch.setattr(manage_state, "refresh_collect_status", lambda c, **k: seen.append(k) or {})
    monkeypatch.setattr(post_onboard, "run_exclusive", lambda *a, **k: None)
    _hw(conn, "F-1", FRESH)
    bos._post_onboard(conn, FRESH, by="t")
    assert seen and FRESH in tuple(seen[0].get("trust_ips") or ())
    src = (ROOT / "APP" / "asset-module" / "backend" / "routers" / "onboard.py").read_text(encoding="utf-8")
    assert "refresh_collect_status(conn, only_ip=body.ip, trust_ips=(body.ip,))" in src


# ---------------------------------------------------------------- 自動納管
def test_自動納管挑候選_判平台不實問未納管主機(conn, calls):
    import auto_onboard

    _hw(conn, "N-1", NEW)
    _hw(conn, "O-1", OLD, ok=1)
    auto_onboard._platform_of(conn, NEW)
    assert calls == []
    auto_onboard._platform_of(conn, OLD)
    assert _hosts(calls, "probe_uname") == [OLD]


def test_自動納管一輪_第一次刷新不連未納管_納管成功的那台第二次照舊試連(conn, calls, monkeypatch):
    import auto_onboard

    _hw(conn, "N-1", NEW)
    _hw(conn, "F-1", FRESH)
    monkeypatch.setattr(auto_onboard, "run_auto_onboard", lambda c, ip, **k: {
        "details": [{"ip": FRESH, "action": "onboarded"}, {"ip": NEW, "action": "failed"}]})
    monkeypatch.setattr(manage_state, "collect_facts_into_assets", lambda c, **k: {})
    monkeypatch.setattr(auto_onboard, "run_post_onboard", lambda c, d: [])
    auto_onboard.scheduled_cycle.__wrapped__(conn=conn)
    assert _hosts(calls, "probe_collect") == [FRESH]


# ---------------------------------------------------------------- 取得納管指令／貼指令輪詢
def test_貼指令輪詢_判平台不實問未納管主機(conn, calls, monkeypatch):
    import onboard_eligibility
    import paste_watch

    monkeypatch.setattr(onboard_eligibility, "_ptr_lookup", lambda ip: set())
    _hw(conn, "N-1", NEW)
    paste_watch._ensure(conn)
    conn.execute("INSERT INTO onboard_paste_pending (ip, platform, issued_at) VALUES (?,?,datetime('now','localtime'))",
                 (NEW, None))
    conn.commit()
    tried = []
    r = dict(conn.execute("SELECT * FROM onboard_paste_pending WHERE ip=?", (NEW,)).fetchone())
    paste_watch._try_one(conn, r, paste_watch._now(), lambda ip, acct: tried.append(ip) or (False, "Permission denied"),
                         lambda ip: False, lambda s: {}, lambda s, b: None, None)
    assert _hosts(calls, "probe_uname") == []
    assert tried == [NEW], "等待輪詢本身是納管流程的偵測（使用者決策 ONBOARD-FLOW1），照舊"


@pytest.fixture
def client(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        _hw(c, "N-1", NEW)
        _hw(c, "O-1", OLD, ok=1)
        c.close()

        def _get_db():
            cc = db.get_connection(p)
            try:
                yield cc
            finally:
                cc.close()

        api.app.dependency_overrides[api.get_db] = _get_db
        api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}
        try:
            yield TestClient(api.app, raise_server_exceptions=False)
        finally:
            api.app.dependency_overrides.pop(api.get_db, None)
            api.app.dependency_overrides.pop(api.require_auth, None)


def test_取得納管指令_判平台不實問未納管主機(client, calls, monkeypatch):
    import onboard_bundle
    import onboard_eligibility
    import onboard_engine
    import paste_watch

    monkeypatch.setattr(onboard_eligibility, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: "#!/bin/sh\n")
    monkeypatch.setattr(onboard_engine, "resolve_collector_ip", lambda conn: "10.99.0.1")
    plats = []

    def _issue(conn, ips, by, platform_of=None):
        plats.extend(platform_of(ip) for ip in ips)
        return []

    monkeypatch.setattr(paste_watch, "issue", _issue)
    client.post("/api/onboard/paste/issue", json={"ips": [NEW]})
    assert plats, "有走到判平台"
    assert calls == []


# ---------------------------------------------------------------- 批次健檢
def test_批次健檢_未納管不連_結果列寫未試登入_已納管照連(client, calls, monkeypatch):
    import health_probe

    probed = []

    def _batch(ips, platform_of=None, **k):
        probed.extend(ips)
        return [{"ip": ip, "platform": platform_of(ip), "reachable": True, "error": None, "unresolved": False,
                 "overall": "green", "notes": [], "not_probed": None, "complete": True,
                 "coverage": {"done": 1, "total": 1, "missing": [], "text": ""}} for ip in ips]

    monkeypatch.setattr(health_probe, "check_batch", _batch)
    r = client.post("/api/health-check/run", json={"ips": [NEW, OLD]})
    assert r.status_code == 200, r.text
    assert probed == [OLD]
    assert NEW not in _hosts(calls, "probe_uname")       # 已納管那台照舊可實問（改前就會問兩次，不在本單範圍）
    item = next(x for x in r.json()["items"] if x["ip"] == NEW)
    assert item["not_probed"] == manage_state.NOT_ONBOARDED_NOT_TRIED


# ---------------------------------------------------------------- 納管失敗診斷
def test_納管失敗診斷_未納管不實問uname_寫明未試(conn, calls):
    import _app_shared

    _hw(conn, "N-1", NEW)
    msg = _app_shared._collect_diagnosis(conn, NEW, "linux", None, 0, None)
    assert calls == [] and "未試" in msg
    _hw(conn, "O-1", OLD, ok=1)
    _app_shared._collect_diagnosis(conn, OLD, "linux", None, 0, None)
    assert OLD in _hosts(calls, "probe_uname")
