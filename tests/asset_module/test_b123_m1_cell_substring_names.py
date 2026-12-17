"""W-B123-M1（複審 97d67860 中級缺口，天條）：主機名片段的認定再補幾種寫法。

97d67860 每段要「整段完全符合」才算主機名，`esx-n1:22:22`、`root@esx-n1`、`esx-n1:ssh`、`esx-n1(舊)`、
`esx-n1（舊）`、`主機esx-n1` 都認不出 → 名單上有 esx-n1 也放行（R2／R3／R4 三版都漏）。
改成在每段裡找出所有像主機名的子字串（英數開頭、至少一個英文字母、本身不是位址）。
單一目標（沒有分隔字元）也先全形轉半形：整格只寫 `ｅｓｘ－ｎ１`、名單只有 esx-n1 要擋。
多擋的代價（多出 root、ssh 這種片段去比名單與解析）用解析次數表釘住。例子位址一律 10.99.x；DNS 假掉。
"""
import json
import socket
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


def _hw(conn, serial, ip, hostname, os_="Red Hat Enterprise Linux 8"):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, hostname=hostname,
                       environment="測試", asset_status="使用中", collect_ok=1, os=os_)


FRAGS = ["esx-n1:22:22", "root@esx-n1", "esx-n1:ssh", "esx-n1(舊)", "esx-n1（舊）", "主機esx-n1", "主機esx-n1:22"]


# ---------------------------------------------------------------- (a) 段內子字串
@pytest.mark.parametrize("frag", FRAGS)
def test_子字串_無登記目標_擋(conn, frag):
    cell = f"{frag}, 10.99.9.50"
    _vc(conn, "esx-n1")
    assert cell in oe.vmware_targets(conn, [cell]), (cell, oe._split_cell_target(cell))


@pytest.mark.parametrize("frag", FRAGS)
def test_子字串_登記格經drop擋(conn, frag):
    cell = f"{frag}, 10.99.9.50"
    _hw(conn, "M1", cell, "h-m1")
    _vc(conn, "esx-n1")
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "M1", "ip": cell}])
    assert kept == [] and len(skipped) == 1, cell


def test_子字串_拆出的片段():
    assert oe._split_cell_target("root@esx-n1, 10.99.9.50") == [
        "10.99.9.50", "root", "esx-n1", "root@esx-n1, 10.99.9.50"]
    assert oe._split_cell_target("esx-n1:22:22, 10.99.9.50") == ["10.99.9.50", "esx-n1", "esx-n1:22:22, 10.99.9.50"]
    assert oe._split_cell_target("主機esx-n1, 10.99.9.50") == ["10.99.9.50", "esx-n1", "主機esx-n1, 10.99.9.50"]


def test_子字串_位址帶埠號_歸位址_不當主機名():
    # ips_of 整段認不出 `10.99.9.51:22`；段內子字串是位址 → 收進位址（不漏），純數字片段（22、9300、7.0）不算
    assert oe._split_cell_target("10.99.9.51:22, 10.99.9.50") == [
        "10.99.9.50", "10.99.9.51", "10.99.9.51:22, 10.99.9.50"]
    assert oe._split_cell_target("9300 7.0") == ["9300 7.0"]


def test_子字串_位址帶埠號_在名單上_擋(conn):
    _vc(conn, "10.99.9.51")
    cell = "10.99.9.51:22, 10.99.9.50"
    assert cell in oe.vmware_targets(conn, [cell])
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "X", "ip": cell}])
    assert kept == [] and len(skipped) == 1


# ---------------------------------------------------------------- (b) 單一目標全形轉半形
def test_單一目標_全形_名單只有半形_擋(conn):
    _vc(conn, "esx-n1")
    assert "ｅｓｘ－ｎ１" in oe.vmware_targets(conn, ["ｅｓｘ－ｎ１"])


def test_單一目標_全形_經drop也擋(conn):
    _vc(conn, "esx-n1")
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "X", "ip": "ｅｓｘ－ｎ１"}])
    assert kept == [] and len(skipped) == 1


def test_單一目標_半形_照舊整串一個():
    assert oe._split_cell_target("esx-n1") == ["esx-n1"]
    assert oe._split_cell_target("ｅｓｘ－ｎ１") == ["ｅｓｘ－ｎ１", "esx-n1"]


# ---------------------------------------------------------------- (c)(i) 不誤擋
@pytest.mark.parametrize("target", ["Cisco Catalyst 9300", "10.99.9.71, 10.99.9.70", "srv-app01", "esx-n9",
                                    "(srv-app01), 10.99.9.70", "root@srv-app01, 10.99.9.70", "srv-app01:ssh, 10.99.9.70",
                                    "ｓｒｖ－ａｐｐ０１"])
def test_不誤擋_名單與登記都沒有(conn, target):
    _vc(conn, "esx-n1", "10.99.9.50")
    _hw(conn, "R1", "10.99.9.70", "srv-app01")
    assert oe.vmware_targets(conn, [target]) == {}, target


# ---------------------------------------------------------------- (c)(ii) 名稱解析次數（假的 getaddrinfo 計數）
#: (格子, 送去解析的名稱)。W-B122-BE-R6（中 1）起：只有「整段去包裝、去埠號後就是乾淨主機名」的才解析，
#: 段內切出來的子字串（root、ssh、主機esx-n1 的 esx-n1、esx-n1（舊） 的 esx-n1）只比名單與登記。註解：97d67860／6681a1df 的次數。
RESOLVE_COUNT = [
    ("10.99.9.21, 10.99.9.20", []),                                  # 0／0
    ("10.99.9.50", []),                                              # 0／0
    ("esx-n1", ["esx-n1"]),                                          # 1／1
    ("esx-n1, 10.99.9.50", ["esx-n1"]),                              # 1／1
    ("Cisco Catalyst 9300", ["Cisco", "Catalyst"]),                  # 2／2
    ("(srv-app01), 10.99.9.70", ["srv-app01"]),                      # 1／1
    ("root@srv-app01, 10.99.9.70", []),                              # 0／2
    ("esx-n1:ssh, 10.99.9.50", []),                                  # 0／2
    ("esx-n1:22:22, 10.99.9.50", ["esx-n1"]),                        # 0／1（整段去掉 :22:22 就是乾淨主機名）
    ("主機esx-n1, 10.99.9.50", []),                                  # 0／1
    ("esx-n1（舊）, 10.99.9.50", []),                                # 0／1
    ("ｅｓｘ－ｎ１", ["esx-n1"]),                                      # 1／2（全形原字串不解析，半形那個解析）
]


@pytest.mark.parametrize("cell,expect", RESOLVE_COUNT)
def test_名稱解析次數(tmp_path, monkeypatch, cell, expect):
    calls: list[str] = []

    def fake_gai(host, *a, **k):
        calls.append(host)
        raise socket.gaierror(socket.EAI_NONAME, "fake")

    monkeypatch.setattr(socket, "getaddrinfo", fake_gai)
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    try:
        _vc(c, "10.99.9.20")
        oe.vmware_targets(c, [cell])
    finally:
        c.close()
    assert sorted(calls) == sorted(expect), (cell, calls)
    assert not any(oe._CELL_SEP.search(x) for x in calls), calls
