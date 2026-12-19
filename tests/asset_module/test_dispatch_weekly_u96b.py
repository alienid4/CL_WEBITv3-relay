"""W-U96b：每週自動範圍設定畫面的後端（設計第 6 節＋Antigravity 檢核裁定 R1～R12）。

每一條裁定至少一支測試；R1 的負向案例用真的試登入閘門（REAL_SSH_GATE），不吃 conftest 的預設放行。
例子位址一律 10.99.x。不對任何主機發探測：開跑一律用假的啟動函式。
"""
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly as dw  # noqa: E402
import quiet_window as qw  # noqa: E402
import scan_scope  # noqa: E402

REAL_SSH_GATE = True  # R1 驗的就是「跟收集同一支資格判定」，不要被 conftest 打開

SAT = datetime(2026, 10, 24, 22, 0)
NEXT_SAT = datetime(2026, 10, 31, 22, 0)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: False)
    yield c
    c.close()


def _hw(conn, sn, ip, ok=None, status="使用中", env="測試", host=None, os_="Red Hat Enterprise Linux 8",
        created="2025-01-01 00:00:00"):
    conn.execute("INSERT INTO hardware (asset_serial, ip, hostname, asset_status, created_at, collect_ok, os, "
                 "environment) VALUES (?,?,?,?,?,?,?,?)", (sn, ip, host or ("h" + sn.lower()), status, created, ok,
                                                            os_, env))
    conn.commit()


def _audit(conn, ip, at, ok=1, trig="manual"):
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, ok, created_at) "
                 "VALUES (?,?,?,?,?,?)", (ip, "linux", "root", trig, ok, at))
    conn.commit()


def _seg(conn, cidr, raw=None, excluded=1, location="", purpose="", lo=None, hi=None):
    conn.execute("INSERT INTO network_segment (cidr, raw_cidr, category, environment, scan_excluded, location, "
                 "purpose_desc, net_start, net_end) VALUES (?,?,?,?,?,?,?,?,?)",
                 (cidr, raw if raw is not None else cidr, "SERVER", "測試", excluded, location, purpose, lo, hi))
    conn.commit()


def _policy(conn, **kw):
    db.set_setting(conn, scan_scope.POLICY_KEY, json.dumps(kw))


def _result(conn, ip, alive):
    run = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, started_at, target_count) "
                       "VALUES ('manual','ok', datetime('now','localtime'), 1)").lastrowid
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, route, status) VALUES (?,?,?,?,?)",
                 (run, ip, alive, "agent", "needs_agent"))
    conn.commit()


def _weekly_run(conn, status="ok", finished=None, error=None, by="(每週排程)", raw=None):
    """一筆每週收集紀錄（triggered_by 照真的 run_dispatch 由每週排程開跑時寫的值）。"""
    finished = finished or qw.local_now().strftime("%Y-%m-%d %H:%M:%S")
    rid = conn.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, targets_raw, status, started_at, "
                       "finished_at, target_count, error) VALUES ('weekly', ?, ?, ?, ?, ?, 1, ?)",
                       (by, raw, status, finished, finished, error)).lastrowid
    conn.commit()
    return rid


def _save_auto(conn, **kw):
    envs = dw._envs(kw["auto_envs"]) if "auto_envs" in kw else dw.settings(conn)["auto_envs"]
    kw.setdefault("expected_count", dw.auto_range(conn, envs, kw.get("advice_managed"))["count"])
    return dw.save(conn, **kw)


class Starter:
    def __init__(self):
        self.calls = []

    def __call__(self, db_path, targets, **kw):
        self.calls.append((targets, kw))
        return {"started": True}


