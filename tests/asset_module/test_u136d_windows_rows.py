"""W-FIX-U136d（D3）：Windows 那套的納管稽核列（platform=windows）只認「關卡自己寫的 VMware 拒絕句」——固定開頭／整句格式，
不是任意位置出現 vmware／esxi／vcenter／vcsa／vmkernel 字樣。

起因（第四次獨立審查 revG）：W-FIX-U136c（3dc48296）讓 Windows 列「訊息含那幾個字就永久算 VMware」，訊息裡帶到操作人帳號
（vcenter-admin）、主機名（ocp-esxi-w1）、機型（VxRail (VMware vSAN)、VMware tools）就誤中，而且沒有解除方式（主線完全不讀 Windows 列）。

Windows 列只有兩種寫入點會寫 refused（對照表 test_u136c_refusal_catalog.py 的 WRITE_SITES）：
  · win_onboard.onboard_one → refusal(platform='windows') 的回傳（VM_PLATFORM、VM_WIN_BLOCK、VM_AUDIT_HISTORY、VM_DISPATCH、
    VM_OVERRIDE_ESXI 這幾句是 VMware）
  · /api/onboard 帶 platform=windows（_login_gate／_platform_refusal 的 VM_LOGIN、VM_PLATFORM…；引擎結果 VM_ENGINE、VM_VCSA）
這張表裡判定為 VMware 的每一種格式，寫在 Windows 列都要算；其餘（含碰巧帶到那幾個字的）不算。非 Windows 列的判法不動。
全部假資料、假位址 10.99.x；只讀寫暫存庫，不連線。
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "d3.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _vm_formats():
    """關卡（與引擎）真的會寫進 Windows 列的 VMware 拒絕句——用程式裡的常數組（常數改了跟著改）。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    nok = cd.NOT_ONBOARDABLE_TEXT
    esxi = cd.TAB_LABEL[cd.TAB_ESXI]
    return {
        "VM_ENGINE": [eng.ESXI_REFUSED_MESSAGE, eng.vmware_refusal("esxi"),
                      f"{eng.ESXI_REFUSED_MESSAGE}｜資產登記作業系統：VMware ESXi 7"],
        "VM_VCSA": [eng.VCSA_REFUSED_MESSAGE, eng.vmware_refusal("vcsa")],
        "VM_LOGIN": ["VMware 設備不可納管，沒有登入：依據：vCenter 名單", "VMware 設備不可納管，沒有登入：x"],
        "VM_PLATFORM": [f"VMware 平台（ESXi／vCenter）——{nok}；不登入、不納管",
                        "VMware 平台（ESXi／vCenter）——不登入、不納管",
                        "VMware 平台（ESXi／vCenter）——不登入、不納管。同一格的 esxi01 在 vCenter 名單上"],
        "VM_WIN_BLOCK": [f"VMware（vCenter 名單）——{nok}；不登入、不納管", f"VMware（）——{nok}；不登入、不納管",
                         f"VMware（依據：主機名稱 a（b））——{nok}；不登入、不納管"],
        "VM_DISPATCH": [f"2-1 收集判定這台是 VMware——{nok}；不登入、不納管"],
        "VM_AUDIT_HISTORY": [oe.audit_vmware_why({"created_at": "2026-12-01 00:00:00"}), oe.audit_vmware_why({})],
        "VM_OVERRIDE_ESXI": [f"人工指定為「{esxi}」——{nok}，不走 Windows 納管（a 於 b）",
                             f"人工指定為「{esxi}」——{nok}，不走 Linux／AIX 納管（a 於 b）"],
    }


#: revG 報告裡誤中的例子＋同類（Windows 列不算；寫在 linux 列照舊規則——不動）
FALSE_HITS = [
    "人工指定為「網路設備」——另有納管方式，不走 Windows 納管（vcenter-admin 於 2026-12-01）",
    "OpenShift 節點不納管，請到叢集頁看——另有納管方式，不走 Windows 納管。依據：主機名稱 ocp-esxi-w1 有 OCP 字樣",
    "儲存設備——另有納管方式，不走 Windows 納管。依據：機型 VxRail (VMware vSAN)",
    "網路設備——另有納管方式，不走 Windows 納管。依據：VMware tools",
    "2-1 收集判定為另有納管方式（storage）——不走 Windows 納管（vcsa-backup01）",
    "疑似設備・待確認：資產登記 S1 的「作業系統」寫「VMware Photon OS (64-bit)」（泛稱「Other Linux」）——作業系統只有虛擬平台填的泛稱類型、"
    "沒有實測——先確認是不是設備；不登入、不建帳號、不納管——不納管，不走 Windows 納管",
    "uname: VMkernel detected",
    "VMware 設備不可納管",
    "某個原因；VMware 設備不可納管，沒有登入：x",
    "其他原因（ESXi 不可納管，請改由 vCenter／RVTools 取得）",
    f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）",
    "Windows 納管：登入失敗（帳號 vcenter-admin）",
]


def _all_vm():
    return [(k, m) for k, ms in _vm_formats().items() for m in ms]


