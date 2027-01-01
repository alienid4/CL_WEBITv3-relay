"""W-U131-FIX（天條）：登記成 Windows／Linux 的 vCenter（作業系統欄判不出 VMware）也要擋。

審查者造了四種：用途「VMware vCenter Server」、資產名稱「vCenter」、機型「VMware vCenter Server Appliance」、
主機名「vcenter01」——作業系統欄寫 Windows，改前 6.1 歸 WinRM 待納管、Windows 納管 refusal 回 None（不擋）。

改法：共用判定 onboard_eligibility.is_vmware_platform（judge_for_asset、platform_refusal、win_onboard.refusal、
collect_dispatch._vmware_history、vmware_cell_reason 都經過它）多看「登記身分欄位的 VMware 管理設備字樣」
（vmware_identity_rules.json），judge_for_asset 另外把字樣命中放在所有非 VMware 結論之前（寧可多擋）。
每個入口各測一次正例；反例（跑在 VMware 上的客體 VM、模糊用途）不可被誤擋。
"""
import json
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

REAL_SSH_GATE = True

IP = "10.99.52.1"
WIN_OS = "Windows Server 2016 Standard"
LIN_OS = "Red Hat Enterprise Linux 8.10"

#: 正例：作業系統欄寫一般伺服器，但其他身分欄位寫明是 VMware 管理設備（審查者的四種＋ESXi／vSphere／VCSA 各欄位）
POSITIVE = [
    pytest.param({"asset_purpose": "VMware vCenter Server"}, "用途", id="用途vCenter"),
    pytest.param({"asset_name": "vCenter"}, "資產名稱", id="資產名稱vCenter"),
    pytest.param({"device_model": "VMware vCenter Server Appliance"}, "機型", id="機型VCSA"),
    pytest.param({"hostname": "vcenter01"}, "主機名", id="主機名vcenter01"),
    pytest.param({"hostname": "VCSA-02.example.local"}, "主機名", id="主機名VCSA大寫"),
    # W-U131-FIX2：vsphere 只看作業系統、CIA 作業系統、機型三欄（用途「vSphere 管理主機」不再算，見 test_u131_identity_fix2）
    pytest.param({"device_model": "VMware vSphere Host"}, "機型", id="機型vSphere"),
    pytest.param({"asset_name": "ESXi 管理"}, "資產名稱", id="資產名稱ESXi"),
    pytest.param({"device_model": "ESXi Host"}, "機型", id="機型ESXi"),
    pytest.param({"os_cia": "VMware vCenter 7"}, "作業系統（CIA）", id="CIA作業系統vCenter"),
    pytest.param({"asset_purpose": "ｖＣｅｎｔｅｒ　伺服器"}, "用途", id="全形字"),
]

#: 反例：跑在 VMware 上的一般客體 VM、主機名剛好含 vm、用途只提到 VMware 廠牌、受 vCenter 管理的 VM
NEGATIVE = [
    pytest.param({"device_model": "VMware Virtual Platform"}, id="機型VMwareVirtualPlatform"),
    pytest.param({"device_model": "VMware7,1"}, id="機型VMware7,1"),
    pytest.param({"device_model": "VMware20,1"}, id="機型VMware20,1"),
    pytest.param({"hostname": "vmweb01"}, id="主機名含vm"),
    pytest.param({"hostname": "srv-vm-ap01"}, id="主機名含-vm-"),
    pytest.param({"asset_purpose": "備份 VMware 環境的伺服器"}, id="用途只提VMware廠牌"),
    pytest.param({"asset_purpose": "VMware Horizon 連線伺服器"}, id="用途Horizon"),
    pytest.param({"vi_sdk_server": "vcenter01.example.local"}, id="受vCenter管理的VM"),
    pytest.param({"asset_name": "VM 範本"}, id="資產名稱VM"),
]


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _seed(conn, extra, os_=WIN_OS, ip=IP, serial="VC-1"):
    extra = dict(extra)
    host = extra.pop("hostname", "hsrv01")
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, hostname=host,
                       environment="測試", asset_status="使用中", **extra)
    conn.commit()
    return dict(conn.execute("SELECT * FROM hardware WHERE asset_serial=?", (serial,)).fetchone())