def _audits(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM collect_attempt_log WHERE kind='dispatch_weekly_setting' ORDER BY id")]


def _sum_ok(ar):
    return ar["registered"] == (ar["count"] + ar["env_filtered_out"] + ar["excluded_force"]
                                + ar["excluded_advice"] + ar["dead_skipped"])


def _advice_world(conn):
    """一般段 10.99.1.x 兩台；資安建議排除段 10.99.3.0/24 裡：M1 已納管、M2 沒納管、M3 已納管但一直不通。"""
    _hw(conn, "A1", "10.99.1.1")
    _hw(conn, "A2", "10.99.1.2")
    _hw(conn, "M1", "10.99.3.1", ok=1)
    _hw(conn, "M2", "10.99.3.2", ok=None)
    _hw(conn, "M3", "10.99.3.3", ok=1)
    _result(conn, "10.99.3.3", 0)
    _seg(conn, "10.99.3.0/24")


# ================================================================ R1 建議排除段內已納管的照收
def test_R1_開關預設關_位址清單跟改前逐筆相同(conn):
    _advice_world(conn)
    assert dw.settings(conn)["advice_managed"] is False
    ar = dw.auto_range(conn, count_managed=True)
    # 改前：建議排除段整段不收（逐筆、順序都一樣）
    assert ar["ips"] == ["10.99.1.1", "10.99.1.2"]
    assert ar["excluded_advice"] == 3 and ar["advice_managed_included"] == 0
    assert ar["advice_managed"] == 2, "試算時關著也要算出「如果打開會放回幾個」給畫面看"
    assert _sum_ok(ar)
    # F3：一般讀（沒要求）不算那個數字，送出的清單一樣
    plain = dw.auto_range(conn)
    assert plain["ips"] == ar["ips"] and plain["advice_managed"] is None
    assert plain["advice_managed_counted"] is False


def test_R1_開關開_只放回過資格判定的_一直不通的分開列(conn):
    _advice_world(conn)
    ar = dw.auto_range(conn, [], True)
    assert ar["ips"] == ["10.99.1.1", "10.99.1.2", "10.99.3.1"]
    assert (ar["advice_managed_included"], ar["advice_managed_sent"], ar["advice_managed_dead"]) == (2, 1, 1)
    assert ar["excluded_advice"] == 1 and ar["dead_skipped"] == 1
    assert _sum_ok(ar)


def test_W_INT_2122_已放回下鑽筆數等於漏斗數字_同一份計算(conn):
    _advice_world(conn)
    ar = dw.auto_range(conn, [], True)
    d = dw.detail(conn, "advice_managed_back", envs="", advice_managed=True)
    assert d["kind"] == "advice_managed_back" and d["available"] is True
    assert d["total"] == len(d["items"]) == ar["advice_managed_included"] == 2
    assert sorted(i["ip"] for i in d["items"]) == ["10.99.3.1", "10.99.3.3"]       # M1 送出、M3 一直不通；M2 沒納管不在
    assert {i["why"] for i in d["items"]} == {"已放回"}
    # 送出＋一直不通＝已放回（漏斗口徑）
    assert ar["advice_managed_sent"] + ar["advice_managed_dead"] == d["total"]


def test_W_INT_2122_開關關著_已放回下鑽是空的_數字也是0(conn):
    _advice_world(conn)
    ar = dw.auto_range(conn, [], False)
    d = dw.detail(conn, "advice_managed_back", envs="", advice_managed=False)
    assert ar["advice_managed_included"] == 0 and d["total"] == 0 and d["items"] == []
    assert dw.detail(conn, "advice_managed", envs="", advice_managed=False)["total"] == 2   # 既有「已納管共」下鑽不變


def test_R1_已撤銷納管的不放回(conn):
    _hw(conn, "M1", "10.99.3.1", ok=1)
    _seg(conn, "10.99.3.0/24")
    _audit(conn, "10.99.3.1", "2026-01-01 00:00:00", trig="revoke")
    assert dw.auto_range(conn, [], True)["ips"] == []


def test_R1_位址換機_舊機退役_新機沒納管_不放回(conn):
    _hw(conn, "OLD", "10.99.3.1", ok=1, status="報廢", host="old1")
    _hw(conn, "NEW", "10.99.3.1", ok=None, host="new1", created="2026-11-01 00:00:00")
    _seg(conn, "10.99.3.0/24")
    assert dw.auto_range(conn, [], True)["ips"] == []


def test_R1_VMware歷史_不放回(conn):
    _hw(conn, "ESX", "10.99.3.1", ok=1, status="報廢", host="esx1", os_="VMware ESXi 8.0")
    _hw(conn, "NEW", "10.99.3.1", ok=1, host="esx1")
    _seg(conn, "10.99.3.0/24")
    assert dw.managed_eligible(conn, "10.99.3.1") is False
    assert dw.auto_range(conn, [], True)["ips"] == []


def test_R1_多台歸屬不明_不放回(conn):
    _hw(conn, "X1", "10.99.3.1", ok=1, host="app11")
    _hw(conn, "X2", "10.99.3.1", ok=1, host="app12")
    _seg(conn, "10.99.3.0/24")
    assert cd.multi_active_owner(conn, "10.99.3.1")
    assert dw.auto_range(conn, [], True)["ips"] == []


def test_R1_強制排除段的已納管_開關開也不放(conn):
    _hw(conn, "M1", "10.99.2.1", ok=1)
    _policy(conn, force_out=["10.99.2.0/24"])
    ar = dw.auto_range(conn, [], True)
    assert ar["ips"] == [] and ar["excluded_force"] == 1 and ar["advice_managed_included"] == 0


def test_R1_Windows用win_onboard判定(conn, monkeypatch):
    import win_onboard

    _hw(conn, "W1", "10.99.3.1", ok=None, os_="Microsoft Windows Server 2019")
    _seg(conn, "10.99.3.0/24")
    assert dw.auto_range(conn, [], True)["ips"] == []
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda c, ip, *a, **k: ip == "10.99.3.1")
    assert dw.auto_range(conn, [], True)["ips"] == ["10.99.3.1"]


def test_R1_查表出錯_開關開往上拋_到點拒跑留紀錄_不當空集合(conn, monkeypatch):
    _advice_world(conn)
    _save_auto(conn, source="auto")
    db.set_setting(conn, "dispatch_weekly_auto_advice_managed", "1")

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(cd, "_ssh_onboarded", boom)
    with pytest.raises(sqlite3.OperationalError):
        dw.auto_range(conn, [], True)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert "database is locked" in dw.status(conn)["last_refusal"]["reason"]


