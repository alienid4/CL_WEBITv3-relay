"""U229：①系統設定收集金鑰區的兩個數字（現在已納管＝6.1 清單同一份）與納管覆蓋率分子。假資料。"""
import datetime as dt
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collector_key  # noqa: E402
import db  # noqa: E402
import v2_hosts  # noqa: E402
import verify_numbers as vn  # noqa: E402

NOW = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
OLD = (dt.datetime.now() - dt.timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")


def _hw(conn, serial, host, ip, os_="Linux", ok=1, at=NOW, status=None):
    f = dict(asset_serial=serial, hostname=host, ip=ip, os=os_, collect_ok=ok, collect_checked_at=at)
    if status:
        f["asset_status"] = status
    db.insert_hardware(conn, **f)


def _conn(tmp):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _mixed(conn):
    """正常 2、退役 1、同一台重複登記 2 筆、超過 7 天沒連上 1、從沒收到 1。"""
    _hw(conn, "A1", "h1", "10.99.1.1")
    _hw(conn, "A2", "h2", "10.99.1.2")
    _hw(conn, "R1", "h3", "10.99.1.3", status="報廢")
    _hw(conn, "D1", "h4", "10.99.1.4")
    _hw(conn, "D2", "h4", "10.99.1.4")
    _hw(conn, "O1", "h5", "10.99.1.5", at=OLD)
    _hw(conn, "N1", "h6", "10.99.1.6", ok=0)
    conn.commit()


def _verify_row(conn):
    before = len(vn.RESULTS)
    vn.check_v2_hosts(conn)
    return next(r for r in vn.RESULTS[before:] if "現在已納管" in r["name"])


def test_兩個數字各算各的_現在已納管等於6點1清單():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            _mixed(conn)
            st = collector_key.status(conn)
            rows = v2_hosts.listing(conn, "onboarded", size=0)["rows"]
            assert st["onboarded_hosts"] == 6                      # 登記筆數：含退役、重複、超過 7 天
            assert st["onboarded_now"] == len(rows) == 3           # 現在已納管：h1、h2、h4
            assert _verify_row(conn)["ok"] is True
        finally:
            conn.close()


def test_數字核對_設定頁的數字算錯會紅(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            _mixed(conn)
            monkeypatch.setattr(collector_key, "_onboarded_now", lambda c: 6)
            fails = vn.FAILS
            assert _verify_row(conn)["ok"] is False
            vn.FAILS = fails
        finally:
            conn.close()


def test_算不出現在已納管_金鑰狀態照樣回(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("假的失敗")

    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            monkeypatch.setattr(v2_hosts, "listing", boom)
            st = collector_key.status(conn)
            assert st["onboarded_now"] is None and st["onboarded_hosts"] == 0
        finally:
            conn.close()


def test_覆蓋率分子跟已納管清單差的是不算進目標的那幾台(monkeypatch):
    import v2_onboard

    def row(conn):
        before = len(vn.RESULTS)
        vn.check_v2_batch3(conn)
        return next(r for r in vn.RESULTS[before:] if "不算進目標" in r["name"])

    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            _hw(conn, "A1", "h1", "10.99.1.1", "Red Hat Enterprise Linux 9")
            _hw(conn, "U1", "h2", "10.99.1.2", None)                       # 未知類：清單有、覆蓋率分子沒有
            conn.commit()
            pg = v2_onboard.progress(conn)
            assert (pg["server"]["onboarded"], len(v2_hosts.listing(conn, "onboarded")["rows"])) == (1, 2)
            fails = vn.FAILS
            assert row(conn)["ok"] is True
            # 分子跟清單的條件對不上（這裡讓分子多數一台）就要紅
            monkeypatch.setattr(v2_onboard, "progress", lambda c: {**pg, "server": {**pg["server"], "onboarded": 2}})
            assert row(conn)["ok"] is False
            vn.FAILS = fails
        finally:
            conn.close()
