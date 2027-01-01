"""W-U136：入口表＝測試。每一個會對目標機登入／探測的入口，連線前都要經過疑似設備判定（appliance_suspect）。

兩層：
1. ENTRY_TABLE（交回的入口表就是這份）：每一列寫「入口 → 經過哪一支共用守門」，測試確認那支守門的程式碼裡真的有呼叫
   疑似設備判定（直接或經由一支會判的共用函式），而且入口函式真的存在。行為面（假連線被呼叫就失敗）在
   test_u136_appliance_suspect.py 逐一測。
2. 掃描：沿用 test_vmware_gate_coverage 的呼叫關係圖（找連線出口、從每個入口往下走），把「共用判斷」換成會判疑似設備的那幾支，
   走得到連線出口而沒經過的入口，必須「剛好」是 ONLY_ONBOARDED 這份名單（只連 collect_ok=1 已納管主機——疑似設備對已納管
   有豁免，判了也一樣放行）或 COMPREHENSION 名單（判斷寫在推導式裡，靜態分析認不出；行為測試另外釘）。
   後端新增會連線的入口沒進表＝紅；表裡的入口已經不需要＝也紅（名單只能跟著程式走）。
"""
import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(Path(__file__).resolve().parent))

#: 會判疑似設備的共用守門（直接呼叫 appliance_suspect.suspect_reason／suspect_map，或本身就是它）
SUSPECT_GATES = {
    ("appliance_suspect", "suspect_reason"), ("appliance_suspect", "suspect_map"),
    ("onboard_eligibility", "login_targets"), ("onboard_eligibility", "login_target_refusal"),
    ("onboard_eligibility", "platform_refusal"), ("onboard_eligibility", "vmware_connect_refusal"),
    ("manage_state", "collect_login_allowed"), ("manage_state", "_explicit_target"),
    ("win_onboard", "refusal"),
    ("collect_dispatch", "_suspect_block"), ("collect_dispatch", "_hard_block"),
}

