"""W-U96a-R1：獨立審查退回的每週整片收集項目（M1、M2、P1、P4、P5、P6、L4、L5、L6、L7、IPv6）。

原則：寧可少連，不可多連；升級後不設定任何東西，會被連線、被試登入的主機集合不可以變大。
"""
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly as dw  # noqa: E402
import scan_scope  # noqa: E402

SAT = datetime(2026, 10, 24, 22, 0)


def _save_auto(conn, **kw):
    """W-U96b R2：會重設基準的存檔要帶畫面試算看到的數字——測試用當下重算的數字代替畫面。"""
    envs = dw._envs(kw["auto_envs"]) if "auto_envs" in kw else dw.settings(conn)["auto_envs"]
    kw.setdefault("expected_count", dw.auto_range(conn, envs, kw.get("advice_managed"))["count"])
    return dw.save(conn, **kw)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: False)
    yield c
    c.close()


def _reg(conn, sn, ip, env="測試", status="使用中"):
    db.insert_hardware(conn, asset_serial=sn, ip=ip, hostname=f"h-{sn}", environment=env, asset_status=status)


def _seg(conn, cidr, excluded=0):
    conn.execute("INSERT INTO network_segment (cidr, raw_cidr, category, environment, scan_excluded) "
                 "VALUES (?,?,?,?,?)", (cidr, cidr, "SERVER", "測試", excluded))
    conn.commit()


class Starter:
    def __init__(self):
        self.calls = []

    def __call__(self, db_path, targets, **kw):
        self.calls.append((targets, kw))
        return {"started": True}


def _runs(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM collect_dispatch_run WHERE trigger='weekly' ORDER BY id")]


def _audits(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM collect_attempt_log WHERE kind='dispatch_weekly_setting' ORDER BY id")]


# ---------------------------------------------------------------- M1 掃描範圍規則
def test_M1_自動範圍排除強制排除與資安建議排除_加總對得起來(conn):
    for i in range(1, 4):
        _reg(conn, f"A{i}", f"10.99.1.{i}")            # 一般段
        _reg(conn, f"B{i}", f"10.99.2.{i}")            # 強制排除段
        _reg(conn, f"C{i}", f"10.99.3.{i}")            # 資安建議排除段
        _reg(conn, f"D{i}", f"10.99.4.{i}")            # 建議排除但手動強制納入
    _reg(conn, "E1", "10.99.5.1", env="正式")          # 環境濾掉
    _seg(conn, "10.99.3.0/24", excluded=1)
    _seg(conn, "10.99.4.0/24", excluded=1)
    db.set_setting(conn, scan_scope.POLICY_KEY, json.dumps(
        {"force_out": ["10.99.2.0/24"], "force_in": ["10.99.4.0/24"], "respect_recommended_exclude": False}))
    ar = dw.auto_range(conn, ["測試"])
    assert ar["ips"] == [f"10.99.1.{i}" for i in range(1, 4)] + [f"10.99.4.{i}" for i in range(1, 4)]
    assert (ar["excluded_force"], ar["excluded_advice"], ar["env_filtered_out"]) == (3, 3, 1)
    assert ar["registered"] == (ar["count"] + ar["env_filtered_out"] + ar["dead_skipped"]
                                + ar["excluded_force"] + ar["excluded_advice"])


def test_M1_強制排除可以是比登記更大的網段_一直不通的也照加總(conn):
    _reg(conn, "A", "10.99.1.1")
    _reg(conn, "B", "10.99.1.2")
    _reg(conn, "C", "10.99.200.7")
    run = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, started_at, target_count) "
                       "VALUES ('manual','ok', datetime('now','localtime'), 1)").lastrowid
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, route, status) "
                 "VALUES (?, '10.99.1.2', 0, 'import', 'import_only')", (run,))
    db.set_setting(conn, scan_scope.POLICY_KEY, json.dumps({"force_out": ["10.99.128.0/17"]}))
    ar = dw.auto_range(conn, [])
    assert ar["ips"] == ["10.99.1.1"] and ar["excluded_force"] == 1 and ar["dead_skipped"] == 1
    assert ar["registered"] == (ar["count"] + ar["env_filtered_out"] + ar["dead_skipped"]
                                + ar["excluded_force"] + ar["excluded_advice"]) == 3


def test_M1_到點開跑也不送被排除的位址(conn):
    _reg(conn, "A", "10.99.1.1")
    _reg(conn, "B", "10.99.3.1")
    _seg(conn, "10.99.3.0/24", excluded=1)
    _save_auto(conn, source="auto")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    assert st.calls[0][0] == "10.99.1.1" and "掃描範圍排除 1" in st.calls[0][1]["targets_label"]


