"""守門：所有「會對目標機連線或發帳號金鑰」的入口，連線前都要過 VMware 共用判斷（天條）。

為什麼要有這支（W-B122-BE-R6 追加，R7 改嚴格版）：ESXi／vCenter 不可連線這個洞補了六輪，每一輪都只補被指出來的那個入口。
這支用靜態分析把後端所有函式的呼叫關係畫出來，從每一個入口（沒有人呼叫的函式；R8 起帶路由裝飾器與註冊成背景工作／排程的函式不管有沒有人呼叫都算；
命令列工具的進入點）往下走，**只要有一條沒被擋住就走得到連線出口的路**，就紅，訊息寫出整條呼叫鏈。

## 什麼叫「被擋住」（R7 嚴格版）

一條路上的某個函式 F，**本身直接呼叫**共用判斷（GATES），而且：
1. 呼叫位置（行、欄）在 F「往下一個函式的那個參照」**之前**——判在連線之後不算；
2. 判斷的結果有被用到——整行丟掉（``oe.vmware_connect_refusal(conn, row=row)`` 單獨一行）不算；
   指定給變數的，那個變數之後要被讀到；
3. 判斷的參數不能全是常數（除了 conn）——``vmware_targets(conn, ["10.99.0.1"])`` 這種判別台的寫法不算。
才擋住 F 往下的那條邊。**不往上層傳染**：F 的呼叫者不會因為「下面某處判過」就算過（R6 寬鬆版的 216 個包裝函式就是這樣來的）。

「拒絕就直接 raise」的守門包裝（RAISE_GATES，目前兩支）整行呼叫也算擋；它們本身要直接判、而且有 raise（另一支測試釘住）。
R9（S2）：那一行如果包在 try 的本體裡、而 except 接得住拒絕例外（裸 except、HTTPException、Exception、BaseException）就**不算擋**。
平台判斷傳 ``probe=lambda ...: None`` 或 ``allow_probe=False`` 的那一路，不算走得到實問 uname（manage_state.probe_uname）；
``probe=probe`` 照呼叫者的。``allow_probe=manage_state.collect_login_allowed(...)`` 也算不實問——它底下的
collect_dispatch._ssh_onboarded 直接判 VMware（R8：vmware_targets 比名單與登記，_vmware_history 比作業系統）才放行（test_平台實問許可一定先判VMware 釘住）。
R9（S2）：這幾條只在被呼叫的**確實是** manage_state.collect_platform_of／collect_platform_explain／collect_platform_for 時才認；
``allow_probe=`` 那支也要解析到 manage_state.collect_login_allowed——自寫的同名函式、別的函式帶同名參數都不算。

結構上過不了、但人工看過確實正確的，寫進 MANUAL（人工確認清單：哪一行判、判的是不是同一台、是不是在連線前、結果有沒有拿來擋），
清單裡的函式視為擋住它往下的所有邊。MANUAL 筆數釘在 MANUAL_MAX（只能減不能加）；每筆還要「往下任何深度真的有呼叫共用判斷」，
裡面的判斷被拿掉就紅。真的不必判的入口寫進 ALLOW（筆數釘在 ALLOW_MAX）。

## 出口（SINK）——怎麼找的

找法：`grep -nE '"ssh"|WSMan\\(|SSHClient\\(|Transport\\(|ansible|sys\\.executable|shell=True|os\\.system|asyncssh|pypsrp' backend/**/*.py`
逐一看過，寫成下面的規則（自動偵測）；認不出的明列在 EXTRA_SINKS。
- 指令列表（list／tuple）裡的「指令字」是 ssh／scp／sftp／ansible／ansible-playbook：第一個字；或前面是 timeout／nice／env／
  stdbuf／nohup／setsid／ionice／sudo 這類包裝（及其選項、秒數），往後找；寫絕對路徑（``/usr/bin/ssh``）看檔名；
  放在模組層常數（``SSH = "ssh"``）也認；``cmd.append("ssh")``／``cmd.insert(0, "ssh")`` 也認。
- ``shell=True`` 的呼叫或 ``os.system``／``os.popen``：字串（含 f-string、字串相加的常數部分）裡有 ssh／scp／sftp／ansible 這個字。
- ``WSMan(...)``（WinRM／PSRP）；模組有 ``from pypsrp.client import`` 時的 ``Client(...)``。
- ``paramiko.SSHClient()`` 而且同一個函式有 ``.connect(``；``paramiko.Transport(...)``。
- ``asyncssh.connect(...)`` 等 asyncssh 連線呼叫。
- 用子行程跑 ssh 工具檔：``[sys.executable, <ssh_legacy_* 工具檔>]``（工具檔名直接寫或放在模組層常數裡）。
- 類別：建構一個「方法裡有出口」的類別＝走得到出口（SSHRunner、SshSession、AnsibleRunner）。
- R9（S3）：``"ssh …".split()``、``shlex.split("ssh …")``（拆出的第一個字，略過包裝，是 ssh 類）；
  ``asyncio.create_subprocess_exec("ssh", …)``、``asyncio.create_subprocess_shell("… ssh …")``；
  ``ssh_mux.run``（照呼叫端組的 argv 跑 ssh，本身列在 EXTRA_SINKS）；
  建出 ``SSHClient()`` 並 return 出去（連線在別的函式做）的那支函式。

## 盲區（抓不到的，寫進交回的「沒測到的」）

- 動態呼叫：``getattr(模組, "名字")``、模組層字典派發（``_D = {"u": f}`` 再 ``_D["u"]()``）、``importlib.import_module``、
  ``__import__``、執行緒 target 用 getattr 字串。這些都連不上呼叫關係，**會少報**。
- ``obj.method()`` 而 obj 型別未知（工廠產生的實例）只在類別本身被參照時才連得上。
- 判了但「用錯結果」：結果有被讀，但讀了之後沒拿來擋（例如只寫進 log、或條件寫反、或被下一行覆寫）——看不出來。
- 判別台：參數裡有變數就算，那個變數是不是「等一下要連的那台」看不出來。拒絕型守門（RAISE_GATES）與
  ``allow_probe=manage_state.collect_login_allowed(conn, 另一台)`` 也一樣：判的是不是同一台看不出來（複審騙法 c3b、c4b、c4d）。
- 判斷在條件分支裡（只有某些情況才判）、或只判迴圈最後一台：位置在前就算。
- 一般共用判斷（GATES）包在 try 裡、拒絕時自己 raise 再被同一個 except 吃掉（複審騙法 d09）：看不出來——
  R9 只對 RAISE_GATES 做「try 接住就不算」，GATES 的 except 多半是 fail-closed 的補判，一律當擋會誤紅。
- 指令字放在變數裡、但不是模組層字串常數（函式內組出來、從設定讀、``shutil.which("ssh")``）：認不出來
  （例外：交給 ssh_mux.run 的 argv 由出口本身代表，不必認指令字）。
- 字串拆指令只認「字串字面值／f-string／字串相加」直接 .split()；先存進變數再 split、或 f-string 開頭就是變數：認不出來。
- paramiko：SSHClient 存進物件屬性、放進容器、或從工廠以外的方式交出去：認不出來（只認同一支函式 return 出去）。
- 自己開 socket 講 SSH 協定（複審騙法 d11）、os.system 的指令字串在函式內組出來（d20）：抓不到。ping／TCP 探埠／nmap 不算登入出口（不在範圍）。
- judge_scope（名稱查詢共用範圍）巢狀使用、或用 contextvars.copy_context 把範圍帶進別的執行緒共用：本檔不檢查，靠各自的測試。
- 新的連線寫法不在上面的規則裡（新的連線套件、自己開 socket 講 SSH 協定）：抓不到，要改這支加規則。
  **新寫的連線程式不保證會被抓到**——寫了新連線方式要回來補出口規則。
- tools/ 底下的子行程工具本身不算入口（由「sys.executable 跑工具檔」那個出口代表，判斷在呼叫端）。
- 只連得上本專案後端模組；外部套件、shell 腳本、前端不在範圍。
- 入口＝沒有任何呼叫者的函式＋帶裝飾器的函式＋Thread(target=…)／submit(…)／模組層任務表裡的函式；
  用字串名字註冊的（排程表以字串存）會被當成入口——寧可多報。巢狀函式／lambda 裡的判斷不算外層判過（R8 M3c）。
"""
from __future__ import annotations