def test_R1_查表出錯_開關關_範圍不受影響_只標錯誤(conn, monkeypatch):
    _advice_world(conn)

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(cd, "_ssh_onboarded", boom)
    ar = dw.auto_range(conn, [], False, count_managed=True)
    assert ar["ips"] == ["10.99.1.1", "10.99.1.2"]
    assert ar["advice_managed"] is None and "locked" in ar["advice_managed_error"]


def test_R1_髒值當關(conn):
    _advice_world(conn)
    db.set_setting(conn, "dispatch_weekly_auto_advice_managed", "yes")
    assert dw.settings(conn)["advice_managed"] is False
    assert dw.auto_range(conn)["ips"] == ["10.99.1.1", "10.99.1.2"]


# ================================================================ R2 重設基準要帶試算數字
def test_R2_切自動_沒帶或帶錯數字擋下_帶對才存(conn):
    _hw(conn, "A1", "10.99.1.1")
    with pytest.raises(ValueError, match="試算"):
        dw.save(conn, source="auto")
    with pytest.raises(ValueError, match="不一致"):
        dw.save(conn, source="auto", expected_count=7)
    assert dw.settings(conn)["source"] == "manual", "擋下就什麼都不存"
    s = dw.save(conn, source="auto", expected_count=1)
    assert s["source"] == "auto" and s["auto_baseline"] == 1 and s["baseline_has_snapshot"]


def test_R2_改開關也要帶數字_只改時間煞車節奏不用(conn):
    _advice_world(conn)
    _save_auto(conn, source="auto")
    with pytest.raises(ValueError, match="試算"):
        dw.save(conn, advice_managed=True)
    dw.save(conn, advice_managed=True, expected_count=3)
    assert dw.status(conn)["auto_baseline"] == 3
    dw.save(conn, time="23:00", surge_pct=30, auto_gap_seconds=200)     # 不重設基準：不用帶
    assert dw.status(conn)["auto_baseline"] == 3


def test_R2_有未確認的暴增_不可以靠改設定洗掉煞車(conn):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}", env="測試")
    _hw(conn, "P1", "10.99.7.1", env="正式")
    _save_auto(conn, source="auto")                                    # 基準 11
    for i in range(10, 20):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}", env="測試")            # 21：暴增
    assert any(b["kind"] == "surge" for b in dw.status(conn)["pre_check"]["blockers"])
    with pytest.raises(ValueError, match="未確認的暴增"):
        _save_auto(conn, auto_envs="正式")                             # 改環境想把數字變小來洗基準
    with pytest.raises(ValueError, match="未確認的暴增"):
        _save_auto(conn, advice_managed=True)
    assert dw.status(conn)["auto_baseline"] == 11


def test_R2_試算後資料變動再存檔_擋下(conn):
    _hw(conn, "A1", "10.99.1.1")
    preview = dw.status(conn, envs="")["auto"]["count"]
    _hw(conn, "A2", "10.99.1.2")                                     # 試算後多登記一台
    with pytest.raises(ValueError, match="不一致"):
        dw.save(conn, source="auto", expected_count=preview)


# ================================================================ R3 排除段解析不出
def test_R3_強制排除段解析不出_永遠拒跑_不能確認放行(conn):
    _hw(conn, "A1", "10.99.1.1")
    _policy(conn, force_out=["10.99.x.0/24"])
    _save_auto(conn, source="auto")
    pc = dw.status(conn)["pre_check"]
    assert [b["kind"] for b in pc["blockers"]] == ["unparsed_force"]
    with pytest.raises(ValueError, match="沒有解析不出的建議排除段"):
        dw.save(conn, accept_unparsed_fingerprint="whatever")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert dw.status(conn)["last_refusal"]["kind"] == "unparsed"


def test_R3_建議排除段解析不出_確認清單後才跑_清單變了要重確認(conn):
    _hw(conn, "A1", "10.99.1.1")
    _seg(conn, None, raw="10.99.4.0/24、10.99.5.0/24", location="甲機房", purpose="測試段")
    _save_auto(conn, source="auto")
    blk = dw.status(conn)["pre_check"]["blockers"]
    assert [b["kind"] for b in blk] == ["unparsed_advice"]
    fp = blk[0]["fingerprint"]
    with pytest.raises(ValueError, match="已經變了"):
        dw.save(conn, accept_unparsed_fingerprint="0" * 64)
    s = dw.save(conn, accept_unparsed_fingerprint=fp, by="amy")
    assert s["pre_check"]["ok"] is True and s["unparsed_ack"]["fingerprint"] == fp
    last = _audits(conn)[-1]
    assert "10.99.4.0/24、10.99.5.0/24" in last["message"], "操作紀錄留被確認的原文"
    # 同原文再新增一列壞的：指紋要變（不去重），要重新確認
    _seg(conn, None, raw="10.99.4.0/24、10.99.5.0/24", location="甲機房", purpose="測試段")
    blk = dw.status(conn)["pre_check"]["blockers"]
    assert blk and blk[0]["kind"] == "unparsed_advice" and blk[0]["changed"] is True
    assert blk[0]["fingerprint"] != fp


