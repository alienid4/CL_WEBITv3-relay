"""U93（2.116.0）：2.1 主機清單每列帶 ocp 旗標——OpenShift 節點標「OCP 節點」、批次納管排除。
判定跟批次納管同一套（onboard_eligibility.OcpIndex：登記 OS CoreOS／用途寫 OCP 節點／人工指定），VMware 天條優先。
只多一個旗標：頁籤筆數、列數不變。全部假資料（10.99.x）。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import v2_hosts  # noqa: E402


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    hw = [
        dict(asset_serial="L-1", hostname="web01", ip="10.99.1.1", os="Red Hat Enterprise Linux 9", asset_status="使用中"),
        dict(asset_serial="O-1", hostname="node-a1", ip="10.99.2.1", os="Red Hat Enterprise Linux CoreOS", asset_status="使用中"),
        dict(asset_serial="O-2", hostname="host-x9", ip="10.99.2.2", os="Linux", asset_status="使用中",
             asset_purpose="OCP 4.12 demo-nh Worker01"),
        dict(asset_serial="A-1", hostname="host-x8", ip="10.99.2.3", os="Linux", asset_status="使用中",
             asset_purpose="OCP4.12 demo-bq1 AP 09"),           # AP 機是一般主機（不是節點），不標
        dict(asset_serial="E-1", hostname="esx01", ip="10.99.3.1", os="VMware ESXi 7.0", asset_status="使用中"),
    ]
    for h in hw:
        db.insert_hardware(c, **h)
    c.commit()
    yield c
    c.close()


def test_OCP節點有旗標_一般Linux與ESXi沒有(conn):
    rows = {r["name"]: r for r in v2_hosts.listing(conn, "all", size=0)["rows"]}
    assert rows["node-a1"]["ocp"] is True            # 登記 OS 是 CoreOS
    assert rows["host-x9"]["ocp"] is True         # 用途寫 OCP 節點（2.114.1 U91 規則）
    assert rows["web01"]["ocp"] is False
    assert rows["host-x8"]["ocp"] is False
    assert rows["esx01"]["ocp"] is False and rows["esx01"]["vmware"] is True   # VMware 天條優先，不標 OCP
    assert all("ocp" in r and set(r) <= set(v2_hosts.LIST_FIELDS) for r in rows.values())


def test_加旗標不改台數(conn):
    r = v2_hosts.listing(conn, "all", size=0)
    assert r["total"] == len(r["rows"]) == 5
