"""W-B122-BE-R3（複審 H3，天條）：一格主機名與位址混寫時，主機名那段也要拿去比 vCenter ESXi 名單。

vCenter 名單上有 esx-n1，目標或登記格寫 `esx-n1, 10.99.9.50`（.50 沒登記）——以前只取位址、丟掉主機名 → 不擋，
收集端照 .50 去連。一格兩個主機名（`esx-n1;esx-n2`）同樣不擋。寧可多擋。
另外把三處分隔字元（onboard_eligibility._CELL_SEP、manage_state.ips_of、collect_dispatch._IP_CELL_SPLIT）釘成同一組。
例子位址一律 10.99.x；DNS 假掉，不連任何主機。
"""
import inspect
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402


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


def _vc(conn, *hosts):
    for h in hosts:
        conn.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                     (json.dumps({"esxi_host": h}),))
    conn.commit()


def _hw(conn, serial, ip, hostname=None):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, hostname=hostname or ("h-" + serial.lower()),
                       environment="測試", asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")


MIXED = ["esx-n1, 10.99.9.50", "esx-n1 10.99.9.50", "esx-n1;10.99.9.50", "10.99.9.50/esx-n1",
         "esx-n1;esx-n2", "esx-n1.example.local, 10.99.9.50", "10.99.9.50、esx-n1", "esx-n1\n10.99.9.50"]


# ---------------------------------------------------------------- ① 無登記，目標字串混寫
@pytest.mark.parametrize("target", MIXED)
def test_H3_無登記_混寫目標_vmware_targets擋(conn, target):
    _vc(conn, "esx-n1")
    assert target in oe.vmware_targets(conn, [target]), target


@pytest.mark.parametrize("target", MIXED)
def test_H3_無登記_混寫目標_drop_vmware_targets擋(conn, target):
    _vc(conn, "esx-n1")
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "X", "ip": target}])
    assert kept == [] and len(skipped) == 1, target


def test_H3_兩個主機名_第二個才在名單_擋(conn):
    _vc(conn, "esx-n2")
    assert "esx-n1;esx-n2" in oe.vmware_targets(conn, ["esx-n1;esx-n2"])


def test_H3_名單寫FQDN_格內寫短名_擋(conn):
    _vc(conn, "esx-n1.example.local")
    assert "esx-n1, 10.99.9.50" in oe.vmware_targets(conn, ["esx-n1, 10.99.9.50"])


# ---------------------------------------------------------------- ② 登記格混寫，經呼叫端
@pytest.mark.parametrize("cell", ["esx-n1, 10.99.9.50", "esx-n1;10.99.9.50", "10.99.9.50／esx-n1"])
def test_H3_登記格混寫_drop_vmware_targets擋(conn, cell):
    _hw(conn, "M1", cell)
    _vc(conn, "esx-n1")
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "M1", "ip": cell}])
    assert kept == [] and len(skipped) == 1, cell


def test_H3_登記格混寫_帳號收集目標不含(conn):
    import account_inventory

    _hw(conn, "M1", "esx-n1, 10.99.9.50")
    _vc(conn, "esx-n1")
    assert [r["asset_serial"] for r in account_inventory._targets(conn)] == []


def test_H3_登記格混寫_週健檢清單標成VMware(conn):
    import account_inventory

    _hw(conn, "M1", "esx-n1;10.99.9.50")
    _vc(conn, "esx-n1")
    got = account_inventory.list_collectable_hosts(conn)
    assert len(got) == 1 and got[0]["vmware"] is True and got[0]["excluded"] is True, got


# ---------------------------------------------------------------- ③ 第二個位址才在名單（不可只取第一個）
@pytest.mark.parametrize("sep", [", ", ";", "/", " "])
def test_R2_5_無登記_第二個位址才在名單_擋(conn, sep):
    target = f"10.99.9.61{sep}10.99.9.60"
    _vc(conn, "10.99.9.60")
    assert target in oe.vmware_targets(conn, [target]), target
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "X", "ip": target}])
    assert kept == [] and len(skipped) == 1


# ---------------------------------------------------------------- ④ 不誤擋、單一值行為不變
@pytest.mark.parametrize("target", ["esx-n9, 10.99.9.70", "esx-n9;esx-n8", "Cisco Catalyst 9300", "esx-n9",
                                    "10.99.9.70", "10.99.9.70/24"])
def test_不誤擋_都不在名單(conn, target):
    _vc(conn, "esx-n1", "10.99.9.50")
    assert oe.vmware_targets(conn, [target]) == {}, target


def test_單一主機名_單一位址_照舊整串一個():
    assert oe._split_cell_target("esx-n1") == ["esx-n1"]
    assert oe._split_cell_target("esx-n1.example.local.") == ["esx-n1.example.local."]
    assert oe._split_cell_target("10.99.9.50") == ["10.99.9.50"]
    assert oe._split_cell_target(" 10.99.9.50 ") == [" 10.99.9.50 "]
    assert oe._split_cell_target("") == [""]
    assert oe._split_cell_target(None) == [None]


def test_斜線網段寫法_仍取位址_數字片段不當主機名(conn):
    # R4（H4）：最後一律附原字串
    assert oe._split_cell_target("10.99.9.20/24") == ["10.99.9.20", "10.99.9.20/24"]
    _vc(conn, "10.99.9.20")
    assert "10.99.9.20/24" in oe.vmware_targets(conn, ["10.99.9.20/24"])


def test_設備型號名_拆成英文字片段_數字不算():
    assert oe._split_cell_target("Cisco Catalyst 9300") == ["Cisco", "Catalyst", "Cisco Catalyst 9300"]


def test_主機名含底線也算():
    assert oe._split_cell_target("SRV_01, 10.99.9.50") == ["10.99.9.50", "SRV_01", "SRV_01, 10.99.9.50"]


# ---------------------------------------------------------------- (3) 三處分隔字元同一組
def _char_class(pattern: str) -> set[str]:
    m = re.search(r"\[([^\]]+)\]", pattern)
    assert m, pattern
    body, out, i = m.group(1), set(), 0
    while i < len(body):
        if body[i] == "\\":
            out.add(body[i:i + 2])
            i += 2
        else:
            out.add(body[i])
            i += 1
    return out


def test_三處分隔字元同一組():
    import collect_dispatch as cd

    ms_src = inspect.getsource(manage_state._ips_of_cached.__wrapped__)
    ms_pat = re.search(r're\.split\(r"([^"]+)"', ms_src).group(1)
    a = _char_class(oe._CELL_SEP.pattern)
    b = _char_class(ms_pat)
    c = _char_class(cd._IP_CELL_SPLIT.pattern)
    assert a == b == c, (a, b, c)
    assert {",", ";", "／", "/", "、", "\\s"} <= a
