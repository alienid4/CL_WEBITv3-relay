"""2.123.0 審查 F5：盤中被延後的 HMC 排程收集，收盤後補跑時「沒事做／已有一條在跑」不可以被記成補跑失敗。

hmc_schedule.tick_in_background 回 False 有三種意思：沒有到期的 HMC、背景鎖忙、開不了背景執行緒。
以前 _catchup_hmc_schedule 直接把 False 交給 _catchup_result → 一律判失敗、重試 3 次、狀態條停在 failed。
規則：前兩種＝補跑完成（done、不重試）；只有開不了執行緒才是失敗。全部假函式，不連任何設備。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import hmc_schedule  # noqa: E402
import quiet_window as qw  # noqa: E402
import scan_service  # noqa: E402

ENTRY = "hmc_schedule_tick"


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    p = tmp_path / "c.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(qw, "in_quiet_window", lambda conn, now=None: False)
    monkeypatch.setattr(scan_service, "is_running", lambda: False)
    qw._MEM_PENDING.clear()
    yield c
    c.close()


def _no_thread(monkeypatch):
    """開不了背景執行緒＝tick_in_background 走到 Thread().start() 例外那條路。"""
    import threading

    class Boom:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")
    monkeypatch.setattr(threading, "Thread", Boom)
    monkeypatch.setattr(hmc_schedule, "tick", lambda c, now=None: pytest.fail("不可同步跑 tick"))


def _state(conn):
    r = conn.execute("SELECT state, attempts FROM quiet_window_pending WHERE entry = ?", (ENTRY,)).fetchone()
    return (r[0], r[1]) if r else None


def test_沒有到期的HMC_補跑標完成_不重試(conn, monkeypatch):
    monkeypatch.setattr(hmc_schedule, "due_ips", lambda *a, **k: [])
    _no_thread(monkeypatch)
    ok, _ = scan_service._catchup_result(scan_service.CATCHUP[ENTRY](conn))
    assert ok is True
    qw.pending_mark(conn, ENTRY, "t")
    scan_service._quiet_catchup_run(conn)
    assert _state(conn) == ("done", 0)


def test_背景鎖忙_已有一條在跑_補跑標完成(conn, monkeypatch):
    monkeypatch.setattr(hmc_schedule, "due_ips", lambda *a, **k: ["10.99.0.21"])
    _no_thread(monkeypatch)
    assert hmc_schedule._BG_LOCK.acquire(blocking=False)
    try:
        ok, _ = scan_service._catchup_result(scan_service.CATCHUP[ENTRY](conn))
        assert ok is True
        qw.pending_mark(conn, ENTRY, "t")
        scan_service._quiet_catchup_run(conn)
        assert _state(conn) == ("done", 0)
    finally:
        hmc_schedule._BG_LOCK.release()


def test_有到期_鎖空著_開不了執行緒_才算失敗(conn, monkeypatch):
    monkeypatch.setattr(hmc_schedule, "due_ips", lambda *a, **k: ["10.99.0.21"])
    _no_thread(monkeypatch)
    ok, why = scan_service._catchup_result(scan_service.CATCHUP[ENTRY](conn))
    assert ok is False and why
    assert not hmc_schedule._BG_LOCK.locked()                 # 開不了執行緒要把鎖放掉
    qw.pending_mark(conn, ENTRY, "t")
    scan_service._quiet_catchup_run(conn)
    assert _state(conn) == ("failed", 1)


def test_判斷不出有沒有到期_不當成沒事做(conn, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("設定讀不到")
    monkeypatch.setattr(hmc_schedule, "due_ips", boom)
    _no_thread(monkeypatch)
    ok, _ = scan_service._catchup_result(scan_service.CATCHUP[ENTRY](conn))
    assert ok is False


def test_有開出背景執行緒_照舊算成功(conn, monkeypatch):
    monkeypatch.setattr(hmc_schedule, "tick_in_background", lambda c: True)
    assert scan_service.CATCHUP[ENTRY](conn) is True


@pytest.mark.parametrize("entry,mod,fn", [("san_schedule_tick", "san_schedule", "tick"),
                                          ("storage_health_tick", "storage_health", "tick")])
def test_其他回整數的入口_0台不算失敗(conn, monkeypatch, entry, mod, fn):
    """核對：SAN 排程、儲存設備每日檢查的 tick 回處理台數（int），0＝沒事做；_catchup_result 只把 `is False` 判失敗。"""
    m = __import__(mod)
    monkeypatch.setattr(m, fn, lambda c, now=None: 0)
    ok, _ = scan_service._catchup_result(scan_service.CATCHUP[entry](conn))
    assert ok is True