# ---------------------------------------------------------------- M2 算範圍出錯不可無聲
def test_M2_到點算範圍丟資料庫錯誤_寫拒跑紀錄與失敗紀錄(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(dw, "_plan", boom)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    runs = _runs(conn)
    assert len(runs) == 1 and runs[0]["status"] == "failed"
    assert "OperationalError" in runs[0]["error"] and "database is locked" in runs[0]["error"]
    assert "OperationalError" in dw.status(conn)["last_refusal"]["reason"]


def test_M2_窗外補跑算範圍出錯_也留紀錄不往上丟(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    monkeypatch.setattr(dw, "_plan", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("x")))
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: pytest.fail("不可開跑"))
    assert dw.run_catchup(conn) is True
    assert "OperationalError" in _runs(conn)[0]["error"]


# ---------------------------------------------------------------- P1 手動時不算自動範圍
def test_P1_手動時status不算自動範圍_要預覽才算(conn, monkeypatch):
    _reg(conn, "A", "10.99.1.1")
    calls = []
    real = dw.auto_range
    monkeypatch.setattr(dw, "auto_range", lambda c, *a, **k: calls.append(1) or real(c, *a, **k))
    s = dw.status(conn)
    assert s["auto"] is None and s["auto_count"] is None and calls == []
    s = dw.status(conn, preview_auto=True)
    assert s["auto"]["count"] == 1 and len(calls) == 1 and s["source"] == "manual"


