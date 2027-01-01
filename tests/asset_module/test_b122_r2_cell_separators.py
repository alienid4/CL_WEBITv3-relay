"""W-B122-BE-R2（複審 H2／M3）：整格用逗號以外的分隔字元時，排程收集的 VMware 過濾也要擋。

drop_vmware_targets 把整格原字串（例 `10.99.9.21;10.99.9.20`）交給 vmware_targets；以前只有含逗號才拆格，
分號、半形斜線、全形斜線、頓號、空白、換行分隔的整串拿去比名單比不到 → 不擋（帳號收集、規格收集、
排程盤點、檔案傳送、目錄清理、OS 重建、週健檢清單、單台收集都經過它）。
M3：_hw_rows_by_ips 的 LIKE 預篩之後要精確確認——目標 10.99.9.2 不可因為格內有 10.99.9.21／10.99.9.20 就被擋。
例子位址一律 10.99.x；DNS 假掉，不連任何主機。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

SEPS = {"逗號": ", ", "分號": ";", "半形斜線": "/", "全形斜線": "／", "頓號": "、", "空白": " ", "換行": "\n"}
A, B = "10.99.9.21", "10.99.9.20"          # B 在 vCenter ESXi 名單上


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(oe, "_resolve_ips", lambda part: ({part} if oe.onboard_ipv4(part) == part else set()))
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _vc(conn, esxi_host):
    conn.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                 (json.dumps({"esxi_host": esxi_host}),))
    conn.commit()


def _cell(conn, sep, serial="V1"):
    cell = f"{A}{sep}{B}"
    db.insert_hardware(conn, asset_serial=serial, ip=cell, hostname="h-" + serial.lower(), environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, B)
    return cell


@pytest.mark.parametrize("name", list(SEPS))
def test_H2_整格各種分隔_drop_vmware_targets_擋(conn, name):
    cell = _cell(conn, SEPS[name])
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "V1", "ip": cell}])
    assert kept == [] and [s["asset_serial"] for s in skipped] == ["V1"], (name, cell)


@pytest.mark.parametrize("name", list(SEPS))
def test_H2_整格各種分隔_vmware_targets_擋(conn, name):
    cell = _cell(conn, SEPS[name])
    assert cell in oe.vmware_targets(conn, [cell]), (name, cell)


@pytest.mark.parametrize("name", ["分號", "全形斜線", "換行"])
def test_H2_呼叫端_帳號收集目標清單_不含(conn, name):
    import account_inventory

    _cell(conn, SEPS[name])
    assert [r["asset_serial"] for r in account_inventory._targets(conn)] == []


@pytest.mark.parametrize("name", ["分號", "頓號", "空白"])
def test_H2_呼叫端_週健檢清單_標成VMware排除(conn, name):
    import account_inventory

    _cell(conn, SEPS[name])
    got = account_inventory.list_collectable_hosts(conn)
    assert len(got) == 1 and got[0]["vmware"] is True and got[0]["excluded"] is True, got


@pytest.mark.parametrize("name", list(SEPS))
def test_H2_都不在名單_不誤擋(conn, name):
    cell = f"{A}{SEPS[name]}{B}"
    db.insert_hardware(conn, asset_serial="G1", ip=cell, hostname="h-g1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "10.99.9.99")
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "G1", "ip": cell}])
    assert skipped == [] and len(kept) == 1


@pytest.mark.parametrize("sep", [", ", ";", "／"])
def test_H2_一個有效位址加佔位_也拆_不退回整串(conn, sep):
    """「拆出兩個以上才拆」會讓 `10.99.9.20;0.0.0.0` 變成整串去比、比不到（比原本逗號就拆還鬆）。"""
    cell = f"{B}{sep}0.0.0.0"
    db.insert_hardware(conn, asset_serial="P1", ip=cell, hostname="h-p1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, B)
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "P1", "ip": cell}])
    assert kept == [] and len(skipped) == 1


def test_H2_單一位址與主機名_照舊不拆(conn):
    db.insert_hardware(conn, asset_serial="S1", ip=A, hostname="esx-s1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "esx-s1.example.local")
    assert A in oe.vmware_targets(conn, [A])                 # 單一位址：登記主機名對到名單（FQDN／短名互通）
    assert "esx-s1" in oe.vmware_targets(conn, ["esx-s1"])   # 主機名本身
    assert oe.vmware_targets(conn, [""]) == {}


# ---------------------------------------------------------------- M3：LIKE 預篩後的精確確認
def test_M3_目標是前綴_格內只有更長的位址_不擋(conn):
    db.insert_hardware(conn, asset_serial="V1", ip=f"{A}, {B}", hostname="h-v1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, B)
    assert oe._hw_rows_by_ips(conn, ["10.99.9.2"]) == []
    assert oe.vmware_cell_reason(conn, ["10.99.9.2"]) is None
    assert oe.platform_refusal(conn, "10.99.9.2", "10.99.9.2", platform="linux") is None
    # 對照：真的在格內的位址照擋
    assert oe.vmware_cell_reason(conn, [A])
