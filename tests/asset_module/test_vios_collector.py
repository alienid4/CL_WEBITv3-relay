"""G3 線 B：VIOS 收集＋離線匯入（2026-12-10）。

全部用自造的假輸出（假名、10.99.x）：
- 解析：lsmap -npiv -fmt :、lsmap -fmt :（vSCSI）、lsnports、lsdev -virtual、ioslevel
- 白名單：非白名單指令一定擋（連 SSH 都不叫）；收集時送出去的每個字串都在白名單
- ioscli 前綴：找不到才退回裸指令
- 權限不足：錯誤訊息要講「這個帳號權限不足，改用離線匯入」，且不蓋掉上次結果
- 離線匯入與線上收集落庫結果一致；PuTTY 紀錄檔也認得
- 遷移可重跑：init_db 跑兩次不炸、表都在
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import onboard_engine  # noqa: E402
import vios_collector  # noqa: E402
import vios_parse  # noqa: E402

IOSLEVEL = "3.1.4.50\n"
NPIV = (
    "vfchost0:U9105.42A.FAKE001-V1-C32:5:DEMO-LPAR-A:AIX:LOGGED_IN:fcs0:U78D8.ND0.FAKE01-P1-C2-T0:2:a<LOGGED_IN,STRIP_MERGE>:fcs0:U9105.42A.FAKE001-V5-C32-T1\n"
    "vfchost1:U9105.42A.FAKE001-V1-C33:6:DEMO-LPAR-B:AIX:LOGGED_IN:fcs1:U78D8.ND0.FAKE01-P1-C2-T1:2:a<LOGGED_IN,STRIP_MERGE>:fcs1:U9105.42A.FAKE001-V6-C33-T1\n"
    "vfchost2:U9105.42A.FAKE001-V1-C34::::NOT_LOGGED_IN:::0:4<NOT_MAPPED,NOT_CONNECTED>::\n"
)
VSCSI = (
    "vhost0:U9105.42A.FAKE001-V1-C11:0x00000005:vtscsi0:Available:0x8100000000000000:hdisk5:"
    "U78D8.ND0.FAKE01-P1-C2-T1-W500507680140AB01-L1000000000000:false:vtopt0:Available:0x8200000000000000:::N/A\n"
    "vhost1:U9105.42A.FAKE001-V1-C12:0x00000000:\n"
)
LSNPORTS = (
    "name             physloc                        fabric tports aports swwpns  awwpns\n"
    "fcs0             U78D8.ND0.FAKE01-P1-C2-T0           1     64     63   3072    3068\n"
    "fcs1             U78D8.ND0.FAKE01-P1-C2-T1           0     64     64   3072    3072\n"
)
LSDEV = (
    "name             status      description\n"
    "ent4             Available   Virtual I/O Ethernet Adapter (l-lan)\n"
    "vfchost0         Available   Virtual FC Server Adapter\n"
    "vhost0           Available   Virtual SCSI Server Adapter\n"
    "vtscsi0          Available   Virtual Target Device - Disk\n"
)
#: 【推論】格式（跟 AIX lscfg -vpl 同；真機待 168.13 實測）
VPD = {
    "fcs0": ("  fcs0             U78D8.ND0.FAKE01-P1-C2-T0  8Gb PCI Express Dual Port FC Adapter\n\n"
             "        Part Number.................00E0806\n"
             "        Network Address.............10000090FA0B0001\n"
             "        Hardware Location Code......U78D8.ND0.FAKE01-P1-C2-T0\n"),
    "fcs1": ("        Network Address.............10000090FA0B0002\n"
             "        Hardware Location Code......U78D8.ND0.FAKE01-P1-C2-T1\n"),
}
BY_BASE = {"ioslevel": IOSLEVEL, "lsmap -all -npiv -fmt :": NPIV, "lsmap -all -fmt :": VSCSI,
           "lsnports": LSNPORTS, "lsdev -virtual": LSDEV,
           **{f"lsdev -dev {k} -vpd": v for k, v in VPD.items()}}


def _offline_text() -> str:
    return "".join(f"### ioscli {c}\n{BY_BASE[c]}" for _, c in vios_parse.COMMANDS) + \
        "".join(f"### ioscli lsdev -dev {k} -vpd\n{v}" for k, v in VPD.items())


class _PerCallSession:
    """測試用：把 SshSession.exec 轉給（被 monkeypatch 的）onboard_engine._ssh_exec，既有假 SSH 寫法照用。"""

    def __init__(self, host, u, p, timeout=40, **k):
        self.args = (host, u, p)
        OPENED.append(self)

    def exec(self, cmd, timeout=40):
        return onboard_engine._ssh_exec(*self.args, cmd, timeout=timeout)

    def close(self):
        pass


OPENED: list = []


@pytest.fixture(autouse=True)
def _session_adapter(monkeypatch):
    OPENED.clear()
    monkeypatch.setattr(onboard_engine, "open_ssh_session", lambda h, u, p, timeout=40, **k: _PerCallSession(h, u, p, timeout))


def _fake(monkeypatch, fn):
    sent = []

    def ssh(ip, u, p, cmd, timeout=40, **k):
        sent.append(cmd)
        return fn(cmd)
    monkeypatch.setattr(onboard_engine, "_ssh_exec", ssh)
    return sent


def _ok_ioscli(cmd):
    assert cmd.startswith("ioscli ")
    return 0, BY_BASE[cmd[len("ioscli "):]]


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "v.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


# ---------------------------------------------------------------- 解析
def test_解析NPIV_虛擬FC對到實體埠與client分區():
    inv = vios_parse.build({"lsmap_npiv": NPIV, "lsnports": LSNPORTS})
    a, b, c = inv["npiv"]
    assert (a["vfchost"], a["client_id"], a["client_name"], a["fc_name"], a["status"]) == ("vfchost0", 5, "DEMO-LPAR-A", "fcs0", "LOGGED_IN")
    assert a["fabric"] == 1 and b["fabric"] == 0          # 從 lsnports 帶入
    assert a["vfc_client_name"] == "fcs0" and a["ports_logged_in"] == 2
    assert c["client_id"] is None and c["fc_name"] is None and c["fabric"] is None and c["status"] == "NOT_LOGGED_IN"   # 沒對應＝None，不是 0
    assert a["client_wwpns"] is None                       # VIOS 不輸出 client WWPN


def test_解析vSCSI_每組VTD一筆_空vhost留一筆_FC_LUN取出目標WWPN():
    rows = vios_parse.parse_vscsi(VSCSI)
    assert [(r["vhost"], r["vtd"]) for r in rows] == [("vhost0", "vtscsi0"), ("vhost0", "vtopt0"), ("vhost1", None)]
    r0 = rows[0]
    assert r0["client_id"] == 5 and r0["backing_device"] == "hdisk5" and r0["mirrored"] == "false"
    assert r0["target_wwpn"] == "500507680140ab01" and r0["lun_id"] == "1000000000000"
    assert rows[1]["backing_device"] is None and rows[1]["mirrored"] == "N/A"
    assert rows[2]["client_id"] == 0


def test_解析lsnports_lsdev_ioslevel():
    p = vios_parse.parse_lsnports(LSNPORTS)
    assert p[0] == {"port_name": "fcs0", "physloc": "U78D8.ND0.FAKE01-P1-C2-T0", "fabric": 1, "tports": 64,
                    "aports": 63, "swwpns": 3072, "awwpns": 3068}
    assert [d["name"] for d in vios_parse.parse_lsdev_virtual(LSDEV)] == ["ent4", "vfchost0", "vhost0", "vtscsi0"]
    assert vios_parse.parse_ioslevel(IOSLEVEL) == "3.1.4.50"


@pytest.mark.parametrize("raw,want", [
    ("C0:50:76:0C:A8:2F:00:0A", "c050760ca82f000a"), ("0x10000090FA1234AB", "10000090fa1234ab"),
    ("c050760ca82f000a", "c050760ca82f000a"), ("10-00-00-90-fa-12-34-ab", "10000090fa1234ab"),
    ("123", None), ("", None), (None, None), ("zz50760ca82f000a", None)])
def test_WWPN正規化_小寫無冒號16碼(raw, want):
    assert vios_parse.norm_wwpn(raw) == want


# ---------------------------------------------------------------- 白名單
@pytest.mark.parametrize("cmd", ["rmdev -dev vfchost0", "ioscli rmdev -dev vfchost0", "oem_setup_env",
                                 "ioscli lsmap -all -npiv -fmt : ; rmdev -dev vfchost0", "lsmap -all -npiv",
                                 "ioscli mkuser webit3x", "ioscli ioslevel && rm -rf /"])
def test_非白名單指令必擋_連SSH都不叫(monkeypatch, cmd):
    sent = _fake(monkeypatch, lambda c: (0, ""))
    with pytest.raises(vios_collector.NotWhitelisted):
        vios_collector._run("10.99.3.1", "u", "p", cmd, 10)
    assert sent == []


def test_白名單只有查詢指令():
    for c in vios_collector.READONLY_COMMANDS:
        verb = c.split()[1] if c.startswith("ioscli ") else c.split()[0]
        assert verb in ("ioslevel", "lsmap", "lsnports", "lsdev"), c
        assert not any(x in c for x in (";", "&", "|", "`", "$(", ">", "<"))


def test_收集送出的每個指令都在白名單(monkeypatch):
    sent = _fake(monkeypatch, _ok_ioscli)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert sent and all(c in vios_collector.READONLY_COMMANDS or vios_parse.FCS_VPD.fullmatch(c[len("ioscli "):])
                        for c in sent)
    assert inv["cmd_style"] == "ioscli" and len(inv["npiv"]) == 3
    # G5：lsnports 列出的兩張卡都收了 WWPN（正規化成 16 位小寫）
    assert {p["port_name"]: p["wwpn"] for p in inv["ports"]} == {"fcs0": "10000090fa0b0001", "fcs1": "10000090fa0b0002"}


def test_ioscli找不到才退回裸指令(monkeypatch):
    def fn(cmd):
        if cmd.startswith("ioscli "):
            return 127, "rksh: ioscli:  not found\n"
        return 0, BY_BASE[cmd]
    sent = _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert sent[0] == "ioscli ioslevel" and sent[1] == "ioslevel"
    assert all(not c.startswith("ioscli ") for c in sent[1:])
    assert inv["cmd_style"] == "bare" and inv["ioslevel"] == "3.1.4.50"


def test_兩種都找不到_講確認是不是VIOS(monkeypatch):
    _fake(monkeypatch, lambda c: (127, "ksh: not found"))
    with pytest.raises(RuntimeError, match="離線匯入"):
        vios_collector.collect("10.99.3.1", "u", "p")


def test_view帳號跑不了lsmap_講權限不足改用離線匯入(monkeypatch):
    def fn(cmd):
        if cmd == "ioscli ioslevel" or cmd == "ioscli lsdev -virtual":
            return _ok_ioscli(cmd)
        return 1, "Access to run command is not valid.\n"
    _fake(monkeypatch, fn)
    with pytest.raises(RuntimeError, match="這個帳號權限不足，改用離線匯入"):
        vios_collector.collect("10.99.3.1", "u", "p")


def test_部分指令被拒_照常回結果並標出權限不足(monkeypatch):
    def fn(cmd):
        if cmd == "ioscli lsnports":
            return 1, "permission denied"
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert "lsnports" in inv["missing"] and inv["failed"]["lsnports"].startswith(vios_collector.PERM_HINT)


def test_連不上直接丟錯(monkeypatch):
    _fake(monkeypatch, lambda c: (onboard_engine.SSH_CONNECT_FAILED, "ssh: connect to host 10.99.3.1 port 22: Connection timed out"))
    with pytest.raises(RuntimeError, match="timed out"):
        vios_collector.collect("10.99.3.1", "u", "p")


# ---------------------------------------------------------------- 離線匯入
def test_離線格式切段_帶不帶ioscli都認得_未知段落列出():
    text = "### ioslevel\n3.1.4.50\n### lsmap -all -npiv -fmt :\n" + NPIV + "### ioscli whoami\nfoo\n"
    out, unknown = vios_parse.split_sections(text)
    assert set(out) == {"ioslevel", "lsmap_npiv"} and unknown == ["ioscli whoami"]
    assert "foo" not in out["lsmap_npiv"]


def test_PuTTY紀錄檔也認得_exit之後不收():
    text = ("=~=~=~=~ PuTTY log 2026.12.10 ~=~=~=~=\r\n$ ioscli ioslevel\r\n3.1.4.50\r\n"
            "$ ioscli lsmap -all -npiv -fmt :\r\n" + NPIV.replace("\n", "\r\n") + "$ lsnports\r\n" + LSNPORTS + "$ exit\r\nlogout\r\n")
    inv = vios_parse.parse_offline(text)
    assert inv["ioslevel"] == "3.1.4.50" and len(inv["npiv"]) == 3 and len(inv["ports"]) == 2
    assert inv["npiv"][0]["fabric"] == 1
    assert "lsmap_vscsi" in inv["missing"]


def test_離線匯入與線上收集_落庫結果一致(monkeypatch, conn):
    _fake(monkeypatch, _ok_ioscli)
    vios_collector.store(conn, "10.99.3.1", vios_collector.collect("10.99.3.1", "u", "p"), "tester", "online")
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "tester", "offline", vios_name="DEMO-VIOS2")
    cols = {"vios_npiv_map": "vfchost, vfchost_physloc, client_id, client_name, client_os, status, fc_name, fc_physloc, fabric, "
                             "ports_logged_in, flags, vfc_client_name, vfc_client_drc, client_wwpns",
            "vios_vscsi_map": "vhost, vhost_physloc, client_id, vtd, status, lun, backing_device, backing_physloc, mirrored, target_wwpn, lun_id",
            "vios_fc_port": "port_name, physloc, fabric, tports, aports, swwpns, awwpns, wwpn"}
    for t, c in cols.items():
        a = [tuple(r) for r in conn.execute(f"SELECT {c} FROM {t} WHERE vios_ip='10.99.3.1' ORDER BY id")]
        b = [tuple(r) for r in conn.execute(f"SELECT {c} FROM {t} WHERE vios_ip='10.99.3.2' ORDER BY id")]
        assert a and a == b, t
    h = {r["ip"]: dict(r) for r in conn.execute("SELECT * FROM vios_host")}
    assert h["10.99.3.1"]["source"] == "online" and h["10.99.3.2"]["source"] == "offline"
    assert h["10.99.3.2"]["vios_name"] == "DEMO-VIOS2"
    for k in ("ioslevel", "npiv_count", "vscsi_count", "port_count"):
        assert h["10.99.3.1"][k] == h["10.99.3.2"][k]
    assert h["10.99.3.1"]["vscsi_count"] == 2       # 空 vhost 不算一筆對應
    assert all(r["collected_at"] for r in conn.execute("SELECT collected_at FROM vios_npiv_map"))


def test_重匯是換掉同一台的快照_不會越積越多(conn):
    inv = vios_parse.parse_offline(_offline_text())
    vios_collector.store(conn, "10.99.3.2", inv, "t", "offline")
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    assert conn.execute("SELECT COUNT(*) FROM vios_npiv_map WHERE vios_ip='10.99.3.2'").fetchone()[0] == 3


def test_沒有任何對應段落_拒絕且不蓋掉上次(conn):
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    with pytest.raises(ValueError, match="保留上次結果"):
        vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline("### ioscli ioslevel\n3.1.4.50\n"), "t", "offline")
    assert conn.execute("SELECT COUNT(*) FROM vios_npiv_map WHERE vios_ip='10.99.3.2'").fetchone()[0] == 3


def test_清單_資產庫登記的VIOS未收集也列出(conn):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip) VALUES ('S-V1', 'demo-vios1', '10.99.3.9')")
    conn.commit()
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline", vios_name="DEMO-VIOS2")
    items = {i["ip"]: i for i in vios_collector.list_hosts(conn)}
    assert items["10.99.3.9"]["collected"] is False and items["10.99.3.9"]["name"] == "demo-vios1"
    assert items["10.99.3.2"]["collected"] is True and items["10.99.3.2"]["source"] == "offline"
    d = vios_collector.detail(conn, "10.99.3.2")
    assert len(d["npiv"]) == 3 and len(d["ports"]) == 2 and d["ioslevel"] == "3.1.4.50"
    assert vios_collector.raw_text(conn, "10.99.3.2").startswith("### ioscli ioslevel")


# ---------------------------------------------------------------- 遷移可重跑
def test_遷移可重跑_init_db兩次表都在(tmp_path):
    p = tmp_path / "r.db"
    db.init_db(p)
    db.init_db(p)
    c = db.get_connection(p)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"vios_host", "vios_npiv_map", "vios_vscsi_map", "vios_fc_port"} <= names
    c.close()


# ---------------------------------------------------------------- API
@pytest.fixture()
def client(tmp_path):
    import api
    from fastapi.testclient import TestClient

    p = tmp_path / "a.db"
    db.init_db(p)

    def _get_db():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}
    try:
        yield TestClient(api.app, raise_server_exceptions=False)
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


def test_API_離線匯入後清單與明細看得到(client):
    r = client.post("/api/vios/import", json={"ip": "10.99.3.2", "text": _offline_text(), "name": "DEMO-VIOS2"})
    assert r.status_code == 200, r.text
    assert r.json()["npiv_count"] == 3 and r.json()["source"] == "offline"
    lst = client.get("/api/vios/hosts").json()
    assert lst["collected"] == 1 and lst["items"][0]["ip"] == "10.99.3.2"
    d = client.get("/api/vios/hosts/10.99.3.2").json()
    assert d["npiv"][0]["client_name"] == "DEMO-LPAR-A"
    assert client.get("/api/vios/offline-guide").json()["commands"][0] == "ioscli ioslevel"


@pytest.mark.parametrize("body,code", [({"ip": "not-an-ip", "text": "x"}, 400), ({"ip": "10.99.3.2", "text": "  "}, 400),
                                       ({"ip": "10.99.3.2", "text": "hello\nworld\n"}, 400)])
def test_API_離線匯入_格式不對擋下(client, body, code):
    assert client.post("/api/vios/import", json=body).status_code == code


# ================================================================ Antigravity 檢核（2026-12-10，3 高 6 中）回歸
def _count_rows(conn, t, ip="10.99.3.2"):
    return conn.execute(f"SELECT COUNT(*) FROM {t} WHERE vios_ip=?", (ip,)).fetchone()[0]


# ---- 第 1 點：只收到部分段落不可清掉舊資料，列入 missing；計數＝保留下來的舊列數（2026-12-11 審查第 2 點改成 flash 口徑）
def test_檢核1_離線只有部分段落_舊明細保留_計數沿用上次列數(conn):
    first = vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    part = "### ioscli lsnports\n" + LSNPORTS.replace("3068", "3000")
    res = vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(part), "t", "offline")
    assert res["npiv_count"] == first["npiv_count"] == 3 and res["vscsi_count"] == first["vscsi_count"]
    assert res["port_count"] == 2 and res["kind"] == "partial"
    assert set(res["carried"]) == {"lsmap_npiv", "lsmap_vscsi"} and res["carried"]["lsmap_npiv"] == first["collected_at"]
    assert {"lsmap_npiv", "lsmap_vscsi", "ioslevel"} <= set(res["missing"])
    assert _count_rows(conn, "vios_npiv_map") == 3 and _count_rows(conn, "vios_vscsi_map") == 3   # 舊的還在
    h = conn.execute("SELECT * FROM vios_host WHERE ip='10.99.3.2'").fetchone()
    assert h["npiv_count"] == 3 and h["ioslevel"] == "3.1.4.50"                                      # 沒收到 ioslevel 沿用舊值
    assert conn.execute("SELECT awwpns FROM vios_fc_port WHERE port_name='fcs0'").fetchone()[0] == 3000   # 收到的那段換新
    assert "lsmap -all -npiv" in vios_collector.raw_text(conn, "10.99.3.2")                                 # 舊原始輸出保留
    d = vios_collector.detail(conn, "10.99.3.2")
    assert set(d["data"]["section_at"]) >= {"lsmap_npiv", "lsnports"}


def test_檢核1_線上lsmap被拒_舊NPIV保留_計數是保留列數(monkeypatch, conn):
    _fake(monkeypatch, _ok_ioscli)
    vios_collector.store(conn, "10.99.3.1", vios_collector.collect("10.99.3.1", "u", "p"), "t", "online")

    def fn(cmd):
        return (1, "Access to run command is not valid.") if "npiv" in cmd else _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert inv["failed"]["lsmap_npiv"].startswith(vios_collector.PERM_HINT)
    res = vios_collector.store(conn, "10.99.3.1", inv, "t", "online")
    assert res["npiv_count"] == 3 and _count_rows(conn, "vios_npiv_map", "10.99.3.1") == 3


# ---- 第 2 點：離線段落空白／被拒／找不到／認不得 → 算沒收到、不覆寫
@pytest.mark.parametrize("body,why", [
    ("", "段落是空的"),
    ("Access to run command is not valid.\n", "權限不足"),
    ("rksh: lsmap:  not found\n", "找不到指令"),
    ("some random text\nmore text\n", "格式認不得"),
])
def test_檢核2_離線NPIV段落無效_列入failed且不覆寫(conn, body, why):
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    text = "### ioscli lsmap -all -npiv -fmt :\n" + body + "### ioscli lsnports\n" + LSNPORTS
    inv = vios_parse.parse_offline(text)
    assert why in inv["failed"]["lsmap_npiv"] and "lsmap_npiv" in inv["missing"]
    vios_collector.store(conn, "10.99.3.2", inv, "t", "offline")
    assert _count_rows(conn, "vios_npiv_map") == 3


def test_檢核2_空白範本整份上傳_拒絕且舊資料不動(client):
    assert client.post("/api/vios/import", json={"ip": "10.99.3.2", "text": _offline_text()}).status_code == 200
    r = client.post("/api/vios/import", json={"ip": "10.99.3.2", "text": vios_parse.offline_script()})
    assert r.status_code == 400 and "段落是空的" in r.text
    assert client.get("/api/vios/hosts/10.99.3.2").json()["npiv_count"] == 3


# ---- 第 3 點：ANSI 控制碼、常見提示字元、其他終端機內容不進 raw、/raw 只給管理員
@pytest.mark.parametrize("prompt", ["$ ", "vios1$ ", "padmin@vios1:/home/padmin$ ", "[padmin@vios1 ~]$ ", "# "])
def test_檢核3_各種提示字元都認得(prompt):
    text = (f"\x1b[0m\x1b]0;vios1\x07{prompt}ioscli ioslevel\r\n3.1.4.50\r\n"
            f"\x1b[1m{prompt}\x1b[0mioscli lsmap -all -npiv -fmt :\r\n" + NPIV.replace("\n", "\r\n") + f"{prompt}exit\r\n")
    inv = vios_parse.parse_offline(text)
    assert inv["ioslevel"] == "3.1.4.50" and len(inv["npiv"]) == 3
    assert inv["npiv"][0]["flags"] == "a<LOGGED_IN,STRIP_MERGE>"        # 內文的 < > 不被當提示字元


def test_檢核3_退格字元會被套用():
    assert vios_parse.clean_text("lsnportx\bs") == "lsnports"


def test_檢核3_最後一段後的其他終端機內容不進raw(conn):
    text = ("$ ioscli lsnports\n" + LSNPORTS + "padmin@vios1:/home/padmin$ oem_setup_env\n"
            "root@vios1:/# cat /etc/passwd\nroot:!:0:0::/:/usr/bin/ksh\nsecret-line\n")
    inv = vios_parse.parse_offline(text)
    vios_collector.store(conn, "10.99.3.2", inv, "t", "offline")
    raw = vios_collector.raw_text(conn, "10.99.3.2")
    assert "passwd" not in raw and "secret-line" not in raw and "fcs0" in raw


def test_檢核3_同段夾雜的非資料行也不進raw():
    good, failed = vios_parse.validate({"lsmap_npiv": NPIV + "whoami-output\nsecret-line\n"}, offline=True)
    assert "secret-line" not in good["lsmap_npiv"] and "vfchost0" in good["lsmap_npiv"]


def test_檢核3_raw只給管理員(tmp_path, monkeypatch):
    import _app_shared
    import api
    from fastapi.testclient import TestClient

    monkeypatch.setattr(_app_shared, "auth_disabled", lambda conn=None: False)
    p = tmp_path / "r.db"
    db.init_db(p)
    c = db.get_connection(p)
    vios_collector.store(c, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    c.close()

    def _get_db():
        cc = db.get_connection(p)
        try:
            yield cc
        finally:
            cc.close()
    api.app.dependency_overrides[api.get_db] = _get_db
    try:
        for role, code in (("user", 403), ("admin", 200)):
            api.app.dependency_overrides[api.require_auth] = lambda role=role: {"username": "u", "role": role}
            assert TestClient(api.app).get("/api/vios/hosts/10.99.3.2/raw").status_code == code, role
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


# ---- 第 4 點：同一指令重複出現取最後一次＋去重
def test_檢核4_同一指令重複出現取最後一次():
    text = "### ioscli lsmap -all -npiv -fmt :\n" + NPIV + "### ioscli lsmap -all -npiv -fmt :\n" + NPIV.splitlines()[0] + "\n"
    inv = vios_parse.parse_offline(text)
    assert len(inv["npiv"]) == 1


def test_檢核4_同段重複行去重():
    assert len(vios_parse.parse_npiv(NPIV + NPIV)) == 3
    assert len(vios_parse.parse_lsnports(LSNPORTS + LSNPORTS)) == 2
    assert [(r["vhost"], r["vtd"]) for r in vios_parse.parse_vscsi(VSCSI + VSCSI)] == [("vhost0", "vtscsi0"), ("vhost0", "vtopt0"), ("vhost1", None)]


# ---- 第 5 點：vSCSI 加總＝下鑽
def test_檢核5_vSCSI計數等於明細筆數_空vhost另列(conn):
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    d = vios_collector.detail(conn, "10.99.3.2")
    assert d["vscsi_count"] == len(d["vscsi"]) == 2 and d["unmapped_vhosts"] == ["vhost1"]
    assert d["npiv_count"] == len(d["npiv"])


# ---- 第 6 點：只收冒號格式的合法裝置名；VTD 不只四個狀態字
def test_檢核6_沒加fmt的表格輸出不收():
    table = ("Name          Physloc                            ClntID ClntName       ClntOS\n"
             "------------- ---------------------------------- ------ -------------- -------\n"
             "vfchost0      U9105.42A.FAKE001-V1-C32               5 DEMO-LPAR-A    AIX\n")
    assert vios_parse.parse_npiv(table) == []
    assert "格式認不得" in vios_parse.check_section("lsmap_npiv", table, offline=True)


def test_檢核6_VTD狀態不在清單也認得():
    rows = vios_parse.parse_vscsi("vhost3:U9105.42A.FAKE001-V1-C13:0x00000007:vtscsi9:Offline:0x8100000000000000:hdisk9:U78D8.ND0.FAKE01-P1-C2-T1\n")
    assert rows[0]["vtd"] == "vtscsi9" and rows[0]["status"] == "Offline" and rows[0]["backing_device"] == "hdisk9"


# ---- 第 7 點：ioscli 沒回出版本（不論原因）就補試裸指令
@pytest.mark.parametrize("bad", [(1, "Execute permission denied\n"), (0, ""), (127, ""), (1, "ioscli: cannot execute\n")])
def test_檢核7_ioscli失敗各種情況都補試裸指令(monkeypatch, bad):
    def fn(cmd):
        return bad if cmd.startswith("ioscli ") else (0, BY_BASE[cmd])
    sent = _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert sent[:2] == ["ioscli ioslevel", "ioslevel"] and inv["cmd_style"] == "bare"


def test_檢核7_兩種都被拒_講權限不足(monkeypatch):
    _fake(monkeypatch, lambda c: (1, "Access to run command is not valid."))
    with pytest.raises(RuntimeError, match=vios_collector.PERM_HINT):
        vios_collector.collect("10.99.3.1", "u", "p")


# ---- 第 8 點：每條指令送出前都檢查盤中
def test_檢核8_每條指令送出前都呼叫gate_丟錯就停(monkeypatch):
    sent = _fake(monkeypatch, _ok_ioscli)
    calls = []

    def gate():
        calls.append(1)
        if len(calls) > 2:
            raise RuntimeError("已進入盤中靜默時段")
    with pytest.raises(RuntimeError, match="盤中"):
        vios_collector.collect("10.99.3.1", "u", "p", gate=gate)
    assert len(sent) == 2 and len(calls) == 3


def test_檢核8_API_收集途中跨進盤中就停(client, monkeypatch):
    import onboard_eligibility
    import quiet_window

    state = {"quiet": False}
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: state["quiet"])
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (raw, None))

    def fn(cmd):
        state["quiet"] = True              # 第一條送出後時間跨過 08:30
        return _ok_ioscli(cmd)
    sent = _fake(monkeypatch, fn)
    r = client.post("/api/vios/collect", json={"ip": "10.99.3.1", "username": "u", "password": "p"})
    assert r.status_code == 409 and "盤中" in r.text and len(sent) == 1          # 2026-12-11 比照 flash：進盤中停止回 409
    assert client.get("/api/vios/hosts").json()["collected"] == 0


# ---- 第 9 點：資產庫多 IP 別名合併成同一台
def test_檢核9_多IP登記_收第二個IP不會拆成兩台(conn):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip) VALUES ('S-V2', 'demo-vios2', '10.99.3.9,10.99.3.10')")
    conn.commit()
    vios_collector.store(conn, "10.99.3.10", vios_parse.parse_offline(_offline_text()), "t", "offline")
    items = vios_collector.list_hosts(conn)
    assert len(items) == 1 and items[0]["collected"] and items[0]["ip"] == "10.99.3.10"
    assert items[0]["name"] == "demo-vios2" and set(items[0]["aliases"]) == {"10.99.3.9", "10.99.3.10"}


# ================================================================ 2026-12-11 獨立審查第 2、10 點
def test_審查2_某段沒收到_計數是保留列數_沿用時間_加總等於下鑽(conn):
    import verify_numbers as vn

    first = vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline("### ioscli lsnports\n" + LSNPORTS), "t", "offline")
    it = next(i for i in vios_collector.list_hosts(conn) if i["ip"] == "10.99.3.2")
    d = vios_collector.detail(conn, "10.99.3.2")
    assert it["npiv_count"] == len(d["npiv"]) == 3 and it["vscsi_count"] == len(d["vscsi"])
    assert it["carried"]["lsmap_npiv"] == first["collected_at"]          # 畫面「沿用上次（時間）」的依據
    assert it["section_at"]["lsmap_npiv"] == first["collected_at"]
    before = vn.FAILS
    vn.check_vios(conn)
    assert vn.FAILS == before


def test_審查2_從沒收過的段落_計數NULL_明細0列_核對照過(conn):
    import verify_numbers as vn

    res = vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline("### ioscli lsnports\n" + LSNPORTS), "t", "offline")
    assert res["npiv_count"] is None and res["vscsi_count"] is None and res["port_count"] == 2 and res["carried"] == {}
    before = vn.FAILS
    vn.check_vios(conn)
    assert vn.FAILS == before


def test_審查1_verify_numbers_check_vios_數字對不上會紅(conn):
    import verify_numbers as vn

    vios_collector.store(conn, "10.99.3.2", vios_parse.parse_offline(_offline_text()), "t", "offline")
    conn.execute("DELETE FROM vios_npiv_map WHERE vfchost='vfchost0'")       # 明細少一列、存的數字沒變
    conn.commit()
    before = vn.FAILS
    vn.check_vios(conn)
    assert vn.FAILS > before


def test_審查1_verify_numbers_check_vios_空庫照過(conn):
    import verify_numbers as vn

    before = vn.FAILS
    vn.check_vios(conn)
    assert vn.FAILS == before


def test_審查10_舊庫補上次嘗試欄位_可重跑(tmp_path):
    import sqlite3

    c = sqlite3.connect(tmp_path / "old.db")
    c.execute("CREATE TABLE vios_host (ip TEXT PRIMARY KEY, vios_name TEXT, ioslevel TEXT, npiv_count INTEGER, "
              "vscsi_count INTEGER, port_count INTEGER, source TEXT, data_json TEXT, raw_json TEXT, collected_at TEXT, "
              "collected_by TEXT)")
    vios_collector.ensure_columns(c)
    vios_collector.ensure_columns(c)                  # 第二次不可炸（ALTER 前先查欄位在不在）
    cols = {r[1] for r in c.execute("PRAGMA table_info(vios_host)")}
    assert {"last_attempt_at", "last_kind", "last_message"} <= cols
    c.close()


def _api_ready(monkeypatch):
    import onboard_eligibility
    import quiet_window

    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: False)
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (raw, None))


def _log_rows(client):
    import api

    gen = api.app.dependency_overrides[api.get_db]()
    c = next(gen)
    try:
        return [dict(r) for r in c.execute("SELECT kind, target, ok, message, detail_json FROM collect_attempt_log "
                                           "WHERE kind='vios_collect' ORDER BY id")]
    finally:
        gen.close()


def test_審查10_連不上_寫上次嘗試與收集紀錄_不含密碼(client, monkeypatch):
    _api_ready(monkeypatch)
    _fake(monkeypatch, lambda c: (onboard_engine.SSH_CONNECT_FAILED, "Authentication failed (pw=Fake-Pw-99)"))
    r = client.post("/api/vios/collect", json={"ip": "10.99.3.1", "username": "u", "password": "Fake-Pw-99"})
    assert r.status_code == 502 and "認證失敗" in r.text and "Fake-Pw-99" not in r.text
    it = next(i for i in client.get("/api/vios/hosts").json()["items"] if i["ip"] == "10.99.3.1")
    assert it["collected"] is False and it["last_kind"] == "auth" and it["last_failed"] and it["kind_label"] == "認證失敗"
    logs = _log_rows(client)
    assert len(logs) == 1 and logs[0]["ok"] == 0 and logs[0]["target"] == "10.99.3.1"
    assert "Fake-Pw-99" not in logs[0]["message"] + (logs[0]["detail_json"] or "")


def test_審查10_收過後權限不足_上次資料不動_狀態標失敗(client, monkeypatch):
    _api_ready(monkeypatch)
    _fake(monkeypatch, _ok_ioscli)
    ok = client.post("/api/vios/collect", json={"ip": "10.99.3.1", "username": "u", "password": "p"})
    assert ok.status_code == 200 and ok.json()["kind"] == "ok"
    _fake(monkeypatch, lambda c: (1, "Access to run command is not valid."))
    r = client.post("/api/vios/collect", json={"ip": "10.99.3.1", "username": "u", "password": "p"})
    assert r.status_code == 502 and vios_collector.PERM_HINT in r.text
    it = next(i for i in client.get("/api/vios/hosts").json()["items"] if i["ip"] == "10.99.3.1")
    assert it["collected"] and it["npiv_count"] == 3 and it["collected_at"] == ok.json()["collected_at"]
    assert it["last_kind"] == "rejected" and it["last_failed"]
    assert [x["ok"] for x in _log_rows(client)] == [1, 0]


def test_審查10_進盤中停止_回409_只留收集紀錄_不改上次狀態(client, monkeypatch):
    import onboard_eligibility
    import quiet_window

    _api_ready(monkeypatch)
    _fake(monkeypatch, _ok_ioscli)
    client.post("/api/vios/collect", json={"ip": "10.99.3.1", "username": "u", "password": "p"})
    state = {"quiet": False}
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: state["quiet"])
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (raw, None))

    def fn(cmd):
        state["quiet"] = True
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    r = client.post("/api/vios/collect", json={"ip": "10.99.3.1", "username": "u", "password": "p"})
    assert r.status_code == 409
    it = next(i for i in client.get("/api/vios/hosts").json()["items"] if i["ip"] == "10.99.3.1")
    assert it["last_kind"] == "ok" and not it["last_failed"]
    logs = _log_rows(client)
    assert [x["ok"] for x in logs] == [1, 0] and "進盤中停止" in logs[-1]["message"]



# ---------------------------------------------------------------- G5：實體 FC 卡 WWPN（lsdev -dev fcsN -vpd）
@pytest.mark.parametrize("name", ["fcs0;rm", "fcs", "fcs1234", "ent0", "fcs0 -attr", "../fcs0"])
def test_fcs_vpd_卡名不合格不送(name):
    with pytest.raises(ValueError):
        vios_parse.fcs_vpd_cmd(name)


@pytest.mark.parametrize("cmd", ["ioscli lsdev -dev fcs0 -vpd ; rmdev -dev fcs0", "lsdev -dev fcs0 -vpd -attr",
                                 "ioscli lsdev -dev hdisk0 -vpd"])
def test_fcs_vpd_白名單樣式以外擋下(monkeypatch, cmd):
    sent = _fake(monkeypatch, lambda c: (0, ""))
    with pytest.raises(vios_collector.NotWhitelisted):
        vios_collector._run("10.99.3.1", "u", "p", cmd, 10)
    assert sent == []


def test_fcs_vpd_單張失敗只記那張_其他照收(monkeypatch):
    def fn(cmd):
        if cmd == "ioscli lsdev -dev fcs1 -vpd":
            return 1, "Access to run command is not valid."
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert {p["port_name"]: p["wwpn"] for p in inv["ports"]} == {"fcs0": "10000090fa0b0001", "fcs1": None}
    assert "fcs_vpd:fcs1" in inv["failed"] and "權限不足" in inv["failed"]["fcs_vpd:fcs1"]


def test_fcs_vpd_認不出NetworkAddress_當沒收到不猜(monkeypatch):
    def fn(cmd):
        if cmd == "ioscli lsdev -dev fcs0 -vpd":
            return 0, "  fcs0  U78D8-P1-C2-T0  FC Adapter\n  Part Number....00E0806\n"
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert {p["port_name"]: p["wwpn"] for p in inv["ports"]}["fcs0"] is None
    assert "Network Address" in inv["failed"]["fcs_vpd:fcs0"]


def test_fcs_vpd_離線匯入也認得():
    text = "".join(f"### ioscli {c}\n{BY_BASE[c]}" for _, c in vios_parse.COMMANDS) + \
        "### ioscli lsdev -dev fcs0 -vpd\n" + VPD["fcs0"] + "### lsdev -dev fcs1 -vpd\n" + VPD["fcs1"]
    inv = vios_parse.parse_offline(text)
    assert {p["port_name"]: p["wwpn"] for p in inv["ports"]} == {"fcs0": "10000090fa0b0001", "fcs1": "10000090fa0b0002"}
    assert "Part Number" not in inv["_raw"]["fcs_vpd:fcs0"]       # 只存認得的兩行


# ---------------------------------------------------------------- 2.101.0 獨立審查第 2、3 點
def test_collect_整次只開一個連線(monkeypatch):
    _fake(monkeypatch, _ok_ioscli)
    vios_collector.collect("10.99.3.1", "u", "p")
    assert len(OPENED) == 1


def test_fcs_vpd_單張連線失敗_只記那張_對應照收(monkeypatch):
    def fn(cmd):
        if cmd == "ioscli lsdev -dev fcs1 -vpd":
            return onboard_engine.SSH_CONNECT_FAILED, "Connection reset by peer"
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert "連不上" in inv["failed"]["fcs_vpd:fcs1"] and inv["npiv"]          # 對應沒被整台拖垮
    assert {p["port_name"]: p["wwpn"] for p in inv["ports"]}["fcs0"] == "10000090fa0b0001"


def test_fcs_vpd_連續連線失敗_熔斷其餘沒試(monkeypatch):
    sent = _fake(monkeypatch, lambda c: (onboard_engine.SSH_CONNECT_FAILED, "Connection reset")
                 if "-vpd" in c else _ok_ioscli(c))
    monkeypatch.setattr(vios_collector, "VPD_BREAKER", 1)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert sum("-vpd" in c for c in sent) == 1 and "fcs1" in inv["failed"]["fcs_vpd_stop"]


def test_fcs_vpd_認證失敗_整次停(monkeypatch):
    _fake(monkeypatch, lambda c: (onboard_engine.SSH_CONNECT_FAILED, "Authentication failed.")
          if "-vpd" in c else _ok_ioscli(c))
    with pytest.raises(vios_collector.ViosCollectError) as ei:
        vios_collector.collect("10.99.3.1", "u", "p")
    assert ei.value.kind == "auth"


def test_fcs_vpd_沒收到_沿用上次WWPN_且標只收到一半(monkeypatch, conn):
    _fake(monkeypatch, _ok_ioscli)
    vios_collector.store(conn, "10.99.3.1", vios_collector.collect("10.99.3.1", "u", "p"), "admin", "online")

    def fn(cmd):
        if cmd == "ioscli lsdev -dev fcs1 -vpd":
            return 1, "timeout"
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    r = vios_collector.store(conn, "10.99.3.1", vios_collector.collect("10.99.3.1", "u", "p"), "admin", "online")
    got = dict(conn.execute("SELECT port_name, wwpn FROM vios_fc_port WHERE vios_ip = ?", ("10.99.3.1",)).fetchall())
    assert got == {"fcs0": "10000090fa0b0001", "fcs1": "10000090fa0b0002"}
    assert r["kind"] == "partial" and "fcs1 實體 WWPN 沿用上次" in r["message"]
    raw = conn.execute("SELECT raw_json FROM vios_host WHERE ip = ?", ("10.99.3.1",)).fetchone()[0]
    assert "fcs_vpd:fcs0" in raw


def test_fcs_vpd_從沒收過_寫缺哪張(monkeypatch, conn):
    def fn(cmd):
        if cmd == "ioscli lsdev -dev fcs1 -vpd":
            return 1, "timeout"
        return _ok_ioscli(cmd)
    _fake(monkeypatch, fn)
    r = vios_collector.store(conn, "10.99.3.1", vios_collector.collect("10.99.3.1", "u", "p"), "admin", "online")
    assert r["kind"] == "partial" and "缺 fcs1 實體 WWPN" in r["message"]


def test_卡名超過白名單位數_略過不丟例外(monkeypatch):
    lsn = BY_BASE["lsnports"] + "fcs1000  U78D8.001.ABCDEF1-P1-C9-T1  1  64  64  2048  2048\n"
    _fake(monkeypatch, lambda c: (0, lsn) if c == "ioscli lsnports" else _ok_ioscli(c))
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert "fcs_vpd:fcs1000" not in inv["failed"]


def test_fcs_vpd_超過張數上限_只收前幾張並講明(monkeypatch):
    sent = _fake(monkeypatch, _ok_ioscli)
    monkeypatch.setattr(vios_parse, "MAX_FCS_VPD", 1)
    inv = vios_collector.collect("10.99.3.1", "u", "p")
    assert sum("-vpd" in c for c in sent) == 1 and "只收前 1 張" in inv["failed"]["fcs_vpd_cap"]
