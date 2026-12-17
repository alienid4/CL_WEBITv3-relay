"""W-U96a (c)(d)(e)(f)：每週整片收集的範圍來源「自動」、暴增煞車、保守節奏、拒跑留紀錄。

使用者 2026-12-16：「之後主機從 4726 台增加到 4800 台，多出來的 74 台不在範圍內怎麼辦？」
預設來源維持手動（升級後不設定任何東西，行為跟 2.117.0 一樣）；「自動」要管理員自己選。
"""
import json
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

SAT = datetime(2026, 10, 24, 22, 0)          # 週六 22:00（預設到點時間）
assert SAT.weekday() == 5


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


def _reg(conn, sn, ip, status="使用中", env="測試"):
    db.insert_hardware(conn, asset_serial=sn, ip=ip, hostname=f"h-{sn}", environment=env, asset_status=status)


def _result(conn, ip, alive):
    run = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, started_at, target_count) "
                       "VALUES ('manual','ok', datetime('now','localtime'), 1)").lastrowid
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, route, status) VALUES (?,?,?,?,?)",
                 (run, ip, alive, "import" if not alive else "agent", "import_only" if not alive else "needs_agent"))
    conn.commit()


class Starter:
    def __init__(self):
        self.calls = []

    def __call__(self, db_path, targets, **kw):
        self.calls.append((targets, kw))
        return {"started": True}


def _finish_run(conn, status="ok"):
    """假裝背景那一輪跑完（Starter 不寫收集紀錄，這裡補一筆 weekly 的結果列；triggered_by 照真的
    run_dispatch 由每週排程開跑時寫的值）。"""
    conn.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, status, started_at, finished_at, "
                 "target_count) VALUES ('weekly', '(每週排程)', ?, datetime('now','localtime'), "
                 "datetime('now','localtime'), 1)", (status,))
    conn.commit()


