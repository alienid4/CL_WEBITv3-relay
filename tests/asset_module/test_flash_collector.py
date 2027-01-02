"""G1 IBM FlashSystem 唯讀收集器（flash_collector／flash_parse／routers/flash）測試。

輸出照 IBM Spectrum Virtualize CLI `-delim :` 格式自造（主機名、IP 全是假的：10.99.x、HOSTA…），
重點：①欄位以表頭為準、不寫死欄序 ②白名單外的指令一律擋（連線之前）③失敗分四種 ④部分失敗不清掉上次結果
⑤遷移可重跑 ⑥每日檢查列 ⑦收集端點（管理員、留收集紀錄、密碼不外洩）。
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import flash_collector as fc  # noqa: E402
import flash_parse as fp  # noqa: E402
import onboard_engine  # noqa: E402


class _PerCallSession:
    """測試用：把 SshSession.exec 轉給（被 monkeypatch 的）onboard_engine._ssh_exec，既有假 SSH 寫法照用。"""

    def __init__(self, host, u, p, timeout=40, **k):
        self.args = (host, u, p)

    def exec(self, cmd, timeout=40):
        return onboard_engine._ssh_exec(*self.args, cmd, timeout=timeout)

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _session_adapter(monkeypatch):
    monkeypatch.setattr(onboard_engine, "open_ssh_session", lambda h, u, p, timeout=40, **k: _PerCallSession(h, u, p, timeout))

IP = "10.99.7.10"
FAKE_PW = "".join(["fake", "-", "pw", "-", "9z"])   # 測試用假值（拆開寫，避免被當成寫死密碼）

LSSYSTEM = """id:0000020421A0B0C0
name:TEST_FS5300
location:local
total_mdisk_capacity:40.0TB
total_used_capacity:12.5TB
code_level:8.7.0.1 (build 175.10.2406041207000)
console_IP:10.99.7.10:443
product_name:IBM FlashSystem 5300
"""
# 欄序故意跟官方範例不同、iscsi_name 帶冒號
LSNODECANISTER = """id:name:UPS_serial_number:WWNN:status:IO_group_id:IO_group_name:config_node:UPS_unique_id:hardware:iscsi_name:iscsi_alias:panel_name:enclosure_id:canister_id:enclosure_serial_number:site_id:site_name
1:node1::500507681000AAAA:online:0:io_grp0:yes::500:iqn.1986-03.com.ibm:2145.testfs.node1::01-1:1:1:78ABCDE::
2:node2::500507681000BBBB:online:0:io_grp0:no::500:iqn.1986-03.com.ibm:2145.testfs.node2::01-2:1:2:78ABCDE::
"""
LSPORTFC = """id:fc_io_port_id:port_id:type:port_speed:node_id:node_name:WWPN:nportid:status:attachment:cluster_use:adapter_location:adapter_port_id
0:1:1:fc:32Gb:1:node1:5005076812158E1A:010400:active:switch:local_partner:2:1
1:2:2:fc:32Gb:1:node1:5005076812158E19:020400:active:switch:local_partner:2:2
2:1:1:fc:32Gb:2:node2:5005076812168E1A:010500:active:switch:local_partner:2:1
3:2:2:fc:N/A:2:node2:5005076812168E19:000000:inactive_unconfigured:none:local_partner:2:2
"""
LSHOST = """id:name:port_count:iogrp_count:status:site_id:site_name:host_cluster_id:host_cluster_name:protocol:owner_id:owner_name:portset_id:portset_name
0:HOSTA:2:4:online:::::scsi:::64:portset64
1:HOSTB_DR:2:4:offline:::::scsi:::64:portset64
"""
HOST_DETAIL = {
    "0": """id:0
name:HOSTA
port_count:2
type:generic
iogrp_count:4
status:online
protocol:scsi
WWPN:100000620B42DD6F
node_logged_in_count:2
state:active
WWPN:100000620B42DDAE
node_logged_in_count:2
state:active
""",
    "1": """id:1
