"""G6 線 E：SAN Fabric（fabricshow／islshow／cfgactvshow）解析、白名單、只收到一半、Fabric 表重建（2026-12-10）。

假輸出全是自造：假名、10.99.x、假 WWN。格式照 Brocade FOS Command Reference 的範例（舊版 FOS 6.4 與新版 8/9）。
"""
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import onboard_engine  # noqa: E402
import san_collector  # noqa: E402
import san_fabric as F  # noqa: E402

# ---------------------------------------------------------------- 假輸出
# 舊版 FOS 6.4：名稱有引號、> 在引號前面、沒有 Fabric Name
FABRICSHOW_64 = """\
Switch ID   Worldwide Name           Enet IP Addr    FC IP Addr      Name
-------------------------------------------------------------------------
  1: fffc01 10:00:00:05:1e:aa:00:01 10.99.10.11     0.0.0.0        >"FAKE_SW_A1"
  2: fffc02 10:00:00:05:1e:aa:00:02 10.99.10.12     0.0.0.0         "FAKE_SW_A2"

The Fabric has 2 switches
"""
# 新版 FOS 9：欄寬不同、IPv6 續行、名稱沒引號、有 Fabric Name
FABRICSHOW_9 = """\
Switch ID   Worldwide Name          Enet IP Addr    FC IP Addr      Name
-----------------------------------------------------------------------------
 11: fffc0b 10:00:c4:f5:7c:bb:00:11 10.99.20.11      0.0.0.0        >FAKE_SW_B1
                                    fd00:99::11
 12: fffc0c 10:00:c4:f5:7c:bb:00:12 10.99.20.12      0.0.0.0         FAKE_SW_B2

The Fabric has 2 switches

Fabric Name: FAKE_FAB_B
"""
ISLSHOW_64 = """\
  1:  0-> 0 10:00:00:05:1e:aa:00:02   2 FAKE_SW_A2      sp:  4.000G bw:  8.000G TRUNK
  2: 41-> (incompatible)
"""
ISLSHOW_64_B = """\
  1:  0-> 0 10:00:00:05:1e:aa:00:01   1 FAKE_SW_A1      sp:  4.000G bw:  8.000G TRUNK
"""
ISLSHOW_9 = """\
  1: 24-> 24 10:00:c4:f5:7c:bb:00:12  12 FAKE_SW_B2      sp: 16.000G bw: 32.000G TRUNK QOS CR_RECOV FEC
  2:162->160 10:00:c4:f5:7c:bb:00:12  12 FAKE_SW_B2      sp:-------- bw: 0.001G
"""
CFGACTV = """\
Effective configuration:
 cfg:   FAKE_CFG_A
 zone:  Z_FAKEHOST1_STG
                10:00:00:00:c9:99:00:01
                50:05:07:68:01:40:99:01
 zone:  Z_FAKEHOST2_STG
                FAKEHOST2_HBA0
                1,4
"""
ALISHOW = """\
 alias: FAKEHOST2_HBA0
                10:00:00:00:c9:99:00:02
"""
SWITCHSHOW_A1 = """\
switchName:     FAKE_SW_A1
switchType:     71.2
switchState:    Online
switchRole:     Principal
switchDomain:   1
switchId:       fffc01
switchWwn:      10:00:00:05:1e:aa:00:01
zoning:         ON (FAKE_CFG_A)
Index Port Address Media Speed State     Proto
==================================================
  0   0   010000   id    N4   Online      FC  E-Port  10:00:00:05:1e:aa:00:02 "FAKE_SW_A2"
"""
# EMC／Connectrix OEM：switchshow 沒有 switchRole 列
SWITCHSHOW_A2 = """\
switchName:     FAKE_SW_A2
switchType:     71.2
switchState:    Online
switchDomain:   2
switchWwn:      10:00:00:05:1e:aa:00:02
Index Port Address Media Speed State     Proto
==================================================
  0   0   020000   id    N4   Online      FC  E-Port  10:00:00:05:1e:aa:00:01 "FAKE_SW_A1"
"""


def _outs(**over):
    o = {c.split()[0]: "" for c in san_collector.READONLY_COMMANDS}
    o.update(over)
    return o


# ---------------------------------------------------------------- 白名單（一般路徑＋舊版 SSH 路徑同一份）
def test_三個指令都在唯讀白名單():
    for c in ("cfgactvshow", "fabricshow", "islshow"):
        assert c in san_collector.READONLY_COMMANDS


def test_一般路徑只送白名單指令(monkeypatch):
    sent = []
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda ip, u, p, cmd, timeout=40, **k: (sent.append(cmd), (0, ""))[1])
    san_collector.collect("10.99.10.11", "u", "p")
    assert sent == san_collector.READONLY_COMMANDS
    assert all(c in san_collector.READONLY_COMMANDS for c in sent)