def test_R3_指紋每筆先去前後空白(conn):
    a = [{"kind": "advice", "raw": " 10.99.4.0/24 ", "location": "甲 ", "purpose": " 用途"}]
    b = [{"kind": "advice", "raw": "10.99.4.0/24", "location": "甲", "purpose": "用途"}]
    assert dw.unparsed_fingerprint(a) == dw.unparsed_fingerprint(b) != ""
    assert dw.unparsed_fingerprint(a + b) != dw.unparsed_fingerprint(b), "重複筆數要保留"
    assert dw.unparsed_fingerprint([{"kind": "force", "raw": "x"}]) == "", "強制排除不進指紋（不能確認）"


# ================================================================ R4 延後、過期、跑完才結案、確認只清自己那一項
def test_R4_延後讀待補跑標記(conn):
    _hw(conn, "A1", "10.99.1.1")
    assert dw.status(conn)["deferred"] is False
    qw.pending_mark(conn, dw.ENTRY, "測試：盤中延後")
    assert dw.status(conn)["deferred"] is True


def test_R4_最近一次真正跑完超過天數_列進要你處理_天數可改(conn):
    dw.save(conn, targets="10.99.9.0/30")
    # 測試時鐘固定（tests/conftest.py），不用真實時間
    old = (qw.local_now() - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
    _weekly_run(conn, "ok", finished=old)
    _weekly_run(conn, "failed", error="拒跑")                         # 拒跑列不算「跑完」
    s = dw.status(conn)
    assert s["overdue_days"] == 8 and s["overdue"] is True and s["state"] == "過期"
    assert s["last_success"]["finished_at"] == old
    assert any(t["kind"] == "overdue" for t in s["todo"])
    s = dw.save(conn, overdue_days=15)
    assert s["overdue"] is False and not any(t["kind"] == "overdue" for t in s["todo"])
    with pytest.raises(ValueError):
        dw.save(conn, overdue_days=0)


def test_R4_確認暴增只清暴增_確認清單只清清單(conn):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _seg(conn, None, raw="壞的一格")
    _save_auto(conn, source="auto")
    fp0 = dw.status(conn)["pre_check"]["blockers"][0]["fingerprint"]
    dw.save(conn, accept_unparsed_fingerprint=fp0)
    for i in range(10, 20):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _seg(conn, None, raw="又一格壞的")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False
    ref = dw.status(conn)["last_refusal"]
    assert sorted(b["kind"] for b in ref["blockers"]) == ["surge", "unparsed_advice"], "預檢一次回全部，不短路"
    s = dw.save(conn, accept_surge=True, accept_surge_count=20)
    assert [b["kind"] for b in s["last_refusal"]["blockers"]] == ["unparsed_advice"]
    assert [b["kind"] for b in s["pre_check"]["blockers"]] == ["unparsed_advice"]
    fp = s["pre_check"]["blockers"][0]["fingerprint"]
    s = dw.save(conn, accept_unparsed_fingerprint=fp)
    assert s["last_refusal"]["blockers"] == [] and s["last_refusal"]["reason"], "拒跑紀錄留到真的跑完"
    assert s["pre_check"]["ok"] is True


def test_R4_開跑後失敗_記失敗_盤中暫停待補跑_記延後不記失敗(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    assert dw.status(conn)["inflight"] is not None
    _weekly_run(conn, "stopped", error="盤中靜默暫停，待補跑")
    qw.pending_mark(conn, dw.ENTRY, "盤中暫停")
    assert dw.settle(conn) == "deferred" and dw.status(conn)["last_refusal"] is None
    qw.pending_finish(conn, dw.ENTRY, True, detail="測試清掉")
    assert dw.settle(conn) == "failed"
    s = dw.status(conn)
    ref = s["last_refusal"]
    assert ref["kind"] == "failed" and "沒有跑完" in ref["reason"]
    assert [t["kind"] for t in s["todo"] if t["kind"] == "last_refused"] == ["last_refused"], "上次沒跑要列進要你處理"
    assert dw.status(conn)["inflight"] is None


# ================================================================ R5 清單與試算只限管理員＋大量讀取稽核
def _client(tmp_path, monkeypatch, role):
    import api
    from fastapi.testclient import TestClient

    p = tmp_path / "api.db"
    db.init_db(p)
    c = db.get_connection(p)
    for i in range(3):
        _hw(c, f"N{i}", f"10.99.6.{i + 1}")
    c.close()

    def _get_db():
        cn = db.get_connection(p)
        try:
            yield cn
        finally:
            cn.close()

    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": role}
    return api, TestClient(api.app, raise_server_exceptions=False), p


def _cleanup(api):
    api.app.dependency_overrides.pop(api.get_db, None)
    api.app.dependency_overrides.pop(api.require_auth, None)


@pytest.mark.parametrize("q", ["detail=sent", "envs=", "advice_managed=1", "detail=find&ip=10.99.6.1"])
def test_R5_非管理員帶清單或試算參數_403(tmp_path, monkeypatch, q):
    import auth

    monkeypatch.setattr(auth, "is_admin", lambda s: False)
    api, client, _ = _client(tmp_path, monkeypatch, "viewer")
    try:
        assert client.get(f"/api/collect/dispatch/weekly?{q}").status_code == 403
        assert client.get("/api/collect/dispatch/weekly").status_code == 200, "一般讀狀態照舊"
    finally:
        _cleanup(api)


def test_R5_管理員下鑽_回清單並寫大量讀取稽核(tmp_path, monkeypatch):
    import auth

    monkeypatch.setattr(auth, "is_admin", lambda s: True)
    api, client, p = _client(tmp_path, monkeypatch, "admin")
    try:
        r = client.get("/api/collect/dispatch/weekly?detail=sent&envs=")
        assert r.status_code == 200 and r.json()["total"] == 3
        assert [x["ip"] for x in r.json()["items"]] == ["10.99.6.1", "10.99.6.2", "10.99.6.3"]
        r = client.get("/api/collect/dispatch/weekly?detail=find&ip=10.99.6.2")
        assert r.status_code == 200 and r.json()["hits"][0]["kind"] == "sent"
        assert client.get("/api/collect/dispatch/weekly?detail=nope").status_code == 400
        c = db.get_connection(p)
        rows = [dict(x) for x in c.execute("SELECT * FROM export_log WHERE path='/api/collect/dispatch/weekly'")]
        c.close()
        assert len(rows) == 2 and rows[0]["row_count"] == 3 and "detail=sent" in rows[0]["filter_summary"]
    finally:
        _cleanup(api)


def test_R5_稽核寫不進去就不回清單(tmp_path, monkeypatch):
    import access_control
    import auth

    monkeypatch.setattr(auth, "is_admin", lambda s: True)

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(access_control, "log_export", boom)
    api, client, _ = _client(tmp_path, monkeypatch, "admin")
    try:
        r = client.get("/api/collect/dispatch/weekly?detail=sent")
        assert r.status_code == 500 and "items" not in r.text
    finally:
        _cleanup(api)


# ================================================================ R6 基準快照
def test_R6_確認視窗的多出來少掉由快照算_沒快照照實說(conn):
    for i in range(3):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    assert dw.status(conn)["auto_baseline_at"]
    conn.execute("UPDATE hardware SET asset_status='報廢' WHERE asset_serial='N0'")
    conn.commit()
    _hw(conn, "N9", "10.99.6.9")
    add = dw.detail(conn, "surge_added")
    rem = dw.detail(conn, "surge_removed")
    assert [x["ip"] for x in add["items"]] == ["10.99.6.9"] and [x["ip"] for x in rem["items"]] == ["10.99.6.1"]
    db.set_setting(conn, "dispatch_weekly_auto_baseline_ips", "")       # 舊基準（升級前記的）沒有快照
    out = dw.detail(conn, "surge_added")
    assert out["available"] is False and out["note"] == "上次沒有清單可比"


# ================================================================ R7 確認要單獨送
def test_R7_確認與改設定混送_400(conn):
    _hw(conn, "A1", "10.99.1.1")
    with pytest.raises(ValueError, match="單獨送"):
        dw.save(conn, accept_surge=True, accept_surge_count=1, enabled=True)
    with pytest.raises(ValueError, match="分開送"):
        dw.save(conn, accept_surge=True, accept_surge_count=1, accept_unparsed_fingerprint="x")
    with pytest.raises(ValueError, match="單獨送"):
        dw.save(conn, accept_unparsed_fingerprint="x", time="23:00")


def test_R7_API混送回400(tmp_path, monkeypatch):
    api, client, _ = _client(tmp_path, monkeypatch, "admin")
    try:
        r = client.put("/api/collect/dispatch/weekly",
                       json={"accept_surge": True, "accept_surge_count": 3, "surge_pct": 50})
        assert r.status_code == 400 and "單獨送" in r.json()["detail"]
    finally:
        _cleanup(api)


# ================================================================ R8 envs 省略與空字串、預檢只看已存
def test_R8_envs省略用已存_空字串是全部_預檢只看已存(conn):
    _hw(conn, "A1", "10.99.1.1", env="測試")
    _hw(conn, "P1", "10.99.7.1", env="正式")
    _save_auto(conn, source="auto", auto_envs="正式")
    assert dw.status(conn)["auto"]["count"] == 1
    s = dw.status(conn, envs="")
    assert s["auto"]["count"] == 2 and s["auto"]["envs"] == [] and s["preview"] is True
    assert s["preview_surge"] is not None, "試算的暴增另給"
    assert s["pre_check"]["ok"] is True, "預檢只看已存設定"


# ================================================================ R10 盤中時段、欄位名一致
def test_R10_每週時間設在平日盤中_存檔擋下_週末不擋(conn):
    with pytest.raises(ValueError, match="盤中"):
        dw.save(conn, weekday=2, time="10:00")
    dw.save(conn, weekday=5, time="10:00")                            # 週六盤中時段不算
    assert dw.settings(conn)["time"] == "10:00"


def test_R10_已存的值落在盤中_不自動改_標出來_改別的欄位照存(conn):
    db.set_setting(conn, "dispatch_weekly_weekday", "1")
    db.set_setting(conn, "dispatch_weekly_time", "09:30")
    s = dw.status(conn)
    assert s["time_in_market"] is True and s["time"] == "09:30"
    assert any(t["kind"] == "in_market" for t in s["todo"])
    dw.save(conn, surge_pct=30)                                        # 時間沒動：不擋
    assert dw.settings(conn)["time"] == "09:30"


def test_R10_GET與PUT欄位名一致(conn):
    s = dw.status(conn)
    for f in ("advice_managed", "overdue_days", "surge_pct", "surge_abs", "auto_batch_size",
              "auto_gap_seconds", "auto_workers", "auto_envs", "source"):
        assert f in s
        assert f in dw.save.__code__.co_varnames
    assert s["num_defaults"]["overdue_days"] == 8


# ================================================================ R11 舊紀錄相容
def test_R11_舊拒跑紀錄沒有kind_延後開頭判延後(conn):
    db.set_setting(conn, "dispatch_weekly_last_refusal", json.dumps(
        {"at": "2026-10-24 22:00:00", "reason": "延後：開跑當下進入盤中靜默時段", "count": 3, "source": "manual"}))
    assert dw.status(conn)["last_refusal"]["kind"] == "deferred"
    db.set_setting(conn, "dispatch_weekly_last_refusal", "純文字的舊紀錄")
    r = dw.status(conn)["last_refusal"]
    assert r["reason"] == "純文字的舊紀錄" and r["kind"] == "refused"


def test_R11_開關開著_負向案例_全部不放回(conn):
    """開關打開時的負向案例一次走一遍：撤銷、換機、VMware、多台、強制排除，一個都不能放回。"""
    _hw(conn, "R1", "10.99.3.1", ok=1)
    _audit(conn, "10.99.3.1", "2026-01-01 00:00:00", trig="revoke")
    _hw(conn, "OLD", "10.99.3.2", ok=1, status="報廢", host="old2")
    _hw(conn, "NEW", "10.99.3.2", ok=None, host="new2", created="2026-11-01 00:00:00")
    _hw(conn, "ESX", "10.99.3.3", ok=1, status="報廢", host="esx3", os_="VMware ESXi 8.0")
    _hw(conn, "ESN", "10.99.3.3", ok=1, host="esx3")
    _hw(conn, "X1", "10.99.3.4", ok=1, host="app11")
    _hw(conn, "X2", "10.99.3.4", ok=1, host="app12")
    _hw(conn, "F1", "10.99.2.1", ok=1)
    _seg(conn, "10.99.3.0/24")
    _policy(conn, force_out=["10.99.2.0/24"])
    ar = dw.auto_range(conn, [], True)
    assert ar["ips"] == [] and ar["advice_managed_included"] == 0
    assert _sum_ok(ar)


# ================================================================ verify_numbers 新不變式
def test_核對程式_每週漏斗不變式全綠(conn):
    import verify_numbers as vn

    _advice_world(conn)
    _hw(conn, "P1", "10.99.7.1", env="正式")
    _policy(conn, force_out=["10.99.7.0/24"])
    before = vn.FAILS
    start = len(vn.RESULTS)
    vn.check_dispatch_weekly_funnel(conn)
    mine = vn.RESULTS[start:]
    assert len(mine) >= 15 and vn.FAILS == before, [r for r in mine if not r["ok"]]


# ================================================================ 6.1 狀態用語
def test_狀態用語_停用_待設定_沒收到_正常(conn):
    assert dw.status(conn)["state"] == "待設定"
    dw.save(conn, targets="10.99.9.0/30")
    assert dw.status(conn)["state"] == "沒收到"
    _weekly_run(conn, "ok")
    assert dw.status(conn)["state"] == "正常"
    dw.save(conn, enabled=False)
    assert dw.status(conn)["state"] == "已停用" and dw.status(conn)["todo"] == []


# ================================================================ W-U96b-F1 獨立審查退回＋補強
def _surge_world(conn):
    """自動範圍 10 個當基準，再多登記 10 個 → 現在 20 個（多 100%，超過預設門檻）：只在預檢算得出、還沒被拒跑過。"""
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    for i in range(10, 20):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    assert dw.status(conn)["auto_baseline"] == 10
    assert any(b["kind"] == "surge" for b in dw.status(conn)["pre_check"]["blockers"])
    assert dw.status(conn)["last_refusal"] is None


def test_F1_自動切手動再切回自動_暴增未確認_擋下_確認後才可切(conn):
    _surge_world(conn)
    s = dw.save(conn, source="manual", targets="10.99.9.0/30", by="amy")      # 切手動本身允許
    assert s["source"] == "manual" and s["surge_hold"] and s["surge_hold"]["count"] == 20
    assert [t["action"] for t in s["todo"] if t["kind"] == "surge"] == ["surge"], "6.1 要有確認按鈕"
    with pytest.raises(ValueError, match="未確認的暴增"):
        dw.save(conn, source="auto", expected_count=20)                        # 帶正確數字也不行
    assert dw.settings(conn)["source"] == "manual" and dw.status(conn)["auto_baseline"] == 10
    # 手動期間不因殘留的暴增拒跑手動範圍
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is True and st.calls[0][0] == "10.99.9.0/30"
    # 確認暴增後可切
    s = dw.save(conn, accept_surge=True, accept_surge_count=20, by="amy")
    assert s["surge_hold"] is None and not [t for t in s["todo"] if t["kind"] == "surge"]
    s = dw.save(conn, source="auto", expected_count=20)
    assert s["source"] == "auto" and s["auto_baseline"] == 20


def test_F1_拒跑留下的暴增_切手動後手動跑完也洗不掉(conn):
    _surge_world(conn)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False                            # 自動：暴增拒跑
    assert dw.status(conn)["last_refusal"]["kind"] == "surge"
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    # 手動那一輪真的跑完 → 拒跑紀錄結案（暴增阻擋項跟著不見）；保留紀錄還在
    dw._finish_success(conn, {"at": "2099-01-01 00:00:00", "source": "manual", "count": 2})
    assert dw.status(conn)["last_refusal"] is None
    with pytest.raises(ValueError, match="未確認的暴增"):
        dw.save(conn, source="auto", expected_count=20)


def test_F1_沒暴增_來回切照舊可以(conn):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    s = dw.save(conn, source="manual", targets="10.99.9.0/30")
    assert s["surge_hold"] is None
    s = dw.save(conn, source="auto", expected_count=10)
    assert s["source"] == "auto" and s["auto_baseline"] == 10


def test_F1_保留紀錄是髒值_當作有暴增_關著也有確認按鈕(conn):
    for i in range(3):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    db.set_setting(conn, dw.HOLD_KEY, "不是 JSON")
    dw.save(conn, enabled=False)
    with pytest.raises(ValueError, match="未確認的暴增"):
        dw.save(conn, source="auto", expected_count=3)
    s = dw.status(conn)
    assert [t["action"] for t in s["todo"]] == ["surge"], "關著也要能確認，不然永遠切不回自動"
    dw.save(conn, accept_surge=True, accept_surge_count=3)
    assert dw.save(conn, source="auto", expected_count=3)["source"] == "auto"


# ---------------------------------------------------------------- F2 暴增未確認時不准改門檻
def test_F2_暴增未確認_改門檻擋下_確認後可改(conn):
    _surge_world(conn)
    with pytest.raises(ValueError, match="先到 6.1"):
        dw.save(conn, surge_pct=200)
    with pytest.raises(ValueError, match="先到 6.1"):
        dw.save(conn, surge_abs=1000)
    assert (dw.settings(conn)["surge_pct"], dw.settings(conn)["surge_abs"]) == (20, 500)
    dw.save(conn, time="23:00")                                               # 別的欄位照改
    dw.save(conn, accept_surge=True, accept_surge_count=20)
    assert dw.save(conn, surge_pct=200)["surge_pct"] == 200


def test_F2_切手動保留的暴增_改門檻也擋(conn):
    _surge_world(conn)
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    with pytest.raises(ValueError, match="先到 6.1"):
        dw.save(conn, surge_pct=200)


def test_F2_沒暴增_改門檻照舊可以(conn):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    s = dw.save(conn, surge_pct=30, surge_abs=100)
    assert (s["surge_pct"], s["surge_abs"]) == (30, 100)


# ---------------------------------------------------------------- F3 開關關著時一般讀狀態不算「其中已納管」
def test_F3_開關關_一般讀狀態與到點預檢不做資格判定_試算與下鑽才算(conn, monkeypatch):
    _advice_world(conn)
    _save_auto(conn, source="auto")
    calls = []
    real = dw.managed_eligible
    monkeypatch.setattr(dw, "managed_eligible", lambda c, ip: calls.append(ip) or real(c, ip))
    s = dw.status(conn)
    assert calls == [] and s["auto"]["advice_managed"] is None and s["auto"]["advice_managed_counted"] is False
    assert dw.pre_check(conn)["ok"] is True and calls == []
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is True and calls == []
    assert st.calls[0][0] == "10.99.1.1\n10.99.1.2", "送出的清單跟改前逐筆相同"
    assert dw.status(conn, envs="")["auto"]["advice_managed"] == 2 and calls       # 試算才算
    calls.clear()
    assert dw.detail(conn, "advice_managed")["total"] == 2 and calls                # 下鑽才算


# ---------------------------------------------------------------- F5 三種改壞會紅
def test_F5_跑完要清進行中_再看一次不重複結案(conn):
    dw.save(conn, targets="10.99.9.0/30")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is True
    assert dw.status(conn)["inflight"] is not None
    _weekly_run(conn, "ok")
    assert dw.settle(conn) == "ok"
    assert dw.status(conn)["inflight"] is None and db.get_setting(conn, "dispatch_weekly_inflight") in ("", None)
    assert dw.settle(conn) is None


def test_F5_靜默設定壞掉_當作盤中_週末時間也擋(conn):
    db.set_setting(conn, qw.KEY_START, "壞掉")
    assert qw.get_config(conn)["broken"] is True
    assert dw.slot_in_market(conn, 5, "23:00") is True, "設定壞掉判不出來＝當作盤中（fail-closed）"
    with pytest.raises(ValueError, match="盤中"):
        dw.save(conn, time="23:00")                                           # 週六 23:00 照理不是盤中
    assert dw.settings(conn)["time"] == "22:00"
    assert dw.status(conn)["time_in_market"] is True


def test_F5_勾選的Windows但有VMware歷史_不放回(conn, monkeypatch):
    import win_onboard

    _hw(conn, "ESX", "10.99.3.1", ok=1, status="報廢", host="w1", os_="VMware ESXi 8.0")
    _hw(conn, "W1", "10.99.3.1", ok=None, host="w1", os_="Microsoft Windows Server 2019")
    _seg(conn, "10.99.3.0/24")
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda c, ip, *a, **k: True)     # 已勾選
    assert cd._vmware_history(conn, "10.99.3.1")
    assert dw.managed_eligible(conn, "10.99.3.1") is False
    ar = dw.auto_range(conn, [], True)
    assert ar["ips"] == [] and ar["advice_managed_included"] == 0


# ---------------------------------------------------------------- F6 結案認開跑那一輪
def test_F6_開跑後跑完前插進別的紀錄_結案的是開跑那一輪(conn):
    dw.save(conn, targets="10.99.9.0/30")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is True
    mine = _weekly_run(conn, "running")                                       # 這一輪開跑建出來的那一列
    _weekly_run(conn, "failed", error="別的拒跑", raw="每週整片收集未執行（來源：手動）")
    _weekly_run(conn, "ok", by="(每週排程補跑)")
    assert dw.settle(conn) == "waiting", "還在跑：不可以拿後來插進來的紀錄結案"
    assert dw.status(conn)["inflight"] is not None and dw.status(conn)["last_refusal"] is None
    conn.execute("UPDATE collect_dispatch_run SET status='ok', finished_at=started_at WHERE id=?", (mine,))
    conn.commit()
    assert dw.settle(conn) == "ok" and dw.status(conn)["inflight"] is None


def test_F6_開跑那一輪失敗_後面插進成功的紀錄_照記失敗(conn):
    dw.save(conn, targets="10.99.9.0/30")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is True
    _weekly_run(conn, "failed", error="連線中斷")
    _weekly_run(conn, "ok", by="(每週排程補跑)")
    assert dw.settle(conn) == "failed"
    assert dw.status(conn)["last_refusal"]["kind"] == "failed"


# ---------------------------------------------------------------- F7 暴增還沒確認時補跑，預檢重算再拒跑
def test_F7_暴增未確認時補跑_重算後再拒跑_不開跑(conn, monkeypatch):
    _surge_world(conn)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    qw.pending_mark(conn, dw.ENTRY, "測試：盤中延後待補跑")
    ran = []
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: ran.append(a) or {})
    assert dw.run_catchup(conn) is True
    assert ran == [], "暴增沒確認：補跑也不可以開跑"
    ref = dw.status(conn)["last_refusal"]
    assert ref["kind"] == "surge" and any(b["kind"] == "surge" for b in ref["blockers"])
    assert dw.status(conn)["auto_baseline"] == 10