#: 入口表（交回用）：(入口檔案, 入口函式, 誰呼叫, 改前有沒有過共用守門, 這次怎麼接（經過的守門）)
ENTRY_TABLE = [
    ("onboard_engine.py", "probe_target", "batch_probe_credentials／precheck_service.run", "引擎本身不查資料庫，靠呼叫端",
     ("routers/onboard.py", "onboard_batch_probe", "platform_refusal")),
    ("onboard_engine.py", "batch_probe_credentials", "POST /api/onboard/batch-probe", "VMware＋platform_refusal",
     ("routers/onboard.py", "onboard_batch_probe", "platform_refusal")),
    ("onboard_engine.py", "onboard", "POST /api/onboard、auto_onboard.run_auto_onboard", "login_target_refusal＋platform_refusal",
     ("routers/onboard.py", "_platform_refusal", "platform_refusal")),
    ("onboard_engine.py", "batch_auto_onboard", "batch_onboard_service._do_batch", "每台 login_targets＋platform_refusal",
     ("batch_onboard_service.py", "_do_batch", "login_targets")),
    ("batch_onboard_service.py", "classify_targets", "批次預覽／start", "沒有（Other Linux 會判成 linux 跑）",
     ("batch_onboard_service.py", "classify_targets", "suspect_map")),
    ("batch_onboard_service.py", "start", "POST /api/onboard/batch-auto（含 include_ips）", "login_target_refusal＋platform_refusal",
     ("batch_onboard_service.py", "start", "login_target_refusal")),
    ("onboard_eligibility.py", "platform_refusal", "所有納管入口資產層", "VMware／OCP／另有納管方式",
     ("onboard_eligibility.py", "platform_refusal", "suspect_reason")),
    ("auto_onboard.py", "find_candidates", "run_auto_onboard／scheduled_cycle", "沒有",
     ("auto_onboard.py", "_mark_skips", "suspect_map")),
    ("auto_onboard.py", "run_auto_onboard", "scheduled_cycle／立即執行", "login_targets＋platform_refusal",
     ("auto_onboard.py", "run_auto_onboard", "login_targets")),
    ("auto_onboard.py", "scheduled_cycle", "掃描後排程／POST /api/auto-onboard/run", "refresh 走 collect_login_allowed",
     ("manage_state.py", "refresh_collect_status", "collect_login_allowed")),
    ("collect_dispatch.py", "_do_ssh", "run_dispatch", "_ssh_onboarded（沒納管不試）＋判定入口",
     ("collect_dispatch.py", "run_dispatch", "_suspect_block")),
    ("collect_dispatch.py", "_do_winrm", "run_dispatch", "判定入口",
     ("collect_dispatch.py", "run_dispatch", "_suspect_block")),
    ("collect_dispatch.py", "_queue_first_collects", "run_dispatch 收到資料之後", "只排 collected（已連上）",
     ("collect_dispatch.py", "run_dispatch", "_suspect_block")),
    ("collect_dispatch.py", "run_dispatch（os_override 可收集）", "6.1 搬移分類後收集", "完全不跑判定入口（只剩 VMware 歷史／同格）",
     ("collect_dispatch.py", "run_dispatch", "_judge_or_block")),
    ("collect_dispatch.py", "_latest_run_impl（os_override）", "6.1 讀取", "人工指定過的列不重判、不納管轉回一鍵納管",
     ("collect_dispatch.py", "_latest_run_impl", "_hard_block")),
    ("post_onboard.py", "_platform_skip", "_collect_one_inner", "vmware_connect_refusal（在前）",
     ("post_onboard.py", "_collect_one_inner", "vmware_connect_refusal")),
    ("post_onboard.py", "_collect_one_inner", "納管後收集佇列", "vmware_connect_refusal",
     ("post_onboard.py", "_collect_one_inner", "vmware_connect_refusal")),
    ("health_probe.py", "check_one", "即時健檢、post_onboard、win_onboard", "呼叫端 collect_login_allowed／vmware_connect_refusal",
     ("routers/system.py", "health_check_run", "collect_login_allowed")),
    ("precheck_service.py", "run", "POST /api/onboard/precheck", "VMware＋platform_refusal",
     ("routers/onboard.py", "onboard_precheck", "platform_refusal")),
    ("routers/onboard.py", "onboard_endpoint", "單台納管", "login_target_refusal＋platform_refusal",
     ("routers/onboard.py", "_login_gate", "login_target_refusal")),
    ("routers/onboard.py", "onboard_preview", "單台納管預覽", "login_target_refusal＋platform_refusal",
     ("routers/onboard.py", "onboard_preview", "login_target_refusal")),
    ("routers/onboard.py", "revoke_endpoint", "取消納管", "login_target_refusal（_login_gate）",
     ("routers/onboard.py", "_login_gate", "login_target_refusal")),
    ("routers/onboard.py", "onboard_paste_issue", "貼指令納管", "login_targets",
     ("routers/onboard.py", "onboard_paste_issue", "login_targets")),
    ("routers/onboard.py", "onboard_verify", "本機執行驗證", "login_targets",
     ("routers/onboard.py", "onboard_verify", "login_targets")),
    ("routers/onboard.py", "win_onboard_one", "Windows 單台納管", "login_target_refusal＋win_onboard.refusal",
     ("routers/onboard.py", "_win_login_gate", "login_target_refusal")),
    ("routers/onboard.py", "agent_stage", "Push Agent 投放", "vmware_connect_refusal",
     ("routers/onboard.py", "agent_stage", "vmware_connect_refusal")),
    ("routers/collect_scan.py", "collect_dispatch_run", "6.1 開始收集（單項／整批）", "run_dispatch",
     ("collect_dispatch.py", "run_dispatch", "_suspect_block")),
    ("routers/collect_scan.py", "manage_state_collect", "收集規格（指名一筆）", "_explicit_target",
     ("manage_state.py", "_explicit_target", "suspect_reason")),
    ("routers/system.py", "health_check_run", "即時健檢", "vmware_targets＋collect_login_allowed",
     ("routers/system.py", "health_check_run", "collect_login_allowed")),
    ("routers/system.py", "host_diag_run（主機分析）", "主機履歷 CPU／檔案系統", "vmware_connect_refusal",
     ("routers/system.py", "host_diag_run", "vmware_connect_refusal")),
    ("manage_state.py", "collect_platform_explain", "判平台第 3 步實問 uname", "呼叫端 allow_probe",
     ("manage_state.py", "collect_platform_explain", "suspect_reason")),
    ("win_onboard.py", "refusal", "Windows 納管／憑證測試／/api/onboard", "VMware；人工指定成 WinRM 就放行",
     ("win_onboard.py", "refusal", "suspect_reason")),
]