def test_舊版SSH路徑白名單跟一般路徑同一份_不收呼叫端指令():
    spec = importlib.util.spec_from_file_location("ssh_legacy_exec_fab", BACKEND / "tools" / "ssh_legacy_exec.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert tool.readonly_commands() == san_collector.READONLY_COMMANDS
    for c in ("cfgactvshow", "fabricshow", "islshow"):
        assert c in tool.readonly_commands()
    # 呼叫端塞 commands／cmd 進來：驗證後的請求裡根本沒有這個欄位（子行程只跑自己讀到的白名單）
    v = tool.validate({"host": "10.99.10.11", "commands": ["cfgsave"], "cmd": "zonecreate x"})
    assert "commands" not in v and "cmd" not in v
    assert not any(c.split()[0] in ("cfgsave", "zonecreate", "cfgenable") for c in tool.readonly_commands())


def test_舊版SSH路徑_回來的指令狀態一樣進盤點(monkeypatch):
    import subprocess

    import ssh_probe

    monkeypatch.setattr(ssh_probe, "legacy_available", lambda: True)
    res = {"ok": True, "lib": "paramiko 3.5.1", "host_key": "ssh-dss",
           "outputs": _outs(switchshow=SWITCHSHOW_A2, fabricshow=FABRICSHOW_64, cfgactvshow=CFGACTV,
                            alishow=ALISHOW, chassisshow="No chassis permission"),
           "rcs": {"chassisshow": 255}}

    class R:
        returncode = 0
        stdout = json.dumps(res)
        stderr = ""
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    inv = san_collector.collect_legacy("10.99.10.12", "u", "p")
    st = inv["cmd_status"]
    assert st["chassisshow"]["state"] == "未收到" and "No chassis permission" in st["chassisshow"]["reason"]
    assert st["fabricshow"]["state"] == "收到"


# ---------------------------------------------------------------- 解析
def test_fabricshow_舊版FOS64():
    r = F.parse_fabricshow(FABRICSHOW_64)
    assert [m["name"] for m in r["members"]] == ["FAKE_SW_A1", "FAKE_SW_A2"]
    assert r["members"][0]["principal"] is True and r["members"][1]["principal"] is False
    assert r["members"][0]["wwn"] == "100000051eaa0001"
    assert r["members"][1]["enet_ip"] == "10.99.10.12"
    assert r["fabric_name"] is None and r["reported_count"] == 2


def test_fabricshow_新版FOS9_沒引號_IPv6續行_FabricName():
    r = F.parse_fabricshow(FABRICSHOW_9)
    assert len(r["members"]) == 2                       # IPv6 續行不當成一台
    assert r["members"][0]["name"] == "FAKE_SW_B1" and r["members"][0]["principal"]
    assert r["members"][0]["domain"] == "11"
    assert r["fabric_name"] == "FAKE_FAB_B"


def test_fabricshow_認不出來回空不丟錯():
    assert F.parse_fabricshow("no fabric")["members"] == []
    assert F.parse_fabricshow("")["members"] == []


def test_islshow_舊新版與黏在一起的埠號():
    a = F.parse_islshow(ISLSHOW_64)
    assert a[0]["remote_name"] == "FAKE_SW_A2" and a[0]["speed"] == "4.000G" and a[0]["flags"] == ["TRUNK"]
    assert a[1]["state"] == "不相容" and a[1]["remote_wwn"] == ""
    b = F.parse_islshow(ISLSHOW_9)
    assert b[0]["flags"] == ["TRUNK", "QOS", "CR_RECOV", "FEC"] and b[0]["bandwidth"] == "32.000G"
    assert b[1]["local_port"] == "162" and b[1]["remote_port"] == "160" and b[1]["speed"] is None
    assert F.parse_islshow("No ISL found") == []


def test_cfgactvshow_生效與沒有生效():
    e = F.parse_effective(CFGACTV)
    assert e["state"] == "有生效設定" and e["cfg"] == "FAKE_CFG_A"
    assert e["zones"]["Z_FAKEHOST2_STG"] == ["FAKEHOST2_HBA0", "1,4"]
    assert F.parse_effective("no configuration in effect")["state"] == "沒有生效設定"
    assert F.parse_effective("")["state"] == "空白"


@pytest.mark.parametrize("raw,want", [
    ("10:00:00:00:C9:99:00:01", "10000000c9990001"),
    ("0x10000000C9990001", "10000000c9990001"),
    (" 10000000c9990001 ", "10000000c9990001"),
    ("FAKEHOST2_HBA0", ""),
    ("1,4", ""),
    (None, ""),
])
def test_WWPN正規化_小寫去冒號(raw, want):
    assert F.norm_wwpn(raw) == want


# ---------------------------------------------------------------- 只收到一半
def test_指令狀態_權限不足標未收到_其他照收():
    st = F.command_status(_outs(chassisshow="No chassis permission", fabricshow=FABRICSHOW_64),
                          failed={"chassisshow": 1})
    assert st["chassisshow"] == {"state": "未收到", "reason": "No chassis permission", "rc": 1}
    assert st["fabricshow"]["state"] == "收到"
    # 結束碼 0 但內容是拒絕字樣（舊 FOS）也算未收到
    st2 = F.command_status(_outs(islshow="rbac: permission denied"))
    assert st2["islshow"]["state"] == "未收到"
    # 沒這段輸出（離線畫面沒貼）
    o = _outs()
    o.pop("islshow")
    assert F.command_status(o)["islshow"]["state"] == "未收到"
    assert any("ISL 串接" in p for p in F.missing_parts(F.command_status(o)))


def test_收集_部分指令被拒_入庫標只收到一半且講缺哪部分(tmp_path, monkeypatch):
    def fake(ip, u, p, cmd, timeout=40, **k):
        if cmd == "chassisshow":
            return 1, "No chassis permission"
        return 0, {"switchshow": SWITCHSHOW_A2, "fabricshow": FABRICSHOW_64, "cfgactvshow": CFGACTV,
                   "alishow": ALISHOW, "islshow": ISLSHOW_64_B}.get(cmd, "")
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    p = tmp_path / "a.db"
    db.init_db(p)
    conn = db.get_connection(p)
    inv = san_collector.collect("10.99.10.12", "u", "p")
    res = san_collector.store(conn, "10.99.10.12", inv, "tester")
    assert "fabric_error" not in res and res["fabric"]["partial"] == 1
    sw = conn.execute("SELECT * FROM san_fabric_switch WHERE ip='10.99.10.12'").fetchone()
    assert sw["status"] == "只收到一半" and sw["chassis_state"] == "未收到"
    assert "No chassis permission" in sw["chassis_reason"]
    assert any("機箱" in x for x in json.loads(sw["missing"]))
    # EMC switchshow 沒有 switchRole：退回 fabricshow 的 > 標記（不是主交換器）
    assert sw["switch_role"] == "Subordinate" and sw["role_source"] == "fabricshow"
    fab = conn.execute("SELECT * FROM san_fabric").fetchone()
    assert fab["status"] == "只收到一半" and fab["effective_cfg"] == "FAKE_CFG_A"


def test_角色判不出來標查不到_不是沒有():
    row = {"ip": "10.99.10.13", "switch_name": "X", "switch_wwn": None, "collected_at": "2026-12-10 10:00:00",
           "data_json": "{}", "raw_json": json.dumps(_outs(switchshow="switchName: X\n"))}
    f = F._switch_facts(row)
    assert f["role"] == "查不到"


# ---------------------------------------------------------------- 重建（兩台同 fabric、另一個 fabric）
def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE san_switch (ip TEXT PRIMARY KEY, switch_name TEXT, switch_wwn TEXT, zoning_cfg TEXT, "
                 "vendor TEXT, port_count INTEGER, zone_count INTEGER, wwpn_count INTEGER, data_json TEXT, "
                 "raw_json TEXT, collected_at TEXT, collected_by TEXT)")
    F.ensure(conn)                           # 正式環境由 db.init_db 啟動時建表；重建本身不跑 DDL
    return conn


def _put(conn, ip, at, **outs):
    o = _outs(**outs)
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 (ip, json.dumps({"cmd_status": F.command_status(o)}), json.dumps(o), at))