# ================================================================ W-AGY-WK：補跑拒跑後 settle 不可蓋掉拒跑紀錄
def _paused_then_surge(conn, monkeypatch):
    """正點開跑（沒暴增）→ 那一輪被盤中暫停、留待補跑 → 期間多登記 10 台變暴增 → 窗外補跑被暴增拒跑
    → 補跑結束（補跑 tick 把待補跑清掉）。回補跑呼叫 run_dispatch 的紀錄。"""
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is True
    _weekly_run(conn, "stopped", error="盤中靜默暫停，待補跑")
    qw.pending_mark(conn, dw.ENTRY, "盤中暫停")
    assert dw.settle(conn) == "deferred"
    for i in range(10, 20):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    ran = []
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: ran.append(a) or {})
    assert dw.run_catchup(conn) is True
    qw.pending_finish(conn, dw.ENTRY, True, detail="補跑結束（拒跑）")
    return ran


def test_AGY_補跑被暴增拒跑後_下一分鐘settle不蓋掉拒跑紀錄(conn, monkeypatch):
    ran = _paused_then_surge(conn, monkeypatch)
    assert ran == []
    dw.settle(conn)                                                           # 下一分鐘 tick 先跑的那一步
    ref = dw.status(conn)["last_refusal"]
    assert ref["kind"] == "surge" and any(b["kind"] == "surge" for b in ref["blockers"]), ref
    assert dw._refusal_has_surge(conn)
    assert dw.status(conn)["inflight"] is None