#: 只連 collect_ok=1（已納管）主機的入口——疑似設備判定對已納管有豁免（同位址現役已納管連帶），判了也一樣放行。
#: 目標清單來自「WHERE collect_ok = 1」：account_inventory._targets、service_inventory／software_inventory._resolve_targets、
#: transfer_service.list_hosts、dir_housekeeping._gate、health_baseline 已納管清單。
ONLY_ONBOARDED = {
    ("account_inventory", "collect_accounts"), ("routers.accounts", "collect_accounts_endpoint"),
    ("scan_service", "_post_scan_collect_accounts"),
    ("service_inventory", "collect_services"), ("routers.assets", "collect_services_endpoint"),
    ("scan_service", "_post_scan_collect_services"),
    ("software_inventory", "collect_software"), ("routers.assets", "software_collect_endpoint"),
    ("scan_service", "_post_scan_collect_software"),
    ("api", "_start_scheduler"), ("routers.transfer", "transfer_command_run"), ("routers.transfer", "transfer_host_files"),
    ("routers.transfer", "transfer_job_create"), ("routers.transfer", "transfer_job_retry"),
    ("routers.transfer", "transfer_job_reverify"), ("routers.transfer", "transfer_preflight"),
    ("routers.transfer", "transfer_pull"), ("transfer_service", "_command_entry"), ("transfer_service", "run_reverify"),
    ("routers.risk", "hk_scan_endpoint"), ("scan_service", "_scheduler_loop"),
    ("health_baseline", "run_weekly_baseline"), ("routers.system", "health_check_baseline_run"),
    ("scan_service", "_catchup_health"),
}
#: 判斷寫在推導式（{ip: w for … if (w := platform_refusal(…))}）裡，靜態分析認不出；行為測試釘住（test_u136_appliance_suspect）。
COMPREHENSION = {
    ("routers.onboard", "onboard_batch_probe"): "第 626 行 platform_refusal（含疑似設備）被擋的不進 todo",
    ("routers.onboard", "onboard_precheck"): "第 692 行 platform_refusal（含疑似設備）被擋的不進 ips_run",
}


def _funcs():
    out = {}
    for p in BACKEND.rglob("*.py"):
        rel = p.relative_to(BACKEND).as_posix()
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.setdefault((rel, n.name), n)
    return out


_GATE_NAMES = {f for _m, f in SUSPECT_GATES} | {"_judge_or_block"}


def _calls(fn) -> set:
    names = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            f = n.func
            names.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None))
    return names


@pytest.mark.parametrize("row", ENTRY_TABLE, ids=[f"{r[0]}:{r[1]}" for r in ENTRY_TABLE])
def test_入口表每一列_守門那支真的有判疑似設備(row):
    funcs = _funcs()
    fname = row[1].split("（")[0]
    assert any(k[0] == row[0] and k[1] == fname for k in funcs), f"入口不存在：{row[0]}:{fname}"
    gfile, gfn, gate = row[4]
    node = funcs.get((gfile, gfn))
    assert node is not None, f"守門所在函式不存在：{gfile}:{gfn}"
    assert gate in _calls(node) or (gfile, gfn) in {(f"{m}.py", f) for m, f in SUSPECT_GATES}, \
        f"{gfile}:{gfn} 沒有呼叫 {gate}"
    if gate in ("_judge_or_block",):
        return
    # 守門那支本身要真的判疑似設備（直接呼叫 appliance_suspect，或它是會判的共用函式）
    gnode = next((n for (f, nm), n in funcs.items() if nm == gate and (f.split(".")[0], nm) in
                  {(m.split(".")[-1], x) for m, x in SUSPECT_GATES}), None)
    if gnode is not None and gate not in ("suspect_reason", "suspect_map"):
        inner = _calls(gnode)
        assert inner & {"suspect_reason", "suspect_map", "_suspect_block", "login_targets", "platform_refusal"}, gate


def test_共用守門每一支都直接判疑似設備():
    funcs = _funcs()
    for m, f in SUSPECT_GATES:
        if m == "appliance_suspect":
            continue
        node = funcs[(m.replace(".", "/") + ".py", f)]
        assert _calls(node) & {"suspect_reason", "suspect_map", "_suspect_block", "login_targets"}, f"{m}.{f}"


def test_掃描_會連線的入口都經過疑似設備判定_例外名單剛好對得上(monkeypatch):
    import test_vmware_gate_coverage as T

    monkeypatch.setattr(T, "GATES", set(SUSPECT_GATES))
    monkeypatch.setattr(T, "HALF_GATES", {})
    monkeypatch.setattr(T, "_HALF_ALL", set())
    g = T.Graph(T.BACKEND, manual={})
    v = T.violations(g)
    got = set(v)
    want = ONLY_ONBOARDED | set(COMPREHENSION)
    new = sorted(got - want)
    stale = sorted(want - got)
    msg = "\n".join(f"- 新入口 {m}.{f}：" + " → ".join(f"{a}.{b}" for a, b in v[(m, f)]) for m, f in new)
    assert not new, ("下列入口走得到連線出口、沒經過疑似設備判定（appliance_suspect）。請接共用守門"
                     f"（login_targets／platform_refusal／vmware_connect_refusal／collect_login_allowed），或寫明理由進名單：\n{msg}")
    assert not stale, f"名單裡這些入口已經會判（或已不存在），請拿掉：{stale}"


def test_只連已納管的入口_目標清單真的只取已納管():
    """ONLY_ONBOARDED 的理由是「目標清單只取 collect_ok=1」——那幾支挑目標的 SQL 要真的有這個條件。"""
    for f in ("account_inventory.py", "service_inventory.py", "software_inventory.py", "transfer_service.py",
              "dir_housekeeping.py", "health_baseline.py"):
        t = (BACKEND / f).read_text(encoding="utf-8")
        assert "collect_ok = 1" in t or "collect_ok=1" in t, f