import ast
import os
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
#: 可以指到另一份程式（例如舊版本解出來的資料夾）重跑同一套檢查
BACKEND = Path(os.environ.get("VMWARE_GATE_BACKEND") or (ROOT / "APP" / "asset-module" / "backend"))

GATES = {
    ("onboard_eligibility", "vmware_targets"), ("onboard_eligibility", "login_target_refusal"),
    ("onboard_eligibility", "login_targets"), ("onboard_eligibility", "platform_refusal"),
    ("onboard_eligibility", "vmware_connect_refusal"),
    ("manage_state", "drop_vmware_targets"), ("manage_state", "_explicit_target"),
}

#: R8（M3b）：只判一半的函式不算共用判斷——名單那一半（只比 vCenter 名單／同一格）與作業系統那一半（只看登記的作業系統）。
#: 同一個函式**兩半都直接呼叫**（結果都有用到）才算擋住，位置取兩半裡較晚的那一個。
HALF_GATES = {
    "list": {("onboard_eligibility", "cell_vmware_reason"), ("collect_dispatch", "_vmware_cell"),
             ("collect_dispatch", "_vmware_cell_block"), ("collect_dispatch", "_vmware_cell_reason")},
    "os": {("collect_dispatch", "_vmware_history")},
}
_HALF_ALL = set().union(*HALF_GATES.values())

#: R8（M3a）：註冊成背景工作／排程的寫法——這些位置參照到的頂層函式一律算入口（不管有沒有別人呼叫）
_SPAWN_CALLS = {"Thread", "Timer", "submit", "spawn", "run_in_executor", "add_job", "start_new_thread"}

#: 自動規則認不出、但會連目標機或發金鑰的出口：(模組, 函式或類別) → 說明
EXTRA_SINKS = {
    ("agent_auth", "issue_host_key"): "發 agent 的主機金鑰（等於讓那台機器能把資料推進來）",
    ("transfer_runner", "AnsibleRunner"): "檔案傳送：ansible／scp 到目標機",
    ("ssh_probe", "probe_modern"): "用 importlib 載入 tools/ssh_legacy_probe.py 後直接握手（動態呼叫，自動規則連不上）",
    # R9（S3）：ssh_mux.run 照呼叫端給的 argv 跑 ssh（argv 不是字面清單時自動規則認不出指令字）——本身就算出口
    ("ssh_mux", "run"): "多工 SSH：照呼叫端組的 argv 跑 ssh（ControlMaster）",
}

_CMD_HEADS = {"ssh", "scp", "sftp", "ansible", "ansible-playbook"}
_WRAP_HEADS = {"timeout", "nice", "env", "stdbuf", "nohup", "setsid", "ionice", "sudo"}
_SHELL_RE = re.compile(r"(?:^|[\s;&|/'\"(`])(?:ssh|scp|sftp|ansible|ansible-playbook)(?:\s|$|['\"`])")
_ASYNCSSH = {"connect", "connect_reverse", "create_connection", "start_client", "SSHClientConnection"}
#: 平台判斷實問 uname 的那支：呼叫端傳 probe=lambda: None／allow_probe=False 時，這一路走不到它（見 Graph._probe_mode）
_PROBE = ("manage_state", "probe_uname")
#: R9（S2）：probe／allow_probe 放寬規則只認這三支（manage_state 的平台判斷）；別的函式帶同名參數不算
_PLATFORM_FNS = {("manage_state", "collect_platform_of"), ("manage_state", "collect_platform_explain"),
                 ("manage_state", "collect_platform_for")}