def test_AGY_守住一_暴增沒確認前下一次不放行(conn, monkeypatch):
    _paused_then_surge(conn, monkeypatch)
    dw.settle(conn)
    st = Starter()
    assert dw.tick(conn, NEXT_SAT, starter=st) is False and st.calls == [], "暴增沒確認：下一週不可以開跑"
    assert dw.status(conn)["auto_baseline"] == 10


def test_AGY_守住二_要你處理顯示暴增_不是泛稱失敗(conn, monkeypatch):
    _paused_then_surge(conn, monkeypatch)
    dw.settle(conn)
    kinds = [t["kind"] for t in dw.status(conn)["todo"]]
    assert "surge" in kinds and "last_refused" not in kinds, kinds


def test_AGY_補跑時已停用_也清進行中_不記成失敗(conn, monkeypatch):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    assert dw.tick(conn, SAT, starter=Starter()) is True
    _weekly_run(conn, "stopped", error="盤中靜默暫停，待補跑")
    qw.pending_mark(conn, dw.ENTRY, "盤中暫停")
    dw.save(conn, enabled=False)
    assert dw.run_catchup(conn) is True
    qw.pending_finish(conn, dw.ENTRY, True, detail="已停用")
    assert dw.settle(conn) is None and dw.status(conn)["last_refusal"] is None