def test_重建_同fabric合併_ISL去重_zone展開別名_可重跑():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64,
         islshow=ISLSHOW_64.splitlines()[0], cfgactvshow=CFGACTV, alishow=ALISHOW)
    _put(conn, "10.99.10.12", "2026-12-10 10:05:00", switchshow=SWITCHSHOW_A2, fabricshow=FABRICSHOW_64,
         islshow=ISLSHOW_64_B, cfgactvshow=CFGACTV, alishow=ALISHOW)
    _put(conn, "10.99.20.11", "2026-12-10 10:10:00", fabricshow=FABRICSHOW_9, islshow=ISLSHOW_9,
         cfgactvshow="no configuration in effect")
    s1 = F.rebuild(conn)
    s2 = F.rebuild(conn)                     # 可重跑：結果一樣、不重複
    assert s1 == s2 and s1["fabrics"] == 2
    fabs = {r["fabric_key"]: dict(r) for r in conn.execute("SELECT * FROM san_fabric")}
    a = fabs["wwn:100000051eaa0001"]           # 沒有 Fabric Name → 用主交換器 WWN
    assert a["key_basis"] == "principal_wwn" and a["switch_count"] == 2 and a["collected_count"] == 2
    assert a["isl_count"] == 1                 # 兩端各報一次，只留一條
    assert a["zone_count"] == 2 and a["collected_at"] == "2026-12-10 10:05:00"
    b = fabs["name:FAKE_FAB_B"]
    assert b["key_basis"] == "fabric_name" and b["effective_state"] == "沒有生效設定"
    assert b["collected_count"] == 1 and "FAKE_SW_B2" in json.loads(b["missing"])["not_collected"]
    z = conn.execute("SELECT member, member_kind, member_wwpn, member_alias FROM san_fabric_zone "
                     "WHERE zone_name='Z_FAKEHOST2_STG' ORDER BY member").fetchall()
    assert [tuple(r) for r in z] == [("1,4", "domain,port", None, None),
                                     ("FAKEHOST2_HBA0", "alias", "10000000c9990002", "FAKEHOST2_HBA0")]
    assert conn.execute("SELECT COUNT(*) FROM san_fabric_zone WHERE collected_at IS NULL").fetchone()[0] == 0
    d = F.detail(conn, "wwn:100000051eaa0001")
    assert {m["name"] for m in d["members"]} == {"FAKE_SW_A1", "FAKE_SW_A2"}
    assert {m["switch_role"] for m in d["members"]} == {"Principal", "Subordinate"}
    assert d["isls"][0]["reported_by"] == "10.99.10.11,10.99.10.12"
    # 加總＝下鑽：每個 fabric 格子上的數字＝點進去的筆數
    for key, f in fabs.items():
        dd = F.detail(conn, key)
        assert f["switch_count"] == len(dd["members"]), key
        assert f["isl_count"] == len(dd["isls"]), key
        assert f["zone_member_count"] == len(dd["zones"]), key
        assert f["zone_count"] == len({z["zone_name"] for z in dd["zones"]}), key
        assert f["collected_count"] == sum(1 for m in dd["members"] if m["collect_status"] != "沒收到"), key
    # 沒收過的成員：fabricshow 有標主交換器 → 其他台是 Subordinate（不是查不到）
    b_members = {m["name"]: m for m in F.detail(conn, "name:FAKE_FAB_B")["members"]}
    assert b_members["FAKE_SW_B2"]["collect_status"] == "沒收到" and b_members["FAKE_SW_B2"]["switch_role"] == "Subordinate"


