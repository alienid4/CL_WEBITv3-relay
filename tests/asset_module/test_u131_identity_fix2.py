"""W-U131-FIX2：「登記身分欄位有 VMware 字樣就擋」——已納管的不動、字樣收窄、設定檔壞掉不 500、補守門。

主管：還沒納管的照新規則擋；**已經納管的維持改前行為、一筆資料都不改、任何台數都不變**。
「改前」＝字樣規則不存在（vmware_identity_hit 恆回 None）的行為——這裡的對照組就是把它換成恆回 None 再跑一次。
合成資料位址一律 10.99.x。
"""
import json
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import win_onboard  # noqa: E402

REAL_SSH_GATE = True          # 用真的 _ssh_onboarded（不要 conftest 的恆 True）

WIN_OS = "Windows Server 2016 Standard"
LIN_OS = "Red Hat Enterprise Linux 8.10"
OLD = "2026-01-01 00:00:00"     # 證據時間：在登記建立之前
NEW = "2099-01-01 00:00:00"     # 證據時間：在登記建立之後

#: 字樣真的會命中的幾種登記（收窄後仍算 VMware 管理設備）
HITS = [
    ("H1", {"asset_name": "vCenter"}, WIN_OS),
    ("H2", {"hostname": "vcenter01"}, WIN_OS),
    ("H3", {"asset_purpose": "VMware vCenter Server"}, LIN_OS),
    ("H4", {"os_cia": "VMware vCenter 7"}, LIN_OS),
    ("H5", {"device_model": "VMware vCenter Server Appliance"}, WIN_OS),
    ("H6", {"hostname": "esxi07"}, LIN_OS),
]


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _fresh_rules(monkeypatch):
    """每支測試重讀一次規則、日誌旗標歸零（模組層的快取不跨測試）。"""
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERR_LOGGED", False, raising=False)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERROR", None, raising=False)   # 錯誤原因也還原（不留給後面的測試）
    monkeypatch.setattr(oe, "_ID_EXEMPT_ERR_LOGGED", False, raising=False)
    yield


def _clear():
    from fleet_cache import clear
    clear()


def _seed(conn, serial, ip, os_=LIN_OS, extra=None, status="使用中", created=None):
    extra = dict(extra or {})
    host = extra.pop("hostname", f"h-{serial.lower()}")
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, hostname=host, environment="測試",
                       asset_status=status, **extra)
    if created:
        conn.execute("UPDATE hardware SET created_at = ? WHERE asset_serial = ?", (created, serial))
    conn.commit()
    return dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (serial,)).fetchone())


def _no_words(monkeypatch):
    """對照組：字樣規則不存在（＝ 5ea4cb09 的行為）。"""
    monkeypatch.setattr(oe, "vmware_identity_hit", lambda _a: None)