# ---------------------------------------------------------------- P4 確認後的時間講清楚
def test_P4_暴增拒跑與確認後回應都講下一次排定時間(conn):
    for i in range(10):
        _reg(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto", enabled=True)
    for i in range(10, 13):
        _reg(conn, f"N{i}", f"10.99.6.{i + 1}")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False
    err = _runs(conn)[0]["error"]
    assert "下一次排定時間（2026-10-31 22:00）才會跑" in err and "2-1 手動開始" in err
    out = dw.save(conn, accept_surge=True, accept_surge_count=13)
    nxt = dw.next_run(conn)
    assert nxt and f"下一次排定時間（{nxt}）才會跑" in out["accept_note"] and "2-1 手動開始" in out["accept_note"]


# ---------------------------------------------------------------- P5 確認要帶看到的數字
def test_P5_確認暴增數字對不上回錯_講現在多少(conn):
    for i in range(5):
        _reg(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    with pytest.raises(ValueError) as e:
        dw.save(conn, accept_surge=True, accept_surge_count=4)
    assert "現在算出 5 個" in str(e.value) and "請重新確認" in str(e.value)
    with pytest.raises(ValueError):
        dw.save(conn, accept_surge=True)
    assert dw.save(conn, accept_surge=True, accept_surge_count=5)["auto_baseline"] == 5


def test_P5_端點_數字不一致回400(tmp_path):
    import api
    from fastapi.testclient import TestClient

    p = tmp_path / "t.db"
    db.init_db(p)
    c0 = db.get_connection(p)
    _reg(c0, "A", "10.99.1.1")
    c0.close()

    def _get_db():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}
    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        r = client.put("/api/collect/dispatch/weekly", json={"accept_surge": True, "accept_surge_count": 9})
        assert r.status_code == 400 and "現在算出 1 個" in r.json()["detail"]
        r = client.put("/api/collect/dispatch/weekly", json={"accept_surge": True, "accept_surge_count": 1})
        assert r.status_code == 200 and r.json()["auto_baseline"] == 1
        c1 = db.get_connection(p)
        audits = _audits(c1)
        c1.close()
        assert audits and all(a["actor"] == "tester" for a in audits)
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


# ---------------------------------------------------------------- P6 改設定留紀錄
def test_P6_改設定留紀錄_誰哪一項舊值新值_切自動重設基準也記(conn):
    _reg(conn, "A", "10.99.1.1", env="正式")
    dw.save(conn, surge_pct=50, by="amy")
    _save_auto(conn, source="auto", auto_envs="正式", by="bob")
    dw.save(conn, surge_pct=50, by="amy")                  # 沒變不記
    a = _audits(conn)
    msgs = [(x["actor"], x["message"]) for x in a]
    assert ("amy", "每週整片收集設定：暴增百分比 20 → 50") in msgs
    assert ("bob", "每週整片收集設定：範圍來源 manual → auto") in msgs
    assert ("bob", "每週整片收集設定：自動範圍環境 [] → ['正式']") in msgs
    assert ("bob", "每週整片收集設定：暴增煞車基準（切成自動時重設） None → 1") in msgs
    assert len([m for m in msgs if "暴增百分比" in m[1]]) == 1
    dw.save(conn, accept_surge=True, accept_surge_count=1, by="cat")
    assert _audits(conn)[-1]["message"].startswith("每週整片收集設定：確認暴增（新基準）")
    dw.save(conn, auto_batch_size=128, auto_gap_seconds=300, auto_workers=32, surge_abs=9, by="dan")
    fields = {json.loads(x["detail_json"])["field"] for x in _audits(conn) if x["actor"] == "dan"}
    assert fields == {"一批台數", "批間秒數", "同時台數", "暴增台數"}


# ---------------------------------------------------------------- L4 節奏不比手動激進
def test_L4_存檔不可比手動現行節奏更激進(conn):
    db.set_setting(conn, "dispatch_batch_size", "100")
    db.set_setting(conn, "dispatch_batch_gap_seconds", "200")
    db.set_setting(conn, "dispatch_probe_workers", "20")
    with pytest.raises(ValueError, match="一批台數不可大於"):
        dw.save(conn, auto_batch_size=128)
    with pytest.raises(ValueError, match="批間秒數不可小於"):
        dw.save(conn, auto_gap_seconds=150)
    with pytest.raises(ValueError, match="同時台數不可大於"):
        dw.save(conn, auto_workers=32)
    dw.save(conn, auto_batch_size=100, auto_gap_seconds=200, auto_workers=20)


def test_L4_開跑時再夾一次_手動後來調得更保守(conn):
    _reg(conn, "A", "10.99.1.1")
    _save_auto(conn, source="auto")                         # 預設 256／120／16
    db.set_setting(conn, "dispatch_batch_size", "64")
    db.set_setting(conn, "dispatch_batch_gap_seconds", "600")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    kw = st.calls[0][1]
    assert (kw["batch_size"], kw["gap_seconds"], kw["workers"]) == (64, 600, 16)


# ---------------------------------------------------------------- L5 錯誤訊息欄位名中文
@pytest.mark.parametrize("bad,label", [({"surge_pct": -1}, "暴增百分比"), ({"surge_abs": -1}, "暴增台數"),
                                       ({"auto_batch_size": 8}, "一批台數"), ({"auto_gap_seconds": -1}, "批間秒數"),
                                       ({"auto_workers": 999}, "同時台數")])
def test_L5_錯誤訊息講中文欄位名(conn, bad, label):
    with pytest.raises(ValueError) as e:
        dw.save(conn, **bad)
    assert label in str(e.value) and "auto_" not in str(e.value) and "surge_" not in str(e.value)


# ---------------------------------------------------------------- L6 環境要在可選清單
def test_L6_環境不在可選清單回錯(conn):
    _reg(conn, "A", "10.99.1.1", env="正式")
    with pytest.raises(ValueError) as e:
        dw.save(conn, auto_envs="正式,火星")
    assert "火星" in str(e.value)
    assert dw.save(conn, auto_envs="正式")["auto_envs"] == ["正式"]
    assert dw.save(conn, auto_envs="")["auto_envs"] == []


# ---------------------------------------------------------------- L7 邊展開邊累計
def test_L7_貼很多大網段_很快被拒(conn):
    text = "\n".join(f"10.{100 + i // 4}.{(i % 4) * 64}.0/18" for i in range(40))   # 40 段×16382＝65 萬
    t0 = time.perf_counter()
    with pytest.raises(ValueError) as e:
        cd.parse_targets(text)
    assert time.perf_counter() - t0 < 0.5
    assert "上限" in str(e.value)
    assert len(cd.parse_targets("10.99.0.0/18")) == 16382     # 一段沒超過照收


# ---------------------------------------------------------------- IPv6
def test_IPv6_開始收集照舊整個拒絕(conn):
    with pytest.raises(ValueError, match="不支援 IPv6"):
        cd.parse_targets("10.99.9.1\n2001:db8::1")


def test_IPv6_每週排程讀手動範圍_略過IPv6其餘照跑_狀態留提示(conn):
    db.set_setting(conn, "dispatch_weekly_targets", "10.99.9.0/30\n2001:db8::/64\n10.99.9.9")
    db.set_setting(conn, "dispatch_weekly_enabled", "1")
    s = dw.status(conn)
    assert s["ipv6_skipped"] == 1 and "1 項 IPv6" in s["ipv6_note"] and s["target_count"] == 3
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    targets, kw = st.calls[0]
    assert targets.split("\n") == ["10.99.9.1", "10.99.9.2", "10.99.9.9"]
    assert "略過 IPv6 1 項" in kw["targets_label"]


def test_IPv6_只有IPv6_拒跑留紀錄(conn):
    db.set_setting(conn, "dispatch_weekly_targets", "2001:db8::1")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert "沒有可跑的 IPv4" in _runs(conn)[0]["error"] and "略過 IPv6 1 項" in _runs(conn)[0]["error"]