def test_沒有原文的舊資料_標只收到一半不丟錯():
    conn = _db()
    conn.execute("INSERT INTO san_switch (ip, switch_name, data_json, raw_json, collected_at) VALUES (?,?,?,?,?)",
                 ("10.99.30.1", "OLD", json.dumps({"fabric": [{"wwn": "10:00:00:05:1e:cc:00:01", "name": "OLD"}]}),
                  None, "2026-09-13 10:00:00"))
    s = F.rebuild(conn)
    assert s["fabrics"] == 1 and s["partial"] == 1


def test_遷移可重跑(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    db.init_db(p)                            # 第二次啟動不可壞
    conn = db.get_connection(p)
    F.ensure(conn)
    F.ensure(conn)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"san_fabric", "san_fabric_switch", "san_fabric_member", "san_fabric_isl", "san_fabric_zone"} <= names


def test_重判讀沿用收集當時的結束碼_被拒的不會變收到():
    conn = _db()
    o = _outs(switchshow=SWITCHSHOW_A2, fabricshow=FABRICSHOW_64, chassisshow="Error: chassis access restricted for this user\nsee admin")
    st = F.command_status(o, failed={"chassisshow": 1})
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 ("10.99.10.12", json.dumps({"cmd_status": st}), json.dumps(o), "2026-12-10 10:00:00"))
    san_collector.reparse_stored(conn)
    sw = conn.execute("SELECT chassis_state FROM san_fabric_switch").fetchone()
    assert sw["chassis_state"] == "未收到"


# ================================================================ Antigravity 檢核 12 點（2026-12-10）
def _fab(conn, key):
    return dict(conn.execute("SELECT * FROM san_fabric WHERE fabric_key = ?", (key,)).fetchone())


def _full(**over):
    """一台「全部都收到」的假輸出（給要看『正常』的測試用）。"""
    base = {c.split()[0]: f"{c} ok" for c in san_collector.READONLY_COMMANDS}
    base.update(over)
    return base


def _put_full(conn, ip, at, **outs):
    o = _full(**outs)
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 (ip, json.dumps({"cmd_status": F.command_status(o)}), json.dumps(o), at))


