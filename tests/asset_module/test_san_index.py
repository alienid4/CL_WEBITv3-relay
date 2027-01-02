"""san_index：WWPN → 交換器／埠／zone 的共用索引（2.102.0）。假資料一律 10.99.x、示範 WWPN。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import san_collector  # noqa: E402
import san_index  # noqa: E402

HOST = "c050760000000101"
TGT = "5005076812158e1a"
A, B = "10:00:00:05:1e:00:00:aa", "10:00:00:05:1e:00:00:bb"


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _sw(c, ip, name, own, members, rows):
    data = {"switch": name, "switch_wwn": own, "fabric": [{"wwn": m, "name": n} for m, n in members], "rows": rows}
    c.execute("INSERT INTO san_switch (ip, switch_name, switch_wwn, data_json) VALUES (?,?,?,?)", (ip, name, own, json.dumps(data)))


def test_從沒收過SAN():
    class _C:
        def execute(self, *a):
            raise Exception("no such table: san_switch")
    assert san_index.build(_C())["collected"] is False


def test_多台Fabric_只在zone裡_不猜接在哪台(conn):
    both = [(A, "SWA"), (B, "SWB")]
    _sw(conn, "10.99.1.1", "SWA", A, both, [{"wwpn": TGT, "switch": "SWA", "port": "2", "zones": ["Z1"]},
                                            {"wwpn": HOST, "switch": "", "port": "", "zones": ["Z1"]}])
    _sw(conn, "10.99.1.2", "SWB", B, both, [{"wwpn": HOST, "switch": "", "port": "", "zones": ["Z1"]}])
    ix = san_index.build(conn)["by_wwpn"]
    assert ix[HOST]["switch"] is None and ix[HOST]["in_zone"] and ix[HOST]["basis"] is None
    assert ix[TGT]["switch"] == "SWA" and ix[TGT]["basis"] == "登入埠" and ix[TGT]["switch_ip"] == "10.99.1.1"


def test_單台Fabric_只在zone裡_就是這台(conn):
    _sw(conn, "10.99.1.1", "SWA", A, [(A, "SWA")], [{"wwpn": HOST, "switch": "", "port": "", "zones": ["Z1"]}])
    ix = san_index.build(conn)["by_wwpn"]
    assert ix[HOST]["switch"] == "SWA" and ix[HOST]["basis"] == "Fabric 只有這台"


def test_登入埠不被後面的zone設定蓋掉(conn):
    both = [(A, "SWA"), (B, "SWB")]
    _sw(conn, "10.99.1.1", "SWA", A, both, [{"wwpn": HOST, "switch": "SWA", "port": "7", "zones": ["Z1"]}])
    _sw(conn, "10.99.1.2", "SWB", B, both, [{"wwpn": HOST, "switch": "", "port": "", "zones": ["Z1"]}])
    ix = san_index.build(conn)["by_wwpn"]
    assert (ix[HOST]["switch"], ix[HOST]["port"]) == ("SWA", "7")


def test_反查_多台Fabric_zone_only_不填交換器(conn):
    conn.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn) VALUES ('S1', 'fcs0', ?)", (HOST,))
    both = [(A, "SWA"), (B, "SWB")]
    _sw(conn, "10.99.1.1", "SWA", A, both, [{"wwpn": TGT, "switch": "SWA", "port": "2", "zones": ["Z1"]},
                                            {"wwpn": HOST, "switch": "", "port": "", "zones": ["Z1"]}])
    _sw(conn, "10.99.1.2", "SWB", B, both, [{"wwpn": HOST, "switch": "", "port": "", "zones": ["Z1"]}])
    conn.commit()
    san_collector.reconcile_hba_san(conn)
    r = conn.execute("SELECT san_switch, zone, target_wwpn FROM asset_hba WHERE asset_serial = 'S1'").fetchone()
    assert r["san_switch"] is None and r["zone"] == "Z1" and TGT in r["target_wwpn"]


def test_NPIV只在nsshow看得到_算登入埠(conn):
    """真實 NPIV 埠：switchshow 只寫「N 個 NPIV」不列 WWPN（rows 的埠是空的），虛擬卡 WWPN 只在 nsshow（local_devices）帶埠號。"""
    data = {"switch": "DEMO-SW2", "switch_wwn": B, "fabric": [{"wwn": A, "name": "DEMO-SW1"}, {"wwn": B, "name": "DEMO-SW2"}],
            "rows": [{"wwpn": HOST, "switch": "", "port": "", "zones": ["z1"]}],
            "details": {"local_devices": {HOST: {"port_index": "7", "port_id": "021700"}}}}
    conn.execute("INSERT INTO san_switch (ip, switch_name, switch_wwn, data_json) VALUES ('10.99.6.2','DEMO-SW2',?,?)", (B, json.dumps(data)))
    _sw(conn, "10.99.6.1", "DEMO-SW1", A, [(A, "DEMO-SW1"), (B, "DEMO-SW2")], [{"wwpn": HOST, "switch": "", "port": "", "zones": ["z1"]}])
    ix = san_index.build(conn)
    e = ix["by_wwpn"][HOST]
    assert (e["switch"], e["switch_ip"], e["port"], e["basis"]) == ("DEMO-SW2", "10.99.6.2", "7", "登入埠")
    assert ix["switch_fabric"]["10.99.6.1"] == ix["switch_fabric"]["10.99.6.2"]
    assert ix["fabric_switches"][e["fabric"]] == {"10.99.6.1", "10.99.6.2"}