def _hw_rows(conn):
    """hardware 逐列（建立／更新時間是兩個資料庫各自 insert 的那一秒，不算）。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(hardware)") if r[1] not in ("created_at", "updated_at")]
    return [tuple(r) for r in conn.execute(f"SELECT {', '.join(cols)} FROM hardware ORDER BY asset_serial")]


def _seed_fleet(conn, onboarded=True):
    """字樣命中的六種登記＋兩台一般主機；onboarded＝這八台都 collect_ok=1（我們納管並收集成功過）。"""
    for i, (sn, extra, os_) in enumerate(HITS):
        _seed(conn, sn, f"10.99.81.{i + 1}", os_, extra)
    _seed(conn, "N1", "10.99.81.20", LIN_OS)
    _seed(conn, "N2", "10.99.81.21", WIN_OS)
    if onboarded:
        conn.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = '2026-12-17 08:00:00'")
        conn.commit()


# ====================== A：已納管的主機不受字樣規則影響 ======================

def _refresh(conn, monkeypatch):
    import db as _db
    monkeypatch.setattr(_db, "_now_local", lambda: "2026-12-18 09:00:00")
    return manage_state.refresh_collect_status(conn, runner=lambda _ip: (True, None), workers=1)


def _state(conn):
    _clear()
    s = manage_state.summarize(conn)
    return s.get("counts"), {i.get("asset_serial"): i.get("state") for i in s.get("items") or []}


def test_A_排程刷新_已納管的字樣主機_hardware逐列與改前相同_四態不變(tmp_path, monkeypatch):
    """審查 C2：f5b14fd2 會把已納管、字樣命中的主機改寫成 collect_ok=0＋「VMware 待移除」，四態台數會變。"""
    outs = {}
    for mode in ("改前", "改後"):
        p = tmp_path / f"{mode}.db"
        db.init_db(p)
        c = db.get_connection(p)
        with monkeypatch.context() as m:
            if mode == "改前":
                _no_words(m)
            _seed_fleet(c)
            before = _state(c)
            res = _refresh(c, m)
            outs[mode] = (_hw_rows(c), _state(c), before, res, len(oe.onboarded_esxi(c)))
        c.close()
    base, new = outs["改前"], outs["改後"]
    assert new[0] == base[0]                         # hardware 逐列相同（含 collect_ok／collect_error／時間）
    assert new[1] == base[1] and new[2] == base[2]   # 四態統計（台數與每筆狀態）跟改前相同
    assert new[3] == base[3]                         # 刷新回傳（checked／ok／skipped_vmware）相同
    assert new[3]["skipped_vmware"] == 0 and new[4] == base[4] == 0


def test_A_還沒納管的字樣主機_照新規則擋(conn):
    _seed_fleet(conn, onboarded=False)
    for sn, _extra, _os in HITS:
        row = dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (sn,)).fetchone())
        got = oe.judge_for_asset(conn, row)
        assert got and got[0] == "esxi", sn
        assert oe.is_vmware_platform(row, conn), sn
    kept, vm = manage_state.drop_vmware_targets(conn, [dict(r) for r in conn.execute("SELECT * FROM hardware")])
    assert {x["asset_serial"] for x in vm} == {sn for sn, _e, _o in HITS}


def test_A_6點1頁簽歸類_已納管的跟改前相同_還沒納管的歸ESXi(tmp_path, monkeypatch):
    got = {}
    for mode in ("改前", "改後"):
        p = tmp_path / f"{mode}.db"
        db.init_db(p)
        c = db.get_connection(p)
        with monkeypatch.context() as m:
            if mode == "改前":
                _no_words(m)
            m.setattr(manage_state, "probe_collect", lambda *a, **k: (True, None))
            _seed_fleet(c)                                   # 八台都已納管
            _seed(c, "U1", "10.99.81.30", LIN_OS, {"asset_name": "vCenter"})   # 還沒納管
            ips = ",".join(f"10.99.81.{i}" for i in (1, 2, 3, 4, 5, 6, 20, 21, 30))
            cd.run_dispatch(c, ips, prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
            _clear()
            got[mode] = {r["ip"]: (r["tab"], r["status"]) for r in cd.latest_run(c)["results"]}
        c.close()
    u = got["改後"].pop("10.99.81.30")
    got["改前"].pop("10.99.81.30")
    assert got["改後"] == got["改前"]
    assert u[0] == cd.TAB_ESXI


def test_A_一次收集失敗collect_ok變0_有其他納管證據就不翻成被字樣擋(conn):
    """已納管的判定要穩：collect_ok 會隨一次收集失敗變 0，不能只靠它。"""
    import datetime as _dt
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _seed(conn, "E1", "10.99.82.1", LIN_OS, {"asset_name": "vCenter"}, created=OLD)   # 帳號收集留下的資料
    conn.execute("INSERT INTO host_account (ip, asset_serial, username, last_seen) VALUES ('10.99.82.1','E1','a',?)",
                 (now,))
    _seed(conn, "E2", "10.99.82.2", LIN_OS, {"asset_name": "vCenter"})                # 納管後收集紀錄
    conn.execute("INSERT INTO collect_attempt_log (at, target, kind, ok) VALUES (?, 'E2', 'post_onboard', 1)", (now,))
    _seed(conn, "E3", "10.99.82.3", LIN_OS, {"asset_name": "vCenter"}, created=OLD)   # 納管成功紀錄
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) "
                 "VALUES ('10.99.82.3','linux','manual',1,'done','ok',?)", (now,))
    _seed(conn, "E4", "10.99.82.4", WIN_OS, {"asset_name": "vCenter"})                # Windows 勾選納管中
    conn.execute("INSERT INTO win_onboard_state (machine_key, ip, asset_serial, opted_in) VALUES ('k4','10.99.82.4','E4',1)")
    _seed(conn, "E5", "10.99.82.5", LIN_OS, {"asset_name": "vCenter"}, created=OLD)   # 服務收集留下的資料
    conn.execute("INSERT INTO host_service (ip, asset_serial, port, source, last_seen) "
                 "VALUES ('10.99.82.5','E5',22,'ssh_ss',?)", (now,))
    _seed(conn, "E9", "10.99.82.9", LIN_OS, {"asset_name": "vCenter"})                # 沒有任何證據
    conn.execute("UPDATE hardware SET collect_ok = 0, collect_error = 'Permission denied'")
    conn.commit()
    for sn in ("E1", "E2", "E3", "E4", "E5"):
        row = dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (sn,)).fetchone())
        assert oe.judge_for_asset(conn, row) is None, sn
        assert not oe.is_vmware_platform(row, conn), sn
    e9 = dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = 'E9'").fetchone())
    assert oe.judge_for_asset(conn, e9)[0] == "esxi"


def test_A_位址回收_退役的舊vCenter不連帶擋現役已納管主機(conn):
    """審查 repro_c：同位址有報廢的「舊 vCenter」，現在掛這個位址的 RHEL 已納管。"""
    _seed(conn, "OLD", "10.99.83.1", WIN_OS, {"asset_name": "舊 vCenter"}, status="報廢")
    new = _seed(conn, "NEW", "10.99.83.1", LIN_OS)
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'NEW'")
    conn.commit()
    new = dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = 'NEW'").fetchone())
    assert oe.judge_for_asset(conn, new) is None
    assert cd._vmware_history(conn, "10.99.83.1") is False
    assert cd._ssh_onboarded(conn, "10.99.83.1", new) is True
    assert not oe.vmware_targets(conn, ["10.99.83.1"], resolve=False)
    kept, vm = manage_state.drop_vmware_targets(conn, [new])
    assert kept and not vm


def test_A_位址回收_新登記的vCenter不吃舊主機留下的證據(conn):
    """舊主機（已報廢）留下的帳號資料時間在新登記建立之前——不算新登記已納管，照擋。"""
    _seed(conn, "OLDL", "10.99.84.1", LIN_OS, status="報廢")
    conn.execute("INSERT INTO host_account (ip, asset_serial, username, last_seen) VALUES ('10.99.84.1','OLDL','a',?)",
                 (OLD,))
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) "
                 "VALUES ('10.99.84.1','linux','manual',1,'done','ok',?)", (OLD,))
    vc = _seed(conn, "VC", "10.99.84.1", WIN_OS, {"asset_name": "vCenter"})
    assert oe.judge_for_asset(conn, vc)[0] == "esxi"
    assert oe.vmware_targets(conn, ["10.99.84.1"], resolve=False)
    assert oe.platform_refusal(conn, "10.99.84.1", "10.99.84.1", "windows")


def test_A_位址回收_退役主機收集成功過_不替同位址新登記的vCenter豁免(conn):
    """連帶豁免只看同位址「現役」登記：報廢的舊主機 collect_ok=1，不能讓新登記的 vCenter 跟著算已納管。"""
    _seed(conn, "OLDC", "10.99.87.1", LIN_OS, status="報廢")
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'OLDC'")
    conn.commit()
    vc = _seed(conn, "VCN", "10.99.87.1", WIN_OS, {"asset_name": "vCenter"})
    assert not oe.identity_onboarded(conn, vc)
    assert oe.judge_for_asset(conn, vc)[0] == "esxi"
    assert oe.vmware_targets(conn, ["10.99.87.1"], resolve=False)
    with oe.use_identity_exempt_scope(conn):                 # 整表索引那條一樣
        assert oe.judge_for_asset(conn, vc)[0] == "esxi"


def test_A_作業系統大類判成VMware的_已納管也照舊擋_豁免不擴大(conn, monkeypatch):
    """os_class 虛擬化平台那條是既有行為（天條前已納管的 ESXi 改寫成待移除），不在這次範圍。"""
    row = _seed(conn, "X1", "10.99.85.1", "VMware ESXi 7.0.3", {"hostname": "esxi-bak01"})
    conn.execute("UPDATE hardware SET collect_ok = 1")
    conn.commit()
    row = dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = 'X1'").fetchone())
    assert oe.identity_onboarded(conn, row)              # 證據在（collect_ok=1）
    assert oe.judge_for_asset(conn, row)[0] == "esxi"
    assert oe.is_vmware_platform(row, conn)
    res = _refresh(conn, monkeypatch)
    assert res["skipped_vmware"] == 1
    assert tuple(conn.execute("SELECT collect_ok, collect_error FROM hardware").fetchone()) == (0, oe.VMWARE_LEGACY_REASON)


def test_A_判斷已納管出錯_當作已納管_日誌只記一次(conn, monkeypatch, caplog):
    row = _seed(conn, "Z1", "10.99.86.1", WIN_OS, {"asset_name": "vCenter"})
    row2 = _seed(conn, "Z2", "10.99.86.2", WIN_OS, {"asset_name": "vCenter"})

    def boom(*a, **k):
        raise RuntimeError("資料庫鎖住")
    monkeypatch.setattr(oe.IdentityExemptIndex, "__init__", boom)
    with caplog.at_level(logging.WARNING, logger="onboard_eligibility"):
        assert oe.judge_for_asset(conn, row) is None
        assert oe.judge_for_asset(conn, row2) is None
        with oe.use_identity_exempt_scope(conn):          # 整批範圍裡一樣
            assert oe.judge_for_asset(conn, row) is None
    assert sum("判斷「已納管」出錯" in r.getMessage() for r in caplog.records) == 1


def test_A_沒給conn_字樣命中一律算(conn):
    row = _seed(conn, "C1", "10.99.87.1", WIN_OS, {"asset_name": "vCenter"})
    conn.execute("UPDATE hardware SET collect_ok = 1")
    conn.commit()
    assert oe.is_vmware_platform(row)                    # 沒 conn：看不到已納管 → 照擋（只會多擋）
    assert not oe.is_vmware_platform(row, conn)


def test_A_已納管但寫著字樣的清單_與verify_numbers警告(conn):
    _seed_fleet(conn)
    _seed(conn, "U1", "10.99.81.30", LIN_OS, {"asset_name": "vCenter"})        # 還沒納管：不在清單
    _seed(conn, "X1", "10.99.81.31", "VMware ESXi 7.0.3")                        # 大類就是 VMware：不在清單
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'X1'")
    conn.commit()
    got = oe.vmware_identity_onboarded(conn)
    assert sorted(x["asset_serial"] for x in got) == sorted(sn for sn, _e, _o in HITS)
    assert {x["field"] for x in got} >= {"資產名稱", "主機名", "用途", "作業系統（CIA）", "機型"}
    import verify_numbers
    res = verify_numbers.check_vmware_identity(conn)
    warn = [r for r in res if "已納管" in r["name"]]
    assert warn and warn[0]["ok"] is None and "6 筆" in warn[0]["name"]       # ⚠（不擋部署）
    assert all(r["ok"] is not False for r in res)


def test_A_整批路徑查詢次數不隨列數成長(tmp_path, monkeypatch):
    """latest_run（進頁）在字樣命中的已納管列多寡不同時，查詢次數相同（已納管索引整表建一次）。"""
    counts = []
    for n in (3, 30):
        p = tmp_path / f"q{n}.db"
        db.init_db(p)
        c = db.get_connection(p)
        monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: (True, None))
        for i in range(n):
            _seed(c, f"Q{i}", f"10.99.88.{i + 1}", WIN_OS, {"asset_name": "vCenter"})
        c.execute("UPDATE hardware SET collect_ok = 1")
        c.commit()
        cd.run_dispatch(c, ",".join(f"10.99.88.{i + 1}" for i in range(n)), prober=lambda _ip: [22],
                        ttl_prober=lambda _ip: None, gap_seconds=0)
        _clear()
        k = [0]
        c.set_trace_callback(lambda _s: k.__setitem__(0, k[0] + 1))
        cd.latest_run(c)
        c.set_trace_callback(None)
        counts.append(k[0])
        c.close()
    assert counts[0] == counts[1], counts


# ====================== B：字樣收窄 ======================

DEVICE_NAMES = ["vCenter", "vCenter Server 7.0", "VCSA", "VROPS", "ESXi", "ESXi 主機", "ESXi Host Client",
                "舊 vCenter", "vRealize Operations", "NSX Manager", "vCenter-PRD"]
MENTIONS = ["vCenter 報表（RVTools）", "備份 vCenter 設定", "受 vCenter 管理的 VM", "vROps 收集代理", "備份 VMware 環境",
            "VMware Horizon", "OCP on vSphere", "Template_Windows2019_vSphere7.0_xxxx"]


@pytest.mark.parametrize("field", ["asset_purpose", "asset_name"])
@pytest.mark.parametrize("text", DEVICE_NAMES)
def test_B_自由文字欄_整格是設備名稱或灰色_要擋(text, field):
    hit = oe.vmware_identity_hit({field: text})
    assert hit and hit[0] == {"asset_purpose": "用途", "asset_name": "資產名稱"}[field]


@pytest.mark.parametrize("field", ["asset_purpose", "asset_name"])
@pytest.mark.parametrize("text", MENTIONS)
def test_B_自由文字欄_句子裡提到_不擋(text, field):
    assert oe.vmware_identity_hit({field: text}) is None


@pytest.mark.parametrize("host,blocked", [
    ("esxi01", True), ("ESXI169-101", True), ("esxi-07", True), ("esxi_3", True), ("ESXi01.example.local", True),
    ("esxi-bak01", False), ("esxi-syslog", False), ("bak-esxi01", False), ("esxibak", False),
    ("vcenter01", True), ("ap-vcsa-02.example.local", True), ("prd-vrops01", True), ("VCENTER", True),
    ("ap01.vcenter.example.local", False), ("vsphere01", False), ("nsx-mgr01", False)])
def test_B_主機名(host, blocked):
    assert bool(oe.vmware_identity_hit({"hostname": host})) is blocked


@pytest.mark.parametrize("field", ["os", "os_cia", "device_model"])
def test_B_vsphere只看作業系統_CIA作業系統_機型(field):
    assert oe.vmware_identity_hit({field: "VMware vSphere 7.0"})[1] == "vsphere"
    for other in ("asset_purpose", "asset_name", "hostname"):
        assert oe.vmware_identity_hit({other: "vSphere"}) is None


@pytest.mark.parametrize("row", [
    {"os_cia": "VMware  ESX 4.1"},                  # 兩個空白：收成一個才比得到「vmware esx」
    {"asset_purpose": "NSX　 Manager"},             # 全形空白＋半形空白
    {"asset_name": "ｖＣｅｎｔｅｒ　伺服器"},       # 全形字
    {"device_model": "VMWARE VCENTER SERVER APPLIANCE"},
])
def test_B_正規化_全形轉半形_小寫_空白收成一個(row):
    assert oe.vmware_identity_hit(row) is not None


def test_B_依據寫的是真正命中的欄位與字樣(conn):
    row = _seed(conn, "R1", "10.99.89.1", LIN_OS, {"os_cia": "VMware vCenter 7"})
    got = oe.judge_for_asset(conn, row)
    assert "作業系統（CIA）" in got[2] and "vcenter" in got[2]


def test_B_設定檔與寫死的最低限度一致():
    cfg = json.loads((BACKEND / "vmware_identity_rules.json").read_text(encoding="utf-8"))
    b = oe._VMWARE_ID_BUILTIN
    assert [(r["match"], list(r["fields"]), list(r["words"])) for r in b["rules"]] == \
        [(r["match"], r["fields"], r["words"]) for r in cfg["rules"]]
    for k in ("prefixes", "suffixes", "mention_markers"):
        assert list(b["device_name"][k]) == cfg["device_name"][k]
    assert "vmware" not in {w for r in cfg["rules"] for w in r["words"]}
    assert "vi_sdk_server" not in cfg["fields"]


# ====================== C：開盤尖峰「應有 ESXi」維持改前口徑 ======================

def test_C_開盤尖峰應有ESXi_只看作業系統大類(conn):
    import opening_peak
    _seed(conn, "P1", "10.99.65.1", "VMware ESXi 7.0.3", {"hostname": "esxi101"})
    _seed(conn, "P2", "10.99.65.2", LIN_OS, {"hostname": "esxi102"})           # 字樣命中（主機名），大類是 Linux
    _seed(conn, "P3", "10.99.65.3", LIN_OS, {"hostname": "esxi103", "asset_name": "ESXi"})
    assert sorted(opening_peak.expected_hosts(conn, "esxi*")) == ["esxi101"]


# ====================== D：設定檔讀不到／格式錯 ======================

BROKEN = [None, "{壞掉", '{"fields": {"bogus": "x"}, "rules": []}', '{"rules": [{"match": "regex", "fields": ["os"], '
          '"words": ["x"]}]}', '{"rules": [{"match": "contains", "fields": ["os"], "words": []}]}']


def _broken(monkeypatch, tmp_path, content):
    p = tmp_path / "vmware_identity_rules.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_VMWARE_ID_PATH", p)


@pytest.mark.parametrize("content", BROKEN)
def test_D_設定檔壞掉_用寫死的最低限度照樣擋_不丟例外(conn, monkeypatch, tmp_path, content):
    _broken(monkeypatch, tmp_path, content)
    for text in DEVICE_NAMES:
        assert oe.vmware_identity_hit({"asset_purpose": text}), text
        assert oe.vmware_identity_hit({"asset_name": text}), text
    for text in MENTIONS:
        assert oe.vmware_identity_hit({"asset_purpose": text}) is None, text
    for host in ("esxi01", "vcenter01", "x-vcsa-01", "vrops9"):
        assert oe.vmware_identity_hit({"hostname": host}), host
    assert oe.vmware_identity_hit({"hostname": "esxi-bak01"}) is None
    for field in ("os", "os_cia", "device_model"):
        assert oe.vmware_identity_hit({field: "VMware vSphere 7"})
    assert oe.vmware_identity_rules_error()
    row = _seed(conn, "D1", "10.99.63.1", WIN_OS, {"asset_name": "vCenter"})
    normal = _seed(conn, "D2", "10.99.63.2", LIN_OS)
    assert cd._judge_or_block(conn, row, "10.99.63.1", set())[0] == "esxi"
    assert cd._judge_or_block(conn, normal, "10.99.63.2", set()) is None       # 一般主機不整頁歸 ESXi
    assert oe.vmware_connect_refusal(conn, "D1")[0] == "vmware"


def test_D_設定檔壞掉_唯讀頁不500_日誌只記一次_verify出紅(conn, monkeypatch, tmp_path, caplog):
    _broken(monkeypatch, tmp_path, None)
    _seed(conn, "D1", "10.99.63.1", WIN_OS, {"asset_name": "vCenter"})
    _seed(conn, "D2", "10.99.63.2", LIN_OS)
    monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: (True, None))
    with caplog.at_level(logging.ERROR, logger="onboard_eligibility"):
        cd.run_dispatch(conn, "10.99.63.1,10.99.63.2", prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                        gap_seconds=0)
        _clear()
        tabs = {r["ip"]: r["tab"] for r in cd.latest_run(conn)["results"]}
        import pipeline
        _clear()
        blocks = {i.get("asset_serial"): i.get("onboard_block") for i in pipeline.summarize(conn)["items"]}
        _clear()
        assert manage_state.summarize(conn)
    assert tabs["10.99.63.1"] == cd.TAB_ESXI and tabs["10.99.63.2"] != cd.TAB_ESXI
    assert blocks["D1"] and blocks["D1"]["kind"] == "esxi"      # 不會因設定檔壞掉顯示成「可納管」
    assert blocks["D2"] is None
    assert sum("vmware_identity_rules.json" in r.getMessage() for r in caplog.records) == 1
    import verify_numbers
    bad = [r for r in verify_numbers.check_vmware_identity(conn) if not r["ok"]]
    assert bad and "設定檔" in bad[0]["name"]


def test_D_設定檔只能讓判定更嚴_少字不放寬_多提及字樣不放寬(conn, monkeypatch, tmp_path):
    cfg = json.loads((BACKEND / "vmware_identity_rules.json").read_text(encoding="utf-8"))
    cfg["rules"] = [{"match": "contains", "fields": ["os"], "words": ["vcenter"]}]          # 少了大部分規則
    cfg["device_name"]["mention_markers"] = cfg["device_name"]["mention_markers"] + ["主機", "server"]
    _broken(monkeypatch, tmp_path, json.dumps(cfg, ensure_ascii=False))
    assert oe.vmware_identity_rules_error() is None
    assert oe.vmware_identity_hit({"hostname": "esxi01"})
    assert oe.vmware_identity_hit({"asset_purpose": "ESXi 主機"})
    assert oe.vmware_identity_hit({"asset_name": "vCenter Server 主機 X"})                # 灰色：多加的提及字樣不算
    # 設定檔加一條：照加
    cfg["rules"].append({"match": "contains", "fields": ["asset_purpose"], "words": ["vxrail manager"]})
    _broken(monkeypatch, tmp_path, json.dumps(cfg, ensure_ascii=False))
    assert oe.vmware_identity_hit({"asset_purpose": "某某 VxRail Manager 叢集"})


# ====================== E：分派用的登記列撈齊判定會看的欄 ======================

def test_E_分派登記列與兩個入口找登記都撈判定會看的欄(conn):
    _seed(conn, "E1", "10.99.90.1", LIN_OS, {"hostname": "hsrv90", "asset_name": "vCenter", "os_cia": "x"})
    for row in (cd._known_asset(conn, "10.99.90.1"), win_onboard._asset_for_ip(conn, "10.99.90.1"),
                oe.assets_for_target(conn, None, "hsrv90")[0]):
        assert {"os_cia", "asset_name", "asset_purpose", "device_model", "hostname", "os"} <= set(row), row


def test_E_用主機名找登記的入口_資產名稱與CIA作業系統都看得到(conn):
    _seed(conn, "E2", "10.99.90.2", LIN_OS, {"hostname": "hsrv91", "asset_name": "vCenter"})
    _seed(conn, "E3", "10.99.90.3", LIN_OS, {"hostname": "hsrv92", "os_cia": "VMware vCenter 7"})
    for host in ("hsrv91", "hsrv92"):
        why = oe.platform_refusal(conn, None, host, "linux")
        assert why == "VMware 平台（ESXi／vCenter）——不登入、不納管", (host, why)


def test_E_Windows納管入口找登記_判定用的就是撈到的那列(conn):
    """platform_refusal 用 _asset_for_ip 撈到的列直接判（第一句就是 VMware 平台），不靠同位址補撈。"""
    _seed(conn, "E4", "10.99.90.4", WIN_OS, {"asset_name": "vCenter"})
    assert oe.platform_refusal(conn, "10.99.90.4", "10.99.90.4", "windows") == \
        "VMware 平台（ESXi／vCenter）——不登入、不納管"


def test_E_6點1原因寫真正命中的欄位_不是曾登記為VMware(conn, monkeypatch):
    _seed(conn, "E5", "10.99.90.5", LIN_OS, {"os_cia": "VMware ESXi 6.7"})
    monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: (True, None))
    out = cd.run_dispatch(conn, "10.99.90.5", prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    msg = out["results"][0]["message"]
    assert "作業系統（CIA）" in msg and cd.VMWARE_HISTORY_WHY not in msg


# ====================== F：補守門 ======================

def test_F_判斷SSH已納管出錯_不改歸(conn, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("壞了")
    monkeypatch.setattr(cd, "_ssh_onboarded", boom)
    assert cd.win_reroute_ssh_onboarded(conn, "10.99.91.1") is True
    _seed(conn, "F1", "10.99.91.1", WIN_OS)
    conn.execute("UPDATE hardware SET collect_ok = 1")
    conn.commit()
    row = {"ip": "10.99.91.1", "asset_serial": "F1", "route": cd.ROUTE_SSH, "status": cd.STATUS_NEEDS_CREDENTIAL,
           "open_ports": "22", "message": "原本"}
    assert cd.apply_win_reroute(conn, [row]) == 0
    assert row["route"] == cd.ROUTE_SSH and row["status"] == cd.STATUS_NEEDS_CREDENTIAL


def test_F_後端每個is_vmware_platform呼叫點都給conn():
    """沒給 conn＝看不到已納管、字樣命中一律算——已納管的主機會被多擋（改到它的行為）。"""
    import re

    bad = []
    for p in BACKEND.rglob("*.py"):
        src = p.read_text(encoding="utf-8")
        for m in re.finditer(r"\bis_vmware_platform\(([^()]*(?:\([^()]*\)[^()]*)*)\)", src):
            line = src.count("\n", 0, m.start()) + 1
            head = src[max(0, m.start() - 4):m.start()]
            if head.endswith("def "):
                continue
            if "," not in m.group(1):
                bad.append(f"{p.name}:{line}")
    assert not bad, bad