# ---- 高 1：重建不跑 DDL、整段 BEGIN IMMEDIATE、失敗整段回滾
def test_高1_重建不建表_沒有表就失敗不會偷偷建():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE san_switch (ip TEXT PRIMARY KEY, switch_name TEXT, switch_wwn TEXT, data_json TEXT, "
                 "raw_json TEXT, collected_at TEXT)")
    with pytest.raises(sqlite3.OperationalError):
        F.rebuild(conn)
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='san_fabric'").fetchone()[0] == 0


def test_高1_重建先拿寫入鎖_別人在寫就等_不讀舊快照(tmp_path):
    p = tmp_path / "a.db"
    c1 = sqlite3.connect(p, timeout=0.2)
    c1.row_factory = sqlite3.Row
    c1.execute("CREATE TABLE san_switch (ip TEXT PRIMARY KEY, switch_name TEXT, switch_wwn TEXT, data_json TEXT, "
               "raw_json TEXT, collected_at TEXT)")
    F.ensure(c1)
    c1.commit()
    c2 = sqlite3.connect(p, timeout=0.2, isolation_level=None)
    c2.execute("BEGIN IMMEDIATE")            # 另一個收集正在寫
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            F.rebuild(c1)
    finally:
        c2.execute("ROLLBACK")
        c2.close()
    assert not c1.in_transaction
    assert F.rebuild(c1)["fabrics"] == 0     # 鎖放掉後照常
    c1.close()


def test_高1_重建中途失敗_舊的Fabric表原封不動(monkeypatch):
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64, cfgactvshow=CFGACTV)
    F.rebuild(conn)
    before = conn.execute("SELECT COUNT(*) FROM san_fabric_zone").fetchone()[0]
    assert before > 0
    monkeypatch.setattr(F, "member_kind", lambda m: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        F.rebuild(conn)
    assert conn.execute("SELECT COUNT(*) FROM san_fabric_zone").fetchone()[0] == before
    assert conn.execute("SELECT COUNT(*) FROM san_fabric").fetchone()[0] == 1


# ---- 高 2：單台壞資料隔離、欄位型別檢查、switchshow 沒收到不解析
def test_高2_單台整理失敗不打斷整批(monkeypatch):
    import san_parse

    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64)
    _put(conn, "10.99.30.9", "2026-12-10 10:00:00", switchshow="switchName: BOOM\n", fabricshow=FABRICSHOW_9)
    real = san_parse.parse_switchshow
    monkeypatch.setattr(san_parse, "parse_switchshow",
                        lambda t: (_ for _ in ()).throw(ValueError("壞資料")) if "BOOM" in t else real(t))
    s = F.rebuild(conn)
    assert s["parse_failed"] == 1 and s["switches"] == 2
    bad = conn.execute("SELECT * FROM san_fabric_switch WHERE ip='10.99.30.9'").fetchone()
    assert bad["status"] == "只收到一半" and "整理失敗" in bad["missing"]
    good = conn.execute("SELECT * FROM san_fabric_switch WHERE ip='10.99.10.11'").fetchone()
    assert good["switch_role"] == "Principal"


def test_高2_JSON欄位型別不對不炸():
    conn = _db()
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 ("10.99.30.1", json.dumps([1, 2]), json.dumps("字串"), "2026-12-10 10:00:00"))
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 ("10.99.30.2", json.dumps({"cmd_status": "x", "fabric": "y", "switch": 3}),
                  json.dumps({"switchshow": 5, "fabricshow": FABRICSHOW_64}), "2026-12-10 10:00:00"))
    s = F.rebuild(conn)
    assert s["switches"] == 2 and s["parse_failed"] == 0


def test_高2_switchshow被拒不拿錯誤訊息去解析():
    o = _outs(switchshow="switchRole: Principal\nrbac: permission denied", fabricshow=FABRICSHOW_64)
    row = {"ip": "10.99.10.12", "switch_name": None, "switch_wwn": None, "collected_at": "2026-12-10",
           "raw_json": json.dumps(o), "data_json": json.dumps({"cmd_status": F.command_status(o, {"switchshow": 1})})}
    f = F._switch_facts(row)
    assert f["role_src"] != "switchshow"      # 被拒的輸出不當成 switchshow
    assert f["wwn"] == "100000051eaa0002"      # 改用管理 IP 在 fabricshow 對到自己


# ---- 高 3：重判讀 data_json 不是物件、Fabric 重整失敗都不 500
def test_高3_重判讀_data_json不是物件也照做():
    conn = _db()
    o = _outs(switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64)
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 ("10.99.10.11", json.dumps([1]), json.dumps(o), "2026-12-10 10:00:00"))
    r = san_collector.reparse_stored(conn)
    assert r["updated"] == 1 and r["failed"] == 0 and r["fabric_error"] is None


