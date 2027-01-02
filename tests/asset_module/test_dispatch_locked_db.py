"""每週收集遇到資料庫被鎖（W-WK2，2026-12-31）。

正式機：分批收集做完第一批 1024 個就停住，畫面永遠「執行中」、沒有任何錯誤。重現方式：第二批第一次寫庫時
另一條連線佔住寫鎖——收尾寫「失敗」用同一條連線也寫不進去，背景執行緒的 except 又把例外吞掉。

要守的：
1. 短暫鎖住 → 重試後這一輪照常跑完，結果不多不少
2. 鎖太久 → 這一輪是 failed，錯誤文字看得出停在哪；不可以永遠 running
3. 背景執行緒死掉要留日誌，並保底再把這一輪標成 failed
"""
import logging
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402


class Locker:
    """另一個寫入者：lock() 佔住寫鎖；重試等待（_retry_sleep）被呼叫到第 release_on 次時放掉（None＝不放）。"""

    def __init__(self, path, release_on=1):
        self.holder = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.release_on = release_on
        self.locked = False
        self.sleeps = []

    def lock(self):
        self.holder.execute("BEGIN IMMEDIATE")
        self.locked = True
        self.sleeps = []

    def release(self):
        if self.locked:
            self.holder.execute("ROLLBACK")
            self.locked = False

    def retry_sleep(self, seconds):
        self.sleeps.append(seconds)
        if self.release_on is not None and len(self.sleeps) >= self.release_on:
            self.release()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    real = db.get_connection

    def quick(path=None):
        c = real(path)
        c.execute("PRAGMA busy_timeout = 30")     # 測試不用真的等 5 秒
        return c

    monkeypatch.setattr(db, "get_connection", quick)
    conn = quick(p)
    lk = Locker(p)
    monkeypatch.setattr(cd, "_retry_sleep", lk.retry_sleep, raising=False)
    monkeypatch.setattr(cd, "_sleep", lambda s: None)
    try:
        yield p, conn, lk, quick
    finally:
        lk.release()
        lk.holder.close()
        conn.close()


def _prober(ip):
    return None          # 一律沒回應


def _run(conn, **kw):
    return cd.run_dispatch(conn, "10.99.200.0/24", prober=_prober, batch_size=100, gap_seconds=1, **kw)