name:HOSTB_DR
port_count:2
type:generic
status:offline
WWPN:100000620B42EE01
node_logged_in_count:0
state:offline
WWPN:100000620B42EE02
node_logged_in_count:0
state:offline
""",
}
LSHOSTVDISKMAP = """id:name:SCSI_id:vdisk_id:vdisk_name:vdisk_UID:IO_group_id:IO_group_name:mapping_type:host_cluster_id:host_cluster_name:protocol
0:HOSTA:0:0:HOSTA_rootvg:600507681081801B5800000000000010:0:io_grp0:private:::scsi
0:HOSTA:1:1:HOSTA_uvg:600507681081801B5800000000000011:0:io_grp0:private:::scsi
"""
LSVDISK = """id:name:IO_group_id:IO_group_name:status:mdisk_grp_id:mdisk_grp_name:capacity:type:FC_id:FC_name:RC_id:RC_name:vdisk_UID:fc_map_count:copy_count:fast_write_state:se_copy_count:RC_change:compressed_copy_count:parent_mdisk_grp_id:parent_mdisk_grp_name:owner_id:owner_name:formatting:encrypt:volume_id:volume_name:function
0:HOSTA_rootvg:0:io_grp0:online:0:Pool0:300.00GB:striped:::::600507681081801b5800000000000010:0:1:empty:1:no:0:0:Pool0:::no:yes:0:HOSTA_rootvg:
1:HOSTA_uvg:0:io_grp0:online:0:Pool0:4.00TB:striped::::rcrel0:600507681081801B5800000000000011:0:1:empty:1:no:0:0:Pool0:::no:yes:1:HOSTA_uvg:master
2:spare_vol:0:io_grp0:online:0:Pool0:100.00GB:striped:::::600507681081801B5800000000000012:0:1:empty:1:no:0:0:Pool0:::no:yes:2:spare_vol:
"""
LSEVENTLOG = """sequence_number:last_timestamp:object_type:object_id:object_name:copy_id:status:fixed:event_id:error_code:description
120:241210120000:node:1:node1::alert:no:073003::Fibre Channel port down
"""

OUTS = {"lssystem -delim :": LSSYSTEM, "lsnodecanister -delim :": LSNODECANISTER, "lsportfc -delim :": LSPORTFC,
        "lshost -delim :": LSHOST, "lshostvdiskmap -delim :": LSHOSTVDISKMAP, "lsvdisk -delim :": LSVDISK,
        "lseventlog -delim :": LSEVENTLOG,
        # 官方範例欄位順序（lsfabric 頁，2026-12-11）
        "lsfabric -delim :": (
            "remote_wwpn:remote_nportid:id:node_name:local_wwpn:local_port:local_nportid:state:name:cluster_name:type\n"
            "100000620B42DD6F:011200:1:node1:5005076812158E1A:1:010400:active:HOSTA::host\n"
            "100000620B42DD6F:011200:2:node2:5005076812168E1A:1:010500:inactive:HOSTA::host\n"
            "500507681000BBBB:010500:1:node1:5005076812158E1A:1:010400:active:node2:testfs:node\n"
            "iqn.bogus:000000:1:node1:5005076812158E1A:1:010400:active:x::host\n")}


def _fake(monkeypatch, override=None, sent=None):
    override = override or {}

    def run(ip, u, p, cmd, timeout=40, **kw):
        if sent is not None:
            sent.append(cmd)
        if cmd in override:
            return override[cmd]
        if cmd.startswith("lshost -delim : ") and cmd.split()[-1] in HOST_DETAIL:
            return 0, HOST_DETAIL[cmd.split()[-1]]
        if cmd in OUTS:
            return 0, OUTS[cmd]
        return 1, "CMMVC7205E The command failed because it is not supported."
    monkeypatch.setattr(onboard_engine, "_ssh_exec", run)


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


# ---------------------------------------------------------------- 解析
def test_表頭決定欄位_換欄序也對得上():
    txt = "WWPN:id:node_name:status\n5005076812158E1A:0:node1:active\n"
    rows, probs = fp.parse_concise(txt)
    assert rows == [{"WWPN": "5005076812158E1A", "id": "0", "node_name": "node1", "status": "active"}] and not probs


def test_值帶冒號的欄位會併回去_不會整行錯位():
    rows, probs = fp.parse_concise(LSNODECANISTER)
    assert not probs
    assert rows[0]["iscsi_name"] == "iqn.1986-03.com.ibm:2145.testfs.node1"
    assert rows[0]["enclosure_serial_number"] == "78ABCDE" and rows[1]["panel_name"] == "01-2"


def test_欄位太多又沒有可併欄位_跳過並記問題():
    rows, probs = fp.parse_concise("id:name\n1:a:b\n2:c\n")
    assert rows == [{"id": "2", "name": "c"}] and "多於表頭" in probs[0]


def test_第一行不是表頭_當解析問題():
    rows, probs = fp.parse_concise("1 2 3\n")
    assert rows == [] and probs and probs[0].startswith("第一行不是表頭")


def test_容量換算_IBM_1024進位():
    assert fp.cap_to_bytes("300.00GB") == 300 * 1024 ** 3
    assert fp.cap_to_bytes("4.00TB") == 4 * 1024 ** 4
    assert fp.cap_to_bytes("1073741824") == 1073741824
    assert fp.cap_to_bytes("abc") is None and fp.cap_to_bytes(None) is None


def test_主機單筆_多組WWPN各自帶登入數():
    h = fp.parse_host_detail(HOST_DETAIL["0"])
    assert h["name"] == "HOSTA" and h["type"] == "generic"
    assert [p["wwpn"] for p in h["ports"]] == ["100000620b42dd6f", "100000620b42ddae"]
    assert h["ports"][0]["node_logged_in_count"] == "2" and h["ports"][1]["state"] == "active"


def test_CLI錯誤碼偵測():
    assert fp.cli_error("CMMVC5711E The command failed because you are not authorized.").startswith("CMMVC5711E")
    assert fp.cli_error("id:name\n") is None


def test_整份盤點():
    inv = fp.build_inventory({k.split()[0]: v for k, v in OUTS.items()}, HOST_DETAIL)
    assert inv["system"]["name"] == "TEST_FS5300" and inv["system"]["serial"] == "78ABCDE"
    assert inv["system"]["product_name"] == "IBM FlashSystem 5300"
    assert len(inv["nodes"]) == 2 and inv["nodes"][0]["wwnn"] == "500507681000aaaa"
    assert {p["wwpn"] for p in inv["ports"]} >= {"5005076812158e1a", "5005076812168e19"}
    assert len(inv["hosts"]) == 2 and inv["hosts"][1]["ports"][0]["wwpn"] == "100000620b42ee01"
    m = inv["maps"][1]
    assert m["vdisk_uid"] == "600507681081801B5800000000000011" and m["scsi_id"] == "1" and m["capacity_bytes"] == 4 * 1024 ** 4
    assert inv["vdisks"][0]["vdisk_uid"] == "600507681081801B5800000000000010"     # 統一大寫（G4 Volume Serial 對得上）
    assert inv["vdisks"][1]["rc_function"] == "master" and len(inv["events"]) == 1
    assert set(inv["parsed"]) == {"lssystem", "lsnodecanister", "lsportfc", "lshost", "lshostvdiskmap", "lsvdisk", "lseventlog", "lsfabric"}


# ---------------------------------------------------------------- 白名單
def test_白名單內的指令放行():
    for c in fc.READONLY_COMMANDS.values():
        assert fc.assert_readonly(c) == c
    assert fc.assert_readonly("lshost -delim : 12") == "lshost -delim : 12"


@pytest.mark.parametrize("cmd", [
    "lshostvolumemap -delim :",                  # 官方不存在，不可用
    "rmvdisk 1", "mkuser -name x -usergrp SecurityAdmin", "chsystem -name x", "svctask rmhost 0",
    "lshost -delim : 1; rmhost 1", "lshost -delim : 1 && rmvdisk 0", "lshost -delim : abc", "lshost -delim : ../1",
    "lsvdisk -delim : ; rmvdisk 0", "lsvdiskhostmap -delim : 0", "lsportfc", "  lsportfc -delim :", "",
])
def test_非白名單指令一律擋下_不連線(monkeypatch, cmd):
    sent = []
    _fake(monkeypatch, sent=sent)
    with pytest.raises(ValueError, match="唯讀白名單"):
        fc.assert_readonly(cmd)
    assert sent == []


def test_收集時送出的每一條都在白名單內(monkeypatch):
    sent = []
    _fake(monkeypatch, sent=sent)
    fc.collect(IP, "webit3sc", "pw")
    assert sent and all(fc.assert_readonly(c) for c in sent)
    assert "lshostvolumemap" not in " ".join(sent)
    assert "lshost -delim : 0" in sent and "lshost -delim : 1" in sent


def test_主機id夾帶指令_不會被送出(monkeypatch):
    sent = []
    evil = "id:name:port_count:iogrp_count:status\n0;rmhost 0:EVIL:1:1:online\n5:OK:1:1:online\n"
    _fake(monkeypatch, override={"lshost -delim :": (0, evil)}, sent=sent)
    fc.collect(IP, "u", "p")
    assert not any("rmhost" in c for c in sent) and "lshost -delim : 5" in sent


# ---------------------------------------------------------------- 失敗分類
def test_連不上(monkeypatch):
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda *a, **k: (onboard_engine.SSH_CONNECT_FAILED, "ssh: connect to host 10.99.7.10 port 22: Connection timed out"))
    with pytest.raises(fc.FlashCollectError) as e:
        fc.collect(IP, "u", "p")
    assert e.value.kind == "connect"


def test_認證失敗(monkeypatch):
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda *a, **k: (onboard_engine.SSH_CONNECT_FAILED, "webit3sc@10.99.7.10: Permission denied (password)."))
    with pytest.raises(fc.FlashCollectError) as e:
        fc.collect(IP, "u", "p")
    assert e.value.kind == "auth"


def test_必要指令全部被拒_丟錯不入庫(monkeypatch):
    deny = (1, "CMMVC5711E The command failed because you are not authorized to perform this action.")
    _fake(monkeypatch, override={c: deny for c in fc.READONLY_COMMANDS.values()})
    with pytest.raises(fc.FlashCollectError) as e:
        fc.collect(IP, "u", "p")
    assert e.value.kind == "rejected" and "保留上次結果" in str(e.value)


def test_退出碼0但輸出是CMMVC錯誤_也算被拒(monkeypatch):
    deny = (0, "CMMVC5711E The command failed because you are not authorized.")
    _fake(monkeypatch, override={"lsvdisk -delim :": deny})
    inv = fc.collect(IP, "u", "p")
    assert "lsvdisk" in inv["failed"] and "lsvdisk" not in inv["parsed"]


def test_輸出全看不懂_解析失敗(monkeypatch):
    junk = (0, "這不是 IBM CLI 的輸出\n")
    _fake(monkeypatch, override={c: junk for c in fc.READONLY_COMMANDS.values()})
    with pytest.raises(fc.FlashCollectError) as e:
        fc.collect(IP, "u", "p")
    assert e.value.kind == "parse"


# ---------------------------------------------------------------- 落庫
def test_收集落庫_各表筆數與欄位(monkeypatch, conn):
    _fake(monkeypatch)
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert r["kind"] == "ok" and (r["node_count"], r["port_count"], r["host_count"], r["map_count"], r["vdisk_count"]) == (2, 4, 2, 2, 3)
    s = conn.execute("SELECT * FROM flash_system WHERE ip = ?", (IP,)).fetchone()
    assert s["name"] == "TEST_FS5300" and s["serial"] == "78ABCDE" and s["last_kind"] == "ok" and s["collected_at"]
    assert "lssystem" in json.loads(s["raw_json"])               # 原始輸出留著（可重判讀）
    hp = conn.execute("SELECT wwpn, node_logged_in_count FROM flash_host_port WHERE system_ip = ? AND host_id = '0' ORDER BY wwpn", (IP,)).fetchall()
    assert [tuple(x) for x in hp] == [("100000620b42dd6f", 2), ("100000620b42ddae", 2)]
    m = conn.execute("SELECT vdisk_uid, scsi_id, capacity_bytes FROM flash_host_vdisk_map WHERE system_ip = ? AND vdisk_id = '1'", (IP,)).fetchone()
    assert tuple(m) == ("600507681081801B5800000000000011", "1", 4 * 1024 ** 4)
    v = {x["vdisk_id"]: x["mapped_hosts"] for x in conn.execute("SELECT vdisk_id, mapped_hosts FROM flash_vdisk WHERE system_ip = ?", (IP,))}
    assert v == {"0": 1, "1": 1, "2": 0}                          # 2＝沒有對應主機（疑閒置）
    assert all(x[0] for x in conn.execute("SELECT collected_at FROM flash_fc_port"))
    d = fc.detail(conn, IP)
    assert len(d["hosts"]) == 2 and d["hosts"][0]["wwpns"] and d["hosts"][0]["map_n"] == 2 and "raw_json" not in d


def test_部分指令被拒_那張表保留上次結果_標只收到一半(monkeypatch, conn):
    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    _fake(monkeypatch, override={"lsvdisk -delim :": (1, "CMMVC5711E not authorized")})
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert r["kind"] == "partial" and r["missing"] == ["lsvdisk"] and r["vdisk_count"] == 3
    cap = conn.execute("SELECT capacity_bytes FROM flash_host_vdisk_map WHERE vdisk_id = '0'").fetchone()[0]
    assert cap == 300 * 1024 ** 3                                  # 容量用上次的 lsvdisk 補上
    assert fc.list_systems(conn)[0]["status"] == "只收到一半"


def test_失敗只改上次嘗試_不動上次資料(monkeypatch, conn):
    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    fc.record_failure(conn, IP, "auth", "認證失敗：Permission denied", "admin")
    s = conn.execute("SELECT host_count, last_kind, collected_at FROM flash_system WHERE ip = ?", (IP,)).fetchone()
    assert s["host_count"] == 2 and s["last_kind"] == "auth" and s["collected_at"]
    assert conn.execute("SELECT COUNT(*) FROM flash_host_vdisk_map").fetchone()[0] == 2
    it = fc.list_systems(conn)[0]
    assert it["status"] == "失敗" and it["kind_label"] == "認證失敗"


def test_主機消失了_它的WWPN也一起清掉(monkeypatch, conn):
    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    only_a = "id:name:port_count:iogrp_count:status\n0:HOSTA:2:4:online\n"
    _fake(monkeypatch, override={"lshost -delim :": (0, only_a)})
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert {r[0] for r in conn.execute("SELECT DISTINCT host_id FROM flash_host_port")} == {"0"}


def test_遷移可以重跑(tmp_path):
    p = tmp_path / "m.db"
    db.init_db(p)
    db.init_db(p)
    c = db.get_connection(p)
    fc.ensure(c)
    fc.ensure(c)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'flash_%'")}
    assert names == {"flash_system", "flash_node", "flash_fc_port", "flash_host", "flash_host_port", "flash_vdisk", "flash_host_vdisk_map", "flash_fabric_login"}
    c.close()


def test_清單_資產庫認得FlashSystem_手動收的也列(conn):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, device_model) VALUES ('FSA1', 'FSTEST01', '10.99.7.20', 'IBM Storage-FS5300')")
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, device_model) VALUES ('WEB1', 'websvc01', '10.99.7.21', 'PowerEdge R650')")
    conn.commit()
    fc.record_failure(conn, IP, "connect", "連不上：timed out", None)
    items = {i["ip"]: i for i in fc.list_systems(conn)}
    assert set(items) == {"10.99.7.20", IP}
    assert items["10.99.7.20"]["status"] == "沒收到" and items[IP]["status"] == "失敗"


def test_過期(conn):
    old = (datetime.now() - timedelta(days=fc.STALE_DAYS + 1)).strftime("%Y-%m-%d %H:%M:%S")
    assert fc.status_of({"collected_at": old, "last_kind": "ok"}) == "過期"
    assert fc.status_of({"collected_at": None, "last_kind": None}) == "沒收到"


# ---------------------------------------------------------------- 每日檢查
IT = {"code": "FS", "section": "Storage", "name": "IBM FlashSystem 收集"}


def test_每日檢查_沒收過不出列(conn):
    assert fc.daily_check_rows(conn, IT, datetime.now()) == []


def test_每日檢查_失敗亮異常_成功正常(monkeypatch, conn):
    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    row = fc.daily_check_rows(conn, IT, datetime.now())[0]
    assert row["verdict"] == "ok" and row["rule"] == "flash_collect"
    fc.record_failure(conn, "10.99.7.11", "rejected", "指令被拒：CMMVC5711E", None)
    row = fc.daily_check_rows(conn, IT, datetime.now())[0]
    assert row["verdict"] == "bad" and "1 台" in row["reason"]
    assert any("指令被拒" in d["what"] for d in row["detail"])


def test_每日檢查項目有登記():
    import daily_check as dc

    it = next(i for i in dc.load_items()["items"] if i["code"] == "FS")
    assert it["per"] == "flash_collect" and it["rule"] == "flash_collect"


# ---------------------------------------------------------------- 收集端點
def _endpoint_env(monkeypatch):
    import onboard_eligibility

    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, ip, **k: (ip, None))


def test_端點_成功入庫並留收集紀錄(monkeypatch, conn):
    import routers.flash as rf
    from _app_shared import SanCollectBody

    _endpoint_env(monkeypatch)
    _fake(monkeypatch)
    r = rf.flash_collect_endpoint(SanCollectBody(ip=IP, username="webit3sc", password=FAKE_PW), session=None, conn=conn)
    assert r["ok"] and r["map_count"] == 2
    log = conn.execute("SELECT kind, ok, message FROM collect_attempt_log ORDER BY id DESC LIMIT 1").fetchone()
    assert log["kind"] == "flash_collect" and log["ok"] == 1


def test_端點_失敗回502_密碼不外洩_記上次嘗試(monkeypatch, conn):
    import routers.flash as rf
    from _app_shared import SanCollectBody
    from fastapi import HTTPException

    _endpoint_env(monkeypatch)
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda *a, **k: (onboard_engine.SSH_CONNECT_FAILED, "Permission denied for " + FAKE_PW))
    with pytest.raises(HTTPException) as e:
        rf.flash_collect_endpoint(SanCollectBody(ip=IP, username="u", password=FAKE_PW), session=None, conn=conn)
    assert e.value.status_code == 502 and FAKE_PW not in str(e.value.detail) and "認證失敗" in e.value.detail
    s = conn.execute("SELECT last_kind, last_message FROM flash_system WHERE ip = ?", (IP,)).fetchone()
    assert s["last_kind"] == "auth" and FAKE_PW not in s["last_message"]
    log = conn.execute("SELECT message, detail_json FROM collect_attempt_log ORDER BY id DESC LIMIT 1").fetchone()
    assert FAKE_PW not in (log["message"] or "") + (log["detail_json"] or "")


def test_verify_numbers_清單數字等於明細列數(monkeypatch, conn):
    import verify_numbers as vn

    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    before = vn.FAILS
    vn.check_flash(conn)
    assert vn.FAILS == before


def test_收集端點要管理員而且盤中要二次確認():
    import access_policy

    src = (Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend" / "routers" / "flash.py").read_text(encoding="utf-8")
    assert ("POST", "/api/flash/collect") in access_policy.ADMIN_WRITE
    assert '@router.post("/api/flash/collect", dependencies=[Depends(__import__("quiet_deps").gate("manual_diag"))])' in src
    assert "login_target_refusal" in src and "resolve_storage_login" in src
    assert "AutoAddPolicy" not in src and "sshpass" not in src and "base64" not in src


# ================================================================ Antigravity 檢核 6 高 3 中（2026-12-10）回歸
DENY = (1, "CMMVC5711E The command failed because you are not authorized.")


def _full(monkeypatch, conn):
    _fake(monkeypatch)
    return fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")


def _sys(conn):
    return conn.execute("SELECT * FROM flash_system WHERE ip = ?", (IP,)).fetchone()


# ---- #1 沒收到／看不懂不可當成 0 筆
def test_檢核1_不可空的指令空輸出_當沒收到_保留舊資料(monkeypatch, conn):
    _full(monkeypatch, conn)
    _fake(monkeypatch, override={"lsnodecanister -delim :": (0, "")})
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert "lsnodecanister" in r["missing"] and r["kind"] == "partial" and r["node_count"] == 2
    assert conn.execute("SELECT COUNT(*) FROM flash_node").fetchone()[0] == 2


def test_檢核1_只有警告訊息_不當0筆(monkeypatch, conn):
    _full(monkeypatch, conn)
    _fake(monkeypatch, override={"lsportfc -delim :": (0, "CMMVC6000W Some warning text\n")})
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert "lsportfc" in r["missing"] and r["port_count"] == 4


def test_檢核1_有列被跳過_整張表不換新(monkeypatch, conn):
    _full(monkeypatch, conn)
    cut = LSVDISK.splitlines()[0] + "\n" + LSVDISK.splitlines()[1] + "\n2:spare_vol:0:io_grp0\n"   # 第 3 行被截斷
    _fake(monkeypatch, override={"lsvdisk -delim :": (0, cut)})
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert "lsvdisk" in r["missing"] and r["vdisk_count"] == 3


def test_檢核1_只有表頭但缺必要欄位_不算解析成功():
    inv = fp.build_inventory({"lshostvdiskmap": "id:name:SCSI_id\n"})
    assert "lshostvdiskmap" not in inv["parsed"] and any("缺必要欄位" in p for p in inv["problems"]["lshostvdiskmap"])


def test_檢核1_可以合法為空的指令_空輸出才算0筆():
    inv = fp.build_inventory({"lshost": "", "lshostvdiskmap": "", "lsnodecanister": ""})
    assert "lshost" in inv["parsed"] and "lshostvdiskmap" in inv["parsed"] and "lsnodecanister" not in inv["parsed"]


def test_檢核1_表頭不可以有空欄名():
    t = fp.parse_table("Warning:\nsomething\n")
    assert t["bad_header"] and not t["rows"]


# ---- #2 主機 WWPN 沒收到不可偽裝成沒有 WWPN
def test_檢核2_單台主機WWPN失敗_標只收到一半_沿用上次WWPN(monkeypatch, conn):
    _full(monkeypatch, conn)
    _fake(monkeypatch, override={"lshost -delim : 1": DENY})
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert r["kind"] == "partial" and "lshost_detail" in r["missing"]
    h = {x["host_id"]: x for x in fc.detail(conn, IP)["hosts"]}
    assert h["1"]["wwpns"] == ["100000620b42ee01", "100000620b42ee02"] and h["1"]["host_type"] == "generic"
    assert "部分主機的 WWPN" in fc.list_systems(conn)[0]["missing_text"]


def test_檢核2_從沒收到過WWPN的主機_回None不是空清單(monkeypatch, conn):
    _fake(monkeypatch, override={"lshost -delim : 1": DENY})
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    h = {x["host_id"]: x for x in fc.detail(conn, IP)["hosts"]}
    assert h["1"]["wwpns"] is None and h["0"]["wwpns"] == ["100000620b42dd6f", "100000620b42ddae"]


def test_檢核2_主機超過上限_標只收到一半(monkeypatch, conn):
    monkeypatch.setattr(fc, "MAX_HOST_DETAIL", 1)
    _fake(monkeypatch)
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert "lshost_detail" in r["missing"]


# ---- #3 從沒收到＝NULL
def test_檢核3_第一次就部分失敗_計數存NULL不是0(monkeypatch, conn):
    _fake(monkeypatch, override={"lsvdisk -delim :": DENY, "lshostvdiskmap -delim :": DENY})
    r = fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert r["vdisk_count"] is None and r["map_count"] is None and r["host_count"] == 2
    s = _sys(conn)
    assert s["vdisk_count"] is None and s["map_count"] is None
    d = fc.detail(conn, IP)
    assert all(h["map_n"] is None for h in d["hosts"])
    it = fc.list_systems(conn)[0]
    assert set(it["missing"]) >= {"lsvdisk", "lshostvdiskmap"} and it["map_count"] is None


def test_檢核3_verify_numbers_區分NULL與0(monkeypatch, conn):
    import verify_numbers as vn

    _fake(monkeypatch, override={"lsvdisk -delim :": DENY, "lshostvdiskmap -delim :": DENY})
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    before = vn.FAILS
    vn.check_flash(conn)
    assert vn.FAILS == before


# ---- #4 部分收集要合併舊 data_json／raw_json；mapped_hosts 跟著對照表重算
def test_檢核4_部分收集_合併舊的系統明細事件與原始輸出(monkeypatch, conn):
    _full(monkeypatch, conn)
    _fake(monkeypatch, override={"lssystem -delim :": DENY, "lseventlog -delim :": DENY})
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    s = _sys(conn)
    data, raw = json.loads(s["data_json"]), json.loads(s["raw_json"])
    assert data["system"]["name"] == "TEST_FS5300" and s["name"] == "TEST_FS5300"
    assert len(data["events"]) == 1 and s["event_count"] == len(data["events"])          # 加總＝下鑽
    assert "lssystem" in raw and "lseventlog" in raw and "lsportfc" in raw


def test_檢核4_只換對照表時_mapped_hosts依對照表重算(monkeypatch, conn):
    _full(monkeypatch, conn)
    only0 = LSHOSTVDISKMAP.splitlines()[0] + "\n" + LSHOSTVDISKMAP.splitlines()[1] + "\n"
    _fake(monkeypatch, override={"lsvdisk -delim :": DENY, "lshostvdiskmap -delim :": (0, only0)})
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    v = {x["vdisk_id"]: x["mapped_hosts"] for x in conn.execute("SELECT vdisk_id, mapped_hosts FROM flash_vdisk")}
    assert v == {"0": 1, "1": 0, "2": 0}


def test_檢核4_看不懂的原始輸出不蓋掉上次能用的(monkeypatch, conn):
    _full(monkeypatch, conn)
    _fake(monkeypatch, override={"lsportfc -delim :": (0, "garbage line\n")})
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    assert "5005076812158E1A" in json.loads(_sys(conn)["raw_json"])["lsportfc"]


# ---- #5 lshost <id> 單台失敗、熔斷、盤中 gate
def test_檢核5_lshost單台連不上_只記那台_其餘照收(monkeypatch, conn):
    _fake(monkeypatch, override={"lshost -delim : 0": (onboard_engine.SSH_CONNECT_FAILED, "Connection timed out")})
    inv = fc.collect(IP, "u", "p")
    assert "lshost_detail" in inv["failed"] and {h["host_id"]: h["detail_ok"] for h in inv["hosts"]} == {"0": False, "1": True}
    assert fc.store(conn, IP, inv, "admin")["kind"] == "partial"


def test_檢核5_lshost連續連不上_熔斷不再開新連線(monkeypatch):
    many = "id:name:port_count:iogrp_count:status\n" + "".join(f"{i}:H{i}:1:1:online\n" for i in range(10))
    sent = []
    _fake(monkeypatch, sent=sent, override={"lshost -delim :": (0, many),
                                            **{f"lshost -delim : {i}": (onboard_engine.SSH_CONNECT_FAILED, "timed out") for i in range(10)}})
    inv = fc.collect(IP, "u", "p")
    assert sum(1 for c in sent if c.startswith("lshost -delim : ")) == fc.DETAIL_BREAKER
    assert "熔斷" in inv["failed"]["lshost_detail_stop"]


def test_檢核5_主表中途某一條連不上_只記那一條(monkeypatch):
    _fake(monkeypatch, override={"lsvdisk -delim :": (onboard_engine.SSH_CONNECT_FAILED, "Connection reset")})
    inv = fc.collect(IP, "u", "p")
    assert inv["failed"]["lsvdisk"].startswith("連不上") and "lshost" in inv["parsed"]


def test_檢核5_gate每一條新連線前都呼叫_主表階段擋下就停(monkeypatch):
    sent, calls = [], []
    _fake(monkeypatch, sent=sent)

    def gate():
        calls.append(1)
        if len(calls) > 3:
            raise RuntimeError("盤中")
    with pytest.raises(fc.FlashCollectError) as e:
        fc.collect(IP, "u", "p", gate=gate)
    assert e.value.kind == "paused" and len(sent) == 3 and len(calls) == 4


def test_檢核5_gate在主機WWPN階段擋下_已收主表照樣入庫(monkeypatch, conn):
    sent, calls = [], []
    _fake(monkeypatch, sent=sent)

    def gate():
        calls.append(1)
        if len(calls) > len(fc.READONLY_COMMANDS) + 1:
            raise RuntimeError("盤中")
    inv = fc.collect(IP, "u", "p", gate=gate)
    assert "進盤中停止" in inv["failed"]["lshost_detail_stop"] and len(calls) == len(sent) + 1
    r = fc.store(conn, IP, inv, "admin")
    assert r["kind"] == "partial" and r["map_count"] == 2


def test_檢核5_端點有傳盤中gate進去(monkeypatch, conn):
    import routers.flash as rf
    from _app_shared import SanCollectBody

    _endpoint_env(monkeypatch)
    seen = {}

    def fake_collect(ip, u, p, timeout=40, gate=None):
        seen["gate"] = gate
        raise fc.FlashCollectError("connect", "timed out")
    monkeypatch.setattr(fc, "collect", fake_collect)
    with pytest.raises(Exception):
        rf.flash_collect_endpoint(SanCollectBody(ip=IP, username="u", password=FAKE_PW), session=None, conn=conn)
    assert callable(seen["gate"])


def test_檢核5_端點進盤中停止回409_不改上次嘗試(monkeypatch, conn):
    import routers.flash as rf
    from _app_shared import SanCollectBody
    from fastapi import HTTPException

    _endpoint_env(monkeypatch)
    monkeypatch.setattr(fc, "collect", lambda *a, **k: (_ for _ in ()).throw(fc.FlashCollectError("paused", "盤中")))
    with pytest.raises(HTTPException) as e:
        rf.flash_collect_endpoint(SanCollectBody(ip=IP, username="u", password=FAKE_PW), session=None, conn=conn)
    assert e.value.status_code == 409 and _sys(conn) is None


# ---- #6 store 一個交易、例外先遮密碼
def test_檢核6_store中途失敗_整筆rollback不留半套(monkeypatch, conn):
    _full(monkeypatch, conn)
    _fake(monkeypatch)
    inv = fc.collect(IP, "u", "p")
    inv["nodes"] = [{**inv["nodes"][0], "name": "CHANGED"}]
    inv["ports"][0]["status"] = {"不能存": "dict"}         # 寫 flash_fc_port 時 sqlite 丟錯（在 flash_node 換新之後）
    with pytest.raises(Exception):
        fc.store(conn, IP, inv, "admin")
    assert {r[0] for r in conn.execute("SELECT name FROM flash_node")} == {"node1", "node2"}
    assert conn.execute("SELECT COUNT(*) FROM flash_fc_port").fetchone()[0] == 4


def test_檢核6_端點未預期例外_回500密碼已遮_不裸raise(monkeypatch, conn):
    import routers.flash as rf
    from _app_shared import SanCollectBody
    from fastapi import HTTPException

    _endpoint_env(monkeypatch)
    monkeypatch.setattr(fc, "collect", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom " + FAKE_PW)))
    with pytest.raises(HTTPException) as e:
        rf.flash_collect_endpoint(SanCollectBody(ip=IP, username="u", password=FAKE_PW), session=None, conn=conn)
    assert e.value.status_code == 500 and FAKE_PW not in str(e.value.detail) and e.value.__cause__ is None
    s = _sys(conn)
    assert s["last_kind"] == "error" and FAKE_PW not in s["last_message"]


def test_檢核6_端點寫入失敗_回500留收集紀錄(monkeypatch, conn):
    import routers.flash as rf
    from _app_shared import SanCollectBody
    from fastapi import HTTPException

    _endpoint_env(monkeypatch)
    _fake(monkeypatch)
    monkeypatch.setattr(fc, "store", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database is locked")))
    with pytest.raises(HTTPException) as e:
        rf.flash_collect_endpoint(SanCollectBody(ip=IP, username="u", password=FAKE_PW), session=None, conn=conn)
    assert e.value.status_code == 500 and "寫入資料庫失敗" in e.value.detail
    log = conn.execute("SELECT ok, message FROM collect_attempt_log ORDER BY id DESC LIMIT 1").fetchone()
    assert log["ok"] == 0 and "database is locked" in log["message"]


# ---- #7 多個帶冒號欄位、截斷
def test_檢核7_多個帶冒號欄位無法唯一判定_跳過並記問題():
    t = fp.parse_table("id:iscsi_alias:description\n1:a:b:c\n")
    assert t["rows"] == [] and t["skipped"] == 1 and "無法唯一判定" in t["problems"][0]


def test_檢核7_欄位少於表頭_當截斷_不補空():
    t = fp.parse_table("id:name:status\n1:a\n")
    assert t["rows"] == [] and t["skipped"] == 1 and "疑截斷" in t["problems"][0]


def test_檢核7_iscsi_name能唯一判定_照樣併回():
    t = fp.parse_table("id:iscsi_name:iscsi_alias:x\n1:iqn.1986-03.com.ibm:2145.a::y\n")
    assert t["rows"] == [{"id": "1", "iscsi_name": "iqn.1986-03.com.ibm:2145.a", "iscsi_alias": "", "x": "y"}]


# ---- #8 錯誤／警告分開、只認行首
def test_檢核8_只認行首錯誤_警告與內文不算():
    assert fp.cli_error("CMMVC6000W warn first\nCMMVC5711E real error\n").startswith("CMMVC5711E")
    assert fp.cli_error("CMMVC6000W only a warning\n") is None
    assert fp.cli_error("id:description\n1:see CMMVC5711E in manual\n") is None


def test_檢核8_主機單筆有警告_照樣收(monkeypatch):
    _fake(monkeypatch, override={"lshost -delim : 0": (0, "CMMVC6000W harmless\n" + HOST_DETAIL["0"])})
    inv = fc.collect(IP, "u", "p")
    assert {h["host_id"]: h["detail_ok"] for h in inv["hosts"]} == {"0": True, "1": True}


def test_檢核8_事件內文提到錯誤碼_不誤殺整支指令(monkeypatch):
    ev = LSEVENTLOG + "121:241210120100:node:1:node1::alert:no:073004::see CMMVC5711E\n"
    _fake(monkeypatch, override={"lseventlog -delim :": (0, ev)})
    inv = fc.collect(IP, "u", "p")
    assert "lseventlog" in inv["parsed"] and len(inv["events"]) == 2


# ---- #9 WWPN 正規化與 FC／iSCSI 混用
def test_檢核9_WWPN正規化與驗證():
    assert fp.norm_wwpn("50:05:07:68:12:15:8E:1A") == "5005076812158e1a"
    assert fp.norm_wwpn("5005-0768-1215-8E1A") == "5005076812158e1a"
    assert fp.norm_wwpn(" 0x5005076812158E1A ") == "5005076812158e1a"
    for bad in ("", None, "none", "N/A", "12345", "iqn.1986-03.com.ibm:x"):
        assert fp.norm_wwpn(bad) is None


def test_檢核9_FC接著iSCSI_狀態不會蓋到FC埠_不合法WWPN略過():
    txt = ("id:3\nname:MIX\nWWPN:100000620B42DD6F\nnode_logged_in_count:2\nstate:active\n"
           "iscsi_name:iqn.1994-05.com.example:mix\nnode_logged_in_count:0\nstate:offline\nWWPN:none\nstate:inactive\n")
    h = fp.parse_host_detail(txt)
    assert h["ports"] == [{"wwpn": "100000620b42dd6f", "node_logged_in_count": "2", "state": "active"}]
    assert h["bad_wwpns"] == ["none"]


def test_檢核9_儲存埠WWPN不合法_存空值並記問題():
    bad = LSPORTFC.replace("5005076812168E19", "N/A")
    inv = fp.build_inventory({"lsportfc": bad})
    assert inv["ports"][3]["wwpn"] is None and any("不是 16 位" in p for p in inv["problems"]["lsportfc"])


# ---- 2026-12-11 獨立審查第 7 點：資產庫一台登記兩個 IP，清單不可算兩台
def test_審查7_多IP登記_收第二個IP_清單只算一台(monkeypatch, conn):
    import verify_numbers as vn

    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, device_model) "
                 "VALUES ('S-FS2', 'FSTEST02', '10.99.7.20,10.99.7.21', 'IBM FlashSystem 5300')")
    conn.commit()
    assert len(fc.list_systems(conn)) == 1 and fc.list_systems(conn)[0]["collected"] is False
    _fake(monkeypatch)
    fc.store(conn, "10.99.7.21", fc.collect("10.99.7.21", "u", "p"), "admin")
    items = fc.list_systems(conn)
    assert len(items) == 1 and items[0]["collected"] and items[0]["ip"] == "10.99.7.21"
    assert items[0]["hostname"] == "FSTEST02" and set(items[0]["aliases"]) == {"10.99.7.20", "10.99.7.21"}
    before = vn.FAILS
    vn.check_flash(conn)
    assert vn.FAILS == before


# ---------------------------------------------------------------- U52①：整次收集只登入一次
class _FakeChan:
    def __init__(self, out, rc=0):
        self._out, self._rc, self._sent = out.encode(), rc, False

    def set_combine_stderr(self, v):
        pass

    def exec_command(self, cmd):
        pass

    def shutdown_write(self):
        pass

    def settimeout(self, t):
        pass

    def recv(self, n):
        if self._sent:
            return b""
        self._sent = True
        return self._out

    def exit_status_ready(self):
        return True

    def recv_exit_status(self):
        return self._rc


class _FakeClient:
    def __init__(self, log):
        self.log, self.closed = log, False

    def get_transport(self):
        client = self

        class _T:
            def open_session(self, timeout=None):
                client.log.append("chan")
                return _FakeChan("id:name\n")
        return _T()

    def close(self):
        self.closed = True


def test_SshSession_多條指令只登入一次(monkeypatch):
    log: list[str] = []
    monkeypatch.setattr(onboard_engine, "_ssh_connect", lambda h, u, p, t, **k: log.append("login") or _FakeClient(log))
    with onboard_engine.SshSession(IP, "u", "p") as s:
        for _ in range(5):
            rc, out = s.exec("lshost -delim :")
            assert rc == 0 and "id:name" in out
    assert log.count("login") == 1 and log.count("chan") == 5 and s.logins == 1


def test_SshSession_重新登入有上限(monkeypatch):
    calls = []

    def boom(h, u, p, t):
        calls.append(1)
        raise OSError("Connection reset")
    monkeypatch.setattr(onboard_engine, "_ssh_connect", boom)
    s = onboard_engine.SshSession(IP, "u", "p")
    for _ in range(10):
        rc, _out = s.exec("lssystem -delim :")
        assert rc == onboard_engine.SSH_CONNECT_FAILED
    assert len(calls) == onboard_engine.SshSession.MAX_RELOGIN + 1


class _FlakyClient(_FakeClient):
    """open_session 依劇本：'ok'＝正常、'nochan'＝開 channel 就失敗（指令沒送出）、'drop'＝送出後斷線。"""

    def __init__(self, log, script):
        super().__init__(log)
        self.script = script

    def get_transport(self):
        client = self

        class _T:
            def open_session(self, timeout=None):
                step = client.script.pop(0) if client.script else "ok"
                client.log.append(step)
                if step == "nochan":
                    raise EOFError("channel open failed")
                ch = _FakeChan("id:name\n")
                if step == "drop":
                    def boom(n):
                        raise OSError("Socket is closed")
                    ch.recv = boom
                return ch
        return _T()


def test_SshSession_通道沒開成_重登後重送一次(monkeypatch):
    log: list[str] = []
    script = ["nochan", "ok"]
    monkeypatch.setattr(onboard_engine, "_ssh_connect", lambda h, u, p, t, **k: log.append("login") or _FlakyClient(log, script))
    s = onboard_engine.SshSession(IP, "u", "p")
    rc, out = s.exec("lshost 1")
    assert rc == 0 and "id:name" in out and log.count("login") == 2


def test_SshSession_送出後斷線_不重送_下一條重登(monkeypatch):
    log: list[str] = []
    script = ["drop", "ok"]
    monkeypatch.setattr(onboard_engine, "_ssh_connect", lambda h, u, p, t, **k: log.append("login") or _FlakyClient(log, script))
    s = onboard_engine.SshSession(IP, "u", "p")
    rc, out = s.exec("lshost 1")
    assert rc != 0 and "連線中斷" in out and log.count("login") == 1     # 已送出的不重送（結果不明）
    rc, out = s.exec("lshost 2")
    assert rc == 0 and log.count("login") == 2


def test_SshSession_零星斷線不累積到上限(monkeypatch):
    """每兩條斷一次，跑 20 條：只要中間有指令跑完就歸零，不會第 5 次起全部 SSH_CONNECT_FAILED。"""
    log: list[str] = []
    script = ["ok", "drop"] * 10
    monkeypatch.setattr(onboard_engine, "_ssh_connect", lambda h, u, p, t, **k: log.append("login") or _FlakyClient(log, script))
    s = onboard_engine.SshSession(IP, "u", "p")
    rcs = [s.exec(f"lshost {i}")[0] for i in range(20)]
    assert rcs.count(0) == 10 and onboard_engine.SSH_CONNECT_FAILED not in rcs


def test_collect_整次只開一個連線(monkeypatch):
    opened = []

    class _S(_PerCallSession):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            opened.append(self)
    monkeypatch.setattr(onboard_engine, "open_ssh_session", lambda h, u, p, timeout=40, **k: _S(h, u, p, timeout))
    _fake(monkeypatch)
    fc.collect(IP, "u", "p")
    assert len(opened) == 1



# ---------------------------------------------------------------- G5：lsfabric（誰登入了哪個儲存埠）
def test_lsfabric_落庫_WWPN一把尺_非WWPN丟掉(monkeypatch, conn):
    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    rows = [dict(r) for r in conn.execute(
        "SELECT remote_wwpn, node_name, local_wwpn, local_port, state, remote_name, remote_type FROM flash_fabric_login "
        "WHERE system_ip = ? ORDER BY node_name, remote_wwpn", (IP,))]
    assert len(rows) == 3
    assert rows[0] == {"remote_wwpn": "100000620b42dd6f", "node_name": "node1", "local_wwpn": "5005076812158e1a",
                       "local_port": "1", "state": "active", "remote_name": "HOSTA", "remote_type": "host"}
    assert {r["state"] for r in rows if r["node_name"] == "node2"} == {"inactive"}


def test_lsfabric_被拒_其他照收_舊登入保留(monkeypatch, conn):
    _fake(monkeypatch)
    fc.store(conn, IP, fc.collect(IP, "u", "p"), "admin")
    _fake(monkeypatch, override={"lsfabric -delim :": (1, "CMMVC5711E The command failed because you are not authorized.")})
    inv = fc.collect(IP, "u", "p")
    assert "lsfabric" in inv["failed"] and "lsfabric" not in inv["parsed"]
    fc.store(conn, IP, inv, "admin")
    n = conn.execute("SELECT COUNT(*) FROM flash_fabric_login WHERE system_ip = ?", (IP,)).fetchone()[0]
    assert n == 3          # 沒收到＝保留上次，不洗成 0
    assert conn.execute("SELECT COUNT(*) FROM flash_host WHERE system_ip = ?", (IP,)).fetchone()[0] > 0