def test_高3_重判讀_Fabric重整失敗回fabric_error_已成功筆數照報():
    conn = sqlite3.connect(":memory:")          # 故意沒有 Fabric 表 → 重整一定失敗
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE san_switch (ip TEXT PRIMARY KEY, switch_name TEXT, switch_wwn TEXT, zoning_cfg TEXT, "
                 "vendor TEXT, port_count INTEGER, zone_count INTEGER, wwpn_count INTEGER, data_json TEXT, "
                 "raw_json TEXT, collected_at TEXT, collected_by TEXT)")
    conn.execute("INSERT INTO san_switch (ip, data_json, raw_json, collected_at) VALUES (?,?,?,?)",
                 ("10.99.10.11", "{}", json.dumps(_outs(switchshow=SWITCHSHOW_A1)), "2026-12-10 10:00:00"))
    conn.commit()
    r = san_collector.reparse_stored(conn)
    assert r["updated"] == 1 and r["fabric_error"] and "Fabric 整理失敗" in r["fabric_error"]
    assert not conn.in_transaction
    assert json.loads(conn.execute("SELECT data_json FROM san_switch").fetchone()[0]).get("reparsed_at")


# ---- 高 4：空白輸出、多行拒絕、保留結束碼
def test_高4_空白輸出_必有內容的指令判未收到():
    st = F.command_status(_outs(fabricshow="", islshow="", nsshow=""))
    assert st["fabricshow"]["state"] == "未收到" and "空白" in st["fabricshow"]["reason"]
    assert st["islshow"]["state"] == "未收到"
    assert st["nsshow"]["state"] == "收到"     # 沒接裝置時本來就可能沒輸出


def test_高4_多行拒絕訊息判未收到():
    msg = "rbac: permission denied\n" + "\n".join(f"  hint line {i}" for i in range(10))
    assert F.command_status(_outs(islshow=msg))["islshow"]["state"] == "未收到"


def test_高4_沒有輸出但有結束碼_結束碼保留():
    o = _outs()
    o.pop("chassisshow")
    st = F.command_status(o, failed={"chassisshow": 255})
    assert st["chassisshow"] == {"state": "未收到", "reason": "結束碼 255，沒有輸出", "rc": 255}
    st2 = F.command_status(_outs(chassisshow=""), failed={"chassisshow": 1})
    assert st2["chassisshow"]["rc"] == 1 and "結束碼 1" in st2["chassisshow"]["reason"]


# ---- 高 5：有沒收到的成員＝只收到一半；沒收到 islshow／cfgactvshow 計數存 NULL
def test_高5_有成員沒收到_Fabric標只收到一半():
    conn = _db()
    _put_full(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64,
              islshow=ISLSHOW_64.splitlines()[0], cfgactvshow=CFGACTV, alishow=ALISHOW)
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    sw = conn.execute("SELECT status FROM san_fabric_switch").fetchone()
    assert sw["status"] == "正常"                       # 這台自己全收到
    assert f["status"] == "只收到一半" and "FAKE_SW_A2" in json.loads(f["missing"])["not_collected"]


def test_高5_沒收到islshow與cfgactvshow_計數是NULL不是0():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64)
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    assert f["isl_count"] is None and f["isl_state"] == "未收到"
    assert f["zone_count"] is None and f["zone_member_count"] is None and f["effective_state"] == "未收到"


def test_高5_確認沒有ISL與沒有生效設定_計數是0():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64,
         islshow="No ISL found", cfgactvshow="no configuration in effect")
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    assert f["isl_count"] == 0 and f["isl_state"] == "收到" and f["zone_count"] == 0


# ---- 高 6：主交換器缺 WWN／同名 Fabric 不撞鍵
def test_高6_缺WWN的主交換器與同名Fabric不撞鍵():
    conn = _db()
    ss = "switchName: X{n}\nswitchRole: Principal\nFabric Name: SAME\n"
    for n in (1, 2, 3):
        _put(conn, f"10.99.40.{n}", "2026-12-10 10:00:00", switchshow=ss.format(n=n))
    _put(conn, "10.99.40.4", "2026-12-10 10:00:00", switchshow="switchName: Y\nswitchRole: Principal\n")
    _put(conn, "10.99.40.5", "2026-12-10 10:00:00", switchshow="switchName: Z\nswitchRole: Principal\n")
    s = F.rebuild(conn)
    keys = [r[0] for r in conn.execute("SELECT fabric_key FROM san_fabric")]
    assert s["fabrics"] == 5 and len(set(keys)) == 5
    assert all("wwn:#" not in k and k != "wwn:" for k in keys)


