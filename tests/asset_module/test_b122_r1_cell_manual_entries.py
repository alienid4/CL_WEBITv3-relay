"""W-B122-BE-R1（獨立審查 W-R122-BE H1）：人工入口也要擋「同一格的其他位址」。

資產登記一格寫兩個位址（10.99.9.21, 10.99.9.20）、vCenter ESXi 名單只認得 .20，人工打 .21：
密碼試探（batch-probe）、預檢（precheck）、單台納管、即時檢測、納管後健檢、共用判定
（vmware_targets／login_targets／platform_refusal）都要擋、零次連線。
判定只有一份：onboard_eligibility.cell_vmware_reason（收集分派的 _vmware_cell 也呼叫它）。
M1：名單寫 FQDN、登記寫短名；退役那筆的主機名在名單上——都要擋。
例子位址一律 10.99.x；DNS 以 env 夾具假掉，不連任何主機。
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from test_v2_port_b23 import ROOT

sys.path.insert(0, str(ROOT / "tests" / "asset_module"))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

from test_v2_port_b23_review4 import env  # noqa: E402,F401  (fixture：假 onboard／revoke／win，記每一次連線)

import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

TARGET = "10.99.9.21"   # 人工要打的位址（不在名單上）
SIBLING = "10.99.9.20"  # 同一格的另一個位址（在 vCenter ESXi 名單上）
CELL = f"{TARGET}, {SIBLING}"


def _no_dns(monkeypatch):
    monkeypatch.setattr(oe, "_resolve_ips", lambda part: ({part} if oe.onboard_ipv4(part) == part else set()))
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())


def _vc(conn, esxi_host):
    conn.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                 (json.dumps({"esxi_host": esxi_host}),))
    conn.commit()


@pytest.fixture
def conn(tmp_path, monkeypatch):
    _no_dns(monkeypatch)
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _cell_world(conn, hostname="h-v1", status="使用中", vc=SIBLING):
    db.insert_hardware(conn, asset_serial="V1", ip=CELL, hostname=hostname, environment="測試",
                       asset_status=status, collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, vc)


# ---------------------------------------------------------------- 共用判定（函式層）
def test_H1_vmware_targets_同格其他位址在名單_擋(conn):
    _cell_world(conn)
    assert TARGET in oe.vmware_targets(conn, [TARGET])
    assert TARGET in oe.vmware_targets(conn, [TARGET], reverse=True)


def test_H1_login_targets_拒絕(conn):
    _cell_world(conn)
    ips, why = oe.login_targets(conn, TARGET)
    assert ips == [] and why and "VMware" in why


def test_H1_platform_refusal_單獨呼叫也拒絕(conn):
    _cell_world(conn)
    why = oe.platform_refusal(conn, TARGET, TARGET, platform="linux")
    assert why and "VMware" in why, why


def test_H1_即時檢測的判定_擋(conn):
    import routers.system as rs

    _cell_world(conn)
    assert TARGET in rs._vmware_targets(conn, [TARGET])


def test_H1_收集端也走同一支(conn):
    import collect_dispatch as cd

    _cell_world(conn)
    assert cd._vmware_cell(conn, TARGET, oe.esxi_host_names(conn)) is True


def test_H1_都不在名單_不誤擋(conn):
    _cell_world(conn, vc="10.99.9.99")
    assert oe.vmware_targets(conn, [TARGET]) == {}
    ips, why = oe.login_targets(conn, TARGET)
    assert why is None and ips == [TARGET]
    assert oe.platform_refusal(conn, TARGET, TARGET, platform="linux") is None


def test_H1_名單讀不到_不放行(conn, monkeypatch):
    _cell_world(conn)

    def _boom(_c):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(oe, "esxi_host_names", _boom)
    with pytest.raises(sqlite3.OperationalError):
        oe.vmware_targets(conn, [TARGET])
    with pytest.raises(sqlite3.OperationalError):          # 同格比對自己也不可把讀不到當成沒有（platform_refusal 靠它 fail-closed）
        oe.vmware_cell_reason(conn, [TARGET])
    ips, why = oe.login_targets(conn, TARGET)
    assert ips == [] and why == oe.ELIGIBILITY_FAIL_ERROR
    assert oe.platform_refusal(conn, TARGET, TARGET, platform="linux") == oe.ELIGIBILITY_FAIL_ERROR


def test_H1_登記讀不到_不放行(conn):
    _cell_world(conn)
    with pytest.raises(sqlite3.DatabaseError):
        oe.vmware_cell_reason(_HwLocked(conn), [TARGET])
    assert oe.platform_refusal(_HwLocked(conn), TARGET, TARGET, platform="linux") == oe.ELIGIBILITY_FAIL_ERROR


class _HwLocked:
    """讀 hardware 時丟「database is locked」，其他照常。"""

    def __init__(self, real):
        self._real = real

    def execute(self, sql, *a, **kw):
        if "FROM hardware" in sql:
            raise sqlite3.OperationalError("database is locked")
        return self._real.execute(sql, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_H1_納管後健檢_不探測(conn, monkeypatch):
    import health_probe
    import post_onboard

    _cell_world(conn)
    probed = []
    monkeypatch.setattr(post_onboard, "_collect_one", lambda c, job, sn: (True, "ok"))
    monkeypatch.setattr(health_probe, "check_one", lambda ip, **k: probed.append(ip) or {})
    post_onboard.run_now(conn, "V1", source="onboard")
    assert probed == []


# ---------------------------------------------------------------- M1：主機名、退役
def test_M1_名單寫FQDN_登記主機名是短名_擋(conn):
    db.insert_hardware(conn, asset_serial="V2", ip=TARGET, hostname="esx-v2", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "esx-v2.example.local")
    rows = [{"hostname": "esx-v2", "ip": TARGET}]
    assert oe.cell_vmware_reason(rows, oe.esxi_host_names(conn))
    import collect_dispatch as cd
    assert cd._vmware_cell(conn, TARGET, oe.esxi_host_names(conn)) is True


def test_M1_退役那筆主機名在名單_現役那筆不在_擋(conn):
    import collect_dispatch as cd

    db.insert_hardware(conn, asset_serial="OLD", ip=TARGET, hostname="esx-old", environment="測試",
                       asset_status="報廢", os="Red Hat Enterprise Linux 8")
    db.insert_hardware(conn, asset_serial="NEW", ip=TARGET, hostname="h-new", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "esx-old")
    assert cd._vmware_cell(conn, TARGET, oe.esxi_host_names(conn)) is True
    assert TARGET in oe.vmware_targets(conn, [TARGET])


def test_M1_退役那筆同格其他位址在名單_擋(conn):
    import collect_dispatch as cd

    db.insert_hardware(conn, asset_serial="OLD", ip=CELL, hostname="h-old", environment="測試",
                       asset_status="報廢", os="Red Hat Enterprise Linux 8")
    db.insert_hardware(conn, asset_serial="NEW", ip=TARGET, hostname="h-new", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, SIBLING)
    assert cd._vmware_cell(conn, TARGET, oe.esxi_host_names(conn)) is True
    assert oe.platform_refusal(conn, TARGET, TARGET, platform="linux")


# ---------------------------------------------------------------- HTTP 端點（零次連線）
def _seed(tmp):
    c = db.get_connection(Path(tmp) / "t.db")
    db.insert_hardware(c, asset_serial="V1", ip=CELL, hostname="h-v1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(c, SIBLING)
    c.close()


def test_H1_端點_密碼試探_預檢_單台納管_都不連(env):
    client, tried, tmp = env
    _seed(tmp)
    bp = client.post("/api/onboard/batch-probe", json={"ips": [TARGET], "username": "root", "passwords": ["x1x"]})
    assert bp.status_code == 200, bp.text
    row = bp.json()["results"][0]
    assert row["matched_password_index"] is None and "VMware" in (row.get("error") or ""), row
    pc = client.post("/api/onboard/precheck", json={"ips": [TARGET], "username": "root", "password": "x1x"})
    assert pc.status_code == 200, pc.text
    prow = pc.json()["results"][0]
    assert prow["onboardable"] is False, prow
    ob = client.post("/api/onboard", json={"ip": TARGET, "platform": "linux", "username": "root", "password": "x1x"})
    assert ob.status_code == 400 and "VMware" in ob.text, ob.text
    assert tried == [], tried
