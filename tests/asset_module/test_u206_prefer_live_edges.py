"""U206④ 審查補測：多個位址時不可丟掉其他主機、位址前後空白仍對得上同位址的現役。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import service_inventory  # noqa: E402
import software_inventory  # noqa: E402

PICKERS = {"service": service_inventory._resolve_targets, "software": software_inventory._resolve_targets}


@pytest.fixture()
def make(tmp_path):
    """make((序號, 位址, 資產狀態[, collect_ok]), …)。位址照原字寫進資料庫（含前後空白）。"""
    made = []

    def _make(*registrations):
        p = tmp_path / f"t{len(made)}.db"
        db.init_db(p)
        conn = db.get_connection(p)
        made.append(conn)
        for serial, ip, status, *ok in registrations:
            db.insert_hardware(conn, asset_serial=serial, hostname=f"h-{serial}", ip=ip.strip(),
                               asset_status=status, collect_ok=ok[0] if ok else 1)
            conn.execute("UPDATE hardware SET ip = ? WHERE asset_serial = ?", (ip, serial))
        conn.commit()
        return conn

    yield _make
    for c in made:
        c.close()


def _picked(kind, conn):
    return sorted(t["asset_serial"] for t in PICKERS[kind](conn))


@pytest.mark.parametrize("kind", list(PICKERS))
def test_有退役列但沒有同位址現役_其他主機全部保留(make, kind):
    conn = make(("OLD-1", "10.99.5.1", "報廢"), ("LIVE-2", "10.99.5.2", "使用中"), ("LIVE-3", "10.99.5.3", "使用中"))
    assert _picked(kind, conn) == ["LIVE-2", "LIVE-3", "OLD-1"]


@pytest.mark.parametrize("kind", list(PICKERS))
@pytest.mark.parametrize("old_ip,live_ip", [("10.99.5.9 ", "10.99.5.9"), ("10.99.5.9", " 10.99.5.9 ")])
def test_位址前後空白_仍挑現役(make, kind, old_ip, live_ip):
    conn = make(("A-OLD", old_ip, "報廢"), ("Z-LIVE", live_ip, "使用中"))
    assert _picked(kind, conn) == ["Z-LIVE"]


@pytest.mark.parametrize("kind", list(PICKERS))
def test_現役那筆不可收集_退役那筆可收集_照舊挑退役(make, kind):
    """現況（行為未改，是否要改由使用者決定）：優先的是「現役而且可收集」的登記。"""
    conn = make(("A-LIVE", "10.99.5.20", "使用中", 0), ("Z-OLD", "10.99.5.20", "報廢", 1))
    assert _picked(kind, conn) == ["Z-OLD"]
