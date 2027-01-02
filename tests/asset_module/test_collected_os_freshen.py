"""2.072.0：實測 OS 以主機自己回報的 /etc/os-release 為準（使用者 12-01：納管後以系統真實最新的資料為主）。

測試資料：hardware.os 是 VMware 客體類型（「Red Hat Enterprise Linux 8 (64-bit)」），主機自己回報 rhel 9.4，
舊規則一律 hardware 優先，畫面大版本錯。Antigravity 審查後：不比時間、以整台找、版號無效不採用、IP 重用不採用。
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import collected_os as co  # noqa: E402
import db  # noqa: E402

GROUP = [{"asset_serial": "S1", "ip": "10.99.1.18"}, {"asset_serial": "S2", "ip": "10.99.1.19"}]
OLD = {"platform": "linux", "os": "Red Hat Enterprise Linux 8 (64-bit)", "collected_at": "2026-12-01 10:00:00",
       "via_serial": "S1", "via_ip": "10.99.1.18", "strong": False, "source": "collect"}


def _acct(platform="linux", os="Red Hat Enterprise Linux 9.4", at="2026-10-22 01:00:00", serial="S2", ip="10.99.1.19", ver=True):
    return {"platform": platform, "os": os, "collected_at": at, "via_serial": serial, "via_ip": ip,
            "strong": True, "source": "collect", "has_version": ver}


def test_主機自己回報的版本優先_不比試連時間():
    got = co._freshen(OLD, GROUP, {"S2": _acct()}, {})        # 帳號收集時間比 collect_checked_at 舊也要換
    assert got["os"] == "Red Hat Enterprise Linux 9.4" and got["freshened_from"] == OLD["os"]
    assert got["strong"] is True and got["via_serial"] == "S2", "換了就是實測、來源改成帳號收集那筆"


def test_以整台找_兄弟登記的帳號收集也算():
    assert co._freshen(OLD, GROUP, {}, {"10.99.1.19": _acct()})["os"].endswith("9.4")


def test_IP重用_紀錄屬於別台序號就不採用():
    assert co._freshen(OLD, GROUP, {}, {"10.99.1.18": _acct(serial="OTHER", ip="10.99.1.18")}) is OLD


def test_版號無效或平台不同_不換():
    assert co._freshen(OLD, GROUP, {"S1": _acct(ver=False, os="Red Hat Enterprise Linux")}, {}) is OLD
    assert co._freshen(OLD, GROUP, {"S1": _acct(platform="windows", os="Windows Server 2019")}, {}) is OLD
    assert co._freshen(None, GROUP, {"S1": _acct()}, {}) is None


def test_有效版號判斷與顯示名稱():
    assert co._valid_version("unknown") == "" and co._valid_version(None) == "" and co._valid_version(" 9.4 ") == "9.4"
    assert co._os_release_name("rhel", "9.4") == "Red Hat Enterprise Linux 9.4"
    assert co._os_release_name("debian", "unknown") == "Debian"
    assert co._os_release_name("weird", "1") is None


def test_整合_measured_for_與_measured_map_同一個答案():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        db.insert_hardware(c, asset_serial="S1", hostname="lx1", ip="10.99.1.18", os="Red Hat Enterprise Linux 8 (64-bit)",
                           asset_status="使用中")
        c.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = '2026-12-01 10:00:00', os_cia = 'RHEL' WHERE asset_serial = 'S1'")
        cols = {r[1] for r in c.execute("PRAGMA table_info(host_account)")}
        row = {"asset_serial": "S1", "ip": "10.99.1.18", "username": "root", "os_family": "rhel", "os_id": "rhel",
               "os_version": "9.4", "last_seen": "2026-10-22 01:00:00"}
        row = {k: v for k, v in row.items() if k in cols}
        c.execute(f"INSERT INTO host_account ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        c.commit()
        one = co.measured_for(c, "S1")
        fleet = co._measured_map(c)
        assert one["os"] == "Red Hat Enterprise Linux 9.4", one
        assert fleet["S1"]["os"] == one["os"], "單台與全機隊同一套規則"
        c.close()