_LOGIN_ALLOWED = ("manage_state", "collect_login_allowed")
#: R9（S2）：RAISE_GATES 整行呼叫包在 try 裡、而 except 接得住它丟的拒絕例外（HTTPException 或更寬的）就不算擋
_CATCHES_REFUSAL = {"HTTPException", "StarletteHTTPException", "Exception", "BaseException"}

#: 允許不經共用判斷就走到出口的入口：(模組, 函式) → 理由。**只能減不能加**（見 ALLOW_MAX）。
#: R7：原本兩筆（routers.schedule.host_schedule_get_endpoint、v2_sections.s_schedule：schedule_inventory.detail_for
#: 傳 probe=lambda _h: None 不連線）改由上面的 probe 規則自動認出，白名單清空；
#: test_白名單兩筆的probe一定不連線 照樣釘住 schedule_inventory 每一處都傳回 None 的 lambda。
ALLOW: dict[tuple[str, str], str] = {}
ALLOW_MAX = 0

#: 人工確認清單：(模組, 函式) → 判斷在哪一行／判的是不是同一台／是不是在連線前／結果有沒有拿來擋。
#: 這些函式視為擋住它往下的所有邊。**只能減不能加**（見 MANUAL_MAX）；每筆往下任何深度要真的有呼叫共用判斷。
#: 共同形狀「先拿過濾過的目標清單，再逐台連」：清單來自一支自己直接判斷的函式（drop_vmware_targets 濾掉 VMware 後才回傳），
#: 結果就是要連的名單＝判的是同一台、在連線之前、結果拿來擋（不在清單裡的不連）。靜態分析看不出「資料從判斷流到連線」。
#: 行號是 R7（W-B122-BE-R7）當時的位置。
MANUAL: dict[tuple[str, str], str] = {
    ("transfer_service", "preflight"):
        "第 247 行 hosts = resolve_hosts(conn, ips)：resolve_hosts 第 187 行用 list_hosts（第 141 行 drop_vmware_targets）"
        "對回合格主機，有任何一台不在就整批拒絕（TransferError）；第 259 行之後才建 runner、只探測 hosts 裡的台。",
    ("transfer_service", "create_pull"):
        "第 704 行 h = resolve_hosts(conn, [ip])[0]：同上，不合格（含 VMware）丟 TransferError；第 708 行之後才建 runner 連 h。",
    ("transfer_service", "run_job"):
        "只建 runner 交給 _run_job；_run_job 第 469 行每一波開始前 wave = _drop_ineligible(conn, wave)"
        "（list_hosts→drop_vmware_targets），不在合格清單的台標失敗不傳，之後才 _host_task 連線。",
    ("transfer_service", "run_reverify"):
        "第 816 行 ok_ips 取自 list_hosts（drop_vmware_targets），讀不到＝空集合；第 824 行每台連線前 h['ip'] 不在 ok_ips 就不連"
        "（第 804 行建 runner 本身不連線）。",
    ("transfer_service", "_command_worker_run"):
        "第 959 行 eligible 取自 list_hosts（drop_vmware_targets），讀不到＝空集合；第 975 行每台執行前不在 eligible 就不執行"
        "（第 952 行建 runner 本身不連線）。",
    ("routers.transfer", "transfer_host_files"):
        "第 111 行 h = svc.resolve_hosts(conn, [ip])[0]（list_hosts→drop_vmware_targets，不合格丟例外）；第 113 行才對 h 列目錄。",
    ("account_inventory", "collect_accounts"):
        "第 644 行 targets = _targets(conn, only_serial)：_targets 第 29 行 drop_vmware_targets 濾掉 VMware 才回傳；"
        "第 658 行迴圈只連 targets 裡的台。",
    ("service_inventory", "collect_services"):
        "第 396 行 targets = _resolve_targets(...)：第 40 行 drop_vmware_targets 濾掉 VMware 才回傳；第 416 行迴圈只連 targets。",
    ("software_inventory", "collect_software"):
        "第 205 行 targets = _resolve_targets(...)：第 43 行 drop_vmware_targets 濾掉 VMware 才回傳；第 220 行迴圈只連 targets。",
    ("dir_housekeeping", "scan_host"):
        "第 440 行 host, why = _gate(conn, serial)：_gate 第 359 行 drop_vmware_targets，是 VMware 就回 why、這裡直接 return 不連；"
        "之後只對 _gate 回的 host['ip'] 連線。",
}
MANUAL_MAX = 10
#: 每筆人工確認的「判斷從哪裡來」：依序直接參照下去，最後一支要自己直接呼叫共用判斷（不然就紅——判斷被拿掉或改成間接）
MANUAL_VIA: dict[tuple[str, str], list[tuple[str, str]]] = {
    ("transfer_service", "preflight"): [("transfer_service", "resolve_hosts"), ("transfer_service", "list_hosts")],
    ("transfer_service", "create_pull"): [("transfer_service", "resolve_hosts"), ("transfer_service", "list_hosts")],
    ("transfer_service", "run_job"): [("transfer_service", "_run_job"), ("transfer_service", "_drop_ineligible"),
                                      ("transfer_service", "list_hosts")],
    ("transfer_service", "run_reverify"): [("transfer_service", "list_hosts")],
    ("transfer_service", "_command_worker_run"): [("transfer_service", "list_hosts")],
    ("routers.transfer", "transfer_host_files"): [("transfer_service", "resolve_hosts"), ("transfer_service", "list_hosts")],
    ("account_inventory", "collect_accounts"): [("account_inventory", "_targets")],
    ("service_inventory", "collect_services"): [("service_inventory", "_resolve_targets")],
    ("software_inventory", "collect_software"): [("software_inventory", "_resolve_targets")],
    ("dir_housekeeping", "scan_host"): [("dir_housekeeping", "_gate")],
}

