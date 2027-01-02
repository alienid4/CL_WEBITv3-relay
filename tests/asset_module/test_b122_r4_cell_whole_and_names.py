"""W-B122-BE-R4（複審 H4／H5，天條）。

H4：格子有分隔字元時，3484bf89 只回拆出的片段、不再拿整串比 → 修前擋得住的反而放行：
    登記 hostname 是 `ESX Host 01`（os＝VMware ESXi）、目標寫同一字串；或 vCenter 名單上就寫 `ESX Host 01`。
    修法：回傳值一律包含原字串（整串只比名單與登記，不拿去做名稱解析）。
H5：主機名片段的認定有漏——數字開頭（`9300sw-esx`）、括號／引號包住、`:埠號`、全形英數、全形逗號黏在一起。
另把「幾種格子各做幾次名稱解析」釘住（假的 getaddrinfo 計數，不連任何主機）。例子位址一律 10.99.x。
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


WHOLE = ["ESX Host 01", "vcsa 7.0", "esx01/esx02", "esx;01", "ESXi 7"]


# ---------------------------------------------------------------- H4 整串也要比
@pytest.mark.parametrize("host", WHOLE)
def test_H4_登記主機名含分隔字元且是VMware_目標同字串_擋(conn, host):
    _hw(conn, "E1", "", host, os_="VMware ESXi 7.0.3")
    assert host in oe.vmware_targets(conn, [host]), host


@pytest.mark.parametrize("host", WHOLE)
def test_H4_名單上的名字含分隔字元_無登記_擋(conn, host):
    _vc(conn, host)
    assert host in oe.vmware_targets(conn, [host]), host


@pytest.mark.parametrize("host", WHOLE)
def test_H4_名單上的名字含分隔字元_經drop也擋(conn, host):
    _vc(conn, host)
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "X", "ip": host}])
    assert kept == [] and len(skipped) == 1, host


def test_H4_回傳一律含原字串_不重複_順序穩定():
    assert oe._split_cell_target("esx-n1, 10.99.9.50") == ["10.99.9.50", "esx-n1", "esx-n1, 10.99.9.50"]
    assert oe._split_cell_target("10.99.9.21, 10.99.9.20") == ["10.99.9.21", "10.99.9.20", "10.99.9.21, 10.99.9.20"]
    assert oe._split_cell_target("esx-n1;esx-n1") == ["esx-n1", "esx-n1;esx-n1"]


# ---------------------------------------------------------------- H5 主機名片段的認定
H5 = [("9300sw-esx", "9300sw-esx"), ("1esx", "1esx"), ("(esx-n1)", "esx-n1"), ('"esx-n1"', "esx-n1"),
      ("'esx-n1'", "esx-n1"), ("[esx-n1]", "esx-n1"), ("esx-n1:22", "esx-n1"), ("ｅｓｘ－ｎ１", "esx-n1"),
      ("esx-n1，10.99.9.51", "esx-n1"), ("「esx-n1」", "esx-n1"), ("<esx-n1>", "esx-n1")]


@pytest.mark.parametrize("frag,listed", H5)
def test_H5_片段寫法_名單上有_擋(conn, frag, listed):
    cell = f"{frag}, 10.99.9.50"
    _vc(conn, listed)
    assert cell in oe.vmware_targets(conn, [cell]), (cell, oe._split_cell_target(cell))


@pytest.mark.parametrize("frag,listed", H5)
def test_H5_片段寫法_登記格經drop擋(conn, frag, listed):
    cell = f"{frag}, 10.99.9.50"
    _hw(conn, "M1", cell, "h-m1")
    _vc(conn, listed)
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "M1", "ip": cell}])
    assert kept == [] and len(skipped) == 1, cell


def test_H5_拆出的片段():
    assert oe._split_cell_target("(esx-n1), 10.99.9.50") == ["10.99.9.50", "esx-n1", "(esx-n1), 10.99.9.50"]
    assert oe._split_cell_target("esx-n1:22, 10.99.9.50") == ["10.99.9.50", "esx-n1", "esx-n1:22, 10.99.9.50"]
    got = oe._split_cell_target("esx-n1，10.99.9.51, 10.99.9.50")
    assert got[:3] == ["10.99.9.51", "10.99.9.50", "esx-n1"], got
    assert "9300sw-esx" in oe._split_cell_target("9300sw-esx, 10.99.9.50")


# ---------------------------------------------------------------- 不誤擋
@pytest.mark.parametrize("target", ["Cisco Catalyst 9300", "10.99.9.71, 10.99.9.70", "esx-n9", "srv-app01, 10.99.9.70",
                                    "(srv-app01), 10.99.9.70", "ESX Host 02", "9300 7.0"])
def test_不誤擋_名單與登記都沒有(conn, target):
    _vc(conn, "esx-n1", "10.99.9.50", "ESX Host 01")
    _hw(conn, "R1", "10.99.9.70", "srv-app01")
    assert oe.vmware_targets(conn, [target]) == {}, target


def test_純數字片段_不當主機名():
    got = oe._split_cell_target("9300 7.0")
    assert got == ["9300 7.0"], got


# ---------------------------------------------------------------- 名稱解析次數（假的 getaddrinfo 計數）
RESOLVE_COUNT = [
    ("10.99.9.21, 10.99.9.20", []),
    ("10.99.9.50", []),
    ("esx-n1", ["esx-n1"]),
    ("esx-n1, 10.99.9.50", ["esx-n1"]),
    ("Cisco Catalyst 9300", ["Cisco", "Catalyst"]),
    ("ESX Host 01", ["ESX", "Host"]),
    ("(esx-n1), 10.99.9.50", ["esx-n1"]),
]


@pytest.mark.parametrize("cell,expect", RESOLVE_COUNT)
def test_名稱解析次數_整串不解析(tmp_path, monkeypatch, cell, expect):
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