def _state(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    run = dict(c.execute("SELECT * FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone())
    n, uniq = c.execute("SELECT COUNT(*), COUNT(DISTINCT ip) FROM collect_dispatch_result WHERE run_id=?",
                        (run["id"],)).fetchone()
    c.close()
    return run, n, uniq


def test_長時間鎖住_這一輪是失敗而且看得出停在哪(env, monkeypatch):
    p, conn, lk, _ = env
    # 收集端的重試全部用完（第 1～WRITE_RETRIES 次）之後，收尾的第一次重試才放掉
    lk.release_on = getattr(cd, "WRITE_RETRIES", 5) + 1
    monkeypatch.setattr(cd, "_sleep", lambda s: None if lk.locked else lk.lock())
    with pytest.raises(sqlite3.OperationalError):
        _run(conn)
    run, n, _ = _state(p)
    assert run["status"] == "failed", run
    assert run["finished_at"]
    assert run["batch_done"] == 1 and run["done_count"] == n == 100
    assert "第 2/3 批" in run["error"] and "100/254" in run["error"] and "locked" in run["error"], run["error"]


@pytest.mark.parametrize("release_on", [1, 5])
def test_短暫鎖住後恢復_照常跑完三批(env, monkeypatch, release_on):
    p, conn, lk, _ = env
    lk.release_on = release_on
    did = []

    def gap(_s):
        if not did:
            did.append(1)
            lk.lock()

    monkeypatch.setattr(cd, "_sleep", gap)
    _run(conn)
    run, n, uniq = _state(p)
    assert run["status"] == "ok", run
    assert run["batch_done"] == 3 and run["done_count"] == 254
    assert n == uniq == 254, "重試不可以多寫或漏寫"
    assert len(lk.sleeps) == release_on
    assert all(s == cd.WRITE_RETRY_SECONDS for s in lk.sleeps)


def test_寫結果那一筆遇鎖_重試後不重複(env, monkeypatch):
    p, conn, lk, _ = env
    real = cd._do_import
    lk.release_on = 2

    def imp(c, ip, asset):
        if ip in ("10.99.200.7", "10.99.200.150"):
            lk.lock()
        return real(c, ip, asset)

    monkeypatch.setattr(cd, "_do_import", imp)
    _run(conn)
    run, n, uniq = _state(p)
    assert run["status"] == "ok" and n == uniq == 254 and run["done_count"] == 254


def test_開跑第一寫遇鎖_重試後照常(env):
    p, conn, lk, _ = env
    lk.lock()
    _run(conn)
    run, n, _ = _state(p)
    assert run["status"] == "ok" and n == 254
    assert sqlite3.connect(p).execute("SELECT COUNT(*) FROM collect_dispatch_run").fetchone()[0] == 1


def _lock_before_final(monkeypatch, lk):
    """最後一批存完、寫「完成」之前鎖住。"""
    seen = []

    def queue(conn, rows, by, enqueue=None):
        seen.append(1)
        if len(seen) == 3:
            lk.lock()
        return []

    monkeypatch.setattr(cd, "_queue_first_collects", queue)


def test_收尾那一寫短暫遇鎖_重試後是完成(env, monkeypatch):
    p, conn, lk, _ = env
    _lock_before_final(monkeypatch, lk)
    _run(conn, post_onboard_enqueue=lambda *a, **k: None)
    run, _, _ = _state(p)
    assert run["status"] == "ok" and run["finished_at"]


def test_收尾那一寫鎖太久_是失敗不是執行中(env, monkeypatch):
    p, conn, lk, _ = env
    _lock_before_final(monkeypatch, lk)
    lk.release_on = cd.WRITE_RETRIES + 1
    with pytest.raises(sqlite3.OperationalError):
        _run(conn, post_onboard_enqueue=lambda *a, **k: None)
    run, _, _ = _state(p)
    assert run["status"] == "failed" and "停在收尾" in run["error"], run


def test_背景執行緒_收尾也寫不進去時_留日誌並保底再標一次(env, monkeypatch, caplog):
    p, conn, lk, _ = env
    monkeypatch.setattr(cd, "WRITE_RETRIES", 1, raising=False)
    # 收集端 1 次、run_dispatch 收尾 1 次都等不到；第 3 次（保底那一輪）才放
    lk.release_on = 3
    monkeypatch.setattr(cd, "_sleep", lambda s: None if lk.locked else lk.lock())
    monkeypatch.setattr(cd, "_default_prober", lambda ip, **k: None)
    with caplog.at_level(logging.ERROR, logger="collect_dispatch"):
        cd.start_background(p, "10.99.200.0/24", batch_size=100, gap_seconds=1)
        deadline = time.time() + 30
        while cd.background_running() and time.time() < deadline:
            time.sleep(0.05)
    assert not cd.background_running()
    run, _, _ = _state(p)
    assert run["status"] == "failed", run
    msgs = [r.getMessage() for r in caplog.records]
    assert any("背景收集執行緒出錯" in m and f"run_id={run['id']}" in m and "locked" in m for m in msgs), msgs
    assert any("仍是 running" in m for m in msgs), msgs


def test_背景執行緒自己死掉_保底標成失敗(env, monkeypatch, caplog):
    """run_dispatch 沒收尾就丟例外（不管什麼原因）：日誌有、這一輪不可以留在 running。"""
    p, conn, lk, _ = env

    def dies(c, targets, **kw):
        c.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, targets_raw, target_count, status, "
                  "started_at) VALUES ('manual','t','x',1,'running', datetime('now','localtime'))")
        c.commit()
        cd._tl.run_id = c.execute("SELECT MAX(id) FROM collect_dispatch_run").fetchone()[0]
        raise RuntimeError("假的意外")

    monkeypatch.setattr(cd, "run_dispatch", dies)
    with caplog.at_level(logging.ERROR, logger="collect_dispatch"):
        cd.start_background(p, "10.99.200.1")
        deadline = time.time() + 30
        while cd.background_running() and time.time() < deadline:
            time.sleep(0.05)
    run, _, _ = _state(p)
    assert run["status"] == "failed" and "假的意外" in run["error"], run
    assert any("背景收集執行緒出錯" in r.getMessage() for r in caplog.records)


def test_收集成功的回寫遇鎖_SSH(env, monkeypatch):
    p, conn, lk, _ = env
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os) VALUES "
                 "('S1','host-a','10.99.1.5','Red Hat Enterprise Linux 8')")
    conn.commit()
    monkeypatch.setattr(cd, "_ssh_onboarded", lambda *a: True)

    def prober(ip):
        lk.lock()
        return True, None

    asset = cd._known_asset(conn, "10.99.1.5")
    status, _msg = cd._do_ssh(conn, "10.99.1.5", asset, prober, "unused")
    assert status == cd.STATUS_COLLECTED
    assert sqlite3.connect(p).execute("SELECT collect_ok FROM hardware WHERE asset_serial='S1'").fetchone()[0] == 1