#: 「拒絕就直接 raise」的守門包裝：呼叫它的那一行就算判過（結果不必另外接，拒絕時根本不會往下走）。
#: test_拒絕型守門包裝一定直接判而且會raise 釘住：本身要直接呼叫共用判斷、而且有 raise。
RAISE_GATES = {
    ("routers.onboard", "_login_gate"): "login_target_refusal 回 why 就寫稽核並 raise HTTPException(400)",
    ("routers.onboard", "_win_login_gate"): "login_target_refusal 回 why 就 raise HTTPException(400)",
}


# ----------------------------------------------------------------- 靜態分析
def _modules(base: Path) -> dict[str, ast.Module]:
    out = {}
    for p in sorted(base.rglob("*.py")):
        rel = p.relative_to(base)
        if any(part in {"tests", "__pycache__", ".venv", "node_modules"} for part in rel.parts):
            continue
        name = ".".join(rel.with_suffix("").parts)
        if name.endswith(".__init__"):
            name = name[: -len(".__init__")]
        out[name] = ast.parse(p.read_text(encoding="utf-8-sig"), filename=str(p))
    return out


def _pos(n) -> tuple[int, int]:
    return (getattr(n, "lineno", 0), getattr(n, "col_offset", 0))


def _str_parts(n) -> str:
    """字串運算式裡的常數部分（f-string、相加、% 格式化都拆開），拿來看裡面有沒有 ssh 這個字。"""
    return " ".join(x.value for x in ast.walk(n) if isinstance(x, ast.Constant) and isinstance(x.value, str))


def _is_const(n) -> bool:
    return all(isinstance(x, (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.expr_context))
               for x in ast.walk(n))