# ---------- 判定本身 ----------

@pytest.mark.parametrize("extra,label", POSITIVE)
def test_共用判定_身分欄位有VMware管理設備字樣就是VMware(conn, extra, label):
    row = _seed(conn, extra)
    hit = oe.vmware_identity_hit(row)
    assert hit and hit[0] == label
    assert oe.is_vmware_platform(row)
    got = oe.judge_for_asset(conn, row)
    assert got[0] == "esxi" and label in got[2] and "VMware" in got[2]


@pytest.mark.parametrize("extra", NEGATIVE)
@pytest.mark.parametrize("os_", [WIN_OS, LIN_OS, "Microsoft Windows Server 2019 (64-bit)",
                                 "Red Hat Enterprise Linux 8 (64-bit)"])
def test_客體VM與模糊用途_不誤擋(conn, extra, os_):
    row = _seed(conn, extra, os_=os_)
    assert oe.vmware_identity_hit(row) is None
    assert not oe.is_vmware_platform(row)
    assert oe.judge_for_asset(conn, row) is None


def test_作業系統欄寫VMware類型字串的_改前就判成VMware_改後照擋(conn):
    """這個字串改前就被 classify_os 的 ESXI_OS（esxi|vmware）判成 VMware——只准多擋，不放寬（交回已列給主管決定）。"""
    row = _seed(conn, {}, os_="VMware 類型：Windows Server 2019 (64-bit)")
    assert oe.classify_os(row["os"])[0] == "esxi"
    assert oe.judge_for_asset(conn, row)[0] == "esxi"


def test_字樣命中優先於其他非VMware結論(conn):
    """作業系統欄是儲存設備／認不出的設備、用途寫 vCenter：一律判 VMware（天條優先，寧可多擋）。"""
    for i, os_ in enumerate(("儲存設備", "SomethingOS", "CoreOS")):
        row = _seed(conn, {"asset_purpose": "vCenter"}, os_=os_, ip=f"10.99.52.{10 + i}", serial=f"S-{i}")
        assert oe.judge_for_asset(conn, row)[0] == "esxi"


def test_字樣清單在設定檔_不分大小寫(conn):
    cfg = json.loads((BACKEND / "vmware_identity_rules.json").read_text(encoding="utf-8"))
    words = {w.lower() for r in cfg["rules"] for w in r["words"]}
    for w in ("vcenter", "vcsa", "vsphere", "esxi"):
        assert w in words
    fields = {f for r in cfg["rules"] for f in r["fields"]}
    assert fields >= {"os", "os_cia", "asset_purpose", "asset_name", "device_model", "hostname"}
    assert "vi_sdk_server" not in cfg["fields"]           # 每台 VM 都有「受哪台 vCenter 管」——看它會擋掉全部 VM
    assert "vmware" not in words                          # 只寫廠牌的會擋到客體 VM（機型 VMware Virtual Platform）


@pytest.mark.parametrize("content", [None, "{壞掉", '{"fields": {"os": "作業系統"}, "rules": []}',
                                     '{"fields": {"bogus": "x"}, "rules": []}'])