def test_收集成功的回寫遇鎖_WinRM(env, monkeypatch):
    import winrm_collector

    p, conn, lk, _ = env
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os) VALUES "
                 "('S2','host-b','10.99.1.6','Windows Server 2019')")
    conn.commit()

    def collect(*a, **k):
        lk.lock()
        return {"hostname": "host-b", "is_admin": True}

    monkeypatch.setattr(winrm_collector, "collect", collect)
    asset = cd._known_asset(conn, "10.99.1.6")
    status, _msg = cd._do_winrm(conn, "10.99.1.6", asset, lambda *a: None, None)
    assert status == cd.STATUS_COLLECTED
    c = sqlite3.connect(p)
    assert c.execute("SELECT collect_ok FROM hardware WHERE asset_serial='S2'").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM win_collect_session WHERE ip='10.99.1.6'").fetchone()[0] == 1


def test_收尾用新的連線_原本那條寫不進去也標得成失敗(env, monkeypatch):
    p, conn, lk, _ = env

    def broken(ips, prober, workers=64):
        # 這條連線從此不能 UPDATE（模擬它自己壞掉／卡在壞的交易裡）
        conn.set_authorizer(lambda act, *a: sqlite3.SQLITE_DENY if act == sqlite3.SQLITE_UPDATE else sqlite3.SQLITE_OK)
        raise OSError("探測壞掉")

    monkeypatch.setattr(cd, "_probe_all", broken)
    with pytest.raises(OSError):
        _run(conn)
    run, _, _ = _state(p)
    assert run["status"] == "failed" and "探測壞掉" in run["error"] and "第 1/3 批" in run["error"], run


def test_保底收尾保留停在第幾批與已寫入台數(env, monkeypatch):
    """U235①：run_dispatch 自己的收尾也寫不進去時，背景執行緒保底那次不可以換成一句泛稱。"""
    p, conn, lk, _ = env
    monkeypatch.setattr(cd, "WRITE_RETRIES", 1, raising=False)
    lk.release_on = 3          # 收集端 1 次、run_dispatch 收尾 1 次都等不到；保底那一輪才放
    monkeypatch.setattr(cd, "_sleep", lambda s: None if lk.locked else lk.lock())
    monkeypatch.setattr(cd, "_default_prober", lambda ip, **k: None)
    cd.start_background(p, "10.99.200.0/24", batch_size=100, gap_seconds=1)
    deadline = time.time() + 30
    while cd.background_running() and time.time() < deadline:
        time.sleep(0.05)
    assert not cd.background_running()
    run, _, _ = _state(p)
    assert run["status"] == "failed", run
    assert "第 2/3 批" in run["error"] and "100/254" in run["error"] and "locked" in run["error"], run["error"]


def test_寫結果遇鎖重做_探測與登入次數不變(env, monkeypatch):
    """U235④：重做的只有寫資料庫，不可以多連主機。"""
    p, conn, lk, _ = env
    probed, logins = [], []

    def ssh(c, ip, *a, **k):
        logins.append(ip)
        lk.lock()                      # 緊接著寫結果那一筆就會遇鎖
        return cd.STATUS_COLLECTED, "ok"

    monkeypatch.setattr(cd, "_do_ssh", ssh)
    cd.run_dispatch(conn, "10.99.200.0/28", prober=lambda ip: probed.append(ip) or [22], batch_size=100)
    run, n, uniq = _state(p)
    assert run["status"] == "ok" and n == uniq == 14 and lk.sleeps, (run, lk.sleeps)
    assert len(probed) == len(set(probed)) == 14 and len(logins) == len(set(logins)) == 14


@pytest.mark.parametrize("status", ["ok", "stopped", "interrupted", "failed"])
def test_收尾只改還在執行中的那一列(env, status):
    """U235④：已經結束的紀錄不可以被保底收尾改成失敗。"""
    p, conn, lk, _ = env
    conn.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, targets_raw, target_count, status, "
                 "started_at, error) VALUES ('manual','t','x',1,?, datetime('now','localtime'), '原本的')", (status,))
    conn.commit()
    rid = conn.execute("SELECT MAX(id) FROM collect_dispatch_run").fetchone()[0]
    cd._mark_failed(conn, rid, "後來的")
    run, _, _ = _state(p)
    assert (run["status"], run["error"]) == (status, "原本的"), run