@pytest.mark.parametrize("fmt,msg", _all_vm(), ids=[f"{k}-{i}" for i, (k, _m) in enumerate(_all_vm())])
def test_gate_vmware_formats_count_on_windows_rows(conn, fmt, msg):
    for st in ("refused", "refused_auto"):
        assert oe.windows_row_is_vmware(st, msg) is True, (fmt, st, msg)
    assert oe.windows_row_is_vmware("execute", msg) is False
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) VALUES ('10.99.190.1', 'windows', "
                 "'winrm', 0, 'refused', ?)", (msg,))
    conn.commit()
    assert oe.audit_vmware(conn, "10.99.190.1"), (fmt, msg)
    # 成功列不算
    assert not oe.audit_vmware_map(conn, ["10.99.190.2"])


@pytest.mark.parametrize("msg", FALSE_HITS)
def test_false_hits_not_vmware_on_windows_rows(conn, msg):
    for st in ("refused", "refused_auto"):
        assert oe.windows_row_is_vmware(st, msg) is False, (st, msg)
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) VALUES ('10.99.190.3', 'Windows', "
                 "'winrm', 0, 'refused', ?)", (msg,))
    conn.commit()
    assert oe.audit_vmware(conn, "10.99.190.3") is None, msg


def test_format_table_error_is_fail_closed(monkeypatch):
    """格式表組不出來（import／常數出錯）＝判不出來：Windows 的拒絕列當 VMware（關卡寧可多擋）；非拒絕階段照舊不算。"""
    def boom():
        raise RuntimeError("test: constants unavailable")
    monkeypatch.setattr(oe, "_windows_vmware_heads", boom)
    assert oe.windows_row_is_vmware("refused", "儲存設備——另有納管方式，不走 Windows 納管") is True
    assert oe.windows_row_is_vmware("execute", "VMware 平台（ESXi／vCenter）——") is False
    assert oe.windows_row_is_vmware("refused", oe.AUDIT_READ_ERROR_WHY) is False


def test_unknown_sentences_still_not_vmware_on_windows_rows():
    for why in (oe.AUDIT_READ_ERROR_WHY, oe.PTR_UNKNOWN_WHY, oe.CELL_TOO_MANY_WHY):
        for m in (why, f"沒有登入：{why}", f"VMware 設備不可納管，沒有登入：{why}"):
            assert oe.windows_row_is_vmware("refused", m) is False, m


@pytest.mark.parametrize("msg", FALSE_HITS)
def test_non_windows_rows_unchanged(msg):
    """非 Windows 列照舊（audit_row_is_vmware 不動）：同一句寫在 linux 列的判定跟 W-FIX-U136c 一樣。"""
    low = oe._drop_dns_probe_name(msg).lower()
    has_word = any(w in low for w in oe._AUDIT_VMWARE_WORDS)
    got = oe.audit_row_is_vmware("refused", msg, "linux", 0)
    if has_word and not oe.is_vmware_unknown_text(msg):
        assert got is True, msg
    assert oe.audit_row_is_vmware("refused", msg, "esxi", 0) is True          # platform 欄是 VMware 類一律算（不動）


def test_real_windows_writer_vmware_formats_read_back(conn, monkeypatch):
    """真的寫入路徑（win_onboard.onboard_one 擋下時寫 refused、platform=windows）：關卡每一句 VMware 拒絕讀回都算；
    關卡的非 VMware 拒絕（帶到那幾個字）讀回不算。"""
    import win_onboard
    vm = [m for k in ("VM_PLATFORM", "VM_WIN_BLOCK", "VM_AUDIT_HISTORY", "VM_DISPATCH", "VM_OVERRIDE_ESXI")
          for m in _vm_formats()[k]]
    for i, why in enumerate(vm + FALSE_HITS[:6]):
        ip = f"10.99.191.{i + 1}"
        monkeypatch.setattr(win_onboard, "refusal", lambda *a, _w=why, **k: _w)
        out = win_onboard.onboard_one(conn, ip, by="tester")
        assert out["stage"] == "refused" and out["message"] == why
        row = conn.execute("SELECT platform, stage FROM onboard_audit WHERE target_ip = ?", (ip,)).fetchone()
        assert tuple(row) == ("windows", "refused")
        assert bool(oe.audit_vmware(conn, ip)) is (why in vm), why


def test_every_windows_gate_vmware_return_is_listed():
    """win_onboard.refusal 每一個 VMware 拒絕寫法（對照表 REASON_RETURNS 標成 VM_*）都在 _vm_formats 裡有格式——
    關卡新增一句 VMware 拒絕卻沒進 Windows 列的格式，這支紅。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_u136c_refusal_catalog as cat
    win_vm_ids = {i for ids in cat.REASON_RETURNS[("win_onboard.py", "refusal")].values() for i in ids
                  if i and str(i).startswith("VM_")}
    gate_vm_ids = {fid for k, rets in cat.REASON_RETURNS.items() if k[0] == "onboard_eligibility.py"
                   for fids in rets.values() for fid in fids if fid and str(fid).startswith("VM_")}
    want = win_vm_ids | gate_vm_ids | {"VM_ENGINE", "VM_VCSA"}
    assert want <= set(_vm_formats()), want - set(_vm_formats())
    # 對照表的 VMware 格式（FORMATS 裡 verdict＝VMware 的）每一種都有
    assert {f["id"] for f in cat.FORMATS if f["verdict"] == cat.VM} == set(_vm_formats())