class Graph:
    def __init__(self, base: Path, manual: dict | None = None):
        self.manual = MANUAL if manual is None else manual
        self.mods = _modules(base)
        self.nodes: dict[tuple[str, str], ast.AST] = {}
        self.cls_methods: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
        self.edges: dict[tuple[str, str], set] = defaultdict(set)
        self.callers: dict[tuple[str, str], set] = defaultdict(set)
        self.ref_pos: dict[tuple, tuple[int, int]] = {}
        self.modes: dict[tuple, set] = defaultdict(set)
        self.psrp_client = {m: any(isinstance(x, ast.ImportFrom) and (x.module or "").startswith("pypsrp.client")
                                   for x in ast.walk(t)) for m, t in self.mods.items()}
        self.gate_pos: dict[tuple[str, str], tuple[int, int]] = {}
        self.half_pos: dict[tuple[str, str], dict[str, tuple[int, int]]] = defaultdict(dict)   # R8 M3b
        self.decorated: set = set()        # R8 M3a：帶裝飾器（路由、啟動事件、診斷註冊）的頂層函式
        self.registered: set = set()       # R8 M3a：被註冊成背景工作／排程（Thread(target=…)、submit(…)、任務表）的頂層函式
        self.consts: dict[str, dict[str, str]] = {}
        self.legacy_names: dict[str, set] = {}
        for m, tree in self.mods.items():
            cs, lg = {}, set()
            for n in tree.body:
                if isinstance(n, ast.Assign):
                    names = [t.id for t in n.targets if isinstance(t, ast.Name)]
                    if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
                        cs.update({x: n.value.value for x in names})
                    if "ssh_legacy" in _str_parts(n.value):
                        lg.update(names)
            self.consts[m], self.legacy_names[m] = cs, lg
            for n in tree.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.nodes[(m, n.name)] = n
                    if n.decorator_list:
                        self.decorated.add((m, n.name))
                elif isinstance(n, ast.ClassDef):
                    self.nodes[(m, n.name)] = n
                    for b in n.body:
                        if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            k = (m, f"{n.name}.{b.name}")
                            self.nodes[k] = b
                            self.cls_methods[(m, n.name)].append(k)
        raw = {m: self._aliases(m, tree) for m, tree in self.mods.items()}
        self.alias = {m: self._with_star(m, raw, set()) for m in self.mods}
        for m, tree in self.mods.items():
            aliases = self.alias[m]
            for n in tree.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self._scan(m, (m, n.name), n, aliases, None)
                elif isinstance(n, ast.ClassDef):
                    for k in self.cls_methods[(m, n.name)]:
                        self._edge((m, n.name), k, (0, 0))
                    for b in n.body:
                        if isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            self._scan(m, (m, f"{n.name}.{b.name}"), b, aliases, n.name)
                        else:
                            self._scan(m, (m, n.name), b, aliases, n.name)
                else:
                    # 模組層：任務表（dict／list／tuple 裡放函式）與模組層的註冊呼叫
                    self._registrations(m, n, aliases, None, module_level=True)
        # R8（M3b）：兩半都直接判過的函式才算擋住，位置取較晚的那一半
        for me, hp in self.half_pos.items():
            if len(hp) == len(HALF_GATES):
                p = max(hp.values())
                old = self.gate_pos.get(me)
                if old is None or p < old:
                    self.gate_pos[me] = p
        for a, bs in self.edges.items():
            for b in bs:
                self.callers[b].add(a)
        self.sinks, self.sink_pos = self._sinks()

    # ---------------------------------------------------------- 名字解析
    def _with_star(self, m, raw, seen) -> dict:
        """`from X import *`：X 的頂層函式／類別與 X 匯入的名字都算進來（routers 都是 from _app_shared import *）。"""
        if m in seen:
            return {}
        seen.add(m)
        out: dict = {}
        for src in raw[m].get("*", ()):
            out.update(self._with_star(src, raw, seen))
            for k in self.nodes:
                if k[0] == src and "." not in k[1]:
                    out[k[1]] = ("sym", k)
        out.update({k: v for k, v in raw[m].items() if k != "*"})
        return out

    def _aliases(self, m: str, tree) -> dict:
        al: dict = {"*": []}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    if a.name in self.mods:
                        al[a.asname or a.name.split(".")[0]] = ("mod", a.name if a.asname else a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom) and (n.module is not None or n.level):
                base = n.module or ""
                if n.level and m.count("."):
                    pkg = m.rsplit(".", n.level)[0] if n.level <= m.count(".") else ""
                    base = f"{pkg}.{base}".strip(".") if base else pkg
                for a in n.names:
                    full = f"{base}.{a.name}".strip(".")
                    if a.name == "*":
                        if base in self.mods:
                            al["*"].append(base)
                    elif full in self.mods:
                        al[a.asname or a.name] = ("mod", full)
                    elif base in self.mods:
                        al[a.asname or a.name] = ("sym", (base, a.name))
        # 模組層的別名：`_CONNECT = _default_connect`（之後呼叫 _CONNECT(...) 等於呼叫 _default_connect）
        for n in tree.body:
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Name) and (m, n.value.id) in self.nodes:
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        al[t.id] = ("sym", (m, n.value.id))
        return al

    def _target(self, m, n, aliases, cls):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if (m, n.id) in self.nodes:
                return (m, n.id)
            a = aliases.get(n.id)
            if a and a[0] == "sym" and a[1] in self.nodes:
                return a[1]
        elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            base = n.value.id
            if base in ("self", "cls") and cls and (m, f"{cls}.{n.attr}") in self.nodes:
                return (m, f"{cls}.{n.attr}")
            a = aliases.get(base)
            if a and a[0] == "mod" and (a[1], n.attr) in self.nodes:
                return (a[1], n.attr)
        return None

    def _edge(self, a, b, pos, mode="normal"):
        self.edges[a].add(b)
        self.modes[(a, b)].add(mode)
        old = self.ref_pos.get((a, b))
        if old is None or pos < old:
            self.ref_pos[(a, b)] = pos

    def _probe_mode(self, call, tgt, m, aliases, cls) -> str:
        """平台判斷的 probe 參數：``probe=lambda ...: None``／``allow_probe=False``＝這一路不實問 uname（noprobe）；
        ``probe=probe``／``allow_probe=allow_probe``＝照呼叫者的（forward）；其他＝一般。
        R9（S2）：只有被呼叫的**確實是** manage_state 的平台判斷三支（_PLATFORM_FNS）才認——自寫的同名參數函式不算。"""
        if tgt not in _PLATFORM_FNS:
            return "normal"
        kw = {k.arg: k.value for k in call.keywords}
        p, a = kw.get("probe"), kw.get("allow_probe")
        if (isinstance(p, ast.Lambda) and isinstance(p.body, ast.Constant) and p.body.value is None) or \
                (isinstance(a, ast.Constant) and a.value is False):
            return "noprobe"
        # allow_probe=manage_state.collect_login_allowed(...)：只有判過「已納管、不是 VMware」才實問
        # （collect_login_allowed → collect_dispatch._ssh_onboarded → vmware_targets＋_vmware_history；test_平台實問許可一定先判VMware 釘住）
        # R9（S2）：要解析到 manage_state.collect_login_allowed 這一支才認，同名的自寫函式不算
        if isinstance(a, ast.Call) and self._target(m, a.func, aliases, cls) == _LOGIN_ALLOWED:
            return "noprobe"
        if (isinstance(p, ast.Name) and p.id == "probe") or (isinstance(a, ast.Name) and a.id == "allow_probe"):
            return "forward"
        return "normal"

    def _registrations(self, m, node, aliases, cls, module_level: bool = False):
        """R8（M3a）：被註冊成背景工作／排程的頂層函式（算入口）。"""
        for n in ast.walk(node):
            refs = []
            if isinstance(n, ast.Call):
                f = n.func
                fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                if fname in _SPAWN_CALLS:
                    refs += list(n.args) + [k.value for k in n.keywords if k.arg in (None, "target", "func", "fn")]
            if module_level and isinstance(n, (ast.Dict, ast.List, ast.Tuple, ast.Set)):
                refs += list(n.values if isinstance(n, ast.Dict) else n.elts)
            for r in refs:
                t = self._target(m, r, aliases, cls)
                if t is not None and "." not in t[1] and \
                        isinstance(self.nodes.get(t), (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.registered.add(t)

    def _scan(self, m, me, node, aliases, cls):
        parents = {c: p for p in ast.walk(node) for c in ast.iter_child_nodes(p)}
        # R8（M3c）：巢狀函式／lambda 裡的判斷不算外層判過（巢狀函式可能根本沒被呼叫、或在連線之後才被呼叫）
        inner = set()
        for x in ast.walk(node):
            if x is not node and isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                inner.update(id(y) for y in ast.walk(x))
        self._registrations(m, node, aliases, cls)
        for n in ast.walk(node):
            tgt = self._target(m, n, aliases, cls)
            if tgt is not None and tgt != me:
                call = parents.get(n)
                mode = self._probe_mode(call, tgt, m, aliases, cls) if isinstance(call, ast.Call) and call.func is n \
                    else "normal"
                self._edge(me, tgt, _pos(n), mode)
            ft = self._target(m, n.func, aliases, cls) if isinstance(n, ast.Call) else None
            if ft is None or id(n) in inner:
                continue
            if ft in RAISE_GATES and self._in_catching_try(n, parents):
                continue                    # R9（S2）：拒絕丟出的例外當場被 except 接住＝沒擋
            if (ft in GATES or ft in RAISE_GATES) and self._gate_used(n, parents, node, discard_ok=ft in RAISE_GATES):
                old = self.gate_pos.get(me)
                if old is None or _pos(n) < old:
                    self.gate_pos[me] = _pos(n)
            elif ft in _HALF_ALL and self._gate_used(n, parents, node):
                kind = next(k for k, v in HALF_GATES.items() if ft in v)
                old = self.half_pos[me].get(kind)
                if old is None or _pos(n) < old:
                    self.half_pos[me][kind] = _pos(n)

    @staticmethod
    def _in_catching_try(call, parents) -> bool:
        """R9（S2）：這個呼叫在某個 try 的本體裡，而那個 try 的 except 接得住拒絕例外（裸 except、HTTPException、Exception…）。"""
        child, p = call, parents.get(call)
        while p is not None:
            if isinstance(p, (ast.Try, getattr(ast, "TryStar", ast.Try))) and any(child is b for b in p.body):
                for h in p.handlers:
                    if h.type is None:
                        return True
                    names = {x.id for x in ast.walk(h.type) if isinstance(x, ast.Name)} | \
                            {x.attr for x in ast.walk(h.type) if isinstance(x, ast.Attribute)}
                    if names & _CATCHES_REFUSAL:
                        return True
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return False
            child, p = p, parents.get(p)
        return False

    @staticmethod
    def _gate_used(call, parents, fn, discard_ok: bool = False) -> bool:
        """判斷的結果有沒有被用到、參數是不是不全是常數（見檔頭「被擋住」2、3）。
        discard_ok：拒絕就 raise 的守門包裝（RAISE_GATES），整行呼叫就算擋。"""
        p = parents.get(call)
        while isinstance(p, ast.Await):
            p = parents.get(p)
        if isinstance(p, ast.Expr) and not discard_ok:
            return False                                   # 整行丟掉
        if isinstance(p, ast.Assign):
            tg = p.targets
        elif isinstance(p, (ast.AnnAssign, ast.NamedExpr)):
            tg = [p.target]
        else:
            tg = None
        if tg is not None:
            ids = {x.id for t in tg for x in ast.walk(t) if isinstance(x, ast.Name)}
            after = _pos(call)
            if not any(isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id in ids and _pos(x) > after
                       for x in ast.walk(fn)):
                return False                               # 指定了但之後沒讀
        args = list(call.args)
        if args and isinstance(args[0], ast.Name) and ("conn" in args[0].id or args[0].id == "db"):
            args = args[1:]
        args += [k.value for k in call.keywords]
        return any(not _is_const(a) for a in args)

    # ---------------------------------------------------------- 出口
    def _cmd_word(self, m, e) -> str | None:
        if isinstance(e, ast.Constant) and isinstance(e.value, str):
            v = e.value
        elif isinstance(e, ast.Name) and e.id in self.consts.get(m, {}):
            v = self.consts[m][e.id]
        else:
            return None
        return v.rsplit("/", 1)[-1].strip()

    def _list_head(self, m, elts) -> str | None:
        for e in elts[:6]:
            w = self._cmd_word(m, e)
            if w in _CMD_HEADS:
                return w
            if w is not None and (w in _WRAP_HEADS or w.startswith("-") or w.replace(".", "").isdigit()):
                continue
            return None
        return None

    @staticmethod
    def _words_head(words) -> str | None:
        """R9（S3）：字串拆成字之後的指令字（同 _list_head 的包裝規則）。"""
        for w in words[:6]:
            w = w.rsplit("/", 1)[-1].strip("'\"")
            if w in _CMD_HEADS:
                return w
            if w in _WRAP_HEADS or w.startswith("-") or w.replace(".", "").isdigit():
                continue
            return None
        return None

    def _direct_sink(self, m, node):
        has_client = has_connect = False
        client_at = None
        # R9（S3）：建出 paramiko SSHClient 再交給呼叫端（return）——連線在別的函式做，建的這支就算出口
        client_names = {t.id for x in ast.walk(node) if isinstance(x, ast.Assign) and isinstance(x.value, ast.Call)
                        and (getattr(x.value.func, "attr", None) or getattr(x.value.func, "id", None)) == "SSHClient"
                        for t in x.targets if isinstance(t, ast.Name)}
        returned = next((x for x in ast.walk(node) if isinstance(x, ast.Return) and x.value is not None and (
            (isinstance(x.value, ast.Call) and
             (getattr(x.value.func, "attr", None) or getattr(x.value.func, "id", None)) == "SSHClient")
            or (isinstance(x.value, ast.Name) and x.value.id in client_names))), None)
        imports_psrp_client = self.psrp_client[m]
        in_compare = {id(c) for x in ast.walk(node) if isinstance(x, ast.Compare) for c in x.comparators}
        for n in ast.walk(node):
            # `route in (ROUTE_SSH, ROUTE_WINRM)` 這種比對用的 tuple 不是指令
            if isinstance(n, (ast.List, ast.Tuple)) and n.elts and id(n) not in in_compare:
                w = self._list_head(m, n.elts)
                if w:
                    return f"執行 {w} 指令", _pos(n)
                e0 = n.elts[0]
                if isinstance(e0, ast.Attribute) and e0.attr == "executable" and \
                        isinstance(e0.value, ast.Name) and e0.value.id == "sys":
                    if any("ssh_legacy" in _str_parts(x) or
                           any(isinstance(y, ast.Name) and y.id in self.legacy_names.get(m, ()) for y in ast.walk(x))
                           for x in n.elts[1:]):
                        return "子行程跑 ssh 工具檔（sys.executable tools/ssh_legacy_*）", _pos(n)
            if isinstance(n, ast.Call):
                f = n.func
                fname = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                fbase = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else None
                if fname in ("append", "insert") and n.args:
                    w = self._cmd_word(m, n.args[-1])
                    if w in _CMD_HEADS:
                        return f"組指令加入 {w}", _pos(n)
                shell = any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True
                            for k in n.keywords)
                if (shell or (fbase == "os" and fname in ("system", "popen"))) and n.args \
                        and _SHELL_RE.search(" " + _str_parts(n.args[0]) + " "):
                    return "shell 字串裡跑 ssh", _pos(n)
                # R9（S3）："ssh …".split()／shlex.split("ssh …")：拆出來的第一個字（略過包裝）是 ssh 類
                if fname == "split" and not n.args and isinstance(f, ast.Attribute) and \
                        isinstance(f.value, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                    w = self._words_head(_str_parts(f.value).split())
                    if w:
                        return f"字串拆成 {w} 指令", _pos(n)
                if fname == "split" and fbase == "shlex" and n.args:
                    w = self._words_head(_str_parts(n.args[0]).split())
                    if w:
                        return f"shlex 拆成 {w} 指令", _pos(n)
                # R9（S3）：asyncio 子行程跑 ssh 類（exec：位置參數就是指令列表；shell：字串裡有 ssh）
                if fname == "create_subprocess_exec" and n.args:
                    w = self._list_head(m, n.args)
                    if w:
                        return f"asyncio 子行程跑 {w}", _pos(n)
                if fname == "create_subprocess_shell" and n.args and _SHELL_RE.search(" " + _str_parts(n.args[0]) + " "):
                    return "asyncio shell 字串裡跑 ssh", _pos(n)
                if fname == "WSMan":
                    return "WinRM（WSMan）連線", _pos(n)
                if fname == "Client" and imports_psrp_client:
                    return "WinRM（pypsrp Client）連線", _pos(n)
                if fname == "Transport" and fbase == "paramiko":
                    return "paramiko Transport 連線", _pos(n)
                if fbase == "asyncssh" and fname in _ASYNCSSH:
                    return "asyncssh 連線", _pos(n)
                if fname == "SSHClient":
                    has_client = True
                    client_at = client_at or _pos(n)
                if fname == "connect":
                    has_connect = True
        if has_client and has_connect:
            return "paramiko SSH 連線", client_at
        if returned is not None:
            return "建出 paramiko SSHClient 交給呼叫端連線", _pos(returned)
        return None

    def _sinks(self):
        out, pos = {}, {}
        for k, node in self.nodes.items():
            if isinstance(node, ast.ClassDef):
                continue
            got = self._direct_sink(k[0], node)
            if got:
                out[k], pos[k] = got
        for k, why in EXTRA_SINKS.items():
            if k in self.nodes:
                out[k], pos[k] = why, (0, 0)
        for c, ms in self.cls_methods.items():
            if c not in out and any(x in out for x in ms):
                out[c], pos[c] = "類別的方法會連線", (0, 0)
        return out, pos

    # ---------------------------------------------------------- 路徑
    def blocked(self, k, t) -> bool:
        if k in self.manual:
            return True
        gp = self.gate_pos.get(k)
        return gp is not None and gp < self.ref_pos.get((k, t), (0, 0))

    def self_gated_sink(self, k) -> bool:
        gp = self.gate_pos.get(k)
        return k in self.manual or (gp is not None and gp < self.sink_pos.get(k, (0, 0)))

    def reaches_gate(self, k) -> bool:
        """往下任何深度有沒有呼叫共用判斷（人工確認清單的健檢用，不拿來放行）。"""
        seen, st = {k}, [k]
        while st:
            x = st.pop()
            for t in self.edges.get(x, ()):
                if t in GATES:
                    return True
                if t not in seen:
                    seen.add(t)
                    st.append(t)
        return False

    def entries(self):
        """入口：沒有人呼叫的函式；R8（M3a）另外加上帶裝飾器（路由、啟動事件）與被註冊成背景工作／排程的頂層函式——
        不管有沒有別人呼叫（同一支函式可能被路由直接打、也被別的函式呼叫，呼叫者判過不代表路由那條判過）。"""
        return sorted(k for k in self.nodes
                      if (not self.callers.get(k) or k in self.decorated or k in self.registered)
                      and k not in GATES and not k[0].startswith("tools."))

    def ungated_path(self, start):
        """從 start 出發、沒有被擋住就走得到出口的一條路（找不到回 None）。"""
        if start in GATES:
            return None
        seen = {(start, "normal")}
        stack = [(start, "normal", [start])]
        while stack:
            k, st, path = stack.pop()
            if k in self.sinks and not self.self_gated_sink(k):
                return path
            for t in sorted(self.edges.get(k, ())):
                if t in GATES or t in RAISE_GATES or self.blocked(k, t):
                    continue
                if st == "noprobe" and t == _PROBE:
                    continue                    # 呼叫端給了 probe=lambda: None／allow_probe=False，這一路不實問 uname
                for mode in self.modes.get((k, t), {"normal"}):
                    ns = st if mode == "forward" else mode
                    if (t, ns) in seen:
                        continue
                    seen.add((t, ns))
                    stack.append((t, ns, path + [t]))
        return None


_G: Graph | None = None


def graph() -> Graph:
    global _G
    if _G is None:
        _G = Graph(BACKEND)
    return _G


def violations(g: Graph | None = None) -> dict:
    g = g or graph()
    out = {}
    for e in g.entries():
        p = g.ungated_path(e)
        if p:
            out[e] = p
    return out


def _fmt(path, g) -> str:
    chain = " → ".join(f"{m}.{f}" for m, f in path)
    return f"{chain}（出口：{g.sinks.get(path[-1])}）"


# ----------------------------------------------------------------- 測試
def test_出口清單抓得到已知的連線函式():
    g = graph()
    for k in [("onboard_engine", "_ssh_connect"), ("manage_state", "SSHRunner"), ("winrm_collector", "_psrp_run"),
              ("agent_auth", "issue_host_key"), ("ssh_probe", "probe_legacy"), ("ssh_probe", "probe_modern"),
              ("san_collector", "collect_legacy")]:
        assert k in g.sinks, k
    assert ("collector_env", "selfcheck") not in g.sinks        # 只建 SSHClient 物件檢查套件，不連線


def test_所有會連線的入口都過VMware判斷():
    g = graph()
    bad = {k: p for k, p in violations(g).items() if k not in ALLOW}
    msg = "\n".join(f"- 入口 {m}.{f}：{_fmt(p, g)}" for (m, f), p in sorted(bad.items()))
    assert not bad, ("下列入口沒有在連線前直接判 VMware（天條，R7 嚴格版：要在同一條路上某個函式裡、往下呼叫之前判，並用結果擋）。"
                     "請呼叫 onboard_eligibility.vmware_connect_refusal／vmware_targets／login_target_refusal 或 "
                     "manage_state.drop_vmware_targets；確定不必判的寫進 ALLOW、結構上過不了但人工確認正確的寫進 MANUAL，"
                     f"都要附理由：\n{msg}")


def test_白名單每筆都有理由_而且只能減不能加():
    assert len(ALLOW) <= ALLOW_MAX, f"ALLOW 有 {len(ALLOW)} 筆，上限 {ALLOW_MAX}：要加白名單得改 ALLOW_MAX（一個天條決定）"
    for k, why in ALLOW.items():
        assert isinstance(why, str) and len(why.strip()) >= 6, f"{k} 的白名單理由太短"


def test_白名單沒有過期的():
    g = graph()
    v = violations(g)
    stale = [k for k in ALLOW if k not in v]
    assert not stale, f"這些白名單已經不會走到出口（或已經有判斷），請拿掉：{stale}"


def test_人工確認清單_只能減不能加_每筆有理由而且真的有判斷():
    assert len(MANUAL) <= MANUAL_MAX, f"MANUAL 有 {len(MANUAL)} 筆，上限 {MANUAL_MAX}：要加得改 MANUAL_MAX（一個天條決定）"
    g = graph()
    for k, why in MANUAL.items():
        assert k in g.nodes, f"人工確認清單的 {k} 已經不存在，請拿掉"
        assert isinstance(why, str) and len(why.strip()) >= 20, \
            f"{k} 的理由太短（要寫判斷在哪一行、是不是同一台、是不是在連線前、結果有沒有拿來擋）"
        assert g.reaches_gate(k), f"人工確認清單的 {k} 往下已經沒有呼叫任何共用判斷——判斷被拿掉了？"


def test_人工確認清單沒有過期的():
    """拿掉任一筆，違規要變多；不變多＝那筆已經不需要了（例如入口已經直接判），請拿掉。"""
    g = graph()
    base = set(violations(g))
    orig = g.manual
    try:
        for k in MANUAL:
            g.manual = {x: y for x, y in MANUAL.items() if x != k}
            assert set(violations(g)) - base, f"人工確認清單的 {k} 拿掉也不會多紅，請拿掉"
    finally:
        g.manual = orig


def test_人工確認清單_判斷來源一路直接參照_最後一支自己直接判():
    g = graph()
    assert set(MANUAL_VIA) == set(MANUAL), "MANUAL 每一筆都要在 MANUAL_VIA 寫判斷從哪裡來"
    for k, chain in MANUAL_VIA.items():
        prev = k
        for x in chain:
            assert x in g.edges.get(prev, ()), f"人工確認 {k}：{prev} 已經不再呼叫 {x}——判斷來源變了，請重看這筆"
            prev = x
        assert prev in g.gate_pos, f"人工確認 {k}：{prev} 已經不自己直接呼叫共用判斷（或結果沒用到）——請重看這筆"


def test_拒絕型守門包裝一定直接判而且會raise():
    g = graph()
    for k in RAISE_GATES:
        assert k in g.gate_pos, f"{k} 不再直接呼叫共用判斷（或結果沒用到）"
        assert any(isinstance(n, ast.Raise) for n in ast.walk(g.nodes[k])), f"{k} 拒絕時不再 raise——呼叫端整行呼叫就不算擋了"


def test_平台實問許可一定先判VMware():
    """allow_probe=collect_login_allowed(...) 被當成「這一路不會對 VMware 實問 uname」——前提是它真的判過 VMware。"""
    g = graph()
    assert ("collect_dispatch", "_ssh_onboarded") in g.edges.get(("manage_state", "collect_login_allowed"), ())
    assert ("collect_dispatch", "_ssh_onboarded") in g.gate_pos, "_ssh_onboarded 不再直接判 VMware（vmware_targets）"


def test_judge_for_asset單獨使用不算過():
    assert ("onboard_eligibility", "judge_for_asset") not in GATES
    assert ("onboard_engine", "platform_refusal") not in GATES


def test_白名單兩筆的probe一定不連線():
    """ALLOW 那兩筆的理由是「schedule_inventory 呼叫 collect_platform_of 時傳 probe=lambda _h: None」——
    這裡把 schedule_inventory 裡每一處 collect_platform_of 都釘住：一定要傳 probe，而且是回 None 的 lambda。"""
    tree = graph().mods["schedule_inventory"]
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "collect_platform_of"]
    assert len(calls) >= 2, "schedule_inventory 裡 collect_platform_of 的呼叫少了——白名單理由要重看"
    for c in calls:
        p = {k.arg: k.value for k in c.keywords}.get("probe")
        assert isinstance(p, ast.Lambda), \
            f"schedule_inventory 第 {c.lineno} 行 collect_platform_of 沒傳 probe=lambda（會實問 uname＝連線）"
        assert isinstance(p.body, ast.Constant) and p.body.value is None, \
            f"schedule_inventory 第 {c.lineno} 行的 probe 不是回 None 的 lambda"
