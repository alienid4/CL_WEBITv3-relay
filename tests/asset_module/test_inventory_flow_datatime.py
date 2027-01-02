"""U206①：開始盤點前要看得到資料時間——凍結的是各台最後一次收到的資料。假資料（10.99.x）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import inventory_flow as inv  # noqa: E402


def _conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _acct(conn, ip, user, seen, gone=None):
    conn.execute("INSERT INTO host_account (ip, username, kind, last_seen, gone_at) VALUES (?,?,?,?,?)", (ip, user, "human", seen, gone))


def test_最舊與最新只看會被凍結的列(tmp_path):
    conn = _conn(tmp_path)
    _acct(conn, "10.99.1.1", "a", "2026-12-01 08:00:11")
    _acct(conn, "10.99.1.2", "b", "2026-12-29 23:10:59")
    _acct(conn, "10.99.1.3", "old", "2026-01-01 00:00:00", gone="2026-02-01 00:00:00")   # 已移除：不會凍結
    _acct(conn, "10.99.1.4", "nt", None)
    conn.commit()
    assert inv.data_time(conn, "account") == {"oldest": "2026-12-01 08:00", "newest": "2026-12-29 23:10"}


def test_沒有資料或機櫃盤點回None(tmp_path):
    conn = _conn(tmp_path)
    for kind in ("account", "software", "service", "rack"):
        assert inv.data_time(conn, kind) is None


def test_清單端點帶資料時間(tmp_path):
    from routers import v2
    conn = _conn(tmp_path)
    _acct(conn, "10.99.1.1", "a", "2026-12-01 08:00:00")
    conn.commit()
    session = conn.execute("SELECT 'tester' AS username, 'admin' AS role").fetchone()
    assert v2.v2_inv_tasks_endpoint("account", session, conn)["data_time"]["newest"] == "2026-12-01 08:00"
