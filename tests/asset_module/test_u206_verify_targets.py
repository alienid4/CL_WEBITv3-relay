"""U206④ 的數字核對不變式：服務／軟體收集挑出的對象裡，同位址有現役登記時不可以是退役那筆。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import machine_scope  # noqa: E402
import verify_numbers as vn  # noqa: E402

IP = "10.99.3.2"


def _conn(tmp_path):
    p = tmp_path / "v.db"
    db.init_db(p)
    conn = db.get_connection(p)
    for serial, status in (("A-LIVE", "使用中"), ("Z-OLD", "報廢")):
        db.insert_hardware(conn, asset_serial=serial, hostname=f"h-{serial}", ip=IP,
                           asset_status=status, collect_ok=1)
    conn.commit()
    return conn


def _verify(conn):
    before = len(vn.RESULTS)
    vn.check_collect_targets_prefer_live(conn)
    return [(r["name"], r["ok"]) for r in vn.RESULTS[before:]]


def test_數字核對_正常資料全過(tmp_path):
    got = _verify(_conn(tmp_path))
    assert len(got) == 2 and all(ok for _n, ok in got), got


def test_數字核對_挑到退役會報(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    monkeypatch.setattr(machine_scope, "prefer_live", lambda rows, live_rows=None: rows)   # 拿掉判斷
    monkeypatch.setattr(machine_scope, "dedupe_targets", lambda rows, only=None: [
        r for r in rows if r["asset_serial"] == "Z-OLD"])
    before = vn.FAILS
    try:
        got = _verify(conn)
        assert len(got) == 2 and not any(ok for _n, ok in got), got
    finally:
        vn.FAILS = before