def test_設定檔壞掉_用程式內最低限度照樣擋_不往外丟(conn, monkeypatch, tmp_path, content):
    """W-U131-FIX2：以前讀不到就丟例外（唯讀頁 500、整頁歸 ESXi）；改成用寫死的最低限度繼續判（照樣擋）。"""
    row = _seed(conn, {"asset_name": "vCenter"})
    normal = _seed(conn, {}, ip="10.99.52.99", serial="OK-1")
    p = tmp_path / "vmware_identity_rules.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERROR", None)       # 錯誤原因也要還原，不然留給後面的測試（verify 會紅）
    monkeypatch.setattr(oe, "_VMWARE_ID_PATH", p)
    assert oe.vmware_identity_hit(row)
    assert oe.vmware_identity_hit(normal) is None
    assert oe.vmware_identity_rules_error()
    assert cd._judge_or_block(conn, row, IP, set())[0] == "esxi"
    assert cd._judge_or_block(conn, normal, "10.99.52.99", set()) is None
    assert oe.vmware_connect_refusal(conn, "VC-1")[0] == "vmware"
    monkeypatch.setattr(oe, "_VMWARE_ID", None)


# ---------- 每個入口 ----------

@pytest.mark.parametrize("extra,label", POSITIVE[:4])
def test_入口_SSH納管單台與批次登入前(conn, extra, label):
    _seed(conn, extra)
    _ips, why = oe.login_targets(conn, IP)
    assert why and "VMware" in why
    assert oe.platform_refusal(conn, IP, IP, "linux")


@pytest.mark.parametrize("extra,label", POSITIVE[:4])
def test_入口_Windows納管(conn, extra, label):
    _seed(conn, extra)
    why = win_onboard.refusal(conn, IP, {"asset_serial": "VC-1"})
    assert why and "VMware" in why
    assert oe.platform_refusal(conn, IP, IP, "windows")


@pytest.mark.parametrize("extra,label", POSITIVE[:4])
def test_入口_每週收集與各收集器(conn, extra, label):
    # W-U131-FIX2：還沒納管的才照字樣擋（已納管的維持改前行為，見 test_u131_identity_fix2）
    row = _seed(conn, extra, os_=LIN_OS)
    kept, vm = manage_state.drop_vmware_targets(conn, [dict(row)])
    assert not kept and vm
    assert oe.vmware_connect_refusal(conn, "VC-1")[0] == "vmware"
    assert not cd._ssh_onboarded(conn, IP, row)           # 收集帳號試登入的放行條件也不成立


@pytest.mark.parametrize("extra,label", POSITIVE[:4])
def test_入口_6點1頁簽歸類_收集當下與讀取(conn, extra, label, monkeypatch):
    _seed(conn, extra)
    called = []
    monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: called.append(a) or (True, None))
    out = cd.run_dispatch(conn, IP, prober=lambda _ip: [22, 443, 5985], ttl_prober=lambda _ip: None, gap_seconds=0)
    r = out["results"][0]
    assert called == []
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi"
    from fleet_cache import clear
    clear()
    row = next(x for x in cd.latest_run(conn)["results"] if x["ip"] == IP)
    assert row["tab"] == cd.TAB_ESXI


def test_入口_舊一輪存成待納管_讀取時也歸ESXi(conn):
    """改版前跑的那一輪（當時判不出）存成 SSH 待佈身分／WinRM 待納管：讀取時依現在的登記重判成 VMware。"""
    _seed(conn, {"asset_purpose": "VMware vCenter Server"})
    run = conn.execute("INSERT INTO collect_dispatch_run (trigger, status) VALUES ('manual','ok')").lastrowid
    for route, st in ((cd.ROUTE_WINRM, cd.STATUS_WIN_PENDING),):
        conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, "
                     "message) VALUES (?,?,1,'22,443,5985',?,?,1,'舊')", (run, IP, route, st))
    conn.commit()
    from fleet_cache import clear
    clear()
    row = next(x for x in cd.latest_run(conn)["results"] if x["ip"] == IP)
    assert row["tab"] == cd.TAB_ESXI and row["status"] == cd.STATUS_NOT_ONBOARDABLE


@pytest.mark.parametrize("extra", NEGATIVE[:4])
def test_反例_各入口不誤擋(conn, extra, monkeypatch):
    row = _seed(conn, extra, os_=LIN_OS)
    _ips, why = oe.login_targets(conn, IP)
    assert why is None
    assert oe.platform_refusal(conn, IP, IP, "linux") is None
    assert oe.vmware_connect_refusal(conn, "VC-1") is None
    kept, vm = manage_state.drop_vmware_targets(conn, [row])
    assert kept and not vm


