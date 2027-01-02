"""U206：6.1 納管失敗清單，同一個位址有現役與退役兩筆登記時，主機名與窗口取現役那筆。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import onboard_failures as of  # noqa: E402

IP = "10.99.2.1"


def _rows(tmp_path, registrations):
    p = tmp_path / "t.db"
    db.init_db(p)
    conn = db.get_connection(p)
    try:
        for serial, status in registrations:
            db.insert_hardware(conn, asset_serial=serial, hostname=f"h-{serial}", ip=IP,
                               asset_status=status, user_name=f"窗口-{serial}")
        conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, "
                     "ok, stage, message, created_at) VALUES (?,'linux','u','manual','tester',0,'connect',"
                     "'Permission denied','2026-09-17 10:00:00')", (IP,))
        conn.commit()
        return of.current_failures(conn)
    finally:
        conn.close()


@pytest.mark.parametrize("registrations", [
    [("LIVE", "使用中"), ("OLD", "報廢")],      # 退役後寫入（改前會取到退役）
    [("OLD", "報廢"), ("LIVE", "使用中")],
    [("A-LIVE", "使用中"), ("Z-OLD", "停用")],  # 序號大小反過來
    [("Z-LIVE", "使用中"), ("A-OLD", "閒置")],
])
def test_同位址現役加退役_取現役那筆_不看讀取順序(tmp_path, registrations):
    live = next(s for s, st in registrations if st == "使用中")
    (row,) = _rows(tmp_path, registrations)
    assert (row["asset_serial"], row["hostname"], row["contact"]) == (live, f"h-{live}", f"窗口-{live}")


def test_只有退役登記_照舊取最後讀到的那筆(tmp_path):
    (row,) = _rows(tmp_path, [("OLD-1", "報廢"), ("OLD-2", "停用")])
    assert row["asset_serial"] == "OLD-2"
