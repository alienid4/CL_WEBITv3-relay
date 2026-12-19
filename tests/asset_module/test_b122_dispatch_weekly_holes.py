"""W-B122-BE (3)(4)(5)：每週整片收集三個小洞。

(3) 有未確認的暴增（_surge_pending）時，不論來源是自動或手動、或同一請求自動切手動，一律不准改
    auto_envs／advice_managed（以前只有「會重設基準」的存檔才擋，手動狀態下改這兩項可把暴增保留洗掉）。
(4) run_catchup「已停用或沒有範圍」分支：另一輪還在跑時不可先清掉進行中（inflight）——
    正點那一輪若其實還在跑、最後跑完 ok，清掉了 settle 就不會結案拒跑、不會更新基準。
(5) 下次開跑已被擋（pre_check ok=False）時，狀態不可回「正常」。
例子位址一律 10.99.x；不對任何主機發探測（開跑一律用假的啟動函式）。
"""
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly as dw  # noqa: E402
import quiet_window as qw  # noqa: E402

REAL_SSH_GATE = True

SAT = datetime(2026, 10, 24, 22, 0)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: False)
    yield c
    c.close()


def _hw(conn, sn, ip, env="測試"):
    conn.execute("INSERT INTO hardware (asset_serial, ip, hostname, asset_status, created_at, os, environment) "
                 "VALUES (?,?,?,?,?,?,?)", (sn, ip, "h" + sn.lower(), "使用中", "2025-01-01 00:00:00",
                                            "Red Hat Enterprise Linux 8", env))
    conn.commit()


def _save_auto(conn, **kw):
    envs = dw._envs(kw["auto_envs"]) if "auto_envs" in kw else dw.settings(conn)["auto_envs"]
    kw.setdefault("expected_count", dw.auto_range(conn, envs, kw.get("advice_managed"))["count"])
    return dw.save(conn, **kw)


def _weekly_run(conn, status="ok", by="(每週排程)"):
    t = qw.local_now().strftime("%Y-%m-%d %H:%M:%S")
    rid = conn.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, status, started_at, finished_at, "
                       "target_count) VALUES ('weekly', ?, ?, ?, ?, 1)", (by, status, t, t)).lastrowid
    conn.commit()
    return rid


class Starter:
    def __init__(self):
        self.calls = []

    def __call__(self, db_path, targets, **kw):
        self.calls.append((targets, kw))
        return {"started": True}


def _surge_world(conn):
    """自動範圍 10 個當基準，再多登記 10 個 → 20 個（多 100%）：預檢算得出暴增。"""
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    for i in range(10, 20):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}", env="正式" if i >= 15 else "測試")
    assert dw._surge_pending(conn, dw.settings(conn))


# ---------------------------------------------------------------- (3)
def test_3_手動狀態保留暴增_改環境_擋下(conn):
    _surge_world(conn)
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    assert dw.status(conn)["surge_hold"]
    with pytest.raises(ValueError, match="未確認的暴增") as ei:
        dw.save(conn, auto_envs="測試")
    msg = str(ei.value)
    # R1 M2：講清楚順序——先到 6.1 確認暴增，再回來改範圍（想縮小範圍消掉暴增的人也看得懂）
    assert msg.index("先到 6.1") < msg.index("再回來改範圍") and "縮小範圍" in msg, msg
    assert dw.settings(conn)["auto_envs"] == []


def test_3_手動狀態保留暴增_改建議排除段開關_擋下(conn):
    _surge_world(conn)
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    with pytest.raises(ValueError, match="未確認的暴增"):
        dw.save(conn, advice_managed=True)
    assert dw.settings(conn)["advice_managed"] is False


def test_3_同一請求自動切手動又改環境_擋下_來源也不變(conn):
    _surge_world(conn)
    with pytest.raises(ValueError, match="未確認的暴增"):
        dw.save(conn, source="manual", targets="10.99.9.0/30", auto_envs="測試")
    s = dw.settings(conn)
    assert s["source"] == "auto" and s["auto_envs"] == []


