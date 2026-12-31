"""U206④：同一個位址有現役與退役兩筆登記時，服務與軟體收集挑現役那筆（以前資料會掛到退役那筆）。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import machine_scope  # noqa: E402
import service_inventory  # noqa: E402
import software_inventory  # noqa: E402

IP = "10.99.3.1"
PICKERS = {"service": service_inventory._resolve_targets, "software": software_inventory._resolve_targets}


@pytest.fixture()
def make(tmp_path):
    made = []

    def _make(*registrations):
        p = tmp_path / f"t{len(made)}.db"
        db.init_db(p)
        conn = db.get_connection(p)
        made.append(conn)
        for serial, status in registrations:
            db.insert_hardware(conn, asset_serial=serial, hostname=f"h-{serial}", ip=IP,
                               asset_status=status, collect_ok=1)
        conn.commit()
        return conn

    yield _make
    for c in made:
        c.close()


def _picked(kind, conn, only=None):
    return [t["asset_serial"] for t in PICKERS[kind](conn, only)]


@pytest.mark.parametrize("kind", list(PICKERS))
@pytest.mark.parametrize("registrations,live", [
    ([("A-LIVE", "使用中"), ("Z-OLD", "報廢")], "A-LIVE"),        # 退役那筆序號較大
    ([("Z-LIVE", "使用中"), ("A-OLD", "停用")], "Z-LIVE"),        # 退役那筆序號較小
    ([("HW-001", "閒置"), ("DYN-001", "使用中")], "DYN-001"),     # 退役那筆是 CIA 登記、現役不是
])
def test_同位址有現役_批次挑現役(make, kind, registrations, live):
    assert _picked(kind, make(*registrations)) == [live]


@pytest.mark.parametrize("kind", list(PICKERS))
def test_只有退役登記_照舊收一筆(make, kind):
    assert _picked(kind, make(("Z-OLD", "報廢"), ("A-OLD", "停用"))) == ["A-OLD"]
    assert _picked(kind, make(("DYN-001", "報廢"), ("HW-001", "停用"))) == ["HW-001"]


@pytest.mark.parametrize("kind", list(PICKERS))
def test_指定單台退役那筆_照指定(make, kind):
    conn = make(("A-LIVE", "使用中"), ("Z-OLD", "報廢"))
    assert _picked(kind, conn, "Z-OLD") == ["Z-OLD"]
    assert _picked(kind, conn, "A-LIVE") == ["A-LIVE"]


@pytest.mark.parametrize("kind", list(PICKERS))
def test_指定單台_即使整台展開含現役_也不蓋掉指定的那台(make, kind, monkeypatch):
    """現行的整台展開不跨退役／現役；這條釘住「指定單台不套用優先現役」，展開規則日後改了也一樣。"""
    import manage_state

    conn = make(("A-LIVE", "使用中"), ("Z-OLD", "報廢"))
    monkeypatch.setattr(manage_state, "expand_to_machines", lambda c, serials: ["A-LIVE", "Z-OLD"])
    assert _picked(kind, conn, "Z-OLD") == ["Z-OLD"]


def test_沒有退役列_原樣回傳_不呼叫現役候選():
    rows = [{"asset_serial": "A", "ip": IP, "asset_status": "使用中"}]

    def boom():
        raise AssertionError("沒有退役列時不該掃全機隊")

    assert machine_scope.prefer_live(rows, boom) is rows