# ---- 中 7：生效設定照收集時間取最新；空白標只收到一半
def test_中7_最新一台說已停用_不被舊快照的生效zone蓋掉():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 09:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64, cfgactvshow=CFGACTV)
    _put(conn, "10.99.10.12", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A2, fabricshow=FABRICSHOW_64,
         cfgactvshow="no configuration in effect")
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    assert f["effective_state"] == "沒有生效設定" and f["zone_source"] == "10.99.10.12" and f["zone_count"] == 0
    assert any("生效設定不一致" in x for x in json.loads(f["missing"])["fabric"])


def test_中7_cfgactvshow認不出內容_標只收到一半():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64,
         cfgactvshow="??? garbled ???")
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    assert f["effective_state"] == "空白" and f["zone_count"] is None
    sw = conn.execute("SELECT status, missing FROM san_fabric_switch").fetchone()
    assert sw["status"] == "只收到一半" and "認不出" in sw["missing"]


# ---- 中 8：成員以最新 fabricshow 為準
def test_中8_舊快照的成員不會復活():
    old = FABRICSHOW_64.replace("The Fabric has 2 switches",
                                '  3: fffc03 10:00:00:05:1e:aa:00:03 10.99.10.13     0.0.0.0         "GONE_SW"\n\nThe Fabric has 3 switches')
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 09:00:00", switchshow=SWITCHSHOW_A1, fabricshow=old)
    _put(conn, "10.99.10.12", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A2, fabricshow=FABRICSHOW_64)
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    names = {r[0] for r in conn.execute("SELECT name FROM san_fabric_member")}
    assert "GONE_SW" not in names and f["switch_count"] == 2
    assert any("成員清單不一致" in x for x in json.loads(f["missing"])["fabric"])


# ---- 中 9：已收台數去重、跟下鑽一致
def test_中9_同一台兩個IP_已收只算一台_跟下鑽一致():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64)
    _put(conn, "10.99.10.21", "2026-12-10 09:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64)   # 同一台另一個管理 IP
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    d = F.detail(conn, "wwn:100000051eaa0001")
    assert f["collected_count"] == 1 == sum(1 for m in d["members"] if m["collect_status"] != "沒收到")
    assert f["switch_count"] == len(d["members"]) == 2
    a1 = next(m for m in d["members"] if m["name"] == "FAKE_SW_A1")
    assert a1["collected_ip"] == "10.99.10.11"     # 取最新那次


def test_中9_收過但查不到WWN_用管理IP對到成員():
    conn = _db()
    _put(conn, "10.99.10.12", "2026-12-10 10:00:00", fabricshow=FABRICSHOW_64)     # 沒有 switchshow
    F.rebuild(conn)
    f = _fab(conn, "wwn:100000051eaa0001")
    d = F.detail(conn, "wwn:100000051eaa0001")
    assert f["collected_count"] == 1 == sum(1 for m in d["members"] if m["collect_status"] != "沒收到")
    assert json.loads(f["missing"])["not_collected"] == ["FAKE_SW_A1"]


# ---- 中 10：The Fabric has N switches 要核對；沒名稱時 IP 不當名稱
def test_中10_fabricshow台數對不上_記缺漏():
    short = FABRICSHOW_64.replace("The Fabric has 2 switches", "The Fabric has 3 switches")
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=short)
    F.rebuild(conn)
    sw = conn.execute("SELECT status, missing FROM san_fabric_switch").fetchone()
    assert sw["status"] == "只收到一半" and "寫 3 台，只認出 2 台" in sw["missing"]


def test_中10_沒有名稱時最後一欄IP不當名稱():
    r = F.parse_fabricshow("  1: fffc01 10:00:00:05:1e:aa:00:01 10.99.10.11     0.0.0.0\n")
    m = r["members"][0]
    assert m["name"] is None and m["enet_ip"] == "10.99.10.11" and m["fc_ip"] == "0.0.0.0"


# ---- 中 11：ISL 去重時本端 WWN 用成員表補、回報來源不重複
def test_中11_本端缺WWN也能跟對端配成同一條ISL():
    conn = _db()
    # A1 沒收到 switchshow（WWN 只能靠管理 IP 在 fabricshow 對）；A2 有 switchshow
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", fabricshow=FABRICSHOW_64, islshow=ISLSHOW_64.splitlines()[0])
    _put(conn, "10.99.10.12", "2026-12-10 10:05:00", switchshow=SWITCHSHOW_A2, fabricshow=FABRICSHOW_64, islshow=ISLSHOW_64_B)
    F.rebuild(conn)
    isls = conn.execute("SELECT local_wwn, reported_by FROM san_fabric_isl").fetchall()
    assert len(isls) == 1 and isls[0]["reported_by"] == "10.99.10.11,10.99.10.12"