def test_3_整包送但兩項沒變_照存(conn):
    _surge_world(conn)
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    s = dw.save(conn, auto_envs="", advice_managed=False, time="23:00")       # 畫面整包送、這兩項沒變
    assert s["time"] == "23:00"


def test_3_確認暴增後_改環境照可以(conn):
    _surge_world(conn)
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    dw.save(conn, accept_surge=True, accept_surge_count=20)
    assert dw.save(conn, auto_envs="測試")["auto_envs"] == ["測試"]


def test_3_沒暴增_手動狀態改環境照可以(conn):
    for i in range(3):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    dw.save(conn, targets="10.99.9.0/30")
    assert dw.save(conn, auto_envs="測試", advice_managed=True)["auto_envs"] == ["測試"]


# ---------------------------------------------------------------- (4)
def test_4_已停用_但另一輪還在跑_不清進行中_跑完ok照結案(conn, monkeypatch):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    assert dw.tick(conn, SAT, starter=Starter()) is True
    mine = _weekly_run(conn, "running")
    qw.pending_mark(conn, dw.ENTRY, "盤中暫停（進窗時尚有未處理的項目）")
    dw._record_refusal(conn, SAT, "上週拒跑（測試）", 10, "auto", run_row=False)   # 這一輪跑完應結案的舊拒跑
    for i in range(10, 12):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    dw.save(conn, enabled=False)
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: True)
    assert dw.run_catchup(conn) is None, "另一輪還在跑：回 pending，下一次再看"
    assert dw.status(conn)["inflight"] is not None, "還在跑就不可以清掉進行中"
    # 那一輪其實跑完了（ok）：settle 要照常結案、更新基準
    conn.execute("UPDATE collect_dispatch_run SET status='ok' WHERE id=?", (mine,))
    conn.commit()
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: False)
    assert dw.settle(conn) == "ok"
    assert dw.status(conn)["last_refusal"] is None and dw.status(conn)["inflight"] is None
    # 之後補跑：已停用 → 沒東西要補
    assert dw.run_catchup(conn) is True


def test_4_已停用_沒有另一輪在跑_照舊清進行中_不記失敗(conn):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    assert dw.tick(conn, SAT, starter=Starter()) is True
    _weekly_run(conn, "stopped")
    qw.pending_mark(conn, dw.ENTRY, "盤中暫停")
    dw.save(conn, enabled=False)
    assert dw.run_catchup(conn) is True
    assert db.get_setting(conn, "dispatch_weekly_inflight") in ("", None)
    qw.pending_finish(conn, dw.ENTRY, True, detail="已停用")
    assert dw.settle(conn) is None and dw.status(conn)["last_refusal"] is None


def test_4_另一輪在跑_沒有Run脈絡也不炸(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: True)
    assert qw.current() is None
    assert dw.run_catchup(conn) is None


# ---------------------------------------------------------------- (5)
def test_5_上次跑完但下次被暴增擋住_不是正常(conn):
    for i in range(10):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    _weekly_run(conn, "ok")
    assert dw.status(conn)["state"] == "正常"
    for i in range(10, 20):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    s = dw.status(conn)
    assert s["pre_check"]["ok"] is False
    assert s["state"] == "待設定", s["state"]


def test_5_預檢算不出來_失敗(conn, monkeypatch):
    for i in range(3):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}")
    _save_auto(conn, source="auto")
    _weekly_run(conn, "ok")

    def _boom(*a, **k):
        raise RuntimeError("壞了")

    monkeypatch.setattr(dw, "pre_check", _boom)
    assert dw.status(conn)["state"] == "失敗"


def test_5_手動狀態保留暴增_不擋手動範圍_仍是正常(conn):
    _surge_world(conn)
    dw.save(conn, source="manual", targets="10.99.9.0/30")
    _weekly_run(conn, "ok")
    s = dw.status(conn)
    assert s["pre_check"]["ok"] is True and s["surge_hold"]
    assert s["state"] == "正常"


def test_5_已停用_有阻擋項_仍是已停用(conn):
    dw.save(conn, enabled=False)
    assert dw.status(conn)["state"] == "已停用"
