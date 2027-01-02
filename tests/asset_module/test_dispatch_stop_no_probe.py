"""按了「停止收集」之後，不可以再對任何位址發探測或登入（U235③，2026-12-31）。

遇鎖重試帶出來的邊角：停止旗標只在批間等待結束時看一次，之後的寫庫可能因鎖等上一分多鐘；
那段時間按停止，下一批照樣整批探測。
"""
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import quiet_window  # noqa: E402


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(cd, "_sleep", lambda s: None)
    yield c
    c.close()


def _stop_now(conn):
    rid = conn.execute("SELECT MAX(id) FROM collect_dispatch_run").fetchone()[0]
    assert cd.request_stop(rid)


def _stop_now_any():
    """探測執行緒裡不能用測試的資料庫連線，直接按記憶體裡的停止旗標。"""
    for ev in list(cd._stop_events.values()):
        ev.set()


def _stop_on_checkpoint(monkeypatch, conn, nth):
    """第 nth 次盤中靜默檢查（它跑在 _write 裡，就是遇鎖會重試的那種寫入）時按停止。"""
    seen = []

    def checkpoint(c, entry, require_context=True):
        seen.append(1)
        if len(seen) == nth:
            _stop_now(conn)
        return True

    monkeypatch.setattr(quiet_window, "checkpoint", checkpoint)


def _run_row(conn):
    return dict(conn.execute("SELECT * FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone())


def test_批間寫庫重試中按停止_下一批一個位址都不探(conn, monkeypatch):
    probed = []
    # 第一批：批次前 1 次＋逐台 100 次 checkpoint；第二批的批次前是第 102 次
    _stop_on_checkpoint(monkeypatch, conn, 102)
    cd.run_dispatch(conn, "10.99.200.0/24", prober=lambda ip: probed.append(ip), batch_size=100, gap_seconds=1)
    assert len(probed) == 100, len(probed)
    run = _run_row(conn)
    assert run["status"] == cd.STATUS_STOPPED and run["done_count"] == 100 and "完成 1/3 批" in run["error"], run


def test_第一批開始前按停止_不探測(conn, monkeypatch):
    probed = []
    _stop_on_checkpoint(monkeypatch, conn, 1)
    cd.run_dispatch(conn, "10.99.200.0/28", prober=lambda ip: probed.append(ip), batch_size=100)
    assert probed == []
    assert _run_row(conn)["status"] == cd.STATUS_STOPPED


def test_探測中按停止_不做慢速重試也不量TTL(conn, monkeypatch):
    lock = threading.Lock()
    first, retry, ttl = [], [], []
    monkeypatch.setattr(cd, "_ever_alive", lambda c, ips: set(ips))     # 沒回應的都當「以前活過」

    def prober(ip):
        with lock:
            first.append(ip)
            if len(first) == 14:                              # 主探測的最後一個位址
                for ev in cd._stop_events.values():
                    ev.set()
        return [] if ip.endswith(".1") else None          # .1＝活著但沒有可連的埠（正常會量 TTL）

    cd.run_dispatch(conn, "10.99.200.0/28", prober=prober, retry_prober=lambda ip: retry.append(ip),
                    ttl_prober=lambda ip: ttl.append(ip), batch_size=100, workers=1)
    assert len(first) == 14 and retry == [] and ttl == [], (len(first), retry, ttl)
    run = _run_row(conn)
    assert run["status"] == cd.STATUS_STOPPED and run["done_count"] == 0, run


@pytest.mark.parametrize("port,worker", [(22, "_do_ssh"), (5985, "_do_winrm")])
def test_逐台寫庫重試中按停止_那一台不登入(conn, monkeypatch, port, worker):
    import win_onboard

    logins = []
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda c, ip: True)
    monkeypatch.setattr(cd, worker, lambda c, ip, *a, **k: logins.append(ip) or (cd.STATUS_COLLECTED, "ok"))
    # 1＝批次前、2＝第一台、3＝第二台
    _stop_on_checkpoint(monkeypatch, conn, 3)
    cd.run_dispatch(conn, "10.99.200.1-5", prober=lambda ip: [port], ttl_prober=lambda ip: None, batch_size=100)
    assert logins == ["10.99.200.1"], logins
    run = _run_row(conn)
    assert run["status"] == cd.STATUS_STOPPED and run["done_count"] == 1, run


def test_整批探測到一半按停止_還沒送出的位址不再探(conn):
    probed = []

    def prober(ip):
        probed.append(ip)
        if len(probed) == 3:
            _stop_now_any()
        return [22]

    cd.run_dispatch(conn, "10.99.200.0/24", prober=prober, batch_size=256, workers=1)
    assert len(probed) == 3, len(probed)
    run = _run_row(conn)
    assert run["status"] == cd.STATUS_STOPPED and run["done_count"] == 0, run


def test_沒按停止_每個位址探測與登入各一次(conn, monkeypatch):
    probed, logins = [], []
    monkeypatch.setattr(cd, "_do_ssh",
                        lambda c, ip, *a, **k: logins.append(ip) or (cd.STATUS_COLLECTED, "ok"))
    cd.run_dispatch(conn, "10.99.200.0/28", prober=lambda ip: probed.append(ip) or [22], batch_size=5,
                    gap_seconds=1)
    assert sorted(probed) == sorted(logins) and len(set(probed)) == len(probed) == 14
    assert _run_row(conn)["status"] == "ok"