def _runs(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM collect_dispatch_run WHERE trigger='weekly' ORDER BY id")]


def _seed_mix(conn):
    """A 回應過、B 從沒探過、C 探過一直不通、D 探過不通但存活掃描看過、E 退役、F 正式環境。"""
    _reg(conn, "A", "10.99.9.10")
    _reg(conn, "B", "10.99.9.11")
    _reg(conn, "C", "10.99.9.12")
    _reg(conn, "D", "10.99.9.13")
    _reg(conn, "E", "10.99.9.14", status="報廢")
    _reg(conn, "F", "10.99.8.5", env="正式")
    _result(conn, "10.99.9.10", 1)
    _result(conn, "10.99.9.12", 0)
    _result(conn, "10.99.9.13", 0)
    conn.execute("INSERT INTO scan_history (ip, scan_ok) VALUES ('10.99.9.13', 1)")
    conn.commit()


# ---------------------------------------------------------------- 預設＝手動，行為跟以前一樣
def test_c_預設來源手動_沒範圍不跑_亮紅_不寫失敗紀錄只記拒跑原因(conn):
    s = dw.status(conn)
    assert s["source"] == "manual" and s["range_missing"] is True and s["targets"] == ""
    assert dw.next_run(conn) is None and not dw.is_due(conn, SAT)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert _runs(conn) == [], "預設安裝不可以多冒出失敗的收集紀錄"
    ref = dw.status(conn)["last_refusal"]
    assert ref and "空白" in ref["reason"] and ref["source"] == "manual"
    assert dw.settings(conn)["last_at"] is None, "沒跑就不記「今天跑過了」"
    # 一天只記一次
    dw.tick(conn, SAT.replace(minute=30), starter=st)
    assert json.loads(db.get_setting(conn, "dispatch_weekly_last_refusal", ""))["at"].endswith("22:00:00")


def test_c_手動有範圍_開跑參數跟以前一模一樣(conn):
    dw.save(conn, targets="10.99.9.0/24")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    assert st.calls == [("10.99.9.0/24", {"triggered_by": "(每週排程)", "full": True, "trigger": "weekly"})]


def test_c_自動範圍_曾回應加從沒探過_一直不通的不打_退役不算_照IP排序(conn):
    _seed_mix(conn)
    ar = dw.auto_range(conn, [])
    assert ar["ips"] == ["10.99.8.5", "10.99.9.10", "10.99.9.11", "10.99.9.13"]
    assert (ar["responded"], ar["never_probed"], ar["dead_skipped"]) == (2, 2, 1)
    ar = dw.auto_range(conn, ["正式"])
    assert ar["ips"] == ["10.99.8.5"] and ar["env_filtered_out"] == 4


def test_c_一格多IP_自動範圍也拆開(conn):
    _reg(conn, "M", "10.99.7.1, 10.99.7.2")
    assert dw.auto_range(conn, [])["ips"] == ["10.99.7.1", "10.99.7.2"]


def test_c_切成自動_到點跑自動範圍_保守節奏_照網段順序(conn):
    _seed_mix(conn)
    s = _save_auto(conn, source="auto")
    assert s["source"] == "auto" and s["auto_count"] == 4 and s["auto_baseline"] == 4
    assert s["range_missing"] is False and dw.next_run(conn, datetime(2026, 10, 19, 9, 0)) == "2026-10-24 22:00"
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    targets, kw = st.calls[0]
    assert targets.split("\n") == ["10.99.8.5", "10.99.9.10", "10.99.9.11", "10.99.9.13"]
    assert (kw["batch_size"], kw["gap_seconds"], kw["workers"]) == (256, 120, 16)
    assert kw["full"] is True and kw["trigger"] == "weekly" and "每週自動範圍（4 個" in kw["targets_label"]
    assert not dw.tick(conn, SAT.replace(minute=30), starter=st), "同一天不跑第二次"


def test_c_自動範圍環境過濾與節奏可設定(conn):
    _seed_mix(conn)
    _save_auto(conn, source="auto", auto_envs="正式", auto_batch_size=128, auto_gap_seconds=180, auto_workers=32)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    targets, kw = st.calls[0]
    assert targets == "10.99.8.5" and (kw["batch_size"], kw["gap_seconds"], kw["workers"]) == (128, 180, 32)
    assert "環境：正式" in kw["targets_label"]
    for bad in ({"auto_batch_size": 8}, {"auto_workers": 200}, {"surge_pct": -1}, {"source": "guess"}):
        with pytest.raises(ValueError):
            dw.save(conn, **bad)


def test_c_自動模式_手動整片收集不改寫範圍也不改來源(conn):
    _seed_mix(conn)
    _save_auto(conn, source="auto")
    assert dw.remember_full_targets(conn, "10.99.9.0/24", 254) is False
    s = dw.settings(conn)
    assert s["source"] == "auto" and s["targets"] == ""
    dw.save(conn, source="manual")
    assert dw.remember_full_targets(conn, "10.99.9.0/24", 254) is True


def test_c_切回手動_空白照舊亮紅不跑(conn):
    _seed_mix(conn)
    _save_auto(conn, source="auto")
    dw.save(conn, source="manual")
    s = dw.status(conn)
    assert s["source"] == "manual" and s["range_missing"] is True
    st = Starter()
    assert not dw.tick(conn, SAT, starter=st) and st.calls == []


def test_c_來源值不認得一律當手動(conn):
    db.set_setting(conn, "dispatch_weekly_source", "AUTO ")
    assert dw.settings(conn)["source"] == "manual"


# ---------------------------------------------------------------- (f) 拒跑留紀錄
def test_f_自動範圍為0_拒跑_留失敗紀錄_status看得到(conn):
    _save_auto(conn, source="auto")
    assert dw.status(conn)["range_missing"] is True and dw.status(conn)["auto_count"] == 0
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    runs = _runs(conn)
    assert len(runs) == 1 and runs[0]["status"] == "failed" and "0 個位址" in runs[0]["error"]
    s = dw.status(conn)
    assert s["last_run"]["status"] == "failed" and "0 個位址" in s["last_refusal"]["reason"]
    assert not dw.tick(conn, SAT.replace(minute=1), starter=st) and len(_runs(conn)) == 1, "一天只記一筆"


def test_f_自動範圍超過上限_拒跑留紀錄(conn, monkeypatch):
    _seed_mix(conn)
    _save_auto(conn, source="auto")
    monkeypatch.setattr(cd, "HARD_MAX_TARGETS", 3)
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert "上限" in _runs(conn)[0]["error"]


def test_f_手動範圍壞掉_以前安靜吞掉_現在留紀錄(conn):
    db.set_setting(conn, "dispatch_weekly_targets", "這不是IP")
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    runs = _runs(conn)
    assert len(runs) == 1 and "格式" in runs[0]["error"]
    assert dw.status(conn)["last_refusal"]["source"] == "manual"


# ---------------------------------------------------------------- (d) 暴增煞車
def test_d_暴增門檻_剛好不擋_超過才擋_百分比與台數先到的算(conn):
    s = dict(dw.settings(conn), surge_pct=20, surge_abs=500)
    db.set_setting(conn, "dispatch_weekly_auto_baseline", "10")
    assert dw.surge_reason(conn, 12, s) is None                  # 多 2＝20%（剛好）
    assert "超過煞車門檻" in dw.surge_reason(conn, 13, s)         # 多 3＞20%
    db.set_setting(conn, "dispatch_weekly_auto_baseline", "10000")
    assert dw.surge_reason(conn, 10500, s) is None               # 多 500（剛好；20% 是 2000）
    assert dw.surge_reason(conn, 10501, s) is not None           # 多 501＞500 台（先到）
    assert dw.surge_reason(conn, 9000, s) is None                # 變少不擋
    db.set_setting(conn, "dispatch_weekly_auto_baseline", "")
    assert "基準" in dw.surge_reason(conn, 5, s), "沒有基準也擋（fail-safe）"


def test_d_暴增到點拒跑_人確認後才跑_跑完基準更新(conn):
    for i in range(10):
        _reg(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")                       # 基準 10
    for i in range(10, 13):
        _reg(conn, f"N{i}", f"10.99.6.{i + 1}")        # 13 台：多 30%
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert "超過煞車門檻" in _runs(conn)[0]["error"]
    s = dw.save(conn, accept_surge=True, accept_surge_count=13)
    # W-U96b R4：確認暴增只清暴增阻擋項；那一週確實沒跑，拒跑紀錄留到真的跑完才結案
    assert s["auto_baseline"] == 13 and s["last_refusal"]["blockers"] == []
    assert s["pre_check"]["ok"] is True
    nxt = datetime(2026, 10, 31, 22, 0)
    assert dw.tick(conn, nxt, starter=st) and len(st.calls[0][0].split("\n")) == 13
    _finish_run(conn)
    assert dw.settle(conn) == "ok"
    s = dw.status(conn)
    assert s["auto_baseline"] == 13 and s["last_refusal"] is None and s["last_refusal_resolved"]


def test_d_沒暴增照跑_基準跟著上一次(conn):
    for i in range(10):
        _reg(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    _reg(conn, "N10", "10.99.6.11")                    # 多 1 台（10%）
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    # W-U96b R4：開跑≠跑完——基準等這一輪真的跑完（status=ok）才更新
    assert dw.status(conn)["auto_baseline"] == 10
    assert dw.settle(conn) == "waiting"
    _finish_run(conn)
    assert dw.settle(conn) == "ok"
    assert dw.status(conn)["auto_baseline"] == 11


def test_d_門檻是設定_有預設值(conn):
    s = dw.status(conn)
    assert (s["surge_pct"], s["surge_abs"]) == (20, 500)
    assert (s["auto_batch_size"], s["auto_gap_seconds"], s["auto_workers"]) == (256, 120, 16)
    s = dw.save(conn, surge_pct=50, surge_abs=100)
    assert (s["surge_pct"], s["surge_abs"]) == (50, 100)
    assert db.get_setting(conn, "dispatch_weekly_surge_pct", "") == "50"


# ---------------------------------------------------------------- (e) 節奏真的傳到 run_dispatch
def test_e_背景開跑把節奏傳到run_dispatch_手動不傳(conn, monkeypatch, tmp_path):
    import quiet_window as qw

    seen = []
    monkeypatch.setattr(cd, "run_dispatch", lambda c, t, **kw: seen.append(kw) or {})
    monkeypatch.setattr(qw, "defer_if_quiet", lambda *a, **k: False)
    cd.start_background(tmp_path / "t.db", "10.99.9.1", triggered_by="t", trigger="weekly",
                        batch_size=256, gap_seconds=120, workers=16)
    for _ in range(100):
        if not cd.background_running():
            break
        time.sleep(0.05)
    assert (seen[0]["batch_size"], seen[0]["gap_seconds"], seen[0]["workers"]) == (256, 120, 16)
    cd.start_background(tmp_path / "t.db", "10.99.9.1", triggered_by="t")
    for _ in range(100):
        if not cd.background_running():
            break
        time.sleep(0.05)
    assert (seen[1]["batch_size"], seen[1]["gap_seconds"], seen[1]["workers"]) == (None, None, None)


def test_e_窗外補跑_自動範圍也用保守節奏(conn, monkeypatch):
    _seed_mix(conn)
    _save_auto(conn, source="auto")
    seen = []
    monkeypatch.setattr(cd, "run_dispatch", lambda c, t, **kw: seen.append((t, kw)) or True)
    assert dw.run_catchup(conn) is True
    t, kw = seen[0]
    assert t.split("\n")[0] == "10.99.8.5" and (kw["batch_size"], kw["gap_seconds"], kw["workers"]) == (256, 120, 16)


def test_e_窗外補跑_手動範圍參數跟以前一樣(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/24")
    seen = []
    monkeypatch.setattr(cd, "run_dispatch", lambda c, t, **kw: seen.append((t, kw)) or True)
    assert dw.run_catchup(conn) is True
    assert seen == [("10.99.9.0/24", {"triggered_by": "(每週排程補跑)", "full": True, "trigger": "weekly"})]


# ---------------------------------------------------------------- (h) 沿用既有端點
def test_h_既有端點帶新欄位_不新增端點(tmp_path):
    import api
    from fastapi.testclient import TestClient

    p = tmp_path / "t.db"
    db.init_db(p)
    c0 = db.get_connection(p)
    _reg(c0, "P1", "10.99.8.5", env="正式")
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
        g = client.get("/api/collect/dispatch/weekly").json()
        assert g["source"] == "manual" and "auto_count" in g and "last_refusal" in g
        assert g["auto"] is None, "U96-R1 P1：手動時讀設定不算自動範圍"
        g = client.get("/api/collect/dispatch/weekly?preview_auto=1").json()
        assert g["auto"]["count"] == 1 and g["source"] == "manual"
        r = client.put("/api/collect/dispatch/weekly", json={"source": "auto", "auto_envs": "正式"})
        assert r.status_code == 400 and "試算" in r.json()["detail"], "W-U96b R2：重設基準要帶試算數字"
        r = client.put("/api/collect/dispatch/weekly", json={"source": "auto", "auto_envs": "正式", "expected_count": 1})
        assert r.status_code == 200 and r.json()["source"] == "auto" and r.json()["auto_envs"] == ["正式"]
        r = client.put("/api/collect/dispatch/weekly", json={"source": "guess"})
        assert r.status_code == 400
        r = client.put("/api/collect/dispatch/weekly", json={"surge_abs": -5})
        assert r.status_code == 400
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)