def test_中11_同一台重複回報同一條_來源不重複():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64,
         islshow=ISLSHOW_64.splitlines()[0] + "\n" + ISLSHOW_64.splitlines()[0])
    F.rebuild(conn)
    isls = conn.execute("SELECT reported_by FROM san_fabric_isl").fetchall()
    assert len(isls) == 1 and isls[0]["reported_by"] == "10.99.10.11"


# ---- 中 12：讀取 API 不跑 DDL
def test_中12_overview與detail不建表():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    with pytest.raises(sqlite3.OperationalError):
        F.overview(conn)
    with pytest.raises(sqlite3.OperationalError):
        F.detail(conn)
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0


# ---------------------------------------------------------------- U49：單台 Fabric 的 islshow 空白＝0 條，不是沒收到
FABRICSHOW_ONE = """\
Switch ID   Worldwide Name           Enet IP Addr    FC IP Addr      Name
-------------------------------------------------------------------------
  1: fffc01 10:00:00:05:1e:aa:00:01 10.99.10.11     0.0.0.0        >"FAKE_SW_A1"

The Fabric has 1 switches
"""


def test_U49_單台Fabric_islshow空白算收到0條():
    st = F.command_status(_outs(fabricshow=FABRICSHOW_ONE, islshow=""))
    assert st["islshow"]["state"] == "收到"
    assert "ISL 串接（islshow）" not in " ".join(F.missing_parts(st))


def test_U49_多台Fabric_islshow空白仍當沒收到():
    st = F.command_status(_outs(fabricshow=FABRICSHOW_64, islshow=""))
    assert st["islshow"]["state"] == "未收到"


def test_U49_fabricshow沒收到_islshow空白仍當沒收到():
    st = F.command_status(_outs(fabricshow="", islshow=""))
    assert st["islshow"]["state"] == "未收到"


def test_U49_fabricshow自報台數跟認出的不一樣_不當單台():
    st = F.command_status(_outs(fabricshow=FABRICSHOW_ONE.replace("has 1 switches", "has 2 switches"), islshow=""))
    assert st["islshow"]["state"] == "未收到"


# ---- 2026-12-11 獨立審查第 1 點：verify_numbers 的 SAN Fabric 不變式（清單數字＝明細列數；NULL＝明細 0 列）
def _vn_fails(conn):
    import verify_numbers as vn

    before = vn.FAILS
    vn.check_san_fabric(conn)
    return vn.FAILS - before


def _fabrics_sample():
    conn = _db()
    _put(conn, "10.99.10.11", "2026-12-10 10:00:00", switchshow=SWITCHSHOW_A1, fabricshow=FABRICSHOW_64,
         islshow=ISLSHOW_64.splitlines()[0], cfgactvshow=CFGACTV, alishow=ALISHOW)
    _put(conn, "10.99.20.11", "2026-12-10 10:10:00", fabricshow=FABRICSHOW_9)       # islshow／cfgactvshow 沒收到＝NULL
    F.rebuild(conn)
    return conn


def test_審查1_check_san_fabric_空庫與正常資料都過():
    assert _vn_fails(_db()) == 0
    conn = _fabrics_sample()
    assert _fab(conn, "name:FAKE_FAB_B")["isl_count"] is None
    assert _vn_fails(conn) == 0


@pytest.mark.parametrize("tamper", [
    "DELETE FROM san_fabric_member WHERE name='FAKE_SW_A2'",                                    # 交換器數≠成員列數
    "UPDATE san_fabric_member SET collected_ip=NULL",                                         # 已收≠有 collected_ip 的列數
    "DELETE FROM san_fabric_isl",                                                             # ISL 數≠ISL 列數
    "INSERT INTO san_fabric_isl (fabric_key, local_name) VALUES ('name:FAKE_FAB_B', 'X')",   # ISL 是 NULL 卻有列
    "DELETE FROM san_fabric_zone WHERE member='1,4'",                                         # zone 成員數≠zone 列數
    "INSERT INTO san_fabric_zone (fabric_key, zone_name) VALUES ('name:FAKE_FAB_B', 'Z')",   # zone 是 NULL 卻有列
    "INSERT INTO san_fabric_member (fabric_key, wwn) VALUES ('ghost', 'x')",                 # 不屬於任何 Fabric 的列
])
def test_審查1_check_san_fabric_數字對不上會紅(tamper):
    conn = _fabrics_sample()
    conn.execute(tamper)
    assert _vn_fails(conn) >= 1
