"""N19（2026-12-11）主機 → 業務系統與等級 L1～L3；N18 納管時間／人。假資料一律 10.99.x、DEMO- 名稱。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import host_biz  # noqa: E402
import v2_onboard  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def hw(c, serial, host, ip, api="", cat="", status="使用中"):
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, system_category, asset_status) VALUES (?,?,?,?,?,?)",
              (serial, host, ip, api, cat, status))


def bs(c, api, name, cls=None, override=None):
    c.execute("INSERT INTO business_system (api_id, name, sys_class, sys_class_override) VALUES (?,?,?,?)", (api, name, cls, override))


def test_有系統有分級_第一類是L1(conn):
    bs(conn, "N-001", "示範證券系統", "S1-第一類系統軟體（核心）")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    got = host_biz.of(host_biz.index(conn), "10.99.1.1")
    assert got["text"] == "示範證券系統" and got["level"] == "L1"


def test_資產庫找不到_或沒填代碼_都寫未登記(conn):
    hw(conn, "S1", "demo-a", "10.99.1.1", "")
    idx = host_biz.index(conn)
    assert host_biz.of(idx, "10.99.1.1")["text"] == "未登記" and host_biz.of(idx, "10.99.1.1")["level"] == "未登記"
    assert host_biz.of(idx, "10.99.9.9")["level"] == "未登記"


def test_有系統沒分級寫未分級_對照表沒有的列代碼並標明(conn):
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-404")
    got = host_biz.of(host_biz.index(conn), "10.99.1.1")
    assert got["level"] == "未分級" and got["text"] == "N-404（對照表沒有）"


def test_對照表沒名稱用資產名稱_同業務系統頁(conn):
    """U69：對照表沒有這個代碼時，跟 3.1 業務系統頁一樣用登記的資產名稱，不是只顯示代碼。"""
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, asset_name, asset_status) VALUES (?,?,?,?,?,?)",
                 ("S9", "demo-z", "10.99.1.9", "N-224", "示範監控系統", "使用中"))
    bs(conn, "N-225", None)
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, asset_name, asset_status) VALUES (?,?,?,?,?,?)",
                 ("S8", "demo-y", "10.99.1.8", "N-225", "示範乙系統", "使用中"))
    idx = host_biz.index(conn)
    assert host_biz.of(idx, "10.99.1.9")["text"] == "示範監控系統"
    assert host_biz.of(idx, "10.99.1.8")["text"] == "示範乙系統"


def test_手動覆寫優先_沒分級看登記自己的系統類別(conn):
    bs(conn, "N-001", "甲系統", "S3-第三類", "第二類")
    bs(conn, "N-002", "乙系統")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    hw(conn, "S2", "demo-b", "10.99.1.2", "N-002", cat="S1-第一類系統軟體")
    idx = host_biz.index(conn)
    assert host_biz.of(idx, "10.99.1.1")["level"] == "L2"
    assert host_biz.of(idx, "10.99.1.2")["level"] == "L1"


def test_同一台多個系統全列_等級取最高(conn):
    bs(conn, "N-001", "甲系統", "第三類")
    bs(conn, "N-002", "乙系統", "第一類")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    hw(conn, "S2", "demo-a", "10.99.1.1", "N-002")          # 同主機名＝同一台（machine_key）
    got = host_biz.of(host_biz.index(conn), "10.99.1.1")
    assert got["level"] == "L1" and got["text"] == "乙系統、甲系統"


def test_一格兩個IP_兩個IP都對得到(conn):
    bs(conn, "N-001", "甲系統", "第二類")
    hw(conn, "S1", "demo-a", "10.99.1.1, 10.99.1.2", "N-001")
    idx = host_biz.index(conn)
    assert host_biz.of(idx, "10.99.1.2")["text"] == "甲系統"


def test_同一台另一筆沒填IP_掛的系統也要算(conn):
    import machine_identity
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'hostname')")
    machine_identity.refresh(conn)                      # 主機名口徑：同名＝同一台，不管 IP（legacy 口徑下沒 IP 本來就算另一台）
    bs(conn, "N-001", "甲系統", "第一類")
    hw(conn, "S1", "demo-a", "10.99.1.1", "")
    hw(conn, "S2", "demo-a", "", "N-001")
    assert host_biz.of(host_biz.index(conn), "10.99.1.1")["level"] == "L1"


def test_對照表有填但認不出_寫未分級_不改看登記類別(conn):
    bs(conn, "N-001", "甲系統", "其他")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001", cat="S1-第一類")
    assert host_biz.of(host_biz.index(conn), "10.99.1.1")["level"] == "未分級"


def test_退役的登記不算(conn):
    bs(conn, "N-001", "甲系統", "第一類")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001", status="報廢")
    assert host_biz.of(host_biz.index(conn), "10.99.1.1")["level"] == "未登記"


def test_納管時間與納管人取最近一次成功(conn):
    bs(conn, "N-001", "甲系統", "第一類")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    for ok, by, trig, at in [(1, "alice", "manual", "2026-12-01 10:00:00"), (0, "bob", "manual", "2026-12-05 10:00:00"),
                             (1, "", "auto", "2026-12-03 02:00:00")]:
        conn.execute("INSERT INTO onboard_audit (target_ip, ok, triggered_by, trigger, created_at, stage) VALUES (?,?,?,?,?,?)",
                     ("10.99.1.1", ok, by, trig, at, "done"))
    got = v2_onboard.host_info(conn, ["10.99.1.1", "10.99.1.9"])
    assert got["10.99.1.1"]["onboarded_at"] == "2026-12-03 02:00:00" and got["10.99.1.1"]["onboarded_by"] == "自動納管"
    assert got["10.99.1.1"]["biz_level"] == "L1"
    assert got["10.99.1.9"]["onboarded_at"] is None and got["10.99.1.9"]["biz_level"] == "未登記"


def test_端點只讀登記_viewer可查():
    import access_policy
    assert ("POST", "/api/v2/onboard/host-info") in access_policy.VIEWER_WRITE


def test_host_info_帶收集帳號UID_新名優先(tmp_path, monkeypatch):
    """U66：已納管加「收集帳號 UID」；同一台同時有舊名 webit3scan 與新名時取新名。"""
    import sqlite3
    import v2_onboard
    import onboard_engine
    conn = sqlite3.connect(str(tmp_path / "t.db"))
    conn.execute("CREATE TABLE host_account (ip TEXT, username TEXT, uid INTEGER, gone_at TEXT)")
    conn.executemany("INSERT INTO host_account VALUES (?,?,?,NULL)", [
        ("10.99.0.1", "webit3scan", 1008), ("10.99.0.1", onboard_engine.DEFAULT_ACCOUNT, 50100),
        ("10.99.0.2", "webit3scan", 1008), ("10.99.0.3", "oracle", 50100)])
    conn.commit()
    import host_biz
    monkeypatch.setattr(host_biz, "index", lambda c: {})
    monkeypatch.setattr(host_biz, "of", lambda b, ip: {"text": "未登記", "level": "未登記", "systems": []})
    out = v2_onboard.host_info(conn, ["10.99.0.1", "10.99.0.2", "10.99.0.3"])
    assert out["10.99.0.1"]["collector_uid"] == 50100
    assert out["10.99.0.2"]["collector_uid"] == 1008
    assert out["10.99.0.3"]["collector_uid"] is None
    assert out["10.99.0.1"]["uid_std"] == onboard_engine.SERVICE_UID == 50100


# ---------------------------------------------------------------- U73：等級退路看伺服器資料彙整表；U72：納管時間
def _srv(c, ip, level):
    import srv_sheet

    srv_sheet.ensure(c)
    c.execute("INSERT INTO srv_sheet_batch (imported_at, rows) VALUES ('2026-12-12 08:00:00', 1)")
    bid = c.execute("SELECT MAX(id) FROM srv_sheet_batch").fetchone()[0]
    c.execute("INSERT INTO srv_sheet_row (batch_id, row_no, ip, ips, sys_level) VALUES (?,?,?,?,?)", (bid, 1, ip, ip, level))


def test_U73_對照表與登記都沒分級_用伺服器資料彙整表的系統等級(conn):
    bs(conn, "N-001", "甲系統")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    hw(conn, "S2", "demo-b", "10.99.1.2", "N-001")
    _srv(conn, "10.99.1.1", "第二類")
    idx = host_biz.index(conn)
    assert host_biz.of(idx, "10.99.1.1")["level"] == "L2"
    assert host_biz.of(idx, "10.99.1.2")["level"] == "未分級"      # 彙整表沒這台：照舊未分級，不拿別台的


def test_U73_對照表有分級_優先於彙整表(conn):
    bs(conn, "N-001", "甲系統", "第一類")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    _srv(conn, "10.99.1.1", "第三類")
    assert host_biz.of(host_biz.index(conn), "10.99.1.1")["level"] == "L1"


def test_U73_彙整表寫法認不出_照舊未分級(conn):
    bs(conn, "N-001", "甲系統")
    hw(conn, "S1", "demo-a", "10.99.1.1", "N-001")
    _srv(conn, "10.99.1.1", "測試")
    assert host_biz.of(host_biz.index(conn), "10.99.1.1")["level"] == "未分級"


def test_U72_取消納管不算納管時間(conn):
    hw(conn, "S1", "demo-a", "10.99.1.1")
    for trig, at in [("manual", "2026-12-01 10:00:00"), ("revoke", "2026-12-05 10:00:00")]:
        conn.execute("INSERT INTO onboard_audit (target_ip, ok, triggered_by, trigger, created_at, stage) VALUES (?,?,?,?,?,?)",
                     ("10.99.1.1", 1, "alice", trig, at, "done"))
    assert v2_onboard.host_info(conn, ["10.99.1.1"])["10.99.1.1"]["onboarded_at"] == "2026-12-01 10:00:00"


def test_U72_Windows舊主機收進來沒稽核_看Windows納管狀態(conn):
    import win_onboard

    hw(conn, "S1", "demo-win", "10.99.1.5")
    win_onboard._upsert(conn, "10.99.1.5", opted_in=1, last_ok=1, last_message="上線前已收成功過，視為已納管",
                        last_at="2026-12-12 09:00:00", onboarded_by="(上線前已收過)", onboarded_at="2026-12-12 09:00:00")
    got = v2_onboard.host_info(conn, ["10.99.1.5"])["10.99.1.5"]
    assert got["onboarded_at"] == "2026-12-12 09:00:00" and got["onboarded_by"] == "(上線前已收過)"


def test_U73_U74_CIA群組名稱寫第幾類_拿來當等級_不是第幾類寫群組名稱(conn):
    """使用者 12-12 貼的 CIA：群組名稱「H2-第二類系統設備」「H3-第三類系統設備」「H4-測試設備」。"""
    bs(conn, "N-008", "示範權證系統")
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, group_name, asset_status) VALUES (?,?,?,?,?,?)",
                 ("S1", "demo-p", "10.99.2.1", "N-008", "H2-第二類系統設備", "使用中"))
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, group_name, asset_status) VALUES (?,?,?,?,?,?)",
                 ("S2", "demo-t", "10.99.2.2", "N-008", "H4-測試設備", "使用中"))
    idx = host_biz.index(conn)
    assert host_biz.of(idx, "10.99.2.1")["level"] == "L2"
    assert host_biz.of(idx, "10.99.2.2")["level"] == "測試設備"


def test_U74_同一台有L2也有測試設備_取L2_排序在L3後未分級前(conn):
    bs(conn, "N-008", "示範權證系統")
    bs(conn, "N-009", "示範乙系統")
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, group_name, asset_status) VALUES (?,?,?,?,?,?)",
                 ("S1", "demo-p", "10.99.2.1", "N-008", "H9-IT 管理性系統", "使用中"))
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, api_id, group_name, asset_status) VALUES (?,?,?,?,?,?)",
                 ("S2", "demo-p", "10.99.2.1", "N-009", "H3-第三類系統設備", "使用中"))
    got = host_biz.of(host_biz.index(conn), "10.99.2.1")
    assert got["level"] == "L3" and [s["level"] for s in got["systems"]] == ["L3", "IT 管理性系統"]
    assert host_biz.rank("L3") < host_biz.rank("測試設備") < host_biz.rank("未分級")


def test_host_info_帶主機名與作業系統大類_納管視窗核對用(conn):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status) VALUES ('H1','demo-host','10.99.1.7','Red Hat Enterprise Linux 9','使用中')")
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status) VALUES ('H2','old-host','10.99.1.8','Windows Server 2012','報廢')")
    conn.commit()
    import v2_onboard
    out = v2_onboard.host_info(conn, ["10.99.1.7", "10.99.1.8", "10.99.1.9"])
    assert out["10.99.1.7"]["hostname"] == "demo-host" and out["10.99.1.7"]["os_class"] == "Linux"
    assert not out["10.99.1.8"]["hostname"]          # 只剩退役登記：不給名字
    assert not out["10.99.1.9"]["hostname"] and not out["10.99.1.9"]["os_class"]
