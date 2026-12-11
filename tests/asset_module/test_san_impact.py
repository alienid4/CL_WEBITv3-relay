"""G7 壞一台會倒什麼＋SAN 單點（san_impact）。判定規則用純資料測，整合用假資料庫（10.99.x、示範 WWPN）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import hmc_collector  # noqa: E402
import san_impact as si  # noqa: E402
import test_san_path as tp  # noqa: E402


def P(hba, vios, sw, node, reliable=True, sw_s="same", fabric=1):
    return {"layers": {"hba": hba, "vios": vios, "switch": sw, "switch_s": sw if sw_s == "same" else sw_s, "fabric": fabric, "node": node,
                       "storage": ("storage:" + node.split(":", 1)[1].split("/")[0]) if node else None},
            "reliable": reliable}


FOUR = [P("hba:h/fcs0", "vios:1", "switch:a", "node:s/n1"), P("hba:h/fcs0", "vios:1", "switch:a", "node:s/n2"),
        P("hba:h/fcs1", "vios:2", "switch:b", "node:s/n1"), P("hba:h/fcs1", "vios:2", "switch:b", "node:s/n2")]


# ---------------------------------------------------------------- 判定規則（檢核第 1、2、3、12 點）
def test_四路_壞一台交換器_剩兩條但交換器只剩一台_降級():
    v, why = si.disk_verdict(FOUR, {"switch:a"})
    assert v == "降級" and "交換器只剩一個" in why


def test_四路_壞無關設備_不受影響():
    assert si.disk_verdict(FOUR, {"switch:z"}) == ("不受影響", "沒有路徑經過它")


def test_四路_兩台交換器一起壞_中斷():
    assert si.disk_verdict(FOUR, {"switch:a", "switch:b"})[0] == "中斷"


def test_整台儲存壞_兩個節點都斷():
    assert si.disk_verdict(FOUR, {"storage:s"})[0] == "中斷"


def test_原本零條活路_不說因它中斷():
    assert si.disk_verdict([], {"switch:a"})[0] == "不受影響"


def test_儲存層不知道_模擬交換器照樣算得出():
    paths = [P("hba:h/fcs0", "-", "switch:a", None), P("hba:h/fcs1", "-", "switch:b", None)]
    assert si.disk_verdict(paths, {"switch:a"})[0] == "降級"


def test_交換器層不知道_模擬交換器_資料不足():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1"), P("hba:h/fcs1", "-", None, "node:s/n2")]
    assert si.disk_verdict(paths, {"switch:a"})[0] == "資料不足"


def test_跨層異常的路徑不算可靠存活():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1"), P("hba:h/fcs1", "-", "switch:b", "node:s/n2", reliable=False)]
    assert si.disk_verdict(paths, {"switch:a"})[0] == "中斷"


def test_單點_四路沒有():
    assert si.disk_spof(FOUR) == ([], [])


def test_單點_兩條同一台交換器():
    assert si.disk_spof([P("hba:h/fcs0", "-", "switch:a", "node:s/n1"), P("hba:h/fcs1", "-", "switch:a", "node:s/n2")]) == (["switch:a"], [])


def test_單點_有一層判不出_不算單點也不算沒有():
    assert si.disk_spof([P("hba:h/fcs0", "-", "switch:a", None), P("hba:h/fcs1", "-", "switch:b", "node:s/n2")]) == ([], ["node"])


def test_單點_只剩一條():
    assert si.disk_spof([FOUR[0]])[0] == ["只剩一條活路徑"]


# ---------------------------------------------------------------- 全庫（假資料庫）
@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    hmc_collector.ensure_tables(c)
    yield c
    c.close()


def _hw(c, serial, host, ip, os="AIX 7.2", status="使用中", api="AP01", av=3):
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status, api_id, availability) VALUES (?,?,?,?,?,?,?)",
              (serial, host, ip, os, status, api, av))


def _full(c):
    tp._seed_host(c)
    tp._seed_hmc_vios(c)
    tp._seed_flash(c)
    tp._seed_aix(c)
    _hw(c, tp.SER, "aix01", "10.99.5.1")


def test_全庫_分母是全部現役AIX_沒收過的算資料不足(conn):
    _full(conn)
    _hw(conn, "DEMO-AIX02", "aix02", "10.99.5.2")                         # 從沒收過磁碟路徑
    _hw(conn, "DEMO-AIX03", "aix03", "10.99.5.3", status="報廢")           # 退役不算
    _hw(conn, "DEMO-LNX01", "lnx01", "10.99.5.4", os="Red Hat Enterprise Linux 8")
    inv = si.inventory(conn)
    assert inv["aix_total"] == 2
    r = si.simulate(inv, ["switch:10.99.6.1"])
    assert sum(r["count"].values()) == r["total"] == 2
    v = {h["hostname"]: h["verdict"] for h in r["hosts"]}
    assert v["aix02"] == "資料不足"
    assert "AIX" in r["scope_note"] and "ESXi" in r["scope_note"]


def test_全庫_同一台兩筆登記只算一台(conn):
    _full(conn)
    _hw(conn, "DEMO-AIX01-B", "aix01", "10.99.5.1")      # 同主機名同 IP、序號不同（machine_key 兩種口徑都算一台）
    assert si.inventory(conn)["aix_total"] == 1


def test_全庫_壞交換器_唯一活路徑經過它_中斷(conn):
    _full(conn)
    inv = si.inventory(conn)
    r = si.simulate(inv, ["switch:10.99.6.1"])
    h = next(x for x in r["hosts"] if x["hostname"] == "aix01")
    assert h["verdict"] == "中斷" and h["worst_disk"] == "hdisk2"
    assert r["systems"][0]["ha_note"].startswith("HA 對未填")


def test_全庫_設備清單有交換器VIOS儲存_不含HBA(conn):
    _full(conn)
    keys = {d["key"] for d in si.devices(si.inventory(conn))}
    assert {"switch:10.99.6.1", "vios:10.99.3.1", "node:10.99.7.10/node1", "storage:10.99.7.10"} <= keys
    assert not any(k.startswith("hba:") for k in keys)


def test_全庫_單點與三個數字(conn):
    _full(conn)
    s = si.spof(si.inventory(conn))
    assert any(r["device"] == "只剩一條活路徑" and r["hostname"] == "aix01" for r in s["rows"])
    a, b = s["kpi"]["core_zero_spof"]
    c, d = s["kpi"]["coverage"]
    assert 0 <= a <= b and 0 <= c <= d == 1


def test_全庫_Defined殘留碟不進判定(conn):
    _full(conn)
    conn.execute("UPDATE aix_hdisk SET state = 'Defined' WHERE hdisk = 'hdisk2'")
    h = si.inventory(conn)["hosts"][0]
    assert h["disks"] == [] and h["other_disks"] == ["hdisk2"]


def test_設備顯示名字加IP(conn):
    _full(conn)
    inv = si.inventory(conn)
    names = {d["key"]: d["name"] for d in si.devices(inv)}
    assert names["vios:10.99.3.1"].endswith("（10.99.3.1）")
    assert si.label(inv, "switch:10.99.6.1") == "DEMO-SW1（10.99.6.1）"


# ---------------------------------------------------------------- 2.102.0 審查補測（第 1、2、4、5 點）
def test_活路徑全不可靠_資料不足不是不受影響():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1", reliable=False), P("hba:h/fcs1", "-", "switch:a", "node:s/n2", reliable=False)]
    assert si.disk_verdict(paths, {"switch:a"})[0] == "資料不足"
    assert si.disk_spof(paths) == ([], ["活路徑都有異常"])


def test_儲存埠接在壞的那台_也算經過():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1", sw_s="switch:c"), P("hba:h/fcs1", "-", "switch:b", "node:s/n2", sw_s="switch:c")]
    assert si.disk_verdict(paths, {"switch:c"})[0] == "中斷"


def test_兩端不同台_同Fabric其他交換器_資料不足():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1", sw_s="switch:c", fabric=1),
             P("hba:h/fcs1", "-", "switch:b", "node:s/n2", sw_s="switch:b", fabric=2)]
    v, why = si.disk_verdict(paths, {"switch:x"}, {"switch:x": 1})
    assert v == "降級" and "另 1 條無法確認" in why     # 確定還活的只剩一條（第一條走 ISL 不知道經不經過 x）
    v, why = si.disk_verdict(paths, {"switch:x", "switch:b"}, {"switch:x": 1, "switch:b": 2})
    assert v == "資料不足"


def test_儲存端交換器不知道_模擬交換器資料不足():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1", sw_s=None)]
    assert si.disk_verdict(paths, {"switch:z"})[0] == "資料不足"


def test_一條實體一條經VIOS_不算VIOS單點():
    paths = [P("hba:h/fcs0", "-", "switch:a", "node:s/n1"), P("hba:h/fcs1", "vios:1", "switch:b", "node:s/n2")]
    assert si.disk_spof(paths) == ([], [])


def test_已收過沒有SAN碟_不受影響且算收齊(conn):
    _full(conn)
    conn.execute("DELETE FROM aix_hdisk")
    inv = si.inventory(conn)
    r = si.simulate(inv, ["vios:10.99.3.1"])
    assert r["hosts"][0]["verdict"] == "不受影響" and r["hosts"][0]["why"] == "沒有 SAN 碟"
    s = si.spof(inv)
    assert s["kpi"]["coverage"] == [1, 1] and s["unknown"] == []


def test_覆蓋率分母減分子等於判不出清單筆數(conn):
    _full(conn)
    _hw(conn, "DEMO-AIX02", "aix02", "10.99.5.2")
    s = si.spof(si.inventory(conn))
    a, b = s["kpi"]["coverage"]
    assert b - a == len(s["unknown"])
    assert s["kpi"]["core_zero_spof"][1] == len(s["core"])
    assert s["kpi"]["high_risk"] == sum(1 for r in s["rows"] if r["severity"] == "重大")


def test_NB_Q8MZT_判不出清單帶IP與缺什麼():
    """1.3 SAN 單點：一台都沒收齊時要列哪幾台、缺什麼（NB 12-11 Q8MZT）。"""
    import san_impact
    inv = {"aix_total": 1, "hosts": [{"machine_key": "h:demo-aix", "serials": ["S1"], "hostname": "demo-aix", "ip": "10.99.5.1",
                                      "api_ids": [], "severity": "一般", "aix_state": "沒收過", "collected_at": None,
                                      "disks": [], "complete": False, "gaps": [{"why": "AIX 磁碟路徑沒收過"}]}]}
    out = san_impact.spof(inv)
    assert out["kpi"]["coverage"] == [0, 1]
    u = out["unknown"][0]
    assert u["ip"] == "10.99.5.1" and u["gaps"] == ["AIX 磁碟路徑沒收過"]
