"""G5 SAN 路徑卡資料組裝（san_path.build）。假資料一律 10.99.x、c050… 這類示範 WWPN。"""
import sys
from pathlib import Path

import json

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import hmc_collector  # noqa: E402
import san_path  # noqa: E402

SER = "DEMO-AIX01"
NPIV_W = "c050760000000101"      # 虛擬 FC（NPIV）
PHYS_W = "10000090fa0b0201"      # 實體卡直接配給分區
UID = "60050768108101a2e000000000000123"


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    hmc_collector.ensure_tables(c)
    yield c
    c.close()


def _seed_host(c, san=True):
    c.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn, port_state, san_switch, san_port, zone, collected_at) VALUES (?,?,?,?,?,?,?,'2026-12-11 08:00:00')",
              (SER, "fcs0", "C0:50:76:00:00:00:01:01", "Online", "DEMO-SW1" if san else None, "12" if san else None,
               "z_aix01_fs" if san else None))
    c.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn, port_state, collected_at) VALUES (?,?,?,?,'2026-12-11 08:00:00')", (SER, "fcs1", PHYS_W, "Online"))
    c.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn) VALUES (?,?,?)", (SER, "vfchost0", None))
    # SAN 交換器資料（2.102.0 起交換器段讀 san_index，不再信 asset_hba.san_switch 舊值）
    rows = [{"wwpn": NPIV_W, "switch": "DEMO-SW1", "port": "12", "zones": ["z_aix01_fs"]},
            {"wwpn": "5005076812158e1a", "switch": "DEMO-SW1", "port": "3", "zones": []}] if san else \
        [{"wwpn": "5005076812158e1a", "switch": "DEMO-SW1", "port": "3", "zones": []}]
    data = {"switch": "DEMO-SW1", "switch_wwn": "10:00:00:05:1e:00:00:aa",
            "fabric": [{"wwn": "10:00:00:05:1e:00:00:aa", "name": "DEMO-SW1"}, {"wwn": "10:00:00:05:1e:00:00:bb", "name": "DEMO-SW2"}],
            "rows": rows}
    c.execute("INSERT INTO san_switch (ip, switch_name, switch_wwn, data_json, collected_at) VALUES ('10.99.6.1','DEMO-SW1',?,?,'2026-12-11 08:00:00')",
              ("10:00:00:05:1e:00:00:aa", json.dumps(data)))


def _seed_hmc_vios(c):
    ins = ("INSERT INTO hmc_vfc (hmc_ip, system, lpar_name, lpar_id, slot, vios, vios_slot, wwpn, wwpn_pos, login_status, "
           "collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)")
    for ip, at in (("10.99.1.1", "2026-12-10 10:00:00"), ("10.99.1.2", "2026-12-11 09:00:00")):     # 一對 HMC
        c.execute(ins, (ip, "SYS-A", "aix01", "3", "30", "DEMO-VIOS1", "11", NPIV_W, 0, "1", at))
    c.execute("INSERT INTO vios_host (ip, vios_name) VALUES ('10.99.3.1', 'DEMO-VIOS1')")
    c.execute("INSERT INTO vios_npiv_map (vios_ip, vfchost, vfchost_physloc, client_id, client_name, status, fc_name, fc_physloc, collected_at) "
              "VALUES ('10.99.3.1','vfchost0','U9105.42A.FAKE001-V1-C11',3,'aix01','LOGGED_IN','fcs0','U78D8.ND0.FAKE01-P1-C2-T0','2026-12-11 08:00:00')")
    c.execute("INSERT INTO vios_fc_port (vios_ip, port_name, wwpn) VALUES ('10.99.3.1','fcs0','10000090fa0b0001')")


def _seed_flash(c):
    c.execute("INSERT INTO flash_system (ip, name) VALUES ('10.99.7.10', 'DEMO-FS1')")
    c.execute("INSERT INTO flash_fabric_login (system_ip, remote_wwpn, node_id, node_name, local_wwpn, local_port, state, "
              "remote_name, remote_type, collected_at) VALUES ('10.99.7.10', ?, '1', 'node1', '5005076812158e1a', '1', 'active', 'AIX01', 'host', '2026-12-11 08:00:00')",
              (NPIV_W,))
    c.execute("INSERT INTO flash_host_port (system_ip, host_id, host_name, wwpn, collected_at) VALUES ('10.99.7.10','5','AIX01',?,'2026-12-11 08:00:00')", (NPIV_W,))
    c.execute("INSERT INTO flash_fc_port (system_ip, port_row_id, node_name, port_id, wwpn, collected_at) "
              "VALUES ('10.99.7.10','0','node1','1','5005076812158e1a','2026-12-11 08:00:00')")
    c.execute("INSERT INTO flash_vdisk (system_ip, vdisk_id, name, vdisk_uid, capacity_text, pool) "
              "VALUES ('10.99.7.10','12','aix01_data', ?, '100.00GB', 'Pool0')", (UID.upper(),))