def test_反例_Windows客體VM_Windows納管不擋(conn):
    _seed(conn, {"device_model": "VMware7,1", "vi_sdk_server": "vcenter01.example.local"},
          os_="Microsoft Windows Server 2019 (64-bit)")
    assert win_onboard.refusal(conn, IP, {"asset_serial": "VC-1"}) is None


def test_入口表_每個VMware共用判定都經過字樣判定():
    """入口表守門（test_vmware_gate_coverage 已用靜態分析釘住「每個連線入口都經過 GATES」）：
    這裡再釘「GATES 的每一支往下都會呼叫到 is_vmware_platform／judge_for_asset」——缺一支（改成自己比對）就紅。"""
    import ast

    src = (BACKEND / "onboard_eligibility.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    def calls(fn):
        return {c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", None)
                for c in ast.walk(fns[fn]) if isinstance(c, ast.Call)}

    def reaches(fn, target, seen=None):
        seen = seen or set()
        if fn in seen or fn not in fns:
            return False
        seen.add(fn)
        cs = calls(fn)
        return target in cs or any(reaches(c, target, seen) for c in cs if c in fns)

    # W-U131-FIX2：擋不擋走 vmware_identity_effective（字樣命中且還沒納管），它再呼叫 vmware_identity_hit
    assert "vmware_identity_effective" in calls("is_vmware_platform")
    assert "vmware_identity_effective" in calls("judge_for_asset")
    assert "vmware_identity_hit" in calls("vmware_identity_effective")
    for gate in ("vmware_targets", "login_targets", "login_target_refusal", "platform_refusal",
                 "vmware_connect_refusal", "vmware_cell_reason"):
        assert reaches(gate, "is_vmware_platform"), gate
    # collect_dispatch 的兩支（收集分派、VMware 歷史）與 manage_state 的兩支
    cd_src = (BACKEND / "collect_dispatch.py").read_text(encoding="utf-8")
    assert "oe.judge_for_asset(" in cd_src.split("def _judge_or_block", 1)[1].split("\ndef ", 1)[0]
    assert "oe.is_vmware_platform(r, conn)" in cd_src.split("def _vmware_history", 1)[1].split("\ndef ", 1)[0]
    ms_src = (BACKEND / "manage_state.py").read_text(encoding="utf-8")
    assert "vmware_targets(" in ms_src.split("def drop_vmware_targets", 1)[1].split("\ndef ", 1)[0]
    wo_src = (BACKEND / "win_onboard.py").read_text(encoding="utf-8")
    body = wo_src.split("def refusal(", 1)[1].split("\ndef ", 1)[0]
    assert "oe.is_vmware_platform(full, conn)" in body and "oe.block_for_asset(" in body


def test_只看作業系統大類的那支_只准影響範圍顯示用():
    """vmware_platform_by_os_class 不看身分欄位字樣（會少擋）——只准顯示用與口徑維持改前的地方用；
    擋連線／擋納管的地方用了就紅。"""
    import re

    users = {}
    for p in BACKEND.rglob("*.py"):
        n = len(re.findall(r"\bvmware_platform_by_os_class\(", p.read_text(encoding="utf-8")))
        if n:
            users[p.name] = n
    # onboard_eligibility：定義、is_vmware_platform、row_vmware_signal（OCP 改判口徑，W-U131-FIX2）、
    # vmware_identity_onboarded（唯讀清單排除大類本來就是 VMware 的）；blast_radius：esxi_role_node；
    # opening_peak：expected_hosts（「應有 ESXi」維持改前口徑，W-U131-FIX2）
    assert users == {"onboard_eligibility.py": 4, "blast_radius.py": 1, "opening_peak.py": 1}, users