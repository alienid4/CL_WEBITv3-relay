"""W-FIX-U136c（N2）：全後端「寫進納管稽核、stage＝refused／refused_auto」的地方與訊息格式對照表＋守門。

起因（第三次獨立審查 N2）：關卡自己的非 VMware 拒絕（豁免、退役／報廢、批次包一層的）寫成 refused 之後，讀回時認不得、
照「認不得的當 VMware」被永久當成 VMware。一句一句補擋不完，所以：

  (1) 訊息格式對照表 FORMATS：每一種格式 → 預期判定（VMware／非 VMware／判不出來），用真的判定函式
      （audit_row_is_vmware、audit_vmware_map）逐格驗；批次「失敗：…｜這次選了不佈 root 收集金鑰」、排程「同一筆登記的…」
      兩種包裝也一起驗。VMware 字樣永遠先判（順序不可動）。
  (2) 守門（AST 掃原始碼）：
        · WRITE_SITES：後端每一個寫 onboard_audit 的呼叫點（檔案、函式、stage 寫法、訊息寫法）都要登記、對到格式；
        · REASON_RETURNS：產生拒絕原因的函式（login_targets、_login_address、platform_refusal、win_onboard.refusal、
          疑似設備、退役、audit_vmware_why、引擎 vmware_refusal…）每一個 return 寫法都要登記、對到格式；
        · MESSAGE_ASSIGNS：寫稽核的函式裡餵給訊息的變數，每一個賦值寫法都要登記。
      新增寫入點、新增或改寫一句拒絕原因 → 沒登記就紅（要先想清楚它該判成什麼，再登記）。
  擋不住的：訊息由**資料**組成的部分（例如資產登記的文字、主機名稱、vCenter 名稱）——那是格式裡的變數，判定靠固定字樣；
  呼叫端用別的名字的變數轉一手才寫進稽核（掃描只認登記過的寫入函式名稱；新的寫入函式名稱由 test_write_sites_registered
  的 INSERT 掃描兜住——任何含「INSERT INTO onboard_audit」的 execute 都會被掃到）。
全部只讀原始碼與假字串；不連線、不開資料庫（格式驗證用 :memory:）。
"""
import ast
import re
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

VM, NOT_VM, UNKNOWN = "VMware", "非VMware", "判不出來"


def _mods():
    import appliance_suspect as aps
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_engine as eng
    import win_onboard as win
    return oe, eng, aps, win, cd


# ───────────────────────── (1) 訊息格式對照表 ─────────────────────────
# id、預期判定、分類用的樣式（readonly_crosstab 用來把資料庫裡的訊息歸類；依序比對，第一個中的算）、範例產生器。
# 樣式只看固定字樣，不含任何真實名稱；範例用程式裡的常數組出來（常數改了範例跟著改）。

def _suspect(aps):
    return aps.reason_text({"asset_serial": "S1"}, ("作業系統", "appliance", "Appliance 64-bit"))


def _ex_vm_engine(oe, eng, aps, win, cd):
    return [eng.ESXI_REFUSED_MESSAGE, eng.vmware_refusal("esxi"), f"{eng.ESXI_REFUSED_MESSAGE}｜{eng.ROOT_KEY_OPT_OUT_NOTE}",
            f"{eng.ESXI_REFUSED_MESSAGE}｜資產登記作業系統：VMware ESXi 7"]


FORMATS = [
    # ── 判不出來（先判；VMware 字樣在這幾句裡也不算）──
    {"id": "UNK_CELL", "verdict": UNKNOWN, "pattern": None, "const": "CELL_TOO_MANY_WHY",
     "ex": lambda oe, *_: [f"沒有登入：{oe.CELL_TOO_MANY_WHY}", oe.CELL_TOO_MANY_WHY,
                           f"VMware 設備不可納管，沒有登入：{oe.CELL_TOO_MANY_WHY}"]},
    {"id": "UNK_JUDGE", "verdict": UNKNOWN, "pattern": None, "const": "JUDGE_ERROR_WHY",
     "ex": lambda oe, *_: [oe.JUDGE_ERROR_WHY]},
    {"id": "UNK_NO_TARGET", "verdict": UNKNOWN, "pattern": None, "const": "NO_TARGET_WHY",
     "ex": lambda oe, *_: [oe.NO_TARGET_WHY]},
    {"id": "UNK_AUDIT_READ", "verdict": UNKNOWN, "pattern": None, "const": "_AUDIT_READ_ERROR_CORE",
     "ex": lambda oe, *_: [oe.AUDIT_READ_ERROR_WHY, oe.audit_vmware_why({"error": True}),
                           "VMware 判定：讀取納管紀錄時出錯，無法確認是不是 VMware 設備——不登入、不納管"]},
    {"id": "UNK_PTR", "verdict": UNKNOWN, "pattern": None, "const": "PTR_UNKNOWN_WHY",
     "ex": lambda oe, *_: [oe.PTR_UNKNOWN_WHY, f"沒有登入：{oe.PTR_UNKNOWN_WHY}"]},
    # ── VMware ──
    {"id": "VM_ENGINE", "verdict": VM, "pattern": r"^ESXi 不可納管，請改由 vCenter", "ex": _ex_vm_engine},
    {"id": "VM_VCSA", "verdict": VM, "pattern": r"^VMware 設備（vCenter）不可納管",
     "ex": lambda oe, eng, *_: [eng.VCSA_REFUSED_MESSAGE, eng.vmware_refusal("vcsa")]},
    {"id": "VM_LOGIN", "verdict": VM, "pattern": r"^VMware 設備不可納管，沒有登入：",
     "ex": lambda *_: ["VMware 設備不可納管，沒有登入：依據：vCenter 名單", "VMware 設備不可納管，沒有登入：x"]},
    {"id": "VM_PLATFORM", "verdict": VM, "pattern": r"^VMware 平台（ESXi／vCenter）——",
     "ex": lambda oe, eng, aps, win, cd: ["VMware 平台（ESXi／vCenter）——不登入、不納管",
                                          "VMware 平台（ESXi／vCenter）——不登入、不納管。同一格的 esxi01 在 vCenter 名單上",
                                          f"VMware 平台（ESXi／vCenter）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管"]},
    {"id": "VM_WIN_BLOCK", "verdict": VM, "pattern": r"^VMware（.*）——",
     "ex": lambda oe, eng, aps, win, cd: [f"VMware（vCenter 名單）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管",
                                          f"VMware（）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管"]},
    {"id": "VM_DISPATCH", "verdict": VM, "pattern": r"^2-1 收集判定這台是 VMware——",
     "ex": lambda oe, eng, aps, win, cd: [f"2-1 收集判定這台是 VMware——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管"]},
    {"id": "VM_AUDIT_HISTORY", "verdict": VM, "pattern": r"^VMware——依據：此位址曾在納管時被判定為 VMware",
     "ex": lambda oe, *_: [oe.audit_vmware_why({"created_at": "2026-12-01 00:00:00"}), oe.audit_vmware_why({})]},
    {"id": "VM_OVERRIDE_ESXI", "verdict": VM, "pattern": r"^人工指定為「ESXi」",
     "ex": lambda oe, eng, aps, win, cd: [
         f"人工指定為「{cd.TAB_LABEL[cd.TAB_ESXI]}」——{cd.NOT_ONBOARDABLE_TEXT}，不走 {w}（a 於 b）"
         for w in ("Linux／AIX 納管", "Windows 納管")]},
    # ── 非 VMware（關卡、排程自己的不登入）──
    # DNS 那句只由排程整句直接寫（不會被批次／多 IP 包起來）；括號裡是 DNS 健康檢查用的名稱（不是這台的證據），
    # 只有「整句完全是這個格式」才不看括號——包起來或接了尾巴就照字樣判（寧可多擋），所以不驗包裝
    {"id": "NV_DNS", "verdict": NOT_VM, "pattern": r"^DNS 異常，本輪不納管", "const": "DNS_UNHEALTHY_ERROR", "nowrap": True,
     "ex": lambda oe, *_: [oe.DNS_UNHEALTHY_ERROR, f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）",
                           f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）",
                           f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 esxi-probe.example）"]},
    {"id": "NV_PTR_FAIL", "verdict": NOT_VM, "pattern": r"^反查失敗，下一輪再試", "const": "PTR_FAIL_ERROR",
     "ex": lambda oe, *_: [oe.PTR_FAIL_ERROR]},
    {"id": "NV_ELIGIBILITY", "verdict": NOT_VM, "pattern": r"^無法確認資格", "const": "ELIGIBILITY_FAIL_ERROR",
     # 疑似設備判斷出錯（appliance_suspect.ERROR_WHY）跟資格判定出錯是同一句
     "ex": lambda oe, eng, aps, *_: [oe.ELIGIBILITY_FAIL_ERROR, aps.ERROR_WHY, f"{aps.ERROR_WHY}——不納管，不走 Windows 納管"]},
    {"id": "NV_IPV4", "verdict": NOT_VM, "pattern": None, "const": "IPV4_ONLY_ERROR",
     "ex": lambda oe, *_: [oe.IPV4_ONLY_ERROR, f"主機名稱 host-a 解析出 IPv4 以外的位址，不登入（{oe.IPV4_ONLY_ERROR}）"]},
    {"id": "NV_HOST_DNS", "verdict": NOT_VM, "pattern": r"^主機名稱 .* 解析不到 IPv4 位址", "const": "HOST_DNS_FAIL_CORE",
     "ex": lambda oe, *_: [f"主機名稱 host-a {oe.HOST_DNS_FAIL_CORE}"]},
    {"id": "NV_AUTO_INVALID", "verdict": NOT_VM, "pattern": r"^不自動納管：",
     "ex": lambda *_: ["不自動納管：IP 欄格式不對（資產登記的 IP 欄：10.99.1.1/24）"]},
    {"id": "NV_CANNOT_JUDGE_LOGIN", "verdict": NOT_VM, "pattern": r"^無法確認能不能登入",
     "ex": lambda *_: ["無法確認能不能登入，不登入；請稍後再試", "無法確認能不能登入（RuntimeError），不登入"]},
    {"id": "NV_SUSPECT", "verdict": NOT_VM, "pattern": r"疑似設備",
     "ex": lambda oe, eng, aps, win, cd: [_suspect(aps), f"{_suspect(aps)}——不納管，不走 Linux／AIX 納管",
                                          f"{_suspect(aps)}——不納管，不走 Windows 納管"]},
    {"id": "NV_OS_SKIP", "verdict": NOT_VM, "pattern": r"^作業系統版本不明／未登記", "const": "AUTO_OS_SKIP_WHY",
     "ex": lambda oe, eng, aps, *_: [f"{aps.AUTO_OS_SKIP_WHY}（作業系統分組：Linux（版本不明））",
                                     f"{aps.AUTO_OS_SKIP_WHY}（作業系統分組判斷出錯）"]},
    {"id": "NV_RETIRED", "verdict": NOT_VM, "pattern": r"^退役／報廢的資產不納管", "const": "RETIRED_REFUSAL_CORE",
     "ex": lambda oe, *_: [oe.RETIRED_TARGET_ERROR, oe._retired_message({"停用"}), oe._retired_message({"停用", "報廢"})]},
    {"id": "NV_EXEMPT", "verdict": NOT_VM, "pattern": r"^已標記為非納管設備（豁免）", "const": "EXEMPT_REFUSAL_CORE",
     "ex": lambda oe, *_: [oe.EXEMPT_REFUSAL]},
    {"id": "NV_OCP", "verdict": NOT_VM, "pattern": r"^OpenShift 節點不納管",
     "ex": lambda oe, eng, aps, win, cd: [f"{win.OCP_REFUSAL}——{cd.NOT_ONBOARDABLE_TEXT}，不走 {w}。主機名稱有 OCP"
                                          for w in ("Linux／AIX 納管", "Windows 納管")]},
    {"id": "NV_OTHER_WAY", "verdict": NOT_VM, "pattern": r"不走 (Linux／AIX|Windows) 納管",
     "ex": lambda oe, eng, aps, win, cd: [s.format(w=w) for w in ("Linux／AIX 納管", "Windows 納管") for s in (
         f"儲存設備——{cd.NOT_ONBOARDABLE_TEXT}，不走 {{w}}。資產登記",
         "2-1 收集判定為另有納管方式（storage）——不走 {w}",
         f"人工指定為「網路設備」——{cd.NOT_ONBOARDABLE_TEXT}，不走 {{w}}（a 於 b）")]},
    {"id": "NV_WINDOWS_OFF", "verdict": NOT_VM, "pattern": r"^這一版不嘗試登入 Windows",
     "ex": lambda *_: [__import__("onboard_scope").WINDOWS_BLOCKED_TEXT]},
]
#: 兩種包裝：批次（_opt_out_audit）、排程同一筆登記多個 IP（auto_onboard）——包起來判定不變
WRAPPERS = {
    "批次": lambda m: f"批次自動納管（第 7 批）失敗：{m}｜這次選了不佈 root 收集金鑰",
    "批次＋異常": lambda m: f"批次自動納管（第 7 批）失敗：{m}｜這次選了不佈 root 收集金鑰｜root 收集金鑰異常",
    "多IP": lambda m: f"同一筆登記的 10.99.1.2：{m}——整筆（10.99.1.1,10.99.1.2）不納管",
}
_WRAP_RE = [re.compile(r"^批次自動納管（第 \d+ 批）失敗：(.*?)｜這次選了不佈 root 收集金鑰"),
            re.compile(r"^同一筆登記的 [^：]*：(.*)——整筆（[^（）]*）不納管$")]
#: 不是拒絕的階段（寫進稽核也不算 VMware，除非 platform 欄本身是 VMware 類）
NON_REFUSAL = "非拒絕階段"


def classify(stage, message, platform=None, ok=0) -> str:
    """資料庫裡的一列歸哪一類（給 readonly_crosstab 與這支測試用）。回格式 id；包裝的回「包裝:內層 id」；歸不進去回「未登記」。"""
    oe = _mods()[0]
    if ok:
        return "成功列"
    plat = str(platform or "").strip().lower()
    if any(w in plat for w in ("vmware", "esxi", "vcenter", "vcsa", "vmkernel")):
        return "VM_PLATFORM_COLUMN"
    if str(stage or "") not in ("refused", "refused_auto"):
        return NON_REFUSAL
    s = str(message or "")
    for rx in _WRAP_RE:
        m = rx.match(s)
        if m:
            return f"包裝:{classify(stage, m.group(1))}"
    aps = _mods()[2]
    for f in FORMATS:
        if f.get("const") and getattr(oe, f["const"], None) is None and getattr(aps, f["const"]) in s:
            return f["id"]
        if f.get("const") and getattr(oe, f["const"], None) and getattr(oe, f["const"]) in s:
            return f["id"]
        if f["pattern"] and re.search(f["pattern"], s):
            return f["id"]
    return "未登記"


@pytest.mark.parametrize("fmt", FORMATS, ids=[f["id"] for f in FORMATS])
def test_format_verdicts(fmt):
    oe, eng, aps, win, cd = _mods()
    exs = fmt["ex"](oe, eng, aps, win, cd)
    assert exs
    for ex in exs:
        for wname, wrap in [("原句", lambda m: m), *([] if fmt.get("nowrap") else WRAPPERS.items())]:
            m = wrap(ex)
            assert oe.audit_row_is_vmware("refused", m, "linux", 0) is (fmt["verdict"] == VM), (fmt["id"], wname, m)
            assert oe.is_vmware_unknown_text(m) is (fmt["verdict"] == UNKNOWN), (fmt["id"], wname, m)
            if fmt["verdict"] != VM:
                # 判不出來／非 VMware 的寫成 refused_auto（排程）也不算
                assert oe.audit_row_is_vmware("refused_auto", m, "linux", 0) is False, (fmt["id"], wname, m)
            # 排程挑寫哪個 stage 跟讀回同一支（auto_onboard）：VMware 的一定寫 refused
            assert oe.audit_refusal_is_vmware(eng.ESXI_REFUSED_STAGE, m) is (fmt["verdict"] == VM), (fmt["id"], wname, m)
            got = classify("refused", m)
            want = fmt["id"] if wname == "原句" else f"包裝:{fmt['id']}"
            assert got == want, (fmt["id"], wname, m, got)
            # 成功列、非拒絕階段一律不算
            assert oe.audit_row_is_vmware("refused", m, "linux", 1) is False
            assert oe.audit_row_is_vmware("execute", m, "linux", 0) is False


def test_format_verdicts_through_single_source():
    """同一張表走 audit_vmware_map（真正給關卡、6.1、批次、失敗清單用的那支）：VMware 的才進結果。"""
    oe, eng, aps, win, cd = _mods()
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE onboard_audit (id INTEGER PRIMARY KEY, target_ip TEXT, platform TEXT, login_user TEXT, "
              "trigger TEXT, triggered_by TEXT, ok INTEGER, stage TEXT, message TEXT, output TEXT, "
              "created_at TEXT DEFAULT (datetime('now','localtime')))")
    want = {}
    n = 0
    for f in FORMATS:
        for ex in f["ex"](oe, eng, aps, win, cd):
            for wrap in [lambda m: m, *([] if f.get("nowrap") else WRAPPERS.values())]:
                n += 1
                ip = f"10.99.{n // 250}.{n % 250 + 1}"
                c.execute("INSERT INTO onboard_audit (target_ip, platform, ok, stage, message) VALUES (?, 'linux', 0, 'refused', ?)",
                          (ip, wrap(ex)))
                want[ip] = f["verdict"] == VM
    got = oe.audit_vmware_map(c, list(want))
    assert {ip for ip, v in want.items() if v} == set(got), "VMware 判定跟對照表不一致"


def test_vmware_words_checked_before_non_vmware_marks():
    """VMware 字樣永遠先判（順序不可動）：非 VMware 的固定字樣後面接 VMware 字樣——算 VMware。"""
    oe, eng, aps, win, cd = _mods()
    for f in FORMATS:
        if f["verdict"] != NOT_VM:
            continue
        for ex in f["ex"](oe, eng, aps, win, cd):
            for tail in ("；ESXi 不可納管", "｜VMware 設備不可納管", "（vCenter 名單上）"):
                m = ex + tail
                if "解析不到" in ex and ex.startswith(oe.DNS_UNHEALTHY_ERROR):
                    pass   # DNS 那句只有「整句完全是那個格式」才拿掉括號，接了尾巴就不是那個格式了，照樣算 VMware
                assert oe.audit_refusal_is_vmware("refused", m) is True, (f["id"], m)


def test_unregistered_refused_message_is_vmware():
    """認不得的 refused 照主線當 VMware（寧可多擋）；同一句寫成 refused_auto 不算（排程自己的階段）。"""
    oe = _mods()[0]
    m = "某個以後才加的拒絕原因"
    assert classify("refused", m) == "未登記"
    assert oe.audit_row_is_vmware("refused", m, "linux", 0) is True
    assert oe.audit_row_is_vmware("refused_auto", m, "linux", 0) is False


# ───────────────────────── (2) 守門：AST 掃描 ─────────────────────────
_WRITER_NAMES = {"_log_onboard", "_opt_out_audit", "_audit"}


def _parents(tree):
    p = {}
    for n in ast.walk(tree):
        for ch in ast.iter_child_nodes(n):
            p[ch] = n
    return p


def _encl(parents, n):
    while n in parents:
        n = parents[n]
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return n.name
    return "<module>"


def _call_name(call):
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else None)


def scan_write_sites(src: str, rel: str) -> set:
    """(檔案, 函式, 寫法, stage 原始碼, 訊息原始碼)。寫法：INSERT（直接寫 SQL）或寫入函式名稱。"""
    tree = ast.parse(src)
    par = _parents(tree)
    out = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        nm = _call_name(n)
        if nm == "execute" and len(n.args) > 1 and "INSERT INTO onboard_audit" in ast.unparse(n.args[0]):
            vals = n.args[1]
            elts = vals.elts if isinstance(vals, ast.Tuple) else []
            st = ast.unparse(elts[6]) if len(elts) > 7 else ast.unparse(vals)
            msg = ast.unparse(elts[7]) if len(elts) > 7 else ast.unparse(vals)
            out.add((rel, _encl(par, n), "INSERT", st, msg))
        elif nm in _WRITER_NAMES:
            kw = {k.arg: k.value for k in n.keywords}
            st = kw.get("stage", n.args[5] if len(n.args) > 6 else None)
            msg = kw.get("message", kw.get("detail", n.args[6] if len(n.args) > 6 else None))
            out.add((rel, _encl(par, n), nm, ast.unparse(st) if st is not None else "",
                     ast.unparse(msg) if msg is not None else ""))
    return out


def _backend_sources():
    for p in sorted(list(BACKEND.glob("*.py")) + list(BACKEND.glob("routers/*.py"))):
        src = p.read_text(encoding="utf-8")
        if "onboard_audit" in src:
            yield p.relative_to(BACKEND).as_posix(), src


# 每一個寫入點：對到哪幾種格式（NON_REFUSAL＝寫的 stage 不是 refused／refused_auto）。
# 「ENGINE_RESULT」＝引擎結果（onboard_engine 回的 stage／message）：refused 只有 VMware 那兩句（VM_ENGINE、VM_VCSA），
# 其他是 connect／execute／refused_platform／blocked_policy…（不是拒絕階段）。
ENGINE_RESULT = ["VM_ENGINE", "VM_VCSA", NON_REFUSAL]
_GATE = ["UNK_CELL", "UNK_PTR", "UNK_JUDGE", "UNK_NO_TARGET", "UNK_AUDIT_READ", "VM_LOGIN", "VM_PLATFORM", "VM_WIN_BLOCK",
         "VM_DISPATCH", "VM_AUDIT_HISTORY", "VM_OVERRIDE_ESXI", "NV_PTR_FAIL", "NV_ELIGIBILITY", "NV_IPV4", "NV_HOST_DNS",
         "NV_SUSPECT", "NV_RETIRED", "NV_EXEMPT", "NV_OCP", "NV_OTHER_WAY", "NV_WINDOWS_OFF"]
WRITE_SITES = {
    ("_app_shared.py", "_log_onboard", "INSERT", "stage", "message[:1000]"): ["（共用寫入函式，見呼叫點）"],
    ("auto_onboard.py", "_audit", "INSERT", "stage", "message"): ["（共用寫入函式，見呼叫點）"],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "result.stage", "result.message"): ENGINE_RESULT,
    ("auto_onboard.py", "run_auto_onboard", "_audit", "onboard_engine.ESXI_REFUSED_STAGE", "msg"): ["VM_ENGINE"],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "'connect'", "msg"): [NON_REFUSAL],
    ("auto_onboard.py", "run_auto_onboard", "_audit",
     "onboard_engine.ESXI_REFUSED_STAGE if c['platform'] == 'esxi' else AUTO_REFUSED_STAGE", "msg"): ["NV_DNS"],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "AUTO_REFUSED_STAGE", "msg"): ["NV_AUTO_INVALID"],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "_st", "why"): _GATE + ["NV_CANNOT_JUDGE_LOGIN", "包裝:多IP"],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "'root_key'",
     "f'root 收集金鑰標記失敗（照收集帳號繼續收）：{exc}'"): [NON_REFUSAL],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "'account'", "st['error']"): [NON_REFUSAL],
    ("auto_onboard.py", "run_auto_onboard", "_audit", "'account'", "f'收集帳號換新那步失敗：{exc}'"): [NON_REFUSAL],
    ("batch_onboard_service.py", "_opt_out_audit", "INSERT", "stage", "msg[:1000]"): ["（共用寫入函式，見呼叫點）"],
    ("batch_onboard_service.py", "_do_batch", "_opt_out_audit",
     "'execute' if r['onboarded'] else r['fail_stage'] or 'execute'",
     "None if r['onboarded'] else r['fail_reason']"): ENGINE_RESULT + ["包裝:批次"],
    ("batch_onboard_service.py", "_do_batch", "_opt_out_audit", "'refused'",
     "why or onboard_eligibility.IPV4_ONLY_ERROR"): _GATE + ["NV_CANNOT_JUDGE_LOGIN", "包裝:批次"],
    ("paste_watch.py", "_try_one", "INSERT", "'verify'",
     "'主機上執行納管腳本後，系統自動偵測到收集帳號可登入' + ('；root 收集金鑰可用（ROOTKEY1）' if rk else '')"): [NON_REFUSAL],
    ("routers/onboard.py", "onboard_endpoint", "INSERT", "result.stage", "result.message"): ENGINE_RESULT,
    ("routers/onboard.py", "revoke_endpoint", "INSERT", "result.stage",
     "(f'[{platform_warning}] ' if platform_warning else '') + (result.message or '')"): ENGINE_RESULT,
    ("routers/onboard.py", "onboard_verify", "_log_onboard", "'verify'", "error"): [NON_REFUSAL],
    ("routers/onboard.py", "onboard_verify", "_log_onboard", "'verify'",
     "f\"本機執行後驗證成功：收到 {result['updated']} 個欄位\""): [NON_REFUSAL],
    ("routers/onboard.py", "onboard_endpoint", "_log_onboard", "'refused'", "why"): _GATE,
    ("routers/onboard.py", "_login_gate", "_log_onboard", "'refused'", "why"): _GATE,
    ("routers/onboard.py", "onboard_endpoint", "_log_onboard", "'root_key'", "f'root 收集金鑰標記失敗：{exc}'"): [NON_REFUSAL],
    ("routers/onboard.py", "onboard_endpoint", "_log_onboard", "'account'", "st['error']"): [NON_REFUSAL],
    ("routers/onboard.py", "onboard_endpoint", "_log_onboard", "'collect'", "collect_error"): [NON_REFUSAL],
    ("win_onboard.py", "_audit", "INSERT", "stage", "(message or '')[:1000]"): ["（共用寫入函式，見呼叫點）"],
    ("win_onboard.py", "onboard_one", "_audit", "stage", "f'Windows {action}{picked}：{message}'"): [NON_REFUSAL],
    ("win_onboard.py", "revoke", "_audit", "'revoke'", "'Windows 取消納管（目標機未做任何變更；已收的資料保留）'"): [NON_REFUSAL],
    ("win_onboard.py", "onboard_one", "_audit", "'refused'", "why"): _GATE,
}

# 拒絕原因產生函式：每一個 return 的寫法 → 對到哪幾種格式（None＝放行；「內層」＝回別支函式的結果，見那一支）
REASON_FUNCS = {
    "onboard_eligibility.py": ["_login_address", "login_target_refusal", "login_targets", "_retired_message",
                               "retired_targets", "asset_retired_reason", "audit_vmware_why", "platform_refusal"],
    "appliance_suspect.py": ["reason_text", "suspect_reason", "auto_os_skip"],
    "win_onboard.py": ["refusal"],
    "onboard_engine.py": ["vmware_refusal"],
}
INNER = "（回別支函式的結果，見那一支）"
REASON_RETURNS = {
    ("onboard_eligibility.py", "_login_address"): {
        "(v4s[0], [s, *v4s], None)": [None], "(v4, [v4], None)": [None],
        "(None, [], IPV4_ONLY_ERROR)": ["NV_IPV4"],
        "(None, [], f'主機名稱 {s} {HOST_DNS_FAIL_CORE}')": ["NV_HOST_DNS"],
        "(None, [], f'主機名稱 {s} 解析出 IPv4 以外的位址，不登入（{IPV4_ONLY_ERROR}）')": ["NV_IPV4"]},
    ("onboard_eligibility.py", "login_target_refusal"): {"(targets[0] if targets else None, why)": [INNER]},
    ("onboard_eligibility.py", "login_targets"): {
        "(ips if target in ips else [target, *ips], None)": [None], "([], why)": [INNER],
        "([], f'VMware 設備不可納管，沒有登入：{next(iter(vm.values()))}')": ["VM_LOGIN"],
        "([], f'沒有登入：{next(iter(unknown.values()))}')": ["UNK_CELL", "UNK_PTR"], "([], _sw)": ["NV_SUSPECT"],
        "([], next(iter(bad.values())))": ["NV_RETIRED", "NV_ELIGIBILITY"], "([], PTR_FAIL_ERROR)": ["NV_PTR_FAIL"],
        "([], ELIGIBILITY_FAIL_ERROR)": ["NV_ELIGIBILITY"], "([], AUDIT_READ_ERROR_WHY)": ["UNK_AUDIT_READ"]},
    ("onboard_eligibility.py", "_retired_message"): {
        "f'{RETIRED_REFUSAL_CORE}，沒有登入（資產狀態為{st}）：請先到 CIA 確認資產狀態'": ["NV_RETIRED"]},
    ("onboard_eligibility.py", "retired_targets"): {
        "{}": [None], "{w: _retired_message(blocked[w]) for w in want if w in blocked}": ["NV_RETIRED"],
        "{w: ELIGIBILITY_FAIL_ERROR for w in want}": ["NV_ELIGIBILITY"]},
    ("onboard_eligibility.py", "asset_retired_reason"): {
        "_retired_message(blocked['a']) if 'a' in blocked else None": ["NV_RETIRED"], "None": [None],
        "ELIGIBILITY_FAIL_ERROR": ["NV_ELIGIBILITY"]},
    ("onboard_eligibility.py", "audit_vmware_why"): {
        "AUDIT_READ_ERROR_WHY": ["UNK_AUDIT_READ"],
        "f\"VMware——依據：此位址曾在納管時被判定為 VMware 並拒絕（{vm.get('created_at') or '時間不詳'}）；不登入、不納管\"":
            ["VM_AUDIT_HISTORY"]},
    ("onboard_eligibility.py", "platform_refusal"): {
        "None": [None], "_cell": ["UNK_CELL"], "f'VMware 平台（ESXi／vCenter）——不登入、不納管。{_cell}'": ["VM_PLATFORM"],
        "_sw": ["NV_SUSPECT"], "ELIGIBILITY_FAIL_ERROR": ["NV_ELIGIBILITY"],
        "'VMware 平台（ESXi／vCenter）——不登入、不納管'": ["VM_PLATFORM"], "why": [INNER], "EXEMPT_REFUSAL": ["NV_EXEMPT"],
        "blocked": ["NV_WINDOWS_OFF"]},
    ("appliance_suspect.py", "reason_text"): {
        "f'{LABEL}：資產登記 {sn} 的「{label}」寫「{raw}」（泛稱「{word}」）——{NOTE}；不登入、不建帳號、不納管'": ["NV_SUSPECT"]},
    ("appliance_suspect.py", "suspect_reason"): {
        "reason_text(*got) if got else None": ["NV_SUSPECT"], "None": [None], "ERROR_WHY": ["NV_SUSPECT"]},
    ("appliance_suspect.py", "auto_os_skip"): {
        "out": ["NV_OS_SKIP"], "{}": [None],
        "{r['ip']: f'{AUTO_OS_SKIP_WHY}（作業系統分組判斷出錯）' for r in rows}": ["NV_OS_SKIP"]},
    ("win_onboard.py", "refusal"): {
        "None": [None],
        "f'VMware 平台（ESXi／vCenter）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管'": ["VM_PLATFORM"],
        "f\"VMware（{blk.get('reason') or ''}）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管\"": ["VM_WIN_BLOCK"],
        "oe.audit_vmware_why(_avm)": ["VM_AUDIT_HISTORY", "UNK_AUDIT_READ"],
        "f'2-1 收集判定這台是 VMware——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管'": ["VM_DISPATCH"],
        "f'{_sw}——不納管，不走 {way}'": ["NV_SUSPECT"],
        "f\"人工指定為「{cd.TAB_LABEL.get(ov_tab, ov_tab)}」——{cd.NOT_ONBOARDABLE_TEXT}，不走 {way}（{ov.get('by') or '不詳'} 於 {ov.get('at') or '不詳'}）\"":
            ["VM_OVERRIDE_ESXI", "NV_OTHER_WAY"],
        "f'{OCP_REFUSAL}——{cd.NOT_ONBOARDABLE_TEXT}，不走 {way}。{ocp[1]}'": ["NV_OCP"],
        "f\"{OCP_REFUSAL}——{cd.NOT_ONBOARDABLE_TEXT}，不走 {way}。{blk.get('reason') or ''}\"": ["NV_OCP"],
        "f\"{blk.get('label') or '設備'}——{cd.NOT_ONBOARDABLE_TEXT}，不走 {way}。{blk.get('reason') or ''}\"": ["NV_OTHER_WAY"],
        "f\"2-1 收集判定為另有納管方式（{last['not_onboardable_kind'] or '設備'}）——不走 {way}\"": ["NV_OTHER_WAY"],
        "f'VMware（{_v[2]}）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管'": ["VM_WIN_BLOCK"]},
    ("onboard_engine.py", "vmware_refusal"): {
        "None": [None], "ESXI_REFUSED_MESSAGE": ["VM_ENGINE"], "VCSA_REFUSED_MESSAGE": ["VM_VCSA"]},
}

# 寫稽核的函式裡，餵給訊息的變數（名稱 → 每一個賦值寫法 → 格式）
MESSAGE_ASSIGNS = {
    ("auto_onboard.py", "run_auto_onboard"): {
        ("why", "None"): [None],
        ("msg", "f'{onboard_eligibility.DNS_UNHEALTHY_ERROR}（解析不到 {probe_name}）'"): ["NV_DNS"],
        ("msg", "f\"不自動納管：{c['reject_reason']}（資產登記的 IP 欄：{c.get('record_ip') or ip}）\""): ["NV_AUTO_INVALID"],
        ("msg", "f\"{onboard_engine.ESXI_REFUSED_MESSAGE}｜{c.get('esxi_reason') or ''}\""): ["VM_ENGINE"],
        ("msg", "'找不到適用的 SSH 憑證（請在收集憑證新增 kind=ssh 並設定適用網段）'"): [NON_REFUSAL],
        ("msg", "f'SSH 憑證「{cred_name}」解不開（加密金鑰可能已更換），請重設'"): [NON_REFUSAL],
        ("w", "onboard_eligibility.login_targets(conn, one, ptr_strict=ptr_mode)"): [INNER],
        ("why", "w if len(rec_ips) == 1 else f\"同一筆登記的 {one}：{w}——整筆（{c.get('record_ip')}）不納管\""): ["包裝:多IP"],
        ("w", "onboard_eligibility.platform_refusal(conn, one, one, platform, ocpx=_ocpx)"): [INNER],
        ("w", "'無法確認能不能登入，不登入；請稍後再試'"): ["NV_CANNOT_JUDGE_LOGIN"]},
    ("batch_onboard_service.py", "_do_batch"): {
        ("why", "onboard_eligibility.login_targets(conn, t['ip'], ptr_fail_closed=_ptr_fc)"): [INNER],   # W-FIX-U136d D1
        ("why", "onboard_eligibility.platform_refusal(conn, t['ip'], t['ip'], 'linux')"): [INNER],
        ("why", "f'無法確認能不能登入（{type(exc).__name__}），不登入'"): ["NV_CANNOT_JUDGE_LOGIN"]},
    ("routers/onboard.py", "onboard_endpoint"): {
        ("why", "_platform_refusal(conn, body.ip, _label, body.platform)"): [INNER]},
    ("routers/onboard.py", "_login_gate"): {
        ("why", "_oe.login_target_refusal(conn, raw, allow_hostname=True, ptr_fail_closed=ptr_fail_closed)"): [INNER]},
    ("win_onboard.py", "onboard_one"): {("why", "refusal(conn, ip, asset)"): [INNER]},
}
_ASSIGN_NAMES = {"msg", "why", "w"}


def scan_returns(src: str, funcs) -> dict:
    tree = ast.parse(src)
    out = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in funcs:
            out[node.name] = {ast.unparse(n.value) for n in ast.walk(node) if isinstance(n, ast.Return) and n.value is not None}
    return out


def scan_assigns(src: str, func: str) -> set:
    tree = ast.parse(src)
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func:
            for n in ast.walk(node):
                if isinstance(n, ast.Assign):
                    for t in n.targets:
                        for e in (t.elts if isinstance(t, ast.Tuple) else [t]):
                            if isinstance(e, ast.Name) and e.id in _ASSIGN_NAMES:
                                v = n.value
                                if isinstance(t, ast.Tuple) and isinstance(v, ast.Call):
                                    pass        # tuple 解開：記整個呼叫
                                out.add((e.id, ast.unparse(v)))
    return out


_KNOWN_IDS = {f["id"] for f in FORMATS} | {NON_REFUSAL, INNER, None, "（共用寫入函式，見呼叫點）", "包裝:批次", "包裝:多IP"}


def _check_ids(where, ids):
    bad = [i for i in ids if i not in _KNOWN_IDS]
    assert not bad, f"{where} 對到不存在的格式 {bad}"


def test_write_sites_registered():
    found = set()
    for rel, src in _backend_sources():
        found |= scan_write_sites(src, rel)
    new = found - set(WRITE_SITES)
    gone = set(WRITE_SITES) - found
    assert not new, ("有新的納管稽核寫入點沒登記（先想清楚它寫的 stage／訊息該判成 VMware、非 VMware 還是判不出來，"
                     f"在 FORMATS 補格式、在 WRITE_SITES 登記）：{sorted(new)}")
    assert not gone, f"登記過的寫入點不見了（改寫了就更新登記）：{sorted(gone)}"
    for k, ids in WRITE_SITES.items():
        _check_ids(k, ids)


def test_reason_returns_registered():
    for f, funcs in REASON_FUNCS.items():
        got = scan_returns((BACKEND / f).read_text(encoding="utf-8"), funcs)
        assert set(got) == set(funcs), (f, set(funcs) - set(got))
        for fn, rets in got.items():
            reg = REASON_RETURNS[(f, fn)]
            new, gone = rets - set(reg), set(reg) - rets
            assert not new, (f"{f}:{fn} 有新的拒絕原因寫法沒登記（先決定它該判成什麼、在 FORMATS 補格式、"
                             f"在 REASON_RETURNS 登記）：{sorted(new)}")
            assert not gone, f"{f}:{fn} 登記過的寫法不見了：{sorted(gone)}"
            for k, ids in reg.items():
                _check_ids((f, fn, k), ids)


def test_message_assigns_registered():
    for (f, fn), reg in MESSAGE_ASSIGNS.items():
        got = scan_assigns((BACKEND / f).read_text(encoding="utf-8"), fn)
        new, gone = got - set(reg), set(reg) - got
        assert not new, f"{f}:{fn} 餵給稽核訊息的變數有新的賦值沒登記：{sorted(new)}"
        assert not gone, f"{f}:{fn} 登記過的賦值不見了：{sorted(gone)}"
        for k, ids in reg.items():
            _check_ids((f, fn, k), ids)


def test_guard_actually_catches_new_message():
    """守門本身會抓：在 platform_refusal 加一句新的 return、在 _login_gate 旁邊加一個新的寫入點——都要看得到差異。"""
    src = (BACKEND / "onboard_eligibility.py").read_text(encoding="utf-8")
    anchor = "                return EXEMPT_REFUSAL\n"
    assert anchor in src
    mutated = src.replace(anchor, anchor + "        if conn is None:\n            return '新的拒絕原因'\n", 1)
    got = scan_returns(mutated, ["platform_refusal"])["platform_refusal"]
    assert "'新的拒絕原因'" in got - set(REASON_RETURNS[("onboard_eligibility.py", "platform_refusal")])
    rsrc = (BACKEND / "routers" / "onboard.py").read_text(encoding="utf-8")
    extra = ("\n\ndef _new_gate(conn):\n    _log_onboard(conn, hardware_ip='x', platform='linux', who=None, ok=False, "
             "stage='refused', message='新的一句')\n")
    new = scan_write_sites(rsrc + extra, "routers/onboard.py") - set(WRITE_SITES)
    assert new == {("routers/onboard.py", "_new_gate", "_log_onboard", "'refused'", "'新的一句'")}
    isrc = (BACKEND / "paste_watch.py").read_text(encoding="utf-8") + (
        "\n\ndef _x(conn):\n    conn.execute('INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, "
        "stage, message, output) VALUES (?,?,?,?,?,?,?,?,?)', ('a', 'linux', None, 't', None, 0, 'refused', 'm', None))\n")
    assert ("paste_watch.py", "_x", "INSERT", "'refused'", "'m'") in scan_write_sites(isrc, "paste_watch.py")


def test_every_format_is_reachable_from_some_writer_or_legacy():
    """對照表裡每一種格式要嘛有寫入點／產生函式對到它，要嘛是舊資料（明列）。"""
    used = set()
    for ids in list(WRITE_SITES.values()) + [i for r in REASON_RETURNS.values() for i in r.values()] + \
            [i for r in MESSAGE_ASSIGNS.values() for i in r.values()]:
        used |= set(ids)
    legacy = {"UNK_JUDGE", "UNK_NO_TARGET"}       # 判不出來的另外兩句：vmware_targets／畫面用，寫進稽核時以 login_targets 那句出現
    missing = {f["id"] for f in FORMATS} - used - legacy
    assert not missing, missing