def _seed_aix(c):
    c.execute("INSERT INTO aix_path_collect (asset_serial, state, collected_at) VALUES (?, 'ok', '2026-12-11 08:00:00')", (SER,))
    c.execute("INSERT INTO aix_hdisk (asset_serial, hdisk, is_san, uid_key, path_total, path_alive, verdict, collected_at) "
              "VALUES (?, 'hdisk2', 1, ?, 2, 1, '路徑少一條', '2026-12-11 08:00:00')", (SER, UID))
    c.execute("INSERT INTO aix_hdisk (asset_serial, hdisk, is_san, uid_key) VALUES (?, 'hdisk0', 0, NULL)", (SER,))
    for parent, alive, st in (("fscsi0", 1, "Enabled"), ("fscsi1", 0, "Failed")):
        # lspath：路徑故障時 path_status 仍是 Available、status 才是 Failed（檢核 2026-12-11 第 3 點）
        c.execute("INSERT INTO aix_hdisk_path (asset_serial, hdisk, parent, connection, target_wwpn, path_status, status, alive, collected_at) "
                  "VALUES (?, 'hdisk2', ?, ?, '5005076812158E1A', 'Available', ?, ?, '2026-12-11 08:00:00')", (SER, parent, parent + ",1000", st, alive))


def test_什麼都沒收_每段講缺什麼(conn):
    r = san_path.build(conn, SER)
    assert r["hbas"] == [] and r["hdisks"] == []
    refs = {g["ref"] for g in r["gaps"]}
    assert "G4" in refs


def test_完整一條NPIV路徑_每段都有(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    _seed_aix(conn)
    r = san_path.build(conn, SER)
    by = {h["hba"]: h for h in r["hbas"]}
    assert set(by) == {"fcs0", "fcs1"}                      # 沒 WWPN 的 vfchost0 不畫
    s = by["fcs0"]["segments"]
    assert by["fcs0"]["kind"] == "虛擬（NPIV）" and by["fcs0"]["wwpn"] == NPIV_W
    assert s["vios"]["status"] == "有" and s["vios"]["phys_fc"] == "fcs0" and s["vios"]["phys_wwpn"] == "10000090fa0b0001"
    assert s["vios"]["hmc_ips"] == ["10.99.1.1", "10.99.1.2"]       # 雙 HMC 只算一次
    assert s["san"] == {"status": "有", "health": "正常", "switch": "DEMO-SW1", "port": "12", "zone": "z_aix01_fs",
                        "switch_ip": "10.99.6.1", "basis": "登入埠", "in_zone": True, "stale": []}
    assert s["storage_port"]["logins"][0]["system"] == "DEMO-FS1" and s["storage_port"]["logins"][0]["state"] == "active"
    assert s["storage_host"]["status"] == "有"
    # 實體卡：HMC 有收但沒這個 WWPN＝不適用；SAN、儲存都缺
    p = by["fcs1"]["segments"]
    assert by["fcs1"]["kind"] == "實體" and p["vios"]["status"] == "不適用"
    assert p["san"]["status"] == "缺" and p["storage_port"]["ref"] == "G1" and "沒有任何" in p["storage_port"]["why"]
    # hdisk：只列 SAN 磁碟；UID 大小寫不同也對得上；兩條路徑各自對到儲存埠
    assert [d["hdisk"] for d in r["hdisks"]] == ["hdisk2"]
    d = r["hdisks"][0]
    assert d["vdisk"]["status"] == "有" and d["vdisk"]["name"] == "aix01_data" and d["vdisk"]["system_name"] == "DEMO-FS1"
    assert [(x["hba"], x["alive"], x["status"], x["storage_port"]["node"]) for x in d["paths"]] == \
        [("fcs0", 1, "Enabled", "node1"), ("fcs1", 0, "Failed", "node1")]
    s_ = r["summary"]
    assert (s_["hba_total"], s_["hba_complete"], s_["hdisk_total"], s_["hdisk_matched"], s_["hdisk_path_bad"]) == (2, 1, 1, 1, 1)
    assert s_["vios"] == 1 and s_["storage_nodes"] == 1 and s_["switches"] == 1
    assert r["todo"][0]["kind"] == "路徑異常" and "fscsi1 斷" in r["todo"][0]["text"]


def test_HMC從沒收過_虛擬WWPN不可說成實體卡(conn):
    _seed_host(conn)
    r = san_path.build(conn, SER)
    h = {x["hba"]: x for x in r["hbas"]}["fcs0"]
    assert h["kind"] == "虛擬（NPIV）" and h["segments"]["vios"]["status"] == "缺" and h["segments"]["vios"]["ref"] == "G2"
    assert h["segments"]["storage_port"]["why"] == "FlashSystem 登入紀錄沒收過"   # lsfabric 從沒收過≠沒登入
    assert r["aix_state"] == "沒收過"


def test_收過別台HMC_這台的虛擬WWPN不在裡面_仍是缺不是實體(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    conn.execute("UPDATE hmc_vfc SET wwpn = 'c050760000009999'")
    h = {x["hba"]: x for x in san_path.build(conn, SER)["hbas"]}["fcs0"]
    assert h["kind"] == "虛擬（NPIV）" and h["segments"]["vios"]["status"] == "缺"


def test_不同Frame同分區ID_不會接到別台VIOS(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    conn.execute("INSERT INTO vios_host (ip, vios_name) VALUES ('10.99.3.9', 'OTHER-VIOS')")
    conn.execute("INSERT INTO vios_npiv_map (vios_ip, vfchost, vfchost_physloc, client_id, client_name, status, fc_name) "
                 "VALUES ('10.99.3.9','vfchost5','U9105.42A.FAKE009-V1-C11',3,'aix01','LOGGED_IN','fcs3')")
    v = {x["hba"]: x for x in san_path.build(conn, SER)["hbas"]}["fcs0"]["segments"]["vios"]
    assert v["status"] == "有" and v["vios_ip"] == "10.99.3.1" and v["phys_fc"] == "fcs0"


def test_認不出VIOS是哪台_不亂挑(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    conn.execute("UPDATE vios_host SET vios_name = NULL")
    v = {x["hba"]: x for x in san_path.build(conn, SER)["hbas"]}["fcs0"]["segments"]["vios"]
    assert v["status"] == "缺" and "認不出" in v["why"]


def test_連線異常與資料缺分開(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    conn.execute("UPDATE asset_hba SET port_state = 'Linkdown' WHERE hba_name = 'fcs0'")
    conn.execute("UPDATE vios_npiv_map SET status = 'NOT_LOGGED_IN'")
    conn.execute("UPDATE flash_fabric_login SET state = 'inactive'")
    r = san_path.build(conn, SER)
    s = {x["hba"]: x for x in r["hbas"]}["fcs0"]["segments"]
    assert s["hba"]["status"] == "有" and s["hba"]["health"] == "異常"
    assert s["vios"]["health"] == "異常" and s["storage_port"]["health"] == "異常"
    assert r["summary"]["hba_complete"] >= 1 and r["summary"]["hba_healthy"] == 0
    assert any(t["kind"] == "連線異常" and "Linkdown" in t["text"] for t in r["todo"])


def test_HBA沒收到WWPN_不悄悄少算(conn):
    conn.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn, port_state) VALUES (?, 'fcs5', NULL, 'fcstat failed')", (SER,))
    r = san_path.build(conn, SER)
    assert r["summary"]["hba_total"] == 1 and r["hbas"][0]["segments"]["hba"]["status"] == "缺"


def test_VIOS對應沒收到_講去哪補(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    conn.execute("DELETE FROM vios_npiv_map")
    r = san_path.build(conn, SER)
    v = {x["hba"]: x for x in r["hbas"]}["fcs0"]["segments"]["vios"]
    assert v["status"] == "缺" and v["ref"] == "G3" and v["vios"] == "DEMO-VIOS1"


def test_VIOS實體卡WWPN沒收到_另列缺口(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    conn.execute("UPDATE vios_fc_port SET wwpn = NULL")
    r = san_path.build(conn, SER)
    v = {x["hba"]: x for x in r["hbas"]}["fcs0"]["segments"]["vios"]
    assert v["status"] == "有" and v["phys_wwpn"] is None and v["phys_wwpn_gap"]["ref"] == "G3"
    assert any("WWPN 沒收到" in g["why"] for g in r["gaps"])


def test_缺口去重_同一個原因只列一次(conn):
    _seed_host(conn, san=False)
    conn.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn) VALUES (?, 'fcs2', 'c050760000000103')", (SER,))
    r = san_path.build(conn, SER)
    whys = [g["why"] for g in r["gaps"]]
    assert len(whys) == len(set(whys))
    san = next(g for g in r["gaps"] if g["ref"] == "G6")
    assert set(san["devices"]) >= {"fcs0", "fcs1", "fcs2"}      # 缺口帶受影響的卡


# ---------------------------------------------------------------- 2.101.0 獨立審查第 4 點：單點判定不把「不知道」當「沒有備援」
def _two_live(c, rows):
    """hdisk9：兩條活路徑；rows＝[(parent, target_wwpn)]。"""
    c.execute("INSERT INTO aix_path_collect (asset_serial, state, collected_at) VALUES (?, 'ok', '2026-12-11 08:00:00')", (SER,))
    c.execute("INSERT INTO aix_hdisk (asset_serial, hdisk, is_san, uid_key, path_total, path_alive, verdict) "
              "VALUES (?, 'hdisk9', 1, ?, 2, 2, '正常')", (SER, UID))
    for i, (parent, tw) in enumerate(rows):
        c.execute("INSERT INTO aix_hdisk_path (asset_serial, hdisk, parent, connection, target_wwpn, path_status, status, alive) "
                  "VALUES (?, 'hdisk9', ?, ?, ?, 'Available', 'Enabled', 1)", (SER, parent, f"{tw or i},1000", tw))


def _ports(c):
    for ip, node, w in (("10.99.7.10", "node1", "5005076812158e1a"), ("10.99.7.11", "node1", "5005076812158e2a")):
        c.execute("INSERT INTO flash_fc_port (system_ip, port_row_id, node_name, port_id, wwpn) VALUES (?, ?, ?, '1', ?)",
                  (ip, w[-2:], node, w))


def _disk(c):
    return next(d for d in san_path.build(c, SER)["hdisks"] if d["hdisk"] == "hdisk9")


def test_單點_不同儲存的同名節點不併(conn):
    _ports(conn)
    _two_live(conn, [("fscsi0", "5005076812158e1a"), ("fscsi1", "5005076812158e2a")])
    assert _disk(conn)["spof"] == []


def test_單點_同一儲存同一節點_照報(conn):
    _ports(conn)
    _two_live(conn, [("fscsi0", "5005076812158e1a"), ("fscsi1", "5005076812158e1a")])
    assert _disk(conn)["spof"] == ["活路徑全在同一個儲存節點"]


def test_單點_有一條查不到儲存埠_不下結論(conn):
    _ports(conn)
    _two_live(conn, [("fscsi0", "5005076812158e1a"), ("fscsi1", "50050768ffffffff")])
    d = _disk(conn)
    assert "活路徑全在同一個儲存節點" not in d["spof"] and "儲存節點" in d["spof_unknown"]


def test_單點_一條FC一條vSCSI_不說同一張HBA(conn):
    _ports(conn)
    _two_live(conn, [("fscsi0", "5005076812158e1a"), ("vscsi0", None)])
    d = _disk(conn)
    assert "活路徑全走同一張 HBA" not in d["spof"] and "HBA" in d["spof_unknown"]


def test_單點_兩條同一張HBA_照報(conn):
    _ports(conn)
    _two_live(conn, [("fscsi0", "5005076812158e1a"), ("fscsi0", "5005076812158e2a")])
    assert "活路徑全走同一張 HBA" in _disk(conn)["spof"]


# ---------------------------------------------------------------- 2.102.0：交換器段改讀 san_index（U55-1／2）
def _seg(b, hba):
    return next(it for it in b["hbas"] if it["hba"] == hba)["segments"]


def _sw_rows(c, rows, two=True):
    fab = [{"wwn": "10:00:00:05:1e:00:00:aa", "name": "DEMO-SW1"}] + ([{"wwn": "10:00:00:05:1e:00:00:bb", "name": "DEMO-SW2"}] if two else [])
    data = {"switch": "DEMO-SW1", "switch_wwn": "10:00:00:05:1e:00:00:aa", "fabric": fab, "rows": rows}
    c.execute("UPDATE san_switch SET data_json = ? WHERE ip = '10.99.6.1'", (json.dumps(data),))


def test_NPIV虛擬卡查不到埠_改用VIOS實體卡找交換器(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _sw_rows(conn, [{"wwpn": NPIV_W, "switch": "", "port": "", "zones": ["z_aix01_fs"]},
                    {"wwpn": "10000090fa0b0001", "switch": "DEMO-SW1", "port": "5", "zones": []}])
    s = _seg(san_path.build(conn, SER), "fcs0")["san"]
    assert s["status"] == "有" and s["port"] == "5" and "VIOS 實體卡 fcs0" in s["basis"]


def test_多台Fabric只在zone裡_講認不出接在哪台(conn):
    _seed_host(conn)
    _sw_rows(conn, [{"wwpn": NPIV_W, "switch": "", "port": "", "zones": ["z_aix01_fs"]}])
    s = _seg(san_path.build(conn, SER), "fcs0")["san"]
    assert s["status"] == "缺" and "認不出接在哪台" in s["why"] and s["zone"] == "z_aix01_fs"


def test_SAN從沒收過_跟沒看到分開講(conn):
    _seed_host(conn)
    conn.execute("DELETE FROM san_switch")
    s = _seg(san_path.build(conn, SER), "fcs0")["san"]
    assert s["why"] == "SAN 交換器從沒收過"


def test_路徑帶設備層_鍵用IP(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    _seed_aix(conn)
    d = next(x for x in san_path.build(conn, SER)["hdisks"] if x["hdisk"] == "hdisk2")
    p0 = next(p for p in d["paths"] if p["parent"] == "fscsi0")
    assert {k: v for k, v in p0["layers"].items() if k != "fabric"} == {
        "hba": f"hba:{SER}/fcs0", "vios": "vios:10.99.3.1", "switch": "switch:10.99.6.1", "switch_s": "switch:10.99.6.1",
        "node": "node:10.99.7.10/node1", "storage": "storage:10.99.7.10"}
    assert p0["layers"]["fabric"] is not None
    p1 = next(p for p in d["paths"] if p["parent"] == "fscsi1")
    assert p1["layers"]["vios"] == "-"          # fcs1 是實體卡：沒有 VIOS 層


def test_預載讀取層跟逐台查_結果一模一樣(conn):
    """主機頁（SqlSource）與 G7 全庫（MemSource）走同一段判斷，資料也要一樣——不准出現兩套說法。"""
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    _seed_aix(conn)
    a = san_path.build(conn, SER)
    m = san_path.MemSource(conn)
    b = san_path.build(conn, SER, m)
    assert a == b and SER in m.serials()


def test_預載讀取層_表都沒建也不炸(tmp_path):
    p = tmp_path / "e.db"
    db.init_db(p)
    c = db.get_connection(p)
    b = san_path.build(c, SER, san_path.MemSource(c))
    assert b["hbas"] == [] and b["aix_state"] == "沒收過"
    c.close()


# ---------------------------------------------------------------- 2.102.0 審查補測（第 6、11 點）
LPM_W = "c050760000000102"


def _lpm(c):
    c.execute("INSERT INTO hmc_vfc (hmc_ip, system, lpar_name, lpar_id, slot, vios, vios_slot, wwpn, wwpn_pos, login_status, "
              "collected_at) VALUES ('10.99.1.1','SYS-A','aix01','3','30','DEMO-VIOS1','11',?,1,'0','2026-12-10 10:00:00')", (LPM_W,))


def test_LPM第二組_交換器與儲存都有就寫有_沒有就寫沒有(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    _lpm(conn)
    lpm = _seg(san_path.build(conn, SER), "fcs0")["vios"]["lpm"]
    assert lpm == {"wwpn": LPM_W, "in_zone": False, "storage_host": False}
    conn.execute("INSERT INTO flash_host_port (system_ip, host_id, host_name, wwpn, collected_at) VALUES ('10.99.7.10','5','AIX01',?,'2026-12-11 08:00:00')", (LPM_W,))
    assert _seg(san_path.build(conn, SER), "fcs0")["vios"]["lpm"]["storage_host"] is True


def test_LPM第二組_主要那組也查不到就寫沒資料(conn):
    _seed_host(conn, san=False)
    _seed_hmc_vios(conn)
    _lpm(conn)
    lpm = _seg(san_path.build(conn, SER), "fcs0")["vios"]["lpm"]
    assert lpm["in_zone"] is None and lpm["storage_host"] is None


def test_預載讀取層_LPM與可靠度也一樣(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    _seed_aix(conn)
    _lpm(conn)
    conn.execute("UPDATE asset_hba SET port_state = 'Linkdown' WHERE hba_name = 'fcs0'")
    a = san_path.build(conn, SER)
    b = san_path.build(conn, SER, san_path.MemSource(conn))
    assert a == b and _seg(b, "fcs0")["vios"]["lpm"]["wwpn"] == LPM_W


def test_HBA斷線的路徑不可靠_降速的仍可靠(conn):
    _seed_host(conn)
    _seed_hmc_vios(conn)
    _seed_flash(conn)
    _seed_aix(conn)
    conn.execute("UPDATE asset_hba SET port_state = 'Linkdown' WHERE hba_name = 'fcs0'")
    p0 = next(p for d in san_path.build(conn, SER)["hdisks"] for p in d["paths"] if p["parent"] == "fscsi0")
    assert p0["reliable"] is False and any("Linkdown" in w for w in p0["unreliable_why"])
    conn.execute("UPDATE asset_hba SET port_state = 'Online', downgraded = 1, speed_cur = 8, speed_max = 16 WHERE hba_name = 'fcs0'")
    p0 = next(p for d in san_path.build(conn, SER)["hdisks"] for p in d["paths"] if p["parent"] == "fscsi0")
    assert p0["reliable"] is True


def test_NB_Q8MZT_未納管的AIX_主機頁第一件要你處理是去納管(conn):
    import v2_sections
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status) VALUES ('Q8-1','demo-aix9','10.99.5.9','AIX 7.2','使用中')")
    conn.commit()
    out = v2_sections.san_path(conn, "Q8-1")
    assert out["is_aix"] is True and out["onboarded"] is False
    assert out["todo"][0]["ref"] == "ONBOARD"
    sec = v2_sections.s_san_path(v2_sections.Ctx(conn, "Q8-1"))
    assert not sec.get("unknown")            # 不再只停在一行「無資料」，照樣畫路徑卡


def _two_phys(c, same_fabric: bool):
    """兩張實體 HBA，各接一台交換器；same_fabric＝兩台交換器有 ISL 串在同一個 Fabric。"""
    w1, w2 = "10000090fa0b0301", "10000090fa0b0302"
    for n, w in (("fcs0", w1), ("fcs1", w2)):
        c.execute("INSERT INTO asset_hba (asset_serial, hba_name, wwpn, port_state, collected_at) VALUES (?,?,?,?,'2026-12-11 08:00:00')", (SER, n, w, "Online"))
    sws = (("10.99.6.1", "DEMO-SWA", "10:00:00:05:1e:00:00:a1", w1), ("10.99.6.2", "DEMO-SWB", "10:00:00:05:1e:00:00:b1", w2))
    both = [{"wwn": s[2], "name": s[1]} for s in sws]
    for ip, name, wwn, w in sws:
        data = {"switch": name, "switch_wwn": wwn, "fabric": both if same_fabric else [{"wwn": wwn, "name": name}],
                "rows": [{"wwpn": w, "switch": name, "port": "1", "zones": []}]}
        c.execute("INSERT INTO san_switch (ip, switch_name, switch_wwn, data_json) VALUES (?,?,?,?)", (ip, name, wwn, json.dumps(data)))


def test_U55_5_兩張HBA在不同Fabric_算兩個不提醒(conn):
    _two_phys(conn, same_fabric=False)
    r = san_path.build(conn, SER)
    assert (r["summary"]["fabrics"], r["summary"]["fabric_unknown"]) == (2, 0)
    assert not any("同一個 SAN Fabric" in t["text"] for t in r["todo"])


def test_U55_5_兩張HBA在同一個Fabric_要提醒沒有跨組備援(conn):
    _two_phys(conn, same_fabric=True)
    r = san_path.build(conn, SER)
    assert r["summary"]["fabrics"] == 1 and r["summary"]["switches"] == 2
    t = [t for t in r["todo"] if "同一個 SAN Fabric" in t["text"]]
    assert len(t) == 1 and t[0]["kind"] == "沒有跨組備援"


@pytest.fixture(autouse=True)
def _固定今天(monkeypatch):
    """G9 新鮮度（2.107.0）：種子資料是 2026-12-10／11 收的；固定今天＝12-11 12:00，才不會過兩週自己變紅。"""
    import datetime as _dt
    import san_path as _sp
    monkeypatch.setattr(_sp, "_now", lambda: _dt.datetime(2026, 12, 11, 12, 0, 0))
