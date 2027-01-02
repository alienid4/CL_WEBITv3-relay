"""這台機器「可不可以被納管」——以資產庫登記的作業系統為準的白名單。

## 為什麼要有這一支（2026-09-08 使用者拍板）

批次納管原本只看「有沒有開 22」。問題是**一大堆不是伺服器的東西也開 22**：
交換器、儲存設備、F5、FortiGate、KVM 切換器、還有伺服器的管理卡（iDRAC）。
它們都吃 SSH、banner 也常自報 Linux/Unix，`useradd` 下去有的還會成功。

查 221 實際資料（4784 筆）之後才知道規模——`os` 欄不是伺服器作業系統的有 1051 筆：

    128 網路設備   83 儲存設備   52 Idrac(BMC)   30 APIC   cisco/juniper/HP 交換器
    21 V7R3 / 18 V7R5(IBM i)   6 BIG-IP   6 fortigate   8 ATEN(KVM)   Avamar

**為什麼是白名單不是黑名單**：上面那些值我一個也猜不到，黑名單漏掉一個廠牌
就是在網通設備上建帳號。白名單的失敗方向是「不認得就跳過」，那是對的方向。

## CoreOS／RHCOS 要單獨排除

221 上有約 167 台 CoreOS／RHCOS，那是 **OpenShift 節點**。它們**確實是 Linux、
SSH 進得去、useradd 也會成功**，所以任何「像 Linux 就納管」的判法都會掃到它們。
但 CoreOS 是不可變作業系統，本機帳號會在節點重佈時消失（收集之後會無聲失效），
而且那批機器歸 OpenShift 管。使用者 2026-09-08 原話：「CoreOS／RHCOS不能動他們」。

所以順序很重要：**先比對不可變清單，再比對 Linux 清單**。

## 這裡只回答「可不可以」，不回答「要不要」

環境別（正式／備援不碰）是另一層判斷，留在 batch_onboard_service。
一個函式只回答一件事，兩件混在一起以後沒人敢改。
"""
from __future__ import annotations

import re

#: 不可變作業系統：是 Linux，但**不可以**在上面建本機帳號（見模組說明）。
#: 一定要排在 LINUX_OK 前面比對——"Container Linux" 也會命中 LINUX_OK。
IMMUTABLE_OS = re.compile(
    r"coreos|rhcos|flatcar|container\s*linux|talos|bottlerocket", re.I)

#: 可以納管的伺服器 Linux。白名單：**不在這裡面的一律不跑**。
#: 結尾那個泛用的 `linux` 是給「Linux」「SUSE Linux Enterprise」這類寫法的，
#: 放最後，而且前面已經先擋掉不可變 OS 與設備。
LINUX_OK = re.compile(
    r"red\s*hat|rhel|centos|rocky|almalinux|oracle\s*linux|"
    r"debian|ubuntu|suse|sles|linux", re.I)

WINDOWS_OS = re.compile(r"windows", re.I)

#: 儲存設備：從 appliance 裡獨立出來（2026-10-13 使用者：「是 storage
#: 你怎麼抓不出來，可把 storage 獨立分類出來」）。原本網通／儲存／管理卡全擠在
#: appliance 一類，看不出哪些是儲存——221 實際資料裡儲存設備就有 83 筆。
#:
#: 規則用 `system_stats.STORAGE_RE`——**全站只有一條**。分佈統計的 Storage 分群、
#: pipeline 的 Storage/SAN 類別讀的是同一條；在這裡另寫一套會變成同一件事兩個
#: 答案，改了一邊另一邊靜靜地不一致。
#:
#: 比對順序必須在 WINDOWS_OS 之後：STORAGE_RE 含裸的 `storage`，順序寫錯會把
#: 「Windows Storage Server」這台 Windows 伺服器吃掉，漏掉一台該納管的機器。
def _storage_re():
    import system_stats
    return system_stats.STORAGE_RE

#: 是 Linux（或自稱 Linux），但**不走這支建帳號**的平台（2026-10-22 使用者：「做」）：
#:   - Oracle Linux（含 ODA／Exadata）：平台白名單 10-19 就擋了（onboard_engine），分類這層要一致，
#:     不然 2-1 擺在 SSH 頁簽、首頁算「可納管」，一按納管才被白名單拒
#:   - OS 欄寫「客製」：廠商客製系統（FireEye客製化系統(Linux)、Apex客製化系統(Linux)）
#:     ⚠️ 不可以抓「Apex」這個字——資產用途裡的 Apex 是防毒（Trend Apex One），會誤擋 Windows
#:   - ApplianceOS：設備自帶的作業系統
#: 一定要排在 LINUX_OK 前面比對——它們的字樣多半帶 Linux。結論是 appliance（擋），不是新類別：
#: classify_os 的讀者很多，多一個值它們會收到認不得的類別（見 KIND_NETWORK 那段）。
VENDOR_PLATFORM_OS = re.compile(r"oracle\s*(enterprise\s*)?linux|客製|appliance\s*os", re.I)

AIX_OS = re.compile(r"\baix\b", re.I)
ESXI_OS = re.compile(r"esxi|vmware", re.I)

#: 空值的各種寫法。人工填表填出來的，不是程式產的，所以要寬一點。
_BLANK = {"", "-", "--", "n/a", "na", "n.a.", "無", "不明", "未知"}


def is_blank_name(name) -> bool:
    """W-B122-BE-R11（2.122.1）：主機名欄是不是「沒填」的佔位字（`N/A`、`-`、`無`…，清單＝_BLANK，比對前小寫、去前後空白）。
    佔位字**不是名字**：不拿去比資產登記的主機名、不比 vCenter ESXi 名單、不做名稱正解。
    以前單台判斷把主機名 `N/A` 也當身分，全庫只要有一筆主機名 `N/A` 的 ESXi 登記，所有主機名寫 `N/A` 的一般主機都被當成同一台 VMware。
    VMware 設備本身靠作業系統／類別／位址判，不靠名字，所以排除佔位字不會讓它漏擋。
    R11b（審查退回）：只有「不可能是連線目標」的字才算——在 _BLANK 裡、**而且**不是合法主機名格式（is_hostname，
    先去掉結尾句點，跟 vmware_targets 解析前的處理一樣）。`na`、`n.a.` 是合法主機名，公司 DNS 的搜尋尾碼可能把它解析到
    某台 ESXi，也可能真有 ESXi 叫 `na`，所以照舊當名字比、該解析就解析（寧可多擋）。
    算佔位字：""、-、--、n/a、無、不明、未知；不算：na、n.a.（test_b122_r11b 釘住兩組）。"""
    s = str(name if name is not None else "").strip()
    return s.lower() in _BLANK and not is_hostname(s.rstrip("."))


def classify_os(os_text: str | None) -> tuple[str, str]:
    """回 (類別, 給人看的理由)。

    類別：
      linux      —— 可以走這支批次納管
      immutable  —— 是 Linux 但不可以動（OpenShift 節點）
      windows    —— 走 WinRM，不是這支
      aix        —— 走 ksh 腳本，不是這支
      esxi       —— 虛擬化平台本身，不納管
      appliance  —— 認不出來的：網通／儲存／管理卡等設備
      unknown    —— 資產庫沒填作業系統，無從判斷
    """
    raw = (os_text or "").strip()
    if raw.lower() in _BLANK:
        return "unknown", "資產庫沒填作業系統——判不出這是伺服器還是設備，不自動納管"
    if IMMUTABLE_OS.search(raw):
        return "immutable", (
            f"{raw}——OpenShift 節點（不可變作業系統）。"
            "本機帳號會在節點重佈時消失，且該批機器歸 OpenShift 管，不納管")
    if ESXI_OS.search(raw):
        return "esxi", f"{raw}——虛擬化平台本身，不建本機帳號"
    if WINDOWS_OS.search(raw):
        return "windows", f"{raw}——要走 WinRM 流程，這支不做"
    if AIX_OS.search(raw):
        return "aix", f"{raw}——AIX 要走 ksh 腳本，批次這支只做 Linux"
    if _storage_re().search(raw):
        return "storage", f"{raw}——儲存設備，不建本機帳號"
    if LINUX_OK.search(raw):
        return "linux", raw
    return "appliance", (
        f"{raw}——不在可納管的作業系統清單裡（網通／儲存／管理卡之類的設備）。"
        "認不出來就不碰，不是漏掉")


def eligibility_os(os_text: str | None) -> tuple[str, str]:
    """「能不能納管」用的分類：classify_os 再加一層廠商平台（VENDOR_PLATFORM_OS）→ appliance。

    為什麼不直接改 classify_os：它也是**作業系統分類**的唯一來源（pipeline 的 OS 類型、
    帳號盤點的 OS 桶）。Oracle Linux 是 Linux 沒錯，只是不走這套納管——改 classify_os 會把它
    在作業系統統計裡變成「設備」，那是錯的。擋不擋只在這一層決定。
    """
    kind, why = classify_os(os_text)
    raw = (os_text or "").strip()
    if kind == "linux" and VENDOR_PLATFORM_OS.search(raw):
        return "appliance", (
            f"{raw}——廠商平台（Oracle Linux／客製系統／設備自帶 OS），另有納管方式，不建本機帳號")
    return kind, why


def is_onboardable(os_text: str | None) -> bool:
    """只有明確認得出是伺服器 Linux 才回 True。**認不出來一律 False。**"""
    return eligibility_os(os_text)[0] == "linux"


# ===== 收集分派用：這台「不可以納管」嗎？（2026-09-14）=====
# 使用者：「很明顯看得出是 VMware，可能是 ESXi……雖然它有 SSH，但應該要有一個標記，
# 這樣我就會不去納管它」「我的定義雖然是 Linux，但這種設備我不能納管」。
#
# 收集分派（/adopt 的收集結果表）原本只看 22 有沒有開，開了就去試連、就列進「要憑證」。
# 批次納管那支已經照作業系統白名單擋了，但分派表沒有，畫面上看不出哪台是 ESXi。
#
# 證據兩種，任一成立就不納管，理由寫清楚是哪一種：
#   1. 資產庫登記的作業系統（classify_os）是 ESXi／OpenShift 節點／設備
#   2. vCenter（RVTools）匯入把這台列為 ESXi 主機——作業系統欄沒填或填錯也抓得到

import json as _json
import re as _re

#: 不納管的類別 → 給人看的標籤。**公開名稱**：收集分派要用它把不納管的那幾台
#: 拆成「儲存幾台、ESXi 幾台」（2026-10-13 使用者：統計方塊是合計的，看不出其中
#: 幾台是儲存設備）。呼叫端一律用這個名字，不要去存取底線開頭的私有名。
#:
#: ⚠️ 這張表的鍵**就是** `classify_os` 會回的類別，而 `not_onboardable()` 靠
#: `kind in NOT_ONBOARDABLE_LABEL` 決定要不要擋——所以不要把 classify_os
#: 不會回的值塞進來（banner 自報的那一類見下面的 KIND_BANNER）。
NOT_ONBOARDABLE_LABEL = {
    "esxi": "VMware ESXi",
    "immutable": "OpenShift 節點",
    "storage": "儲存設備",
    "appliance": "設備（不在可納管作業系統清單）",
}

#: SSH banner 自報身分而擋下來的那一類（見本檔最後的 `product_from_banner`）。
#: 它不是 `classify_os` 的結論，所以**刻意不放進 NOT_ONBOARDABLE_LABEL**。
#:
#: 為什麼要給它一個類別：分派結果的「不納管」方塊要拆成各類別的數字，
#: 如果 banner 擋下來的那幾台沒有類別，拆出來的小計就加不回方塊上的總數——
#: 使用者看到「不納管 11」底下只列到 8，只能自己猜剩下 3 台去哪了。
KIND_BANNER = "banner"
_KIND_BANNER_LABEL = "SSH banner 自報的設備"

#: 網路設備：從 appliance 裡再拆出來（2026-10-13 使用者：/adopt 的「SSH 收集」頁簽
#: 混著 Aruba 等網路設備，要獨立一個頁簽看得出幾台）。
#:
#: ⚠️ **不另寫規則**：「這是不是網路設備」全站只有一份——`manage_state._PLATFORM_RULES`
#: 的「網路設備」那一條（首頁平台統計、pipeline 的 OS 類型漏斗都讀它，使用者 2026-08-13
#: 逐條補過 aruba／fortinet／f5／big-ip…）。這裡只是呼叫 `manage_state.platform_of`。
#:
#: 為什麼不改 `classify_os` 讓它直接回 network：classify_os 的 appliance 有很多讀者
#: （pipeline 的 OS 漏斗、批次納管、manage_state），它們各自再細分；在這裡多一個類別
#: 會讓那些讀者突然收到認不得的值。所以只在「不納管的類別」這一層細分——
#: **擋不擋的結論不變**（appliance 本來就擋），變的只是擋下來之後歸哪一類。
#:
#: 也**不**從資產名稱／用途（自由文字）推網路設備：「網管主機」「網路監控」那種
#: 用途寫在一般 Linux 伺服器上很常見，拿來擋會把該納管的伺服器擋掉。
KIND_NETWORK = "network"
_KIND_NETWORK_LABEL = "網路設備"
_ARUBA_NAME = _re.compile(r"aruba|airwave", _re.I)


def is_network_device(text) -> bool:
    """這段文字（作業系統欄／banner 自報的產品名）是不是網路設備。規則見 KIND_NETWORK。"""
    if not text:
        return False
    import manage_state
    return manage_state.platform_of(str(text)) == "網路設備"


def kind_from_banner(product) -> str:
    """SSH banner 自報的產品名 → 不納管的類別。

    banner 認得出來的東西多半有明確歸屬（NetApp 是儲存、Cisco 是網路設備、ESXi 是 ESXi），
    一律丟進「banner」會讓 /adopt 的儲存／網路／ESXi 頁簽漏算這幾台。
    儲存與網路都用全站唯一那條規則判；ESXi 只認產品名寫明 ESXi 的——
    `VMware Avi Load Balancer` 也帶 VMware 字樣，但它是負載平衡器，不是虛擬化平台。
    認不出歸屬的（iDRAC、Avi、FortiGate…）維持 banner。
    """
    p = str(product or "")
    if not p:
        return KIND_BANNER
    import system_stats
    if system_stats.STORAGE_RE.search(p):
        return "storage"
    if _re.search(r"\besxi\b", p, _re.I):
        return "esxi"
    if is_network_device(p):
        return KIND_NETWORK
    return KIND_BANNER


def kind_label(kind) -> str:
    """不納管類別 → 給人看的標籤。

    認不出來的類別**回原字串**，不回空字串也不丟例外：這是顯示用的，
    吞掉未知類別只會讓畫面少一格數字、對不上總數，比印出生字串更難查。
    """
    if kind == KIND_BANNER:
        return _KIND_BANNER_LABEL
    if kind == KIND_NETWORK:
        return _KIND_NETWORK_LABEL
    return NOT_ONBOARDABLE_LABEL.get(kind) or str(kind or "")


#: 自由文字（資產名稱／用途）只採信這幾種**正面認出來**的結論。
#: 不含 appliance——那一類代表「認不出來」，不是證據。
_FROM_FREE_TEXT = ("storage", "esxi", "immutable")

_IPV4 = _re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _name_keys(name) -> set[str]:
    """主機名比對鍵：原字串大寫＋去網域的短名（IP 不去網域，不然 10.x 會變成 10）。"""
    s = str(name or "").strip().upper()
    if not s:
        return set()
    if _IPV4.match(s):
        return {s}
    # [B-03] 以前「見點就砍」（s.split(".")[0]）：堆疊成員「…-254.254-1／-2」會被砍成同一個短名。
    # 改用 system_stats.strip_domain——只有真的網域才去，跟全站「同一台」的判斷同一條。
    import system_stats
    return {s, system_stats.strip_domain(s)}


def esxi_host_names(conn) -> set[str]:
    """vCenter（RVTools）匯入裡被列為 ESXi 主機的名字／IP（正規化後）。
    2.070.x：同一個請求範圍內只掃一次 source_record（fleet_cache.scope_memo；主機履歷一次請求原本掃兩、三次），回拷貝。
    沒有請求範圍、或連線自己寫過時照舊每次重掃。"""
    import fleet_cache

    return set(fleet_cache.scope_memo(conn, "onboard_eligibility.esxi_host_names", lambda: _esxi_host_names(conn)))


def _no_such_table(exc: BaseException) -> bool:
    """只有「沒有這張表」（舊庫）才算沒有證據；鎖庫、I/O 錯、檔案壞掉都不算（跟 collect_dispatch._sqlite_no_table 同一條）。"""
    import sqlite3

    return isinstance(exc, sqlite3.OperationalError) and "no such table" in str(exc).lower()


def _esxi_host_names(conn) -> set[str]:
    """W-B122-BE (1)（天條 fail-closed）：只容忍舊庫沒有 source_record 表（＝沒有名單證據，回空）；
    其他資料庫錯誤一律往上拋——以前全部吞成空名單，只靠 vCenter 名單才認得出的 ESXi 就會被當一般主機。
    fleet_cache.scope_memo 遇到例外不會存（例外發生在指派之前），下一次照樣重讀。"""
    out: set[str] = set()
    try:
        rows = conn.execute(
            "SELECT payload FROM source_record WHERE source = 'vcenter'").fetchall()
    except Exception as exc:  # noqa: BLE001 - 只放過「沒有這張表」，其他往上拋（見上）
        if _no_such_table(exc):
            return out
        # W-B122-BE-R5 (3)：往上拋之前留後端日誌（只寫例外型別，不寫資料）——呼叫端 fail-closed，運維要看得到為什麼
        import logging
        logging.getLogger("onboard_eligibility").warning(
            "讀 vCenter ESXi 名單失敗（%s: %s），往上拋由呼叫端擋下（不當成空名單）", type(exc).__name__, exc)
        raise
    for r in rows:
        try:
            d = _json.loads(r[0] or "{}")
        except (ValueError, TypeError):
            continue
        # R11：名單上寫 `N/A` 這類佔位字的不收（不然主機名也是佔位字的一般主機都會「在名單上」）
        if isinstance(d, dict) and d.get("esxi_host") and not is_blank_name(d["esxi_host"]):
            out |= _name_keys(d["esxi_host"])
    return out


def not_onboardable(os_text, hostname=None, ip=None,
                    esxi_names=frozenset(), extra_text=None, purpose=None) -> tuple[str, str, str] | None:
    """回 (類別, 標籤, 依據)；可以試著納管就回 None。

    `extra_text` = 資產名稱＋資產用途（2026-10-13）。
    `purpose` = 資產用途本身（2.114.1 U91）：寫明是 OCP 叢集節點（Master／Worker／Infra）就擋，
    即使作業系統欄登記成 RHEL 或 Windows（見 is_ocp_node_purpose）。
    使用者指著一台 EMC UnityXT480 NAS 問「是 storage 你怎麼抓不出來」——
    它的作業系統欄是 `N/A`，classify_os 只讀 os 欄，所以回 unknown；
    但「EMC UnityXT480 NAS (iSCSI target)」就寫在資產用途裡，證據一直都在，
    只是判定的人沒去看（normalize_model 早就靠這兩欄猜出 "…storage"）。

    ⚠️ 只有 os 欄判不出來（unknown）時才看這兩欄，而且**只採信會擋下來的結論**：
    資產用途寫著 Linux 不能拿來當「可以納管」的憑據——那兩欄是人填的自由文字，
    拿它開門風險不對稱。失敗方向維持「漏標」。
    """
    kind, why = eligibility_os(os_text)
    if kind == "appliance" and is_network_device(os_text):
        # 擋的結論跟 appliance 一樣，只是歸到網路設備這一類（見 KIND_NETWORK）
        return KIND_NETWORK, _KIND_NETWORK_LABEL, f"依據：資產登記的作業系統「{why}」"
    if kind in NOT_ONBOARDABLE_LABEL:
        return kind, NOT_ONBOARDABLE_LABEL[kind], f"依據：資產登記的作業系統「{why}」"
    if kind == "unknown" and extra_text:
        k2, why2 = classify_os(extra_text)
        # 只收**正面認出來**的類別。appliance 的語意是「不在白名單、認不出來」，
        # 套在自由文字上會把「測試機」這種什麼都沒講的用途也判成設備——那是
        # 把「不知道」當成「知道它不是伺服器」，方向相反。
        if k2 in _FROM_FREE_TEXT:
            return k2, NOT_ONBOARDABLE_LABEL[k2], (
                f"依據：作業系統欄沒填，但資產名稱／用途寫著「{why2}」")
    if kind == "unknown":
        # Aruba（Aruba_Airwave 那種 OS 填 N/A 的，2026-10-22）：只收 aruba／airwave 這兩個廠牌字，
        # 不用 is_network_device——那套有 ios／f5 這種短字，套在自由文字上太容易誤中
        for t in (hostname, extra_text):
            if t and _ARUBA_NAME.search(str(t)):
                return KIND_NETWORK, _KIND_NETWORK_LABEL, (
                    f"依據：作業系統欄沒填，但名稱寫著「{t}」（Aruba 網路設備）")
    if esxi_names and ((_name_keys(hostname) | _name_keys(ip)) & set(esxi_names)):
        return "esxi", NOT_ONBOARDABLE_LABEL["esxi"], (
            "依據：vCenter（RVTools）匯入把它列為 ESXi 主機——虛擬化平台本身，不建本機帳號")
    # 主機名稱有 OCP 字樣（2026-10-22 使用者：「這些有 OCP 字眼都應該算在 OCP，不能算納管失敗，
    # 他本來就不能納管」）：公司 OCP 叢集節點的 FQDN 帶 `.ocpt.`／`.ocp.`，作業系統欄卻登記成 Linux。
    # 放在最後：VMware（vCenter 名單、登記 OS）等正面判定優先（天條順序）。
    if is_ocp_name(hostname):
        return "immutable", NOT_ONBOARDABLE_LABEL["immutable"], f"{OCP_NAME_WHY}「{hostname}」"
    # 用途寫明 OCP 節點（2.114.1 U91）：只改判伺服器 OS／空白（AIX、設備走到這之前已經回了或不改判），
    # 主機名稱有 VMware 字樣的不改判（天條；judge_for_asset 再用完整的 row_vmware_signal 補一層）
    if (kind in ("linux", "windows", "unknown") and is_ocp_node_purpose(purpose)
            and not VMWARE_TEXT.search(str(hostname or ""))):
        return "immutable", NOT_ONBOARDABLE_LABEL["immutable"], f"{OCP_PURPOSE_WHY}「{str(purpose).strip()}」"
    return None


#: 名稱裡的 OCP：要是一段的開頭（`.ocpt.`、`ocp-`、`OCP01`），不抓字中間的（`docp`、`mocpx`）
_OCP_NAME = _re.compile(r"(?<![a-z0-9])ocp", _re.I)
OCP_NAME_WHY = "依據：主機名稱有 OCP 字樣（OpenShift 叢集節點）"


def is_ocp_name(name) -> bool:
    return bool(name) and bool(_OCP_NAME.search(str(name)))


# ===== 從 CIA「用途」欄認 OCP 節點（2.114.1，U91）=====
# 實查：OCP 節點的作業系統欄常登記成「Red Hat Enterprise Linux 8」（甚至一台寫 Windows），
# 但用途欄寫著「OCP 4.12 <叢集> Master01／worker01／Infra01」「OCP Master (<叢集>)」——證據在用途欄。
# 只認「OCP 字樣＋節點角色字」；同一批裡的 Bastion、kong、AP、gateway、跑在叢集旁的應用（DB、Jenkins…）
# 是一般主機，照舊算 Linux、可納管：沒有角色字不認，有排除字也不認。
#
# 判定順序（全站只有這一份，漏斗／首頁／批次納管／收集分派／帳號盤點／資產分類／架構頁都呼叫這裡）：
#   1. 人工指定（os_override）有最終決定權——由呼叫端 resolve，見 OcpIndex.ip_ocp
#   2. VMware 天條：同一台任一筆登記有 VMware 跡象（OS／機型／主機名稱／資產名稱字樣、作業系統大類、
#      vCenter 名單）→ 整台是 VMware，用途不可以把它改成 OCP（row_vmware_signal）
#   3. 只有「伺服器 OS（Linux／Windows）、空白、認不出來、客製」可以被用途改判；
#      儲存、網路、其他認得出來的設備、AIX 不改（purpose_overridable）
#   4. 用途寫明 OCP 節點，或登記 OS 是 CoreOS／RHCOS → OpenShift 節點（ocp_purpose_applies）
# 規則集中在這三個常數（改這裡全站一起變）：
OCP_NODE_ROLE_WORDS = ("master", "worker", "infra", r"control[\s_-]?plane", "bootstrap")
#: 不是節點的用途字：叢集周邊主機與跑在旁邊的應用。「OCP DB Master」「OCP Jenkins Worker」是應用的角色，不是節點。
OCP_NOT_NODE_WORDS = ("bastion", "kong", "gateway", "gw", "ap", "lb", "haproxy", "proxy", "jump", "dns", "nfs",
                      "registry", "db", "database", "jenkins", "harbor", "redis", "mq", "rabbitmq", "kafka",
                      "mongo", "mongodb", "mysql", "oracle", "postgres", "postgresql", "gitlab", "nexus",
                      "elk", "elastic", "elasticsearch", "nginx")
OCP_PURPOSE_WHY = "依據：資產用途寫明是 OCP 叢集節點（Master／Worker／Infra）"
_OCP_ROLE_RE = _re.compile(r"(?<![a-z])(?:" + "|".join(OCP_NODE_ROLE_WORDS) + r")(?:[\s_-]*\d+)?(?![a-z])", _re.I)
# 排除字：連字號也算分隔（「ocp-bastion」「ap-worker」都排除）。方向：排除字只會讓用途這條少擋——
# 但同時有 OCP＋角色字＋排除字的用途本來就曖昧，寧可交給人工指定，也不把周邊主機當節點（不納管＝看不到它）。
_OCP_NOT_NODE_RE = _re.compile(r"(?<![a-z0-9])(?:" + "|".join(OCP_NOT_NODE_WORDS) + r")(?:[\s_-]*\d+)?(?![a-z0-9])", _re.I)
#: VMware 字樣（OS／機型／主機名稱／資產名稱）。pipeline._NAME_VMWARE 是同一條（從這裡 import）。
VMWARE_TEXT = _re.compile(r"虛擬化平台|vcenter|vrops|vcsa|\bnsx\b|vmware|esxi", _re.I)
_CUSTOM_OS = _re.compile(r"客製")


def is_ocp_node_purpose(purpose) -> bool:
    """資產用途是不是寫明「這台是 OCP 叢集節點」。例：「OCP 4.12 demo-nh Master01」「OCP Worker (demo-pf)」→ True；
    「OCP Bastion (demo-pf)」「OCP kong (demo-nh)」「OCP4.12 demo-bq1 AP 09」「OCP DB Master」「ocp-bastion」→ False。"""
    t = str(purpose or "")
    return bool(t) and bool(_OCP_NAME.search(t)) and bool(_OCP_ROLE_RE.search(t)) and not _OCP_NOT_NODE_RE.search(t)


def _ips(raw) -> list[str]:
    import manage_state
    return manage_state.ips_of(raw)


def row_vmware_signal(row, esxi_names=frozenset()) -> bool:
    """這筆登記有沒有任何 VMware 跡象（天條：有就整台不可以被用途改判成 OCP）。
    大類規則讀不到時當成有（fail-closed：寧可不改判，交給原本的判定）。"""
    os_text = _field(row, "os")
    if classify_os(os_text)[0] == "esxi":
        return True
    if any(VMWARE_TEXT.search(str(_field(row, k) or "")) for k in ("os", "device_model", "hostname", "asset_name")):
        return True
    if esxi_names:
        keys = _name_keys(_field(row, "hostname"))
        for ip in _ips(_field(row, "ip")):
            keys |= _name_keys(ip)
        if keys & set(esxi_names):
            return True
    try:
        # W-U131-FIX2：只看作業系統大類（維持改前口徑）——這支決定「能不能被用途改判成 OCP」，影響四態與漏斗的
        # OpenShift 台數；字樣命中、還沒納管的那筆 judge_for_asset 在 OCP 之前就先判成 VMware 擋下
        return vmware_platform_by_os_class(row)
    except Exception:  # noqa: BLE001 - 規則讀不到＝判不出是不是 VMware：當成是（不改判成 OCP）
        return True


def purpose_overridable(row) -> bool:
    """這筆登記可以被「用途」改判成 OCP 節點嗎？只有伺服器 OS（Linux／Windows）、空白、認不出來、客製可以；
    儲存、網路、其他認得出來的設備、AIX 不行（用途是人填的自由文字，不拿它推翻認得出來的設備）。"""
    os_text = _field(row, "os")
    dm = str(_field(row, "device_model") or "")
    if dm and (_storage_re().search(dm) or is_network_device(dm)):
        return False
    kind = classify_os(os_text)[0]
    if kind in ("linux", "windows", "unknown", "immutable"):
        return True
    return kind == "appliance" and bool(_CUSTOM_OS.search(str(os_text or ""))) and not is_network_device(os_text)


def ocp_purpose_applies(rows, esxi_names=frozenset()) -> str | None:
    """**一台**（同一個 machine_group_key 的全部登記）是不是 OCP 節點，回依據文字；不是回 None。
    退役的登記不算證據（IP／名字可能已給別台）。VMware 天條優先；有任何一筆是認得出來的設備就不改判。"""
    from system_stats import is_retired_row

    live = [r for r in rows if not is_retired_row(r)]
    cand = None
    for r in live:          # 先找候選證據（便宜）；OS 是 CoreOS／RHCOS 的優先
        if classify_os(_field(r, "os"))[0] == "immutable":
            cand = f"依據：資產登記的作業系統「{str(_field(r, 'os')).strip()}」（OpenShift 節點）"
            break
    if cand is None:
        p = next((_field(r, "asset_purpose") for r in live if is_ocp_node_purpose(_field(r, "asset_purpose"))), None)
        if p is None:
            return None
        cand = f"{OCP_PURPOSE_WHY}「{str(p).strip()}」"
    if any(row_vmware_signal(r, esxi_names) for r in live):
        return None
    if not all(purpose_overridable(r) for r in live):
        return None
    return cand


def machine_group_key(r) -> str:
    """跟漏斗／首頁同一個分組：退役另成一組（'ret:' 前綴）＋ system_stats.machine_key。"""
    import system_stats as ss

    return ss.lifecycle_prefix(r) + ss.machine_key(_field(r, "hostname"), _field(r, "ip"), _field(r, "asset_serial"))


#: OcpIndex 需要的欄位（SELECT 這些就夠）
OCP_INDEX_COLS = "asset_serial, hostname, ip, os, asset_name, asset_purpose, asset_status, device_model, group_name"


class OcpIndex:
    """整批預載的「哪幾台是 OCP 節點」索引：一次掃完、各判定點共用（不要逐 IP 查資料庫，N+1）。

    - machine(row)／by_serial(sn)：這筆登記所屬那一台的依據（沒有回 None）
    - ip_ocp(ip, ov_map)：這個 IP（含單欄多 IP、同一台其他登記的 IP）上的 OCP 結論，**人工指定最後說了算**
    - ip_vmware(ip)：這個 IP 上有沒有 VMware 跡象（天條）
    主機名稱有 OCP 字樣（2026-10-22 舊規則）只用在 ip_ocp：照舊連退役那筆也算（IP 重配給新主機時會多擋，
    test_ocp_node_purpose 釘住這個行為），但 VMware 的那筆不算。"""

    def __init__(self, rows, esxi_names=frozenset(), ov_map=None):
        rows = list(rows)
        self.ov_map = ov_map or {}
        self.esxi_names = frozenset(esxi_names or ())
        groups: dict[str, list] = {}
        self._key_of: dict[str, str] = {}
        self._rows_by_ip: dict[str, list] = {}
        for r in rows:
            k = machine_group_key(r)
            groups.setdefault(k, []).append(r)
            sn = _field(r, "asset_serial")
            if sn:
                self._key_of[sn] = k
            for ip in _ips(_field(r, "ip")):
                self._rows_by_ip.setdefault(ip, []).append(r)
        self._groups = groups
        self.verdict = {k: v for k, g in groups.items() if (v := ocp_purpose_applies(g, self.esxi_names))}
        self._vm_cache: dict[str, bool] = {}

    @classmethod
    def from_conn(cls, conn, esxi_names=None, with_overrides: bool = False):
        """with_overrides：連人工指定一起載入，ip_ocp 不必再傳 ov_map。人工指定在這裡**只影響 OCP 名稱／用途這一層**
        （指定成 OpenShift＝多擋；指定成別的＝不因名稱／用途擋），不會讓登記 OS 白名單外的機器變成可納管——
        批次納管的白名單照舊只讀資產登記（test_adopt_move 釘住）。"""
        if esxi_names is None:
            esxi_names = esxi_names_or_empty(conn)
        ov = None
        if with_overrides:
            import os_override
            ov = os_override.active_map(conn)
        return cls(conn.execute(f"SELECT {OCP_INDEX_COLS} FROM hardware").fetchall(), esxi_names, ov)

    def machine(self, row) -> str | None:
        return self.verdict.get(machine_group_key(row)) if row is not None else None

    def by_serial(self, serial) -> str | None:
        k = self._key_of.get(serial)
        return self.verdict.get(k) if k else None

    def rows_at(self, ip) -> list:
        out = []
        for i in _ips(ip) or ([str(ip).strip()] if ip else []):
            out.extend(self._rows_by_ip.get(i, []))
        return out

    def _group_vmware(self, k) -> bool:
        if k not in self._vm_cache:
            self._vm_cache[k] = any(row_vmware_signal(r, self.esxi_names) for r in self._groups.get(k, []))
        return self._vm_cache[k]

    def machine_vmware(self, row) -> bool:
        """這筆登記所屬那一台（任一筆）有 VMware 跡象。"""
        return row is not None and self._group_vmware(machine_group_key(row))

    def ip_vmware(self, ip) -> bool:
        """這個 IP 上現役登記所屬的任一台有 VMware 跡象（退役那筆不算：IP 可能早就給別台用）。"""
        from system_stats import is_retired_row
        return any(self._group_vmware(machine_group_key(r)) for r in self.rows_at(ip) if not is_retired_row(r))

    def ip_vmware_device(self, conn, ip) -> bool:
        """這個 IP 上現役登記所屬的任一台，有任一筆登記**判定是 VMware 設備**（judge_for_asset；客體 VM 不算）。"""
        from system_stats import is_retired_row
        return any((got := judge_for_asset(conn, x, esxi_names=self.esxi_names)) and got[0] == "esxi"
                   for r in self.rows_at(ip) if not is_retired_row(r)
                   for x in self._groups.get(machine_group_key(r), []))

    def ip_ocp(self, ip, ov_map=None) -> tuple[bool, str] | None:
        """(是不是 OCP, 依據)；這個 IP 上沒有任何 OCP 相關證據也沒有人工指定 → None。
        人工指定（任一筆登記對得到）最後說了算：指定成 OpenShift 節點 → 擋；指定成別的 → 不因用途／名稱擋。"""
        rows = self.rows_at(ip)
        if not rows:
            return None
        ov_map = ov_map if ov_map is not None else self.ov_map
        ovs = []
        if ov_map:
            import os_override
            for r in rows:
                t, ov = os_override.resolve(ov_map, _field(r, "hostname"), _field(r, "ip"), _field(r, "asset_serial"), "")
                if ov is not None:
                    ovs.append((t, ov))
        ev = next((self.verdict[k] for r in rows if (k := machine_group_key(r)) in self.verdict), None)
        name_row = next((r for r in rows if is_ocp_name(_field(r, "hostname"))), None)
        if not (ovs or ev or name_row):
            return None             # 這個 IP 上沒有任何 OCP 線索：不用再算 VMware（大類規則每筆都要跑，貴）
        if self.ip_vmware(ip):      # VMware 天條最先：連人工指定成 OpenShift 都不改（交給原本的 VMware 判定擋）
            return None
        if ovs:
            import pipeline
            t, ov = ovs[0]
            if t == pipeline.OS_OPENSHIFT:
                return True, f"依據：人工指定為 OpenShift 節點（{ov.get('by') or '不詳'} 於 {ov.get('at') or '不詳'}）"
            return False, f"依據：人工指定為 {t}"
        if ev:
            return True, ev
        h = _field(name_row, "hostname")
        if not row_vmware_signal(name_row, self.esxi_names):
            return True, f"{OCP_NAME_WHY}「{h}」"
        return None


VMWARE_SIBLING_REASON = "依據：同一台的其他登記是 VMware 設備（ESXi／vCenter）——VMware 判定優先於 OCP 名稱／用途"


def vmware_first(block, is_vmware_machine):
    """判定結果只是「OCP 名稱／用途」、而這一台（或這個 IP）其他登記有 VMware 跡象 → 改成 VMware（天條）。
    judge_for_asset 只看得到一筆登記；同一台另一筆是 ESXi 的要靠呼叫端把整台的 VMware 跡象帶進來。
    `is_vmware_machine` 可以給 bool 或不帶參數的函式（只有真的需要時才算，漏斗一次幾千筆）。"""
    if (block and block[0] == "immutable" and str(block[2]).startswith((OCP_NAME_WHY, OCP_PURPOSE_WHY))
            and (is_vmware_machine() if callable(is_vmware_machine) else is_vmware_machine)):
        return "esxi", NOT_ONBOARDABLE_LABEL["esxi"], VMWARE_SIBLING_REASON
    return block


def esxi_names_or_empty(conn) -> frozenset:
    """vCenter 的 ESXi 名單（frozenset）。名字保留是相容舊呼叫端；W-B122-BE (1) 起語意＝esxi_host_names：
    只有舊庫沒有 source_record 表才是空，其他資料庫錯誤往上拋（批次納管、OcpIndex 都走這支——
    吞成空名單＝只靠 vCenter 名單認得的 ESXi 被當一般主機，天條要 fail-closed）。"""
    return frozenset(esxi_host_names(conn))


def ocp_machine_evidence(rows, esxi_names=frozenset()) -> dict[str, str]:
    """{machine_group_key: 依據}——OcpIndex(rows).verdict 的簡寫。"""
    return OcpIndex(rows, esxi_names).verdict


# ===== 同一筆資產，一個入口（2026-10-16）=====
#
# 為什麼要有這支：`not_onboardable()` 的證據是**呼叫端自己湊**的，於是三個呼叫點
# 湊出三組不同的證據——
#     collect_dispatch（/adopt）：os + hostname + ip + esxi_names + extra_text
#     api._onboard_block（資產查詢／資產詳細）：os + hostname + ip        ← 少兩項
#     pipeline._onboard_block_for（漏斗）    ：os + hostname + ip        ← 少兩項
# 同一台 EMC UnityXT480（os 欄 `N/A`、用途寫著 NAS）在 /adopt 判成「儲存設備」，
# 在資產查詢卻判成可納管、還掛著「一鍵納管」按鈕。使用者為了分類不一致抱怨兩次。
#
# 根因不是哪一處寫錯，是「湊證據」這件事本來就不該由呼叫端各做一遍。
# 所以把「蒐集證據 ＋ 呼叫判定」收成這一支，呼叫端只要交出資產列就好。
#
# ⚠️ 參數照抄到第四處也只是把洞複製第四次——要加證據就加在這裡，三頁一起變。


def _field(asset, key):
    """從資產列取一欄。dict 與 sqlite3.Row 都吃；沒撈那一欄就當沒填（回 None）。

    為什麼要容忍欄位不存在：三個呼叫點的 SELECT 不一樣（資產查詢是 `SELECT *`，
    漏斗只撈十幾欄）。少一欄就丟 KeyError 的話，這支共用函式會變成「只有某些
    呼叫點敢用」——那就又退回各寫一份的老路。
    """
    if asset is None:
        return None
    try:
        return asset[key]
    except (KeyError, IndexError, TypeError):
        return None


def asset_free_text(asset) -> str | None:
    """資產名稱＋資產用途併成一段自由文字；兩欄都空回 None。

    `not_onboardable(extra_text=...)` 要的就是這個。為什麼是這兩欄：
    作業系統欄填 `N/A` 的設備，身分常常只寫在這兩欄裡（EMC UnityXT480 NAS）。
    """
    parts = [str(_field(asset, k)).strip() for k in ("asset_name", "asset_purpose")
             if _field(asset, k) not in (None, "")]
    return " ".join(p for p in parts if p) or None


def judge_for_asset(conn, asset, ip=None, esxi_names=None, *, device=False):
    """同一筆資產的「能不能納管」判定——**三個呼叫點唯一的入口**。

    回傳跟 `not_onboardable()` 一樣：(類別, 標籤, 依據) 或 None。

    `device=True`（U108，只有 2-1／6.1 收集分派傳）：原本沒有結論、而且作業系統欄沒登記的，
    再看業務系統與機型兩種設備證據（見 :func:`device_evidence`）。其他呼叫點（已納管主機的收集、
    資產查詢、漏斗…）不傳＝行為不變。

    參數：
      conn        資料庫連線；只拿來查 vCenter 的 ESXi 名單。給 None 代表沒得查。
      asset       資產列（dict 或 sqlite3.Row），要有 os／hostname／asset_name／
                  asset_purpose；少撈了哪一欄就當那一欄沒填，不會炸。
      ip          指定要判的 IP；不給就用資產列上的 ip。
      esxi_names  已經查好的 ESXi 名單。**在迴圈裡逐列判時一定要先查好傳進來**——
                  `esxi_host_names()` 每次都全表掃 source_record 再逐列解 JSON，
                  放進迴圈等於 N 次全表掃。
    """
    if esxi_names is None:
        esxi_names = esxi_host_names(conn) if conn is not None else frozenset()
    got = not_onboardable(
        _field(asset, "os"), _field(asset, "hostname"),
        ip if ip is not None else _field(asset, "ip"),
        esxi_names, extra_text=asset_free_text(asset), purpose=_field(asset, "asset_purpose"))
    # W-U131-FIX（天條）：登記身分欄位寫明是 VMware 管理設備（vCenter／VCSA／vSphere／ESXi…）→ VMware，
    # 排在所有非 VMware 結論之前（一般伺服器、OCP、儲存、網路、認不出的設備都一樣改判，寧可多擋）
    # W-U131-FIX2：已納管的（vmware_identity_effective 看得到 conn 時）照改前，字樣當作沒命中
    if got is None or got[0] != "esxi":
        _hit = vmware_identity_effective(conn, asset)
        if _hit:
            return "esxi", NOT_ONBOARDABLE_LABEL["esxi"], vmware_identity_reason(_hit)
    # VMware 設備優先於「認不出來的設備（appliance）」：Photon／vCenter 字樣 classify_os 只會判成
    # appliance，但天條要的是明確的 VMware 類別（下游一律以 kind=="esxi" 擋 SSH 收集）。
    # 用途改判只給伺服器 OS／空白／客製：機型是儲存／網通的那筆，用途不算（not_onboardable 看不到機型，這裡補，U91 檢核 #11）
    if got is not None and got[2].startswith(OCP_PURPOSE_WHY) and not purpose_overridable(asset):
        got = None
    if (got is None or got[0] == "appliance") and is_vmware_platform(asset, conn):
        return "esxi", NOT_ONBOARDABLE_LABEL["esxi"], VMWARE_PLATFORM_REASON
    # 名稱／用途判成 OCP 的：任何 VMware 跡象（機型／名稱字樣、大類、vCenter 名單）都優先（天條，U91 檢核 #1 #2）
    if got is not None and got[2].startswith((OCP_NAME_WHY, OCP_PURPOSE_WHY)) and row_vmware_signal(asset, esxi_names):
        return "esxi", NOT_ONBOARDABLE_LABEL["esxi"], VMWARE_PLATFORM_REASON
    if got is None and device:
        return device_evidence(asset, ip)
    return got


# ===== U108：設備證據補齊（業務系統、機型）=====
# 使用者 2026-12-16 在公司機 6.1「待納管 › SSH 收集」看到兩台業務系統＝「儲存設備」的位址（一台像 3PAR 服務處理器、
# 一台儲存管理主控台），原因欄寫「請對這台執行納管」——叫人去對儲存設備建帳號。判定原本只看作業系統欄、資產名稱／用途、
# vCenter 名單，不看業務系統；機型只在 VMware／OCP 那兩條用到。
#
# 只在「作業系統欄沒登記、原本也沒有結論」時才用（失敗方向＝漏標，跟資產名稱／用途那條同一個原則）：
#   - 作業系統登記成伺服器（Linux／Windows／AIX）的，登記的作業系統比業務系統名稱、機型字樣更直接，不改判。
#   - VMware 天條、OCP（名稱／用途／同一台其他登記／10250）、人工搬移分類都排在前面（呼叫端照舊先判）。
#   - 只有 2-1／6.1 收集分派這一層用（judge_for_asset(device=True)），不改已納管主機的收集與其他頁面。
DEVICE_BIZ_WHY = "依據：業務系統為"
DEVICE_MODEL_WHY = "依據：機型"
_DEVICE_KINDS = ("storage", "network")
_DEVICE_KIND_LABEL = {"storage": NOT_ONBOARDABLE_LABEL["storage"], "network": _KIND_NETWORK_LABEL}
#: os_class 大類 → 不納管類別（機型那條用；大類名稱是 os_class_groups.json 的 classes）
_MODEL_CLASS_KIND = {"儲存設備": "storage", "網路設備": "network"}

import contextvars as _contextvars  # noqa: E402

#: 這一輪（一次收集分派／一次讀取結果）的「位址 → (類別, 業務系統名稱)」：只收全部業務系統都是設備類的位址
_DEVICE_BIZ: _contextvars.ContextVar = _contextvars.ContextVar("onboard_eligibility_device_biz", default=None)


def device_biz_rules() -> dict[str, frozenset]:
    """os_class_groups.json 的 adopt_groups.device_biz：{"storage": [業務系統名稱…], "network": […]}。
    缺這一段、格式不對（不是物件、值不是字串清單）、或讀不到 → 回 {}＝當作沒有設備類業務系統（不擋、不炸）。"""
    try:
        import os_class
        g = (os_class.load_rules().get("adopt_groups") or {}).get("device_biz")
    except Exception as exc:  # noqa: BLE001 - 讀不到＝沒有這項證據（不擋）；原因留在後端日誌
        import logging
        logging.getLogger("onboard_eligibility").warning("device_biz 設定讀不到（%s: %s），當作沒有設備類業務系統",
                                                         type(exc).__name__, exc)
        return {}
    if not isinstance(g, dict):
        return {}
    out: dict[str, frozenset] = {}
    for k in _DEVICE_KINDS:
        v = g.get(k)
        if isinstance(v, list):
            names = frozenset(s.strip() for s in v if isinstance(s, str) and s.strip())
            if names:
                out[k] = names
    return out


def device_biz_map(conn) -> dict[str, tuple[str, tuple[str, ...]]]:
    """{位址: (類別, 業務系統名稱)}——這個位址的業務系統（跟 6.1「業務系統」欄同一個來源 host_biz）**全部**是設備類才收。
    名稱比對用完整相等（去前後空白），不做包含比對。全部是儲存＝storage、全部是網通＝network、兩種混著＝appliance（仍是設備）。
    沒有業務系統、混著一般系統、設定沒有這一段 → 不收（不擋）。查不到（資料庫錯誤）→ 回 {}，原因進日誌。"""
    rules = device_biz_rules()
    if not rules or conn is None:
        return {}
    try:
        import host_biz
        idx = host_biz.scoped_index(conn)     # U109：同一請求跟 6.1 待納管的業務系統欄共用一份（只讀）
    except Exception as exc:  # noqa: BLE001 - 業務系統查不到＝沒有這項證據（不擋）
        import logging
        logging.getLogger("onboard_eligibility").warning("業務系統查不到（%s: %s），本輪不採業務系統證據", type(exc).__name__, exc)
        return {}
    out: dict[str, tuple[str, tuple[str, ...]]] = {}
    for ip, d in idx.items():
        names = tuple(str(s.get("name") or "").strip() for s in (d.get("systems") or []))
        if not names or not all(names):
            continue
        kinds = []
        for n in names:
            k = next((k for k in _DEVICE_KINDS if n in rules.get(k, ())), None)
            if k is None:
                break
            kinds.append(k)
        else:
            out[ip] = (kinds[0] if len(set(kinds)) == 1 else "appliance", names)
    return out


def set_device_biz(conn):
    """這一輪開始時呼叫：建好業務系統設備對照表放進這個執行緒的範圍，回 token 給 reset_device_biz。
    W-U108-F1(a)：建表時出現沒預料到的例外 → 當作沒有設備類業務系統（不擋）、寫日誌，**不往上丟**——
    收集分派在這一步之後才進 try，丟出去會讓這一輪紀錄卡在 running、位址對照表也不復原。"""
    try:
        m = device_biz_map(conn)
    except Exception:  # noqa: BLE001 - 建不出來＝本輪不採業務系統證據（不擋），細節進日誌
        import logging
        logging.getLogger("onboard_eligibility").exception("業務系統設備對照表建不出來，本輪不採業務系統證據")
        m = {}
    return _DEVICE_BIZ.set(m)


def reset_device_biz(token) -> None:
    _DEVICE_BIZ.reset(token)


class use_device_biz:
    """with use_device_biz(conn): 這段裡的 judge_for_asset(device=True) 會看業務系統證據。"""

    def __init__(self, conn):
        self._conn = conn
        self._tok = None

    def __enter__(self):
        self._tok = set_device_biz(self._conn)
        return self

    def __exit__(self, *exc):
        reset_device_biz(self._tok)
        return False


def _device_biz_for(asset, ip) -> tuple[str, tuple[str, ...]] | None:
    m = _DEVICE_BIZ.get()
    if not m:
        return None
    # W-U108-F1(b)：有給位址就只看這一個位址的業務系統——不看同一格裡其他位址的（避免被同格別台牽連而誤擋）；
    # 沒給位址才看登記那一格的位址
    if ip and str(ip).strip():
        return m.get(str(ip).strip())
    import manage_state
    for i in manage_state.ips_of(_field(asset, "ip")):
        if i in m:
            return m[i]
    return None


def device_biz_of(asset, ip=None) -> tuple[str, tuple[str, ...]] | None:
    """這個位址的業務系統是不是全部屬於設備類：(類別, 業務系統名稱) 或 None（沒有範圍、不是設備類都回 None）。
    U109：給「作業系統登記成伺服器、業務系統卻全是設備」那句提醒用（不改判定，只補一句話）。"""
    return _device_biz_for(asset, ip)


def device_evidence(asset, ip=None) -> tuple[str, str, str] | None:
    """U108：作業系統欄沒登記的位址，看業務系統（A1）與機型（A2）兩種設備證據。回 (類別, 標籤, 依據) 或 None。
    作業系統欄有登記（不論認不認得）一律回 None——那種原本就有結論或交給原本的規則。"""
    if eligibility_os(_field(asset, "os"))[0] != "unknown":
        return None
    biz = _device_biz_for(asset, ip)
    if biz:
        kind, names = biz
        label = _DEVICE_KIND_LABEL.get(kind) or NOT_ONBOARDABLE_LABEL["appliance"]
        return kind, label, DEVICE_BIZ_WHY + "、".join(f"「{n}」" for n in names)
    dm = str(_field(asset, "device_model") or "").strip()
    if dm:
        try:
            import os_class
            cls = os_class.classify(device_model=dm)
        except Exception as exc:  # noqa: BLE001 - 大類規則讀不到＝沒有這項證據（不擋）；VMware 那條在前面已經 fail-closed
            import logging
            logging.getLogger("onboard_eligibility").warning(
                "機型大類判不出：序號=%s 位址=%s 機型=%s 例外=%s: %s", _field(asset, "asset_serial") or "-",
                ip or _field(asset, "ip") or "-", dm, type(exc).__name__, exc)
            return None
        kind = _MODEL_CLASS_KIND.get(cls)
        if kind:
            return kind, _DEVICE_KIND_LABEL[kind], f"{DEVICE_MODEL_WHY}「{dm}」依作業系統大類規則判為{cls}"
    return None


def is_device_evidence(block) -> bool:
    """這個判定是不是 U108 的設備證據（業務系統／機型）——比 OCP 弱，呼叫端遇到它照樣讓 OCP 判定優先。"""
    return bool(block) and len(block) > 2 and str(block[2]).startswith((DEVICE_BIZ_WHY, DEVICE_MODEL_WHY))


#: 2026-10-18 使用者擴大天條（「如果是 VMware 不能跑」「連帳號都不能建立」）：
#: ESXi 之外，vCenter Server Appliance（VCSA，Photon OS）也一律不納管、不收集。
#: 判定**沿用全站唯一一份作業系統大類規則**（os_class_groups.json 的「虛擬化平台」），
#: 不另寫關鍵字清單。跑在 VMware 上的客體 VM（RHEL／Windows）不在此列。
VMWARE_PLATFORM_CLASS = "虛擬化平台"
VMWARE_PLATFORM_REASON = ("依據：作業系統大類為「虛擬化平台」（ESXi／vCenter 等 VMware 設備）"
                          "——不建本機帳號、不經 SSH 收集")


def is_vmware_platform(asset, conn=None) -> bool:
    """這筆資產是不是 VMware 平台本身（ESXi、vCenter／VCSA）：共用的 os_class 規則判成「虛擬化平台」，
    **或** 登記身分欄位有 VMware 管理設備字樣（vmware_identity_effective，W-U131-FIX）。
    2.058.19 審查 P1：os_class 規則檔讀不到**不再回 False**（那會把 vCenter 整類放行）——例外照樣往上丟，
    登入前判定（login_targets）接到就「判不出來＝不登入」；其他頁面跟全站 os_class 一樣報錯，不默默算錯。
    W-U131-FIX2：`conn` 給了才看得到「已納管」——字樣命中但已納管的照改前（不算 VMware）；沒給＝字樣命中一律算
    （只會多擋；test_u131_identity_fix2 釘住後端每個呼叫點都要給 conn）。"""
    return vmware_platform_by_os_class(asset) or vmware_identity_effective(conn, asset) is not None


def vmware_platform_by_os_class(asset) -> bool:
    """只看共用 os_class 規則（作業系統大類＝虛擬化平台），**不看**身分欄位字樣。
    **只准顯示用與口徑維持改前的地方**：blast_radius（拿這筆登記的主機名去找同名的 ESXi 節點——主機名本身含 esxi
    字樣就當 ESXi，會把同名的一般主機錯接到那台 ESXi 的影響範圍）、opening_peak.expected_hosts（「應有 ESXi」台數
    維持改前口徑，W-U131-FIX2）、row_vmware_signal（只決定「能不能被用途改判成 OCP」，影響四態與漏斗的 OpenShift
    台數——維持改前口徑；字樣命中的那筆 judge_for_asset 在 OCP 之前就先擋）。任何擋連線、擋納管的地方一律用
    is_vmware_platform／judge_for_asset（test_u131_vmware_identity 釘住呼叫端白名單）。"""
    import os_class
    return os_class.classify(
        _field(asset, "os"), _field(asset, "device_model"),
        _field(asset, "group_name"), _field(asset, "asset_purpose")) == VMWARE_PLATFORM_CLASS


# ===== W-U131-FIX（天條，2026-12-18）：登記身分欄位的 VMware 管理設備字樣 =====
# 審查者造了四種登記成 Windows 的 vCenter（用途「VMware vCenter Server」、資產名稱「vCenter」、機型「VMware vCenter
# Server Appliance」、主機名「vcenter01」）：os_class 的「虛擬化平台」只在作業系統欄（與機型的 esxi）找字，作業系統欄寫
# Windows 就先命中「Windows」；not_onboardable 只在作業系統欄空白時才看資產名稱／用途。結果四種全部判成一般 Windows。
# 主管定：寧可多擋，依據寫明哪個欄位哪個字；不提供放行開關。
#
# W-U131-FIX2（2026-12-18 獨立審查後）：
#   · 字樣收窄（誤擋太多）：每條規則寫明「哪些字、看哪些欄、怎麼比」（vmware_identity_rules.json 的 rules）——
#       contains           作業系統、CIA 作業系統、機型：含字樣就算（含 vsphere）
#       hostname_contains  主機名（FQDN 先取短名）任何位置含 vcenter／vcsa／vrops
#       hostname_numbered  主機名短名是「esxi 開頭、可有一個 - 或 _、接著數字」（esxi01、esxi169-101、esxi-07）
#       device_name        用途、資產名稱（自由文字）：整格就是設備名稱才算；句子裡「提到」不算（有提及字樣）；
#                          兩邊都不像（灰色）一律算
#   · 設定檔讀不到／格式錯：用下面寫死的最低限度繼續判（照樣擋），錯誤日誌同一行程只記一次，verify_numbers 出 ❌——
#     不再丟例外（以前會讓 6.1、主機履歷、開盤尖峰、漏斗整頁 500 或整頁歸 ESXi）。
#   · 設定檔只能讓判定更嚴：規則與前後綴是「寫死的 ∪ 設定的」；「提及字樣」（命中了反而不算）是「寫死的 ∩ 設定的」。
#   · 已納管（我們曾經納管並收集成功）的主機，字樣規則當作沒命中＝維持改前行為（vmware_identity_effective）。
_VMWARE_ID_PATH = __import__("pathlib").Path(__file__).with_name("vmware_identity_rules.json")
_VMWARE_ID: dict | None = None
#: 設定檔讀不到／格式錯的原因（None＝正常）；verify_numbers 據此出 ❌
_VMWARE_ID_ERROR: str | None = None
#: 錯誤日誌同一行程只記一次
_VMWARE_ID_ERR_LOGGED = False
#: 設定檔可以列的欄位（hardware 的身分欄）與預設的欄位名稱；列了不在這裡的欄位＝設定壞掉
_VMWARE_ID_FIELD_LABELS = {"os": "作業系統", "os_cia": "作業系統（CIA）", "asset_purpose": "用途",
                           "asset_name": "資產名稱", "device_model": "機型", "hostname": "主機名",
                           "group_name": "業務系統", "infra_type": "基礎架構類型"}
_VMWARE_ID_MATCHES = ("contains", "hostname_contains", "hostname_numbered", "device_name")
#: 寫死的最低限度（設定檔讀不到也照這份擋；設定檔只能在上面加）。跟 vmware_identity_rules.json 的內容一致
#（test_u131_identity_fix2 釘住：只用這份判，必擋／必不擋表逐列跟用設定檔判的結果相同）。
_VMWARE_ID_BUILTIN = {
    "rules": (
        {"match": "contains", "fields": ("os", "os_cia", "device_model"),
         "words": ("vcenter", "vcsa", "vsphere", "esxi", "vmware esx", "vrops", "vrealize", "nsx manager",
                   "nsx-t manager", "photon")},
        # W-U136（Antigravity 高 1）：VMware Photon OS（VCSA 等 VMware 元件的作業系統）——資產名稱整格是設備名稱也算
        {"match": "device_name", "fields": ("asset_name",), "words": ("photon os",)},
        {"match": "hostname_contains", "fields": ("hostname",), "words": ("vcenter", "vcsa", "vrops")},
        {"match": "hostname_numbered", "fields": ("hostname",), "words": ("esxi",)},
        {"match": "device_name", "fields": ("asset_purpose", "asset_name"),
         "words": ("vcenter", "vcsa", "vrops", "esxi", "vrealize", "vmware esx", "nsx manager", "nsx-t manager")},
    ),
    "device_name": {
        "prefixes": ("vmware", "舊", "新", "備援", "主", "備"),
        "suffixes": ("server", "appliance", "host", "client", "operations", "manager", "主機", "伺服器", "平台",
                     "管理平台", "管理", "(64-bit)", "(32-bit)"),
        "mention_markers": ("報表", "報告", "設定", "備份", "管理的", "受", "代理", "收集", "監控", "範本", "樣板",
                            "環境", "report", "backup", "agent", "proxy", "template", "collector", "monitor",
                            "plugin", "外掛"),
        "max_len": 256,
    },
}
# W-U131-FIX3：「整格是設備名稱」原本用正規式
#   ^(?:(?:前綴)[\s\-_/]*)*字樣(?:[\s\-_/]*(?:後綴|版本號))*$    版本號＝v?\d+(?:\.\d+)*(?:u\d+[a-z]?)?[a-z]?
# 分隔可以是空的，一串數字可以切成任意多段版本號 → 災難性回溯（vcenter＋24 位數字＋x! 要 2 秒以上，每多一位翻倍）。
# 改成逐位置走一遍的判定（_vmware_id_whole_name）：接受的字串跟上面那個正規式**完全一樣**
#（test_u131_fix3 拿原正規式對短字串逐一比對），花的時間跟長度成多項式、不會爆炸。
#: 自由文字欄超過這個長度就不判「整格是不是設備名稱」，改用保守判定：含設備字樣就算，除非有提及字樣（灰色一律擋）。
#: 設定檔 device_name.max_len 可以改，但夾在下限與上限之間（下限：太短會讓一般設備名稱也走保守判定；上限：判定時間）
_VMWARE_ID_MAX_LEN_FLOOR = 64
_VMWARE_ID_MAX_LEN_CEIL = 1024
_VMWARE_ID_SEP_EXTRA = "-_/"


def _vmware_id_norm(v) -> str:
    import unicodedata
    return " ".join(unicodedata.normalize("NFKC", str(v)).split()).lower()


def _vmware_id_is_sep(ch: str) -> bool:
    """[\\s\\-_/]（Python 的 \\s＝str.isspace）"""
    return ch.isspace() or ch in _VMWARE_ID_SEP_EXTRA


def _vmware_id_version_ends(t: str, i: int) -> list[int]:
    """版本號 v?\\d+(?:\\.\\d+)*(?:u\\d+[a-z]?)?[a-z]? 從 t[i] 開始、所有可能的結尾位置（\\d＝str.isdecimal）。"""
    n = len(t)

    def run(p):                               # 從 p 起連續數字的盡頭
        while p < n and t[p].isdecimal():
            p += 1
        return p

    def az(p):
        return p < n and "a" <= t[p] <= "z"

    j = i + 1 if i < n and t[i] == "v" else i
    if j >= n or not t[j].isdecimal():
        return []
    p = run(j)
    ends = list(range(j + 1, p + 1))          # \d+（取前幾位都行；沒取完時下一字是數字，後面什麼都接不上）
    while p + 1 < n and t[p] == "." and t[p + 1].isdecimal():
        q = run(p + 1)
        ends += range(p + 2, q + 1)           # (?:\.\d+)*
        p = q
    if az(p):                                 # 結尾的 [a-z]?（含單獨一個 u）
        ends.append(p + 1)
    if p + 1 < n and t[p] == "u" and t[p + 1].isdecimal():
        r = run(p + 1)
        ends += range(p + 2, r + 1)           # u\d+
        if az(r):                             # u\d+[a-z]? 再接 [a-z]?
            ends.append(r + 1)
            if az(r + 1):
                ends.append(r + 2)
    return ends


def _vmware_id_whole_name(t: str, word: str, prefixes, suffixes) -> bool:
    """整格就是設備名稱：t 完全符合 ^(?:(?:前綴)分隔*)*字樣(?:分隔*(?:後綴|版本號))*$（分隔＝[\\s\\-_/]）。
    逐位置走一遍（每個位置最多處理一次），不用回溯式正規式（W-U131-FIX3）。"""
    n = len(t)
    # 前段：(?:前綴 分隔*)* 之後可以開始放字樣的位置
    heads, todo = {0}, [0]
    while todo:
        i = todo.pop()
        for pre in prefixes:
            if t.startswith(pre, i):
                j = i + len(pre)
                while True:                   # 前綴後面接 0 個以上分隔，每個位置都可以是下一段的開頭
                    if j not in heads:
                        heads.add(j)
                        todo.append(j)
                    if j < n and _vmware_id_is_sep(t[j]):
                        j += 1
                    else:
                        break
    for h in heads:
        if not t.startswith(word, h):
            continue
        e = h + len(word)
        # 後段：(?:分隔* (?:後綴|版本號))*；done＝剛好收完一段（可以在這裡結束），seen＝可以開始下一個符號的位置
        done, seen, todo = {e}, {e}, [e]
        while todo:
            i = todo.pop()
            nxt = []
            if i < n and _vmware_id_is_sep(t[i]):
                nxt.append((i + 1, False))
            for suf in suffixes:
                if t.startswith(suf, i):
                    nxt.append((i + len(suf), True))
            nxt += [(k, True) for k in _vmware_id_version_ends(t, i)]
            for k, complete in nxt:
                if complete:
                    done.add(k)
                if k not in seen:
                    seen.add(k)
                    todo.append(k)
            if n in done:
                return True
        if n in done:
            return True
    return False


def _vmware_id_compile(rules, prefixes, suffixes, markers, max_len=None) -> dict:
    out = []
    for r in rules:
        words = tuple(dict.fromkeys(_vmware_id_norm(w) for w in r["words"]))
        item = {"match": r["match"], "fields": tuple(r["fields"]), "words": words}
        if r["match"] == "hostname_numbered":
            item["re"] = {w: _re.compile(rf"^{_re.escape(w)}[-_]?\d") for w in words}
        elif r["match"] == "device_name":
            item["pre"] = tuple(sorted(set(prefixes), key=len, reverse=True))
            item["suf"] = tuple(sorted(set(suffixes), key=len, reverse=True))
        out.append(item)
    if not isinstance(max_len, int) or isinstance(max_len, bool):
        max_len = _VMWARE_ID_BUILTIN["device_name"]["max_len"]
    return {"rules": tuple(out), "markers": tuple(markers),
            "max_len": min(max(max_len, _VMWARE_ID_MAX_LEN_FLOOR), _VMWARE_ID_MAX_LEN_CEIL)}


def _vmware_id_validate(cfg) -> tuple[list, dict, list, list, list]:
    """設定檔 → (規則, 欄位名稱, 前綴, 後綴, 提及字樣或 None)。格式不對丟 ValueError（呼叫端改用寫死的）。"""
    if not isinstance(cfg, dict):
        raise ValueError("最外層要是物件")
    labels = cfg.get("fields", {})
    if not isinstance(labels, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                               for k, v in labels.items()):
        raise ValueError("fields 要是 欄名→欄位名稱 的字串對照")
    bad = set(labels) - set(_VMWARE_ID_FIELD_LABELS)
    if bad:
        raise ValueError(f"fields 列了不是身分欄的欄位：{sorted(bad)}")
    rules = cfg.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("rules 要是非空清單")
    out = []
    for i, r in enumerate(rules):
        if not isinstance(r, dict) or r.get("match") not in _VMWARE_ID_MATCHES:
            raise ValueError(f"rules[{i}] 的 match 要是 {list(_VMWARE_ID_MATCHES)} 之一")
        fs, ws = r.get("fields"), r.get("words")
        if (not isinstance(fs, list) or not fs or not all(isinstance(f, str) for f in fs)
                or set(fs) - set(_VMWARE_ID_FIELD_LABELS)):
            raise ValueError(f"rules[{i}] 的 fields 要是非空清單、只能列身分欄")
        if not isinstance(ws, list) or not ws or not all(isinstance(w, str) and _vmware_id_norm(w) for w in ws):
            raise ValueError(f"rules[{i}] 的 words 要是非空字串清單")
        out.append({"match": r["match"], "fields": tuple(fs), "words": tuple(ws)})
    dn = cfg.get("device_name", {})
    if not isinstance(dn, dict):
        raise ValueError("device_name 要是物件")
    lists = []
    for k in ("prefixes", "suffixes", "mention_markers"):
        v = dn.get(k)
        if v is not None and (not isinstance(v, list) or not all(isinstance(x, str) and _vmware_id_norm(x)
                                                                 for x in v)):
            raise ValueError(f"device_name.{k} 要是非空字串清單")
        lists.append(v)
    ml = dn.get("max_len")
    if ml is not None and (not isinstance(ml, int) or isinstance(ml, bool) or ml < 1):
        raise ValueError("device_name.max_len 要是正整數")
    return out, labels, lists[0] or [], lists[1] or [], lists[2], ml


def vmware_identity_rules() -> dict:
    """生效的字樣規則（第一次用到時讀一次設定檔）。**不丟例外**：設定檔讀不到或格式錯＝只用寫死的最低限度
    （照樣擋），錯誤記一次日誌、原因留在 _VMWARE_ID_ERROR（verify_numbers 出 ❌）。
    回 {"rules": (編譯好的規則, …), "markers": (提及字樣, …), "labels": {欄名: 欄位名稱}}。"""
    global _VMWARE_ID, _VMWARE_ID_ERROR, _VMWARE_ID_ERR_LOGGED
    if _VMWARE_ID is not None:
        return _VMWARE_ID
    b = _VMWARE_ID_BUILTIN
    rules, labels = list(b["rules"]), dict(_VMWARE_ID_FIELD_LABELS)
    pre, suf = list(b["device_name"]["prefixes"]), list(b["device_name"]["suffixes"])
    markers = [_vmware_id_norm(x) for x in b["device_name"]["mention_markers"]]
    max_len = b["device_name"]["max_len"]
    err = None
    try:
        c_rules, c_labels, c_pre, c_suf, c_markers, c_max = _vmware_id_validate(
            _json.loads(_VMWARE_ID_PATH.read_text(encoding="utf-8")))
        if c_max is not None:
            max_len = c_max                                # 夾在下限與上限之間（_vmware_id_compile）
        rules += c_rules                                   # 只能加
        labels.update(c_labels)
        pre += c_pre
        suf += c_suf
        if c_markers is not None:                          # 提及字樣只能少（少＝多擋）
            keep = {_vmware_id_norm(x) for x in c_markers}
            markers = [m for m in markers if m in keep]
    except Exception as exc:  # noqa: BLE001 - 設定檔壞掉＝只用寫死的最低限度繼續判（照樣擋），不往外丟
        err = f"{type(exc).__name__}: {exc}"
        if not _VMWARE_ID_ERR_LOGGED:
            _VMWARE_ID_ERR_LOGGED = True
            import logging
            logging.getLogger("onboard_eligibility").error(
                "vmware_identity_rules.json 讀不到或格式錯，改用程式內最低限度規則繼續判（照樣擋）：%s", err)
    compiled = _vmware_id_compile(rules, [_vmware_id_norm(x) for x in pre], [_vmware_id_norm(x) for x in suf],
                                  markers, max_len)
    compiled["labels"] = labels
    _VMWARE_ID_ERROR = err
    _VMWARE_ID = compiled
    return _VMWARE_ID


def vmware_identity_rules_error() -> str | None:
    """設定檔讀不到／格式錯的原因（verify_numbers 用）；正常回 None。"""
    vmware_identity_rules()
    return _VMWARE_ID_ERROR


def _vmware_id_short_host(t: str) -> str:
    return t.strip().split(".")[0].strip()


def _vmware_id_match(rule, t: str) -> str | None:
    """一條規則對一格（已正規化）的命中字樣，沒中回 None。"""
    m = rule["match"]
    if m == "contains":
        return next((w for w in rule["words"] if w in t), None)
    if m == "hostname_contains":
        s = _vmware_id_short_host(t)
        return next((w for w in rule["words"] if w in s), None)
    if m == "hostname_numbered":
        s = _vmware_id_short_host(t)
        return next((w for w in rule["words"] if rule["re"][w].search(s)), None)
    # device_name：整格是設備名稱 → 中；沒有這個字 → 不中；句子裡提到（有提及字樣）→ 不中；其餘（灰色）→ 中
    # W-U131-FIX3：超過長度上限不判「整格是不是設備名稱」（保守判定：只看有沒有提及字樣，沒有就算）
    hit = next((w for w in rule["words"] if w in t), None)
    if hit is None:
        return None
    if len(t) <= _VMWARE_ID["max_len"] and any(
            _vmware_id_whole_name(t, w, rule["pre"], rule["suf"]) for w in rule["words"] if w in t):
        return hit
    if any(mk in t for mk in _VMWARE_ID["markers"]):
        return None
    return hit


def vmware_identity_hit(asset) -> tuple[str, str, str] | None:
    """這筆登記的身分欄位有沒有 VMware 管理設備字樣（**只看字樣，不管有沒有納管**；擋不擋用 vmware_identity_effective）。
    回 (欄位名稱, 字樣, 欄位原值) 或 None。比對前全形轉半形、小寫、空白收成一個。不丟例外（設定壞掉用寫死的）。"""
    rules = vmware_identity_rules()
    if asset is None:
        return None
    for rule in rules["rules"]:
        for key in rule["fields"]:
            raw = _field(asset, key)
            if raw in (None, ""):
                continue
            w = _vmware_id_match(rule, _vmware_id_norm(raw))
            if w:
                return rules["labels"].get(key, key), w, str(raw).strip()
    return None


def vmware_identity_reason(hit) -> str:
    label, word, raw = hit
    return (f"依據：資產登記的「{label}」欄寫著「{raw}」，含 VMware 管理設備字樣「{word}」"
            "——當作 VMware 設備（ESXi／vCenter）：不建本機帳號、不經 SSH／WinRM 收集")


# ===== W-U131-FIX2：已納管的主機，字樣規則當作沒命中（維持改前行為）=====
# 主管：還沒納管的照新規則擋；已經納管的維持改前行為、一筆資料都不改、任何台數都不變（改台數口徑、改寫正式資料要使用者
# 本人同意）。「已納管」＝全站現有幾把「已納管」尺的原始證據，任一成立（寬鬆的超集合，同 collect_dispatch._ssh_onboard_maybe
# 的做法：細節先後交給各自的嚴格判定；這裡寬＝維持改前行為，是允許的方向）：
#   序號鍵（這筆登記本身）：
#     S1 collect_ok=1（SSH 證據 1、首頁已納管）；collect_error＝天條前已納管待移除（onboarded_esxi 認得的那句）
#     S2 納管後收集紀錄（collect_attempt_log kind=post_onboard，SSH 證據 2）——只認真的收到東西的那幾筆
#        （collect_dispatch._post_onboard_got_something，W-U131-FIX3）
#     S3 Windows 勾選納管中（win_onboard_state.opted_in=1，win_onboard.is_opted_in 同一張表）
#   位址鍵（時間要在這筆登記建立之後，同 _audit_evidence／_ssh_onboarded 證據 3 的防位址回收；時間不明＝算）：
#     I1 納管成功紀錄（onboard_audit ok=1、不是取消納管，SSH 證據 3）
#     I2 Windows 勾選納管中的位址
#     I3 收集帳號連上過留下的資料：host_account、host_service（existence.CollectIndex 的位址證據，首頁「已納管但失聯」
#        靠它——**收集失敗一次 collect_ok 變 0 也還在**，所以不會因一次失敗就翻成被字樣擋）
#   連帶：同一位址有一筆現役登記（不是停用／報廢／閒置）自己成立上面任一條 → 這個位址上的其他登記（含退役）也算已納管
#   （「舊 vCenter」報廢登記不連帶擋掉現在掛這個位址、已納管的 RHEL）。
# **不用** _ssh_onboarded 本身：它裡面的 _vmware_history 會呼叫 is_vmware_platform——拿它判豁免會繞回自己。
# 原本就靠作業系統大類判成 VMware 的（os_class 虛擬化平台）完全不經過這裡（is_vmware_platform 先判那條）。
# 查詢次數：整批路徑（latest_run、run_dispatch 每批、排程刷新、vmware_targets）在 use_identity_exempt_scope 範圍內，
# 第一次遇到字樣命中才整表建一次（固定 7 次查詢，不隨列數成長）；範圍外的單台判定只查這筆的位址與序號。
# 判斷出錯＝當作已納管（維持改前行為），日誌同一行程只記一次。
_ID_EXEMPT_SCOPE: _contextvars.ContextVar = _contextvars.ContextVar("oe_identity_exempt_scope", default=None)
_ID_EXEMPT_ERR_LOGGED = False


def _id_ts(v) -> str:
    return str(v or "").strip().replace("T", " ")[:19]


def _id_no_table(exc) -> bool:
    import sqlite3
    return isinstance(exc, sqlite3.OperationalError) and "no such table" in str(exc)


#: 「已納管」靠哪種證據（vmware_identity_onboarded 的 exempt_by／exempt_label）
IDENTITY_EXEMPT_LABELS = {
    "serial": "自己的序號證據",                 # S1～S3
    "ip": "位址證據",                           # I1～I3（時間在這筆登記建立之後）
    "peer": "同位址另一筆現役登記已納管",       # 連帶（舊登記沒退役、位址換成新設備時要人確認）
}


class IdentityExemptIndex:
    """「已納管」證據索引（見上）。`ips`／`serials` 都沒給＝整表；給了＝只查這些位址上的登記與這些序號（單台用）。"""

    def __init__(self, conn, ips=None, serials=None):
        import lifecycle

        full = ips is None and serials is None
        cols = "asset_serial, ip, asset_status, created_at, collect_ok, collect_error"
        if full:
            hw = [dict(r) for r in conn.execute(f"SELECT {cols} FROM hardware")]
        else:
            ips = [i for i in dict.fromkeys(ips or ()) if i]
            serials = [s for s in dict.fromkeys(serials or ()) if s]
            hw = list(_hw_rows_by_ips(conn, ips)) if ips else []
            if serials:
                hw += [dict(r) for r in conn.execute(
                    f"SELECT {cols} FROM hardware WHERE asset_serial IN ({','.join('?' * len(serials))})", serials)]
        retired = frozenset(lifecycle.RETIRED_STATUS)
        self.created: dict = {}
        self.ips_of: dict = {}
        self.active_by_ip: dict[str, set] = {}
        self.S: set = set()
        for r in hw:
            s = r.get("asset_serial")
            cips = _cell_ips(r.get("ip"))
            self.created.setdefault(s, _id_ts(r.get("created_at")))
            self.ips_of.setdefault(s, cips)
            if r.get("collect_ok") == 1 or str(r.get("collect_error") or "") == VMWARE_LEGACY_REASON:
                self.S.add(s)
            if (r.get("asset_status") or "").strip() not in retired:
                for ip in cips:
                    self.active_by_ip.setdefault(ip, set()).add(s)
        q_serials = None if full else sorted({s for s in self.created if s})
        q_ips = None if full else sorted(set(ips) | set(self.active_by_ip) | {i for v in self.ips_of.values() for i in v})
        #: 位址 → 最新一筆證據的時間（"" ＝時間不明，一律算）
        self.I: dict[str, str] = {}

        def _q(sql, col, keys, args=()):
            """sql 裡的 {w} 換成「AND 欄 IN (…)」（整表時換成空字串）；400 個一批（SQLite 參數上限）。"""
            if keys is not None and not keys:
                return []
            try:
                if keys is None:
                    return conn.execute(sql.replace("{w}", ""), args).fetchall()
                rows = []
                for i in range(0, len(keys), 400):
                    part = keys[i:i + 400]
                    rows += conn.execute(sql.replace("{w}", f" AND {col} IN ({','.join('?' * len(part))})"),
                                         (*args, *part)).fetchall()
                return rows
            except Exception as exc:  # noqa: BLE001 - 只有「表不存在」（舊庫）＝沒有這種證據；其他錯誤往上丟（當作已納管）
                if not _id_no_table(exc):
                    raise
                return []

        def _add_ip(rows):
            for ip, ts in rows:
                for one in _cell_ips(ip) or [str(ip or "").strip()]:
                    if one:
                        old = self.I.get(one)
                        t = _id_ts(ts)
                        self.I[one] = "" if (old == "" or not t) else max(old or "", t)

        # S2（W-U131-FIX3）：只認「真的收到東西」的納管後收集紀錄——跟 collect_dispatch._ssh_onboarded 證據 2 同一個判斷
        # （_post_onboard_got_something）。post_onboard._run_now 不管收沒收到都寫一筆、「收集全部」接受任何序號，
        # 只看有沒有紀錄的話，從沒納管過的 vCenter 被按一次「收集全部」就變成豁免。查詢次數不變（同一句 SELECT）。
        import collect_dispatch as _cd
        self.S |= {r[0] for r in _q("SELECT target, ok, detail_json FROM collect_attempt_log "
                                     "WHERE kind = 'post_onboard'{w}", "target", q_serials)
                   if _cd._post_onboard_got_something({"ok": r[1], "detail_json": r[2]})}
        _win = "SELECT ip, asset_serial, onboarded_at FROM win_onboard_state WHERE opted_in = 1{w}"
        win = _q(_win, "ip", q_ips)
        if q_serials:
            win += _q(_win, "asset_serial", q_serials)
        self.S |= {r[1] for r in win if r[1]}
        _add_ip([(r[0], r[2]) for r in win])
        _add_ip(_q("SELECT target_ip, MAX(created_at) FROM onboard_audit WHERE ok = 1 "
                   "AND COALESCE(trigger, '') != 'revoke'{w} GROUP BY target_ip", "target_ip", q_ips))
        _add_ip(_q("SELECT ip, MAX(last_seen) FROM host_account WHERE 1 = 1{w} GROUP BY ip", "ip", q_ips))
        import existence
        srcs = tuple(existence.load_rules().get("collect_service_sources") or ())
        if srcs:
            _add_ip(_q("SELECT ip, MAX(last_seen) FROM host_service WHERE source IN ("
                       + ",".join("?" * len(srcs)) + "){w} GROUP BY ip", "ip", q_ips, srcs))

    def _own(self, serial, ips, created) -> str | None:
        """這筆自己的證據：序號鍵成立回 "serial"、位址鍵成立回 "ip"，都沒有回 None。"""
        if serial and serial in self.S:
            return "serial"
        for ip in ips:
            t = self.I.get(ip)
            if t is not None and (not t or not created or t >= created):
                return "ip"
        return None

    def exempt_reason(self, asset) -> dict | None:
        """這筆登記靠哪種證據算已納管（W-U131-FIX3，給「登記寫著字樣但已納管」清單）：
        {"by": "serial"|"ip"|"peer", "label": 中文, "peer": 連帶的那筆序號或 None, "peer_ip": 共用位址或 None}；
        不算已納管回 None。判斷順序跟 exempt 相同。"""
        serial = _field(asset, "asset_serial")
        # _ctx_ips：vmware_targets 拿名字（不是登記列）判時，這個目標的位址（見 _vmware_targets._verdict）
        ips = list(dict.fromkeys(_cell_ips(_field(asset, "ip")) + _cell_ips(_field(asset, "_ctx_ips"))))
        created = self.created.get(serial) if serial in self.created else _id_ts(_field(asset, "created_at"))
        own = self._own(serial, ips, created)
        if own:
            return {"by": own, "label": IDENTITY_EXEMPT_LABELS[own], "peer": None, "peer_ip": None}
        for ip in ips:                             # 連帶：同一位址的現役登記已納管
            for s2 in sorted(self.active_by_ip.get(ip, ()), key=str):
                if s2 != serial and self._own(s2, self.ips_of.get(s2, ()), self.created.get(s2, "")):
                    return {"by": "peer", "label": IDENTITY_EXEMPT_LABELS["peer"], "peer": s2, "peer_ip": ip}
        return None

    def exempt(self, asset) -> bool:
        """這筆登記算不算已納管（字樣規則當作沒命中）。"""
        return self.exempt_reason(asset) is not None


class _IdExemptScope:
    def __init__(self, conn):
        self.conn = conn
        self._idx = None
        self._err = False

    def get(self):
        if self._idx is None and not self._err:
            try:
                self._idx = IdentityExemptIndex(self.conn)
            except Exception:
                self._err = True
                raise
        if self._err:
            raise RuntimeError("已納管證據索引建不起來")
        return self._idx


def set_identity_exempt_scope(conn):
    """整批路徑用（run_dispatch 每批）：設一個「第一次用到才整表建」的已納管索引；回 token 給 reset。"""
    cur = _ID_EXEMPT_SCOPE.get()
    if cur is not None and cur.conn is conn:
        return _ID_EXEMPT_SCOPE.set(cur)          # 外層已有同一條連線的範圍：沿用
    return _ID_EXEMPT_SCOPE.set(_IdExemptScope(conn))


def reset_identity_exempt_scope(token) -> None:
    _ID_EXEMPT_SCOPE.reset(token)


class use_identity_exempt_scope:
    """with use_identity_exempt_scope(conn): 這段裡字樣命中要判「已納管」時共用同一份整表索引（第一次用到才建）。"""

    def __init__(self, conn):
        self._conn = conn
        self._tok = None

    def __enter__(self):
        self._tok = set_identity_exempt_scope(self._conn)
        return self

    def __exit__(self, *exc):
        reset_identity_exempt_scope(self._tok)
        return False


def identity_onboarded(conn, asset) -> bool:
    """這筆登記算不算已納管（字樣規則的豁免）。判斷出錯＝算（維持改前行為），日誌同一行程只記一次。"""
    global _ID_EXEMPT_ERR_LOGGED
    try:
        sc = _ID_EXEMPT_SCOPE.get()
        if sc is not None and sc.conn is conn:
            idx = sc.get()
        else:
            idx = IdentityExemptIndex(conn, ips=_cell_ips(_field(asset, "ip")) + _cell_ips(_field(asset, "_ctx_ips")),
                                      serials=[_field(asset, "asset_serial")])
        return idx.exempt(asset)
    except Exception as exc:  # noqa: BLE001 - 判不出有沒有納管＝當作已納管（字樣規則不擋＝維持改前行為）
        if not _ID_EXEMPT_ERR_LOGGED:
            _ID_EXEMPT_ERR_LOGGED = True
            import logging
            logging.getLogger("onboard_eligibility").warning(
                "判斷「已納管」出錯，字樣規則當作沒命中（維持改前行為）：%s: %s", type(exc).__name__, exc)
        return True


def vmware_identity_effective(conn, asset) -> tuple[str, str, str] | None:
    """擋不擋用這支：字樣命中、而且還沒納管 → 回命中 (欄位名稱, 字樣, 原值)；沒中或已納管 → None。
    conn 是 None（沒得查有沒有納管）＝字樣命中一律算（只會多擋）。"""
    hit = vmware_identity_hit(asset)
    if hit is None or conn is None:
        return hit
    return None if identity_onboarded(conn, asset) else hit


def vmware_identity_onboarded(conn) -> list[dict]:
    """唯讀清單：登記寫著 VMware 管理設備字樣、但已納管（字樣規則因此不擋）的登記——作業系統大類本來就判成
    VMware 的不在這裡（那條照舊擋）。回 [{asset_serial, hostname, ip, field, word, value, exempt_by, exempt_label,
    exempt_peer, exempt_peer_ip}]——exempt_by＝靠哪種證據豁免（serial／ip／peer，中文見 IDENTITY_EXEMPT_LABELS；
    peer 時 exempt_peer 是連帶的那筆現役登記序號、exempt_peer_ip 是共用的位址）。verify_numbers 出 ⚠ 用。"""
    idx = IdentityExemptIndex(conn)
    out = []
    for r in conn.execute("SELECT * FROM hardware ORDER BY rowid"):
        a = dict(r)
        hit = vmware_identity_hit(a)
        if hit is None or vmware_platform_by_os_class(a):
            continue
        why = idx.exempt_reason(a)
        if why:
            out.append({"asset_serial": a.get("asset_serial"), "hostname": a.get("hostname"), "ip": a.get("ip"),
                        "field": hit[0], "word": hit[1], "value": hit[2], "exempt_by": why["by"],
                        "exempt_label": why["label"], "exempt_peer": why["peer"], "exempt_peer_ip": why["peer_ip"]})
    return out


#: manage_state.refresh_collect_status 寫給「原本 collect_ok=1 的 VMware 列」的 collect_error（2.006.24 起 VMware 不再試連、
#: collect_ok 改 0）。只寫給原本是 1 的——從沒納管過的 ESXi 不寫，才不會被當成「天條前已納管、待移除」。
VMWARE_LEGACY_REASON = ("VMware 設備（ESXi／vCenter）不經 SSH 收集；在禁止納管前曾被納管，收集帳號待移除"
                        "（資料來源：vCenter／RVTools）")


def legacy_signals(conn) -> dict:
    """「這台曾經被當一般主機納管過」的證據來源，查一次給整批用。"""
    try:
        acct = {r[0]: r[1] for r in conn.execute(
            "SELECT ip, COUNT(*) FROM host_account WHERE gone_at IS NULL GROUP BY ip")}
    except Exception:  # noqa: BLE001 - 舊 DB 沒有 host_account 就當沒有帳號資料
        acct = {}
    # 每個 IP 只看最新一筆納管紀錄（審查 2.006.26）：最新一筆是撤銷＝已清掉；舊的成功紀錄可能是 IP 重用前別台的
    try:
        last = {r[0]: {"ok": r[1], "trigger": r[2], "at": r[3]} for r in conn.execute(
            "SELECT a.target_ip, a.ok, a.trigger, a.created_at FROM onboard_audit a "
            "JOIN (SELECT target_ip, MAX(id) AS id FROM onboard_audit GROUP BY target_ip) m ON m.id = a.id")}
    except Exception:  # noqa: BLE001 - 舊 DB 沒有 onboard_audit
        last = {}
    return {"acct": acct, "last_audit": last}


def _audit_evidence(a, last: dict) -> bool:
    """最新一筆納管紀錄是「成功的納管」（不是撤銷），而且發生在這筆登記建立之後（IP 重用前的紀錄不算）。"""
    import manage_state

    def g(k):
        try:
            return a[k]
        except (KeyError, IndexError):
            return None
    created = str(g("created_at") or "")
    for ip in manage_state.ips_of(g("ip")):
        x = last.get(ip)
        if not x or x["ok"] != 1 or (x["trigger"] or "") == "revoke":
            continue
        if created and str(x["at"] or "") < created:
            continue
        return True
    return False


def had_collector_access(a, sig: dict) -> bool:
    """這筆登記有沒有收集帳號的痕跡：collect_ok=1、主機上有收集到的帳號、collect_error 是「VMware 不試連」
    （2.006.24 起 VMware 列會被寫成 0＋這個原因——不能因此把天條前納管的 ESXi 從待移除清單弄丟），
    或納管紀錄有成功的一次（審查 2.006.25）。"""
    import manage_state

    def g(k):
        try:
            return a[k]
        except (KeyError, IndexError):
            return None
    ips = manage_state.ips_of(g("ip"))
    return (g("collect_ok") == 1 or any(sig["acct"].get(ip) for ip in ips)
            or str(g("collect_error") or "") == VMWARE_LEGACY_REASON
            or _audit_evidence(a, sig["last_audit"]))


def onboarded_esxi(conn) -> list[dict]:
    """已被當成一般主機納管／收集，但登記上其實是 ESXi 的清單（**唯讀，不刪任何東西**）。

    天條（使用者 2026-10-17）：ESXi 不可納管、不可建帳號。引擎從現在起會拒絕，
    但之前已經建好的帳號要由使用者決定是否移除——這支只負責把它們列出來。
    條件：hardware.collect_ok=1，或 host_account 有這個 IP 的在線帳號；且同一支正典判定為 esxi。
    """
    sig = legacy_signals(conn)
    acct = sig["acct"]
    esxi_names = esxi_host_names(conn)
    out = []
    for r in conn.execute("SELECT * FROM hardware"):
        a = dict(r)
        ip = (a.get("ip") or "").strip()
        if not had_collector_access(a, sig):
            continue
        got = judge_for_asset(conn, a, esxi_names=esxi_names)
        if got and got[0] == "esxi":
            out.append({"asset_serial": a.get("asset_serial"), "hostname": a.get("hostname"),
                        "ip": ip, "os": a.get("os"), "accounts": acct.get(ip, 0),
                        "reason": got[2]})
    return out


def block_for_asset(conn, asset, ip=None, esxi_names=None) -> dict | None:
    """`judge_for_asset` 的畫面版：回 {kind,label,reason}，可以納管就回 None。

    api.py 與 pipeline.py 都要把結果塞進 JSON 給前端，轉換寫在這裡，不各寫一遍。
    """
    blk = judge_for_asset(conn, asset, ip=ip, esxi_names=esxi_names)
    return {"kind": blk[0], "label": blk[1], "reason": blk[2]} if blk else None


# ===== SSH banner 自報的身分（2026-09-15）=====
# 使用者看到 10.99.198.21「22 通、但收集帳號進不去」被列在待佈身分，問「這是 VM ESXi 嗎？」
# ——banner 自報 `Avi Cloud Controller；VMware Avi Load Balancer software (Broadcom)`，
# 是 VMware 的負載平衡器（NSX ALB），不是 ESXi，但**一樣不該納管**。
#
# 判斷需要的證據**當下就印在畫面上**（連線失敗訊息帶著 banner），只是程式沒拿來用：
# 資產庫沒登記／os 欄空白的機器，光看 os 判不出來，但 banner 已經自報身分了。
#
# ⚠️ 只認「產品自報」的字樣，不做模糊比對：一般 Linux 的 banner 是 OpenSSH 版本字串，
# 不會出現這些產品名。認不出來就不標——失敗方向是「漏標」（維持原本行為），不是誤標。
_BANNER_PRODUCTS = (
    (r"avi (cloud|load)|nsx\s*alb", "VMware Avi Load Balancer（NSX ALB）"),
    (r"esxi|vsphere", "VMware ESXi"),
    (r"\bvmware\b", "VMware 設備"),
    (r"fortigate|fortios", "FortiGate"),
    (r"big-?ip|f5 networks", "F5 BIG-IP"),
    (r"brocade|fabric os|\bfos\b", "Brocade SAN switch"),
    (r"cisco|nx-?os|ios-xe", "Cisco 網路設備"),
    (r"junos|juniper", "Juniper 網路設備"),
    (r"arubaos|aruba networks", "Aruba 網路設備"),
    (r"idrac|integrated dell remote", "iDRAC 管理卡"),
    (r"\bilo\b|integrated lights-out", "iLO 管理卡"),
    (r"netapp|ontap", "NetApp 儲存"),
    (r"powerstore|unity|isilon|storwize|purestorage", "儲存設備"),
)
_BANNER_RES = tuple((_re.compile(p, _re.I), label) for p, label in _BANNER_PRODUCTS)


def product_from_banner(text) -> str | None:
    """SSH 連線訊息（含 banner）自報的產品名；認不出來回 None。"""
    s = str(text or "")
    if not s:
        return None
    for rx, label in _BANNER_RES:
        if rx.search(s):
            return label
    return None


# ===== 唯讀探測的 VMware 目標過濾（2026-10-28，審查 H1／M4）=====
# 即時檢測（/api/health-check/run）、週六健康基準、納管後第一次健檢共用：
# 目標（IP／主機名稱／FQDN／別名）只要有一個名稱或 DNS 解析出的 IP 對到 VMware，就不連線。

_RESOLVE_TIMEOUT_S = 2.0


def canon_ip(s) -> str | None:
    """IP 字面值 → 標準寫法；不是 IP 字面值回 None（2.058.13 審查 P1，天條）。
    IPv4-mapped IPv6（`::ffff:10.99.0.11`、`::FFFF:…`、`0:0:0:0:0:ffff:a63:b`）折回 IPv4——
    Linux 連這種位址實際上就是連那個 IPv4，不折回的話資產庫的 IP 索引對不到，ESXi 會被當成沒登記的主機登入。
    八進位／十六進位／整數／縮寫（`010.99.0.11`、`0x0a…`、`174260235`、`10.99.11`）一律不是 IP（ipaddress 本身就拒收）。"""
    import ipaddress as _ip

    try:
        a = _ip.ip_address(str(s if s is not None else "").strip())
    except ValueError:
        return None
    m = getattr(a, "ipv4_mapped", None)
    return str(m) if m is not None else str(a)


IPV4_ONLY_ERROR = "只接受 IPv4 位址"


def onboard_ipv4(raw) -> str | None:
    """納管／登入入口唯一的位址判定（2.058.14 審查 P1，天條）：回標準寫法的 IPv4，其他一律 None。
    資產庫全是 IPv4，所以不去一一折回各種 IPv6 內嵌寫法（NAT64 `64:ff9b::`、`::a.b.c.d`、`::ffff:0:…`、6to4 `2002:…`）——
    只有 `::ffff:` 這種 IPv4-mapped 折回 IPv4（canon_ip），其餘 IPv6、zone、括號、`:22`、清單、八進位／十六進位／整數／縮寫都不接受。"""
    import ipaddress as _ip

    c = canon_ip(raw)
    if c is None:
        return None
    return c if _ip.ip_address(c).version == 4 else None


def is_hostname(s) -> bool:
    """像主機名稱（RFC 1123 標籤、最後一段以英文字母開頭、不帶結尾的點）。
    最後一段以字母開頭＝把 `010.99.0.11`、`0x0a63000b`、`174260235`、`10.99.11` 這些「看起來像 IP」的排除掉，
    它們不能拿去 DNS 解析（系統解析器會把它們當成八進位／十六進位 IP，連到哪台不由資產庫決定）。"""
    s = str(s or "")
    if not s or len(s) > 253:
        return False
    labels = s.split(".")
    if not all(_re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", lb) for lb in labels):
        return False
    return labels[-1][0].isalpha()


def _login_address(raw, *, allow_hostname: bool = False) -> tuple[str | None, list[str], str | None]:
    """登入目標的位址判定：回 (要連的目標, 要拿去判 VMware 的名稱／IP, 拒絕原因)。
    - IPv4（含 `::ffff:` 折回）→ (標準 IPv4, [IPv4], None)
    - allow_hostname 且是主機名稱 → 必須解析得到 IPv4、而且解析出來的**全部**是 IPv4（解析不到、逾時、混了 IPv6 → 拒絕，
      不退回只用名稱比對；fail-closed，審查 P2-1）→ (檢查過的第一個 IPv4, [主機名稱, 每一個 IPv4], None)。
      2.058.15 審查 P2-3：要連的是**檢查過的那個 IPv4**，不把主機名稱交給 SSH 再解析一次（兩次解析之間 DNS 可能變）；
      主機名稱只留給呼叫端當顯示用。
    - 其他 → (None, [], 「只接受 IPv4 位址」)"""
    s = str(raw or "").strip()
    v4 = onboard_ipv4(s)
    if v4:
        return v4, [v4], None
    if not (allow_hostname and is_hostname(s)):
        return None, [], IPV4_ONLY_ERROR
    addrs = _resolve_ips(s)
    v4s = sorted(a for a in addrs if onboard_ipv4(a))
    if not v4s:
        return None, [], f"主機名稱 {s} {HOST_DNS_FAIL_CORE}"
    if len(v4s) != len(addrs):
        return None, [], f"主機名稱 {s} 解析出 IPv4 以外的位址，不登入（{IPV4_ONLY_ERROR}）"
    return v4s[0], [s, *v4s], None


def login_target_refusal(conn, raw, *, allow_hostname: bool = False, retired_map: dict | None = None,
                         device_ok: bool = False, ptr_fail_closed: bool = False) -> tuple[str | None, str | None]:
    """所有會登入目標機的入口共用（批次試密碼、預檢、一鍵納管、取消納管、Windows 納管、驗證、憑證測試）：
    回 (要連的目標, None) 或 (None, 拒絕原因)。位址不合格、VMware（ESXi／vCenter，含反解名稱）、
    判定本身出錯（fail-closed）都拒絕；拒絕的一律不連線。ptr_fail_closed 見 login_targets。"""
    targets, why = login_targets(conn, raw, allow_hostname=allow_hostname, retired_map=retired_map, device_ok=device_ok,
                                 ptr_fail_closed=ptr_fail_closed)
    return (targets[0] if targets else None), why


#: W-FIX-U136d（D1）：「人在場的入口 PTR 反查失敗＝判不出來、這次不登入」的開關（系統設定 app_settings）。
#: **預設關**（沒有這個鍵、值不是 1／true／on／yes、讀設定出錯——都當關）：關的時候每個入口跟主線 06376c14 完全一樣
#: （反查失敗當成沒有名稱、照常往下走）。開的時候只有四個入口生效——人工單台納管、批次（啟動＋背景每台）、
#: 試密碼 batch-probe、預檢 precheck，由那四個呼叫端明確傳 ptr_fail_closed；其他入口不論開關都不傳（維持主線）。
#: 這一版不做畫面（主管 W-FIX-U136d：公司 DNS 對沒登記反查的內網位址回 SERVFAIL／逾時的情形沒人查證過，先關）。
PTR_FAIL_CLOSED_SETTING = "onboard_ptr_fail_closed"


def ptr_fail_closed_enabled(conn) -> bool:
    """PTR_FAIL_CLOSED_SETTING 開了沒。只讀一次設定（一筆 SELECT），不查 DNS；讀不到／出錯＝關。"""
    try:
        import db
        v = db.get_setting(conn, PTR_FAIL_CLOSED_SETTING)
    except Exception:  # noqa: BLE001 - 讀設定出錯＝關（維持主線行為），不擋登入、不中斷呼叫端
        return False
    return str(v or "").strip().lower() in ("1", "true", "on", "yes")


def login_targets(conn, raw, *, allow_hostname: bool = False, ptr_strict: bool = False, retired_map: dict | None = None,
                  device_ok: bool = False, ptr_fail_closed: bool = False, ocpx=None) -> tuple[list[str], str | None]:
    """**唯一**的登入前判定（2.058.16 審查 P1-A：不要在入口自己拆成「先解析、再只拿 IP 判 VMware」——那樣會把打進來的名稱丟掉）：
    回 (檢查過的 IPv4 清單, None) 或 ([], 拒絕原因)。打進來的名稱**和**解析出的每一個 IPv4 都拿去判 VMware（含 PTR 反解）。
    retired_map：呼叫端已用 retired_targets 對整批 IP 一次判好的結果（批次啟動時用，不用每台各查一次）；None＝這裡自己判。
    ptr_strict：無人在場的排程用——PTR 反查失敗／逾時就拒絕（「反查失敗，下一輪再試」）。
      True／"strict"＝「沒有 PTR」（HOST_NOT_FOUND）不算失敗（只在 DNS 健康檢查通過後用）；
      "all"＝連「沒有 PTR」也拒絕（沒有可以做健康檢查的名稱時：分不出「真的沒有」與「解析器壞了」，2.058.17 審查 P1-2）。
    device_ok（W-U136）：只給「設備專用唯讀收集」（HMC、SAN、Flash、VIOS——用設備自己的唯讀帳號、不建帳號、不佈金鑰）用，
      這幾條本來就是給設備走的，不套「疑似設備」那道；VMware、位址、退役照擋。其他入口一律不准傳（test_u136_entries 釘住呼叫端名單）。
    ptr_fail_closed（W-FIX-U136d D1，預設 False＝主線行為）：PTR 反查失敗／逾時＝判不出來、這次不登入（PTR_UNKNOWN_WHY）。
      只有四個入口在 ptr_fail_closed_enabled(conn) 為真時才傳 True（人工單台納管、批次啟動＋背景每台、試密碼、預檢）；
      ptr_strict（排程）另有自己的嚴格反查，不受這個參數影響。"""
    target, names, why = _login_address(raw, allow_hostname=allow_hostname)
    if why:
        return [], why
    try:
        # W-FIX-U136d（D1）：改前 W-FIX-U136c 是「沒有 ptr_strict 就開」一網打盡（排程以外每個入口都開）；
        # 改成呼叫端明確傳、預設關（關＝主線：反查失敗當成沒有名稱）
        vm = vmware_targets(conn, names, reverse=True, ptr_strict=ptr_strict,
                            ptr_fail_closed=bool(ptr_fail_closed) and not ptr_strict)
    except PtrLookupFailed:
        return [], PTR_FAIL_ERROR
    except Exception:  # noqa: BLE001 - 判不出來＝當作是，不登入（固定字樣回給呼叫端，例外細節只進 log）
        import logging

        logging.getLogger("onboard_eligibility").exception("VMware 判定出錯（fail-closed）")
        return [], ELIGIBILITY_FAIL_ERROR
    vm, unknown = split_vmware_unknown(vm)
    if not vm:
        # 登記看不出來、但已確認是 VMware 的（納管稽核曾拒絕、同一台其他登記、人工指定 ESXi）——天條：一樣不連
        try:
            vm = probed_vmware(conn, [n for n in names if onboard_ipv4(n) == n], ocpx=ocpx, strict=True)
        except AuditReadError:
            return [], AUDIT_READ_ERROR_WHY
        except Exception:  # noqa: BLE001 - 判不出來＝不登入（固定字樣回給呼叫端，例外細節只進 log）
            import logging

            logging.getLogger("onboard_eligibility").exception("VMware 判定出錯（fail-closed）")
            return [], ELIGIBILITY_FAIL_ERROR
    if vm:
        return [], f"VMware 設備不可納管，沒有登入：{next(iter(vm.values()))}"
    if unknown:                       # R8（P4a）：判不出來不寫成 VMware（段數超過上限、反查失敗）
        return [], f"沒有登入：{next(iter(unknown.values()))}"
    ips = [n for n in names if onboard_ipv4(n) == n]
    # W-U136：疑似設備（作業系統只寫虛擬平台泛稱類型、沒有已納管證據）——VMware 之後、退役之前；判斷出錯也不登入
    import appliance_suspect
    _sw = None if device_ok else appliance_suspect.suspect_reason(conn, ips)
    if _sw:
        return [], _sw
    bad = retired_targets(conn, ips) if retired_map is None else {i: retired_map[i] for i in ips if i in retired_map}
    if bad:
        return [], next(iter(bad.values()))
    return (ips if target in ips else [target, *ips]), None


#: 納管入口只擋「停用、報廢」（明確終止）。「閒置」是可逆狀態、可能是待啟用的新機，**不擋**（2026-11-22 GPT 顧問建議；其他用 lifecycle.RETIRED_STATUS 的統計與報表不動）。
LOGIN_BLOCKED_STATUS = frozenset({"停用", "報廢"})
#: 退役那幾句共同的開頭（RETIRED_TARGET_ERROR、_retired_message）——稽核讀回時認得是「不是 VMware」（W-FIX-U136c N2）
RETIRED_REFUSAL_CORE = "退役／報廢的資產不納管"
RETIRED_TARGET_ERROR = f"{RETIRED_REFUSAL_CORE}，沒有登入：請先到 CIA 確認資產狀態"
#: 豁免拒絕（platform_refusal）；稽核讀回時認得是「不是 VMware」（W-FIX-U136c N2）
EXEMPT_REFUSAL_CORE = "已標記為非納管設備（豁免）"
EXEMPT_REFUSAL = f"{EXEMPT_REFUSAL_CORE}——要納管請先在納管頁取消豁免"
#: 打主機名稱時解析不到 IPv4（_login_address）；稽核讀回時認得是「不是 VMware」（W-FIX-U136c N2）
HOST_DNS_FAIL_CORE = "解析不到 IPv4 位址（DNS 失敗或逾時），不登入"
ELIGIBILITY_FAIL_ERROR = "無法確認資格（資格判定失敗），不登入"     # 固定字樣：例外細節只寫伺服器 log，不回給畫面（審查 #11）
_GENERATED_SERIAL_PREFIXES = ("DYN-", "VC-", "AUTO-", "ADOPT-")   # 系統自己建的登記（掃描／vCenter／自動納管），不是 CIA 正本


def _retired_message(statuses) -> str:
    st = "、".join(f"「{s}」" for s in sorted(statuses))
    return f"{RETIRED_REFUSAL_CORE}，沒有登入（資產狀態為{st}）：請先到 CIA 確認資產狀態"


def _is_live_registration(r) -> bool:
    """這筆登記算不算現役證據：明確退役／報廢＝不算；狀態空白的系統自建登記（DYN-／AUTO-…）＝不算（沒有 CIA 值，不能用來反證）；
    其餘（含 CIA 正本狀態空白、未知字樣）＝算現役——大量 CIA 資料狀態欄是空的，不確定就放行（已知限制，審查 #2 不修）。"""
    import lifecycle

    st = (r["asset_status"] or "").strip()
    if st in LOGIN_BLOCKED_STATUS:
        return False
    return bool(st) or not str(r["asset_serial"] or "").startswith(_GENERATED_SERIAL_PREFIXES)


def _hw_cand(d: dict) -> list[str]:
    """一筆登記的「可比對位址」：_hw_rows_by_ips 精確確認用的那一份（R5 拆法＋整格原字＋R6 正規化）。"""
    cand = _cell_ips(d["ip"]) + [str(d["ip"] or "").strip()]                  # R5：同一份拆法
    cand += [y for y in (canon_ip(x) for x in cand) if y]                     # R6：跟 _hw_index 一樣比正規化後的位址
    return cand


#: W-U119-S1（2.122.1 退步急修）：一次請求內「單一位址找登記」的整表索引（見 _HwByIpBatch）。
#: 只有 use_hw_by_ip_batch 範圍內才有：collect_dispatch.latest_run，以及 dispatch_weekly.auto_range 的建議排除段
#: （每週排程到點時 _plan 也會經過這裡）。沒設的（收集當下 run_dispatch 另用 _OE_INDEX、動手前即時重判、其他呼叫端）照舊逐次查資料庫。
_HW_BY_IP_BATCH: _contextvars.ContextVar = _contextvars.ContextVar("onboard_eligibility_hw_by_ip_batch", default=None)

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class _HwByIpBatch:
    """把 `_hw_rows_by_ips(conn, [ip])`（單一位址、走 LIKE 預篩那條）改成「整表讀一次＋查表」，結果逐列相同：
      - 精確確認同一支 _hw_cand（位址交集）；先用「可比對位址 → 列號」找出確認得過的列，再照原本 SQL 的預篩
        （`ip LIKE '%鍵%'`〔只折 ASCII 大小寫〕、`ip GLOB 非 ASCII`、`ip LIKE '%::%'`；ip 是 NULL 一律不中；
        只看 NUL 字元之前那一段，跟 SQLite 讀字串讀到 NUL 就停一致）逐列判，
        兩關都過才收——跟原本「SQL 預篩後再確認」是同一個集合。
      - 順序與同序號去重照原本：依整表掃描順序（rowid），以 asset_serial 為鍵後者覆蓋前者、位置留在第一次出現處。
      - 判不準就退回原本的查庫：鍵含 LIKE 萬用字元（% _）或非 ASCII、或有非文字的位址格（整數等，SQLite 比對時的轉字規則不另模擬）。
      - 索引第一次用到才建（整張表讀一次）；讀失敗照樣往上拋（跟原本查庫失敗同一個地方、同一種例外），下次再試，不留半套。
      - 只認建立它的那條連線；別的連線照舊查庫。回傳每次都是新的 dict（呼叫端改了不影響下一個）。"""

    def __init__(self, conn):
        self.conn = conn
        self._idx = None

    def _build(self):
        rows = [dict(r) for r in self.conn.execute("SELECT * FROM hardware").fetchall()]
        by_cand: dict[str, list[int]] = {}
        odd = False
        for i, d in enumerate(rows):
            raw = d.get("ip")
            if raw is None:
                continue                                  # SQL 預篩對 NULL 一律不成立
            if not isinstance(raw, str):
                odd = True
                continue
            for k in set(_hw_cand(d)):
                by_cand.setdefault(k, []).append(i)
        self._idx = (rows, by_cand, odd)

    def lookup(self, conn, ip) -> list[dict] | None:
        """回跟 _hw_rows_by_ips(conn, [ip]) 相同的列；判不準回 None（呼叫端照舊查庫）。"""
        if conn is not self.conn:
            return None
        want = {ip} | {y for y in (canon_ip(x) for x in (ip,)) if y}
        keys = sorted(want)
        if len(keys) > 50 or any((not isinstance(k, str)) or "%" in k or "_" in k or not k.isascii() for k in keys):
            return None
        if self._idx is None:
            self._build()
        rows, by_cand, odd = self._idx
        if odd:
            return None
        hit: set[int] = set()
        for k in want:
            hit.update(by_cand.get(k, ()))
        low_keys = [k.translate(_ASCII_LOWER) for k in keys]
        found: dict = {}
        for i in sorted(hit):
            # SQLite 的 LIKE／GLOB 把字串讀到 NUL 就停：預篩只看 NUL 之前那一段（補充二：NUL 開頭的格原本會多回一列）
            raw = rows[i]["ip"].split("\x00", 1)[0]
            low = raw.translate(_ASCII_LOWER)
            if (any(k in low for k in low_keys) or "::" in raw
                    or any(ord(ch) > 0x7F for ch in raw)):
                found[rows[i]["asset_serial"]] = dict(rows[i])
        return list(found.values())


class use_hw_by_ip_batch:
    """with use_hw_by_ip_batch(conn): 這段裡 `_hw_rows_by_ips(conn, [單一位址])` 改查同一份整表索引（見 _HwByIpBatch）。
    給一次請求（或一次排程計畫）內逐列判 VMware 的路徑用：collect_dispatch.latest_run、dispatch_weekly.auto_range 的
    建議排除段（每週排程 _plan 也會經過）；巢狀時沿用外層那份。"""

    def __init__(self, conn):
        self._conn = conn
        self._tok = None

    def __enter__(self):
        cur = _HW_BY_IP_BATCH.get()
        self._tok = _HW_BY_IP_BATCH.set(cur if cur is not None and cur.conn is self._conn else _HwByIpBatch(self._conn))
        return self

    def __exit__(self, *exc):
        _HW_BY_IP_BATCH.reset(self._tok)
        return False


def _hw_rows_by_ips(conn, ips: list[str]) -> list[dict]:
    """IP 欄含這些 IP 的登記（IP 欄可能是「a,b」多值，所以整欄精確比對不夠）。少量 IP 用 LIKE 預篩（每 50 個一次查詢），
    多量就整表讀一次；之後用 manage_state.ips_of 精確確認。SQL 次數是 O(批次數)，不是 O(IP 數)。
    W-U119-S1：單一位址、且在 use_hw_by_ip_batch 範圍內 → 查同一份整表索引（結果相同，見 _HwByIpBatch）。"""
    import manage_state

    batch = _HW_BY_IP_BATCH.get()
    if batch is not None and len(ips) == 1:
        got = batch.lookup(conn, ips[0])
        if got is not None:
            return got
    want = set(ips) | {y for y in (canon_ip(x) for x in ips) if y}
    found: dict[str, dict] = {}

    def _take(rows):
        for r in rows:
            d = dict(r)
            if want.intersection(_hw_cand(d)):
                found[d["asset_serial"]] = d

    # R6（必修 3）：撈整列（呼叫端要判作業系統是不是 VMware，不能只有四欄）；預篩另外撈「位址欄含非 ASCII 字元」的列
    # （全形數字 `１０.９９.９.５０` 用 LIKE 比不到），再用 _cell_ips（全形轉半形）精確確認
    cols = "SELECT * FROM hardware"
    # R8（M2）：預篩用「原始＋正規化後」的位址——傳入 ::ffff:10.99.9.50、資料庫存 10.99.9.50 時，原始字串 LIKE 不到
    keys = sorted(want)
    if len(keys) > 50:
        _take(conn.execute(cols + " WHERE ip IS NOT NULL AND trim(ip) <> ''").fetchall())
    else:
        for i in range(0, len(keys), 50):
            chunk = keys[i:i + 50]
            _take(conn.execute(cols + " WHERE " + " OR ".join("ip LIKE ?" for _ in chunk)
                               + " OR ip GLOB ? OR ip LIKE '%::%'",      # 非 ASCII；IPv6 寫法（::ffff:a63:932＝10.99.9.50）
                               [f"%{x}%" for x in chunk] + [_NON_ASCII_GLOB]).fetchall())
    return list(found.values())


#: 位址欄含任何非 ASCII 字元（全形數字、全形標點、中文標註）——SQLite GLOB 以 Unicode 碼位比範圍
_NON_ASCII_GLOB = "*[^\x01-\x7f]*"


def _hw_rows_by_hostnames(conn, names: list[str]) -> list[dict]:
    out: list[dict] = []
    for i in range(0, len(names), 400):
        chunk = names[i:i + 400]
        out += [{"asset_serial": r[0], "hostname": r[1], "ip": r[2], "asset_status": r[3]} for r in conn.execute(
            "SELECT asset_serial, hostname, ip, asset_status FROM hardware "
            f"WHERE lower(trim(hostname)) IN ({','.join('?' * len(chunk))})", chunk)]
    return out


def _blocked_statuses(conn, seeds_by_label: dict) -> dict:
    """{label: 退役狀態字樣集合}：只列「這台機器的全部登記都不是現役、而且至少一筆明確退役／報廢」的。
    『這台機器』＝同一把 system_stats.machine_key（同主機名的多個登記、多 IP 欄、同 serial）的所有登記，不是只看被點的那一列
    （審查 #1／#4：同機有退役正式列＋狀態空白的 DYN-／AUTO- 重複列，用後者進來也要擋）。
    SQL：依主機名一次（分批）撈同機登記，不是每個 IP 一次。"""
    import lifecycle
    import system_stats

    seeds_all = {s["asset_serial"]: s for ss in seeds_by_label.values() for s in ss}
    if not seeds_all:
        return {}
    names = sorted({str(s["hostname"]).strip().lower() for s in seeds_all.values() if str(s["hostname"] or "").strip()})
    pool = dict(seeds_all)
    for r in _hw_rows_by_hostnames(conn, names):
        pool.setdefault(r["asset_serial"], r)
    key = {sn: system_stats.machine_key(r["hostname"], r["ip"], sn) for sn, r in pool.items()}
    by_key: dict[str, list[dict]] = {}
    for sn, r in pool.items():
        by_key.setdefault(key[sn], []).append(r)
    out: dict = {}
    for label, seeds in seeds_by_label.items():
        if not seeds:
            continue
        sib = {r["asset_serial"]: r for s in seeds for r in by_key.get(key[s["asset_serial"]], [s])}
        sib.update({s["asset_serial"]: s for s in seeds})
        if any(_is_live_registration(r) for r in sib.values()):
            continue
        sts = {(r["asset_status"] or "").strip() for r in sib.values()} & set(LOGIN_BLOCKED_STATUS)
        if sts:
            out[label] = sts
    return out


def retired_targets(conn, ips) -> dict[str, str]:
    """{IP: 拒絕原因}：這批 IP 對到的『整台機器』全部登記都是退役／報廢才列（沒登記＝新設備首次納管、有任何現役登記、
    狀態空白的 CIA 登記＝都不擋）。訊息寫實際資產狀態字樣。判定本身出錯＝fail-closed（整批列入固定訊息，例外寫 log）。
    登入前判定（login_targets）與不走 login_targets 的批次探測（batch-probe、precheck）共用；一批 IP 的 SQL 次數是 O(批次數)。"""
    want = list(dict.fromkeys(str(i).strip() for i in (ips or []) if str(i or "").strip()))
    if not want:
        return {}
    try:
        import manage_state

        regs = _hw_rows_by_ips(conn, want)
        seeds: dict[str, list[dict]] = {w: [] for w in want}
        for r in regs:
            tips = set(manage_state.ips_of(r["ip"])) | {str(r["ip"] or "").strip()}
            for w in want:
                if w in tips:
                    seeds[w].append(r)
        blocked = _blocked_statuses(conn, seeds)
        return {w: _retired_message(blocked[w]) for w in want if w in blocked}
    except Exception:  # noqa: BLE001 - 判不出來＝不登入；細節只進伺服器 log
        import logging

        logging.getLogger("onboard_eligibility").exception("退役／報廢判定出錯（fail-closed）")
        return {w: ELIGIBILITY_FAIL_ERROR for w in want}


def asset_retired_reason(conn, asset_serial: str) -> str | None:
    """以序號找這筆登記所屬『整台機器』（含它的每個 IP、同主機名的其他登記），全部都不是現役且有明確退役才回原因；否則 None。
    post_onboard 收集用（不能只看被點的那一列）。判定出錯回固定訊息（fail-closed）。"""
    try:
        import manage_state

        r = conn.execute("SELECT asset_serial, hostname, ip, asset_status FROM hardware WHERE asset_serial = ?",
                         (asset_serial,)).fetchone()
        if r is None:
            return None
        seed = {"asset_serial": r[0], "hostname": r[1], "ip": r[2], "asset_status": r[3]}
        seeds = [seed]
        own_ips = manage_state.ips_of(seed["ip"])
        if own_ips:
            seeds += [x for x in _hw_rows_by_ips(conn, own_ips) if x["asset_serial"] != seed["asset_serial"]]
        blocked = _blocked_statuses(conn, {"a": seeds})
        return _retired_message(blocked["a"]) if "a" in blocked else None
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("onboard_eligibility").exception("資產退役／報廢判定出錯（fail-closed）")
        return ELIGIBILITY_FAIL_ERROR


PTR_FAIL_ERROR = "反查失敗，下一輪再試"
DNS_UNHEALTHY_ERROR = "DNS 異常，本輪不納管"


def vcenter_fqdns(conn, limit: int = 3) -> list[str]:
    """vCenter 名單裡的 ESXi 完整名稱（一定要解析得到的名字）——拿來做 DNS 健康檢查。"""
    out: list[str] = []
    try:
        rows = conn.execute("SELECT payload FROM source_record WHERE source = 'vcenter'").fetchall()
    except Exception:  # noqa: BLE001 - 舊 DB 沒有這張表＝沒有名單
        return out
    for r in rows:
        try:
            d = _json.loads(r[0] or "{}")
        except (ValueError, TypeError):
            continue
        h = str(d.get("esxi_host") or "").strip().rstrip(".") if isinstance(d, dict) else ""
        if h and "." in h and onboard_ipv4(h) is None and is_hostname(h) and h not in out:
            out.append(h)
            if len(out) >= limit:
                break
    return out


def _hosts_file_path() -> str:
    import os

    if os.name == "nt":
        return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "drivers", "etc", "hosts")
    return "/etc/hosts"


def _local_only_names() -> set[str]:
    """不經 DNS 也解析得到的名字（hosts 檔裡的每個名稱、這台自己的主機名稱——nss files／myhostname）。
    沒有 hosts 檔＝沒有要排除的；其他讀取錯誤往上丟（呼叫端當「分不出來」）。全部小寫、去結尾的點。"""
    import socket

    out: set[str] = set()
    try:
        with open(_hosts_file_path(), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                out.update(t.strip().rstrip(".").lower() for t in line.split("#", 1)[0].split()[1:])
    except FileNotFoundError:
        pass
    for fn in (socket.gethostname, socket.getfqdn):
        try:
            out.add(fn().strip().rstrip(".").lower())
        except Exception:  # noqa: BLE001 - 拿不到自己的名字＝不用排除
            pass
    return out


def resolver_health(conn) -> tuple[str, str | None]:
    """排程自動納管每輪開頭的 DNS 健康檢查（2.058.17 審查 P1-2）：正向解析一個「一定要解析得到」的名字。
    回 ("ok", 名稱)／("fail", 名稱)／("none", None)——沒有可以測的名稱時不測，
    呼叫端改用最嚴格的反查（ptr_strict="all"）。RHEL 的 `hosts: files dns myhostname` 在解析器壞掉時
    也可能回 HOST_NOT_FOUND，所以「沒有 PTR」只有在這裡確認解析器正常後才可以當真。
    2.058.19 審查 P1：寫在 hosts 檔、或是這台自己的名字，不經 DNS 也解析得到（DNS 壞了照樣「通過」）——
    這種名字不拿來測；拿掉「收集器自己的完整名稱」退路（myhostname 一定解得到，等於永遠通過）。
    讀 hosts 檔出錯＝分不出來，回 "none"（走最嚴格）。"""
    try:
        local = _local_only_names()
    except Exception:  # noqa: BLE001 - 分不出哪些名字只靠本機解析＝不測，呼叫端走最嚴格的 "all"
        return "none", None
    names = [n for n in vcenter_fqdns(conn, limit=50) if n.lower() not in local][:3]
    if not names:
        return "none", None
    for n in names:
        if _resolve_ips(n):
            return "ok", n
    return "fail", names[0]


class PtrLookupFailed(Exception):
    """PTR 反查失敗或逾時（不是「沒有 PTR」）。"""


def _resolve_ips(host: str) -> set[str]:
    """主機名稱 → IP（getaddrinfo，最多等 2 秒；解析不到回空集合）。IP 本身直接回（標準寫法，IPv4-mapped 折回 IPv4）。"""
    import concurrent.futures
    import socket

    h = host.strip().rstrip(".")
    c = canon_ip(h)
    if c is not None:
        return {c}
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        fut = ex.submit(socket.getaddrinfo, h, None)
        infos = fut.result(timeout=_RESOLVE_TIMEOUT_S)
        return {canon_ip(i[4][0]) or i[4][0] for i in infos if i and i[4]}
    except Exception:  # noqa: BLE001 - 解析不到／逾時：只用名稱比對（下游照樣用 judge_for_asset 判）
        return set()
    finally:
        ex.shutdown(wait=False)


#: gethostbyaddr 的「查無此紀錄」（不是失敗）：h_errno HOST_NOT_FOUND／NO_DATA，Windows 的 WSAHOST_NOT_FOUND／WSANO_DATA
_PTR_NONE_ERRNOS = (1, 4, 11001, 11004)


def _ptr_lookup(ip: str) -> set[str] | None:
    """IP → PTR 名稱（最多等 2 秒）。沒有 PTR 回空集合；查詢失敗或逾時回 None（2.058.16：排程要分得出兩者）。"""
    import concurrent.futures
    import socket

    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        name, aliases, _ = ex.submit(socket.gethostbyaddr, ip).result(timeout=_RESOLVE_TIMEOUT_S)
        return {n for n in [name, *aliases] if n}
    except socket.herror as exc:
        return set() if exc.errno in _PTR_NONE_ERRNOS else None
    except Exception:  # noqa: BLE001 - 逾時／其他錯誤＝反查失敗（回 None，由呼叫端決定要不要擋）
        return None
    finally:
        ex.shutdown(wait=False)


#: W-FIX-U136c（B-1）：_reverse_names 這一次反查「失敗或逾時」（不是沒有 PTR）時把位址記進這裡（呼叫端自己設、自己收）。
#: 回傳值照舊是名稱集合（測試與舊呼叫端不變），失敗只是另外記一筆——不多查一次。
_PTR_FAILED: _contextvars.ContextVar = _contextvars.ContextVar("onboard_eligibility_ptr_failed", default=None)


def _reverse_names(ip: str) -> set[str]:
    """IP → 反解名稱（PTR，最多等 2 秒；解不到或失敗都回空集合）。只給單台指名的路徑用，全機隊不做（逐台等 DNS 太慢）。
    W-FIX-U136c（B-1）：失敗／逾時另外記進 _PTR_FAILED（有人在收時），人在場的登入入口據此「判不出來、這次不登入」。"""
    got = _ptr_lookup(ip)
    if got is None:
        box = _PTR_FAILED.get()
        if box is not None:
            box.add(ip)
    return got or set()


def _reverse_names_checked(ip: str) -> tuple[frozenset, bool]:
    """(_reverse_names 的名稱, 這次反查是不是失敗／逾時)。同一次查詢，不多查。"""
    box: set = set()
    tok = _PTR_FAILED.set(box)
    try:
        names = _reverse_names(ip)
    finally:
        _PTR_FAILED.reset(tok)
    return frozenset(names or ()), bool(box)


def _norm_name(n) -> str:
    import system_stats
    return system_stats.strip_domain(str(n or "").strip().rstrip(".")).lower()


def _hw_index(conn) -> tuple[list, dict, dict]:
    """(登記列, 短名稱→列號, IP→列號)，每列只算一次（審查 N3；查表不逐列掃，全機隊幾千個目標也快）。"""
    import manage_state

    rows = conn.execute("SELECT * FROM hardware").fetchall()
    by_name: dict[str, list[int]] = {}
    by_ip: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        nm = _norm_name(r["hostname"])
        if nm:
            by_name.setdefault(nm, []).append(i)
        for ip in _cell_ips(r["ip"]):              # R5：全形逗號、帶埠號的位址也索引得到
            for k in {ip, canon_ip(ip) or ip}:      # 登記寫成 IPv4-mapped 也對得到（審查 P1）
                by_ip.setdefault(k, []).append(i)
    return rows, by_name, by_ip


def _hw_rows_for(conn, names: set[str], ips: set[str], index: tuple | None = None) -> list:
    """這些名稱／IP 在資產庫的登記：短名稱相同（兩邊都去網域、去結尾的點，FQDN／短名互相對得到），
    或任一 IP（含 DNS 解析出來的）在登記的 IP 欄裡（hardware.ip 可能是「a, b」）。"""
    rows, by_name, by_ip = index if index is not None else _hw_index(conn)
    hit: set[int] = set()
    for n in names:
        hit.update(by_name.get(_norm_name(n), ()))
    for ip in ips:
        hit.update(by_ip.get(ip, ()))
    return [rows[i] for i in sorted(hit)]


#: W-B122-BE／R1（天條）：一格多位址——同一筆登記的其他位址或主機名在 vCenter ESXi 名單上
VMWARE_CELL_WHY = "依據：同一筆資產登記的其他位址或主機名在 vCenter（RVTools）ESXi 名單上——同一台 VMware 設備，不試連"


def cell_vmware_reason(rows, esxi_names) -> str | None:
    """**唯一**的「同一格比對」（純函式，不查資料庫）：給這個位址的登記列（**含退役**，呼叫端負責撈），
    任一筆的主機名或**同一格每個位址**對到 vCenter ESXi 名單 → 回 VMWARE_CELL_WHY；否則 None。
    judge_for_asset 只拿「這一個位址＋主機名」比名單，一格寫兩個位址、名單只認得另一個時就漏掉
    （審查 W-R122-BE H1）。比對鍵＝_name_keys（大寫＋去網域短名，FQDN／短名互通；位址原樣）；
    拆格＝_split_cell_target（W-B122-BE-R5：位址欄與主機名欄都走它，見 _cell_keys）。名單空＝沒有證據，回 None。
    呼叫端：vmware_targets（人工入口：密碼試探、預檢、單台納管、即時檢測、納管後健檢…）、
    platform_refusal、collect_dispatch._vmware_cell（收集分派）。"""
    for r in rows or ():
        # R6（中 3）：登記格段數超過上限＝判不出來，直接擋（不看名單有沒有）
        if _cell_too_many(_field(r, "ip")) or _cell_too_many(_field(r, "hostname")):
            return CELL_TOO_MANY_WHY
    if not esxi_names:
        return None
    names = set(esxi_names)
    for r in rows or ():
        if _cell_keys(_field(r, "hostname")) & names or _cell_keys(_field(r, "ip")) & names:
            return VMWARE_CELL_WHY
    return None


def _cell_keys(raw) -> set[str]:
    """W-B122-BE-R5 (1)：登記格（位址欄或主機名欄）的全部比對鍵——拆法只有 _split_cell_target 一份；
    每段比照 vmware_targets：strip、去結尾句點、canon_ip 後交 _name_keys（原 strip 版也留，跟以前的鍵相容）。
    以前位址欄只用 ips_of＋整串：`esx-n1, 10.99.9.50` 的 esx-n1 比不到，單一位址 10.99.9.50 進來就放行。"""
    keys: set[str] = set()
    for a in _split_cell_target(raw):
        s = str(a or "").strip()
        x = s.rstrip(".")
        keys |= _name_keys(s) | _name_keys(x)
        c = canon_ip(x)
        if c:
            keys |= _name_keys(c)
    return keys


def _cell_ips(raw) -> list[str]:
    """W-B122-BE-R5 (1)：登記位址欄拆出的全部位址（_split_cell_target 再逐段 ips_of；0.0.0.0 照 ips_of 不算）。
    全形逗號分隔（`10.99.9.51，10.99.9.50`）、帶埠號（`10.99.9.51:22`）ips_of 整格認不出來，找登記時會漏。"""
    import manage_state

    return list(dict.fromkeys(ip for a in _split_cell_target(raw) for ip in manage_state.ips_of(a)))


def vmware_cell_reason(conn, ips, rows=()) -> str | None:
    """cell_vmware_reason 的查庫版（給沒有現成登記列的入口，例：platform_refusal）：只撈 IP 欄含這些位址的登記
    （_hw_rows_by_ips：LIKE 預篩＋ips_of 精確確認，含退役；不全表掃），再加上呼叫端已有的列（例：用主機名找到的）。
    名單或登記讀不到一律往上拋（呼叫端 fail-closed），不當成沒有。"""
    names = esxi_host_names(conn)
    ips = [i for i in dict.fromkeys(ips or ()) if i]
    regs = (_hw_rows_by_ips(conn, ips) if ips else []) + list(rows or ())
    # R6（必修 3）：撈到的登記本身作業系統就是 VMware（同一位址另一筆、或位址格用全形逗號／帶埠號寫的那筆）也擋——
    # 以前只比 vCenter 名單，沒有名單時 platform_refusal 會放行。判定走共用的 is_vmware_platform（規則讀不到往上拋）
    if any(is_vmware_platform(r, conn) for r in regs):
        return VMWARE_REG_WHY
    # R8（M1）：名單空也交給 cell_vmware_reason——它先檢查段數（跟 vmware_targets／_vmware_cell 一致），名單空再回 None
    return cell_vmware_reason(regs, names)


#: R6：同一位址（含一格多值、全形、帶埠號寫法）另有一筆登記的作業系統是 VMware
VMWARE_REG_WHY = "依據：同一位址有一筆資產登記的作業系統是 VMware（ESXi／vCenter）——不試連"


#: 跟 manage_state.ips_of、collect_dispatch._IP_CELL_SPLIT 同一組分隔字元（逗號、分號、全形斜線、半形斜線、頓號、
#: 空白含換行）；三處由 test_b122_r3_cell_hostname.test_三處分隔字元同一組 釘住
_CELL_SEP = _re.compile(r"[,;／/、\s]")
#: 格子裡「看起來像主機名」的片段：英數開頭，之後英數、點、連字號、底線（FQDN、結尾句點、NetBIOS 底線、
#: `9300sw-esx` 這種數字開頭都收），且至少含一個英文字母——純數字（`/24` 的 24、型號裡的 9300、`7.0`）不算。
_CELL_NAME = _re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _cell_parts(t: str) -> tuple[list[str], list[str]]:
    """W-B123-M1：一個片段裡的 (位址子字串, 主機名子字串)——findall _CELL_NAME 後分類：
    本身是位址 → 位址（`10.99.9.51:22` 的 .51，ips_of 整段認不出來）；否則至少一個英文字母 → 主機名；純數字丟掉。
    以前要整段完全符合，`root@esx-n1`、`esx-n1:22:22`、`esx-n1(舊)`、`主機esx-n1` 都認不出來。
    括號／引號、`:埠號`、`@` 前的帳號、中文標註都自然被切開，不必逐一列舉。
    代價：`root@x` 的 root、`x:ssh` 的 ssh 也會拿去比名單與解析——寧可多擋；不另外排除「冒號後的服務名」，
    因為冒號後面也可能是主機名（`vc:esx-n1`），排除就會漏擋。"""
    import manage_state

    addrs: list[str] = []
    names: list[str] = []
    for n in _CELL_NAME.findall(t):
        got = manage_state.ips_of(n)
        if got:
            addrs += got
        elif _re.search(r"[A-Za-z]", n):
            names.append(n)
    return addrs, names


#: R6（中 1）：段落前後的包裝字元、結尾的 `:埠號`（可連續多個）——只用來判斷「整段是不是乾淨的主機名」
_CELL_WRAP = "()[]{}<>\"'「」『』"
_CELL_PORT = _re.compile(r"(:\d+)+$")
#: R6（中 3）：一格最多幾段（分隔字元切開、去掉空的）。超過就直接判為要擋：不解析、不連線（fail-closed）。
#: 推估：正常登記格是 1～4 段（主機名＋一兩個位址＋標註），多 IP 的 CIA 格也很少超過 10 段；32 留足餘裕。
CELL_MAX_PARTS = 32
#: R8（M4）：給操作人員看的文字只講觀測事實；**這是「判不出來」，不是「是 VMware」**（P4a：呼叫端用 split_vmware_unknown 分開）
CELL_TOO_MANY_WHY = (f"這一格登記拆出超過 {CELL_MAX_PARTS} 段，無法確認指的是哪幾台、有沒有 VMware 設備，沒有連線；"
                     "請整理這一格的登記內容")
#: R8（M4）：判斷本身出錯、或沒有可判斷的位址與主機名——白話，不帶例外名稱（細節只進後端日誌）
JUDGE_ERROR_WHY = "判斷是不是 VMware 設備時出錯，這次無法確認，沒有連線；請稍後再試"
NO_TARGET_WHY = "這筆登記沒有位址也沒有主機名，無法確認是不是 VMware 設備，沒有連線"
#: W-FIX-U136c（N1）：讀納管稽核（audit_vmware_map）出錯——**判不出來**，不是「曾被判定為 VMware」。這一次照樣不登入、不納管，
#: 但寫進稽核的這句之後讀回來不算 VMware 證據。_AUDIT_READ_ERROR_CORE 也認得 6a5f6037 寫過的舊句
#: 「VMware 判定：讀取納管紀錄時出錯，無法確認是不是 VMware 設備——不登入、不納管」（那版沒上過任何機器，防萬一）。
_AUDIT_READ_ERROR_CORE = "讀取納管紀錄時出錯，無法確認是不是 VMware 設備"
AUDIT_READ_ERROR_WHY = f"{_AUDIT_READ_ERROR_CORE}，這次不登入、不納管；請稍後再試"
#: W-FIX-U136c（B-1）：人在場的登入入口 PTR 反查失敗或逾時——判不出來，這次不登入。
#: W-FIX-U136d（D1）：只在系統設定 PTR_FAIL_CLOSED_SETTING 開的時候、只有四個入口（人工單台納管、批次、試密碼、預檢）用；預設關＝主線。
#: 只靠 PTR 反解名稱才認得出的 ESXi（登記寫一般 Linux），DNS 壞掉時不可以被當成「沒有名稱」而登入。
#: 改前這些入口把失敗當成「沒有 PTR」（_reverse_names 回空集合）；排程另有 PTR_FAIL_ERROR／DNS 健康檢查（不變）。
PTR_UNKNOWN_WHY = "反查失敗（DNS 可能異常），無法確認是不是 VMware 設備，這次不登入；請稍後再試"
#: vmware_targets 回的「判不出來」（不是 VMware）——split_vmware_unknown 用
_TARGET_UNKNOWN_WHYS = (CELL_TOO_MANY_WHY, PTR_UNKNOWN_WHY)


def is_vmware_unknown_text(why) -> bool:
    """R8（P4a）：拒絕原因是「判不出來」（不是確定是 VMware）。給只拿到文字的呼叫端分類用（畫面旗標、稽核階段）。"""
    s = str(why or "")
    return any(x in s for x in (CELL_TOO_MANY_WHY, JUDGE_ERROR_WHY, NO_TARGET_WHY, _AUDIT_READ_ERROR_CORE,
                                PTR_UNKNOWN_WHY))


def is_vmware_text(why) -> bool:
    """拒絕原因是不是「確定是 VMware」：含 VMware 字樣、且不是判不出來那幾種。"""
    return "VMware" in str(why or "") and not is_vmware_unknown_text(why)


#: W-FIX-U136 M1：舊版排程自動納管寫成 stage="refused"、其實不是 VMware 的那幾種原因（只認這幾個固定字樣）
def _auto_not_vmware_marks() -> tuple[str, ...]:
    import appliance_suspect
    import win_onboard
    # W-FIX-U136b：關卡（win_onboard.refusal）自己的非 VMware 拒絕（OCP、設備／另有納管方式、人工指定）也寫成 refused——
    # 那幾句固定以「不走 Linux／AIX 納管」「不走 Windows 納管」或 OCP 那句寫成；關卡的 VMware 拒絕一定帶 VMware 字樣，
    # 而字樣是先判的（audit_refusal_is_vmware），所以加這幾個字不會把 VMware 的那幾句判成「不是」。
    # W-FIX-U136c（N2）：關卡（platform_refusal／login_targets／_login_address）自己的另外幾種非 VMware 拒絕——豁免、退役／報廢
    # （含批次「失敗：…｜這次選了不佈 root 收集金鑰」包一層的）、打主機名稱解析不到 IPv4。全後端寫 refused／refused_auto 的地方
    # 與訊息格式對照表在 tests/asset_module/test_u136c_refusal_catalog.py（新增寫入點或新訊息沒登記就紅）。
    return (DNS_UNHEALTHY_ERROR, IPV4_ONLY_ERROR, PTR_FAIL_ERROR, ELIGIBILITY_FAIL_ERROR, "不自動納管：",
            "無法確認能不能登入", appliance_suspect.LABEL, appliance_suspect.ERROR_WHY, appliance_suspect.AUTO_OS_SKIP_WHY,
            win_onboard.OCP_REFUSAL, "不走 Linux／AIX 納管", "不走 Windows 納管",
            EXEMPT_REFUSAL_CORE, RETIRED_REFUSAL_CORE, HOST_DNS_FAIL_CORE,
            "不適用納管（特殊系統）",     # 2.128.11：非 Red Hat／CentOS／Rocky／Debian 的拒絕（含 VMware 字樣的照舊先判成 VMware）
            "這一版不嘗試登入 Windows")   # 2.128.11：Windows 納管關閉的拒絕，不可以黏成 VMware


def audit_refusal_is_vmware(stage, message) -> bool:
    """W-FIX-U136 M1：一筆納管稽核（onboard_audit）能不能當成「VMware 天條拒絕」。**只在讀取時判，不改寫資料。**
    只有 stage＝onboard_engine.ESXI_REFUSED_STAGE（"refused"）才可能是；舊版排程自動納管把 DNS 異常、IP 欄寫壞、
    疑似設備、作業系統版本不明等也寫成 refused——那些不是 VMware：
      · 判不出來那幾種（is_vmware_unknown_text）→ 不是（R8：判不出來不寫成 VMware；連線前每次都會重判、照樣不連）
      · 有 VMware／ESXi／vCenter／VCSA 字樣 → 是
      · 認得出是上面那幾種固定原因 → 不是
      · 其餘認不得的 → 是（照舊；寧可多擋）"""
    if str(stage or "").strip() != "refused":
        return False
    s = str(message or "")
    if is_vmware_unknown_text(s):
        return False
    low = _drop_dns_probe_name(s).lower()
    if any(w in low for w in _AUDIT_VMWARE_WORDS):
        return True
    try:
        marks = _auto_not_vmware_marks()
    except Exception:  # noqa: BLE001 - 字樣表讀不到＝照舊當 VMware（寧可多擋）
        return True
    return not any(m and m in s for m in marks)


#: 稽核訊息裡算「是 VMware」的字樣（小寫比對）
_AUDIT_VMWARE_WORDS = ("vmware", "esxi", "vcenter", "vcsa", "vmkernel")


def _drop_dns_probe_name(s: str) -> str:
    """W-FIX-U136b：舊版排程 DNS 異常那句「DNS 異常…（解析不到 <名稱>）」——括號裡是**DNS 健康檢查用的名稱**
    （resolver_health 取 vCenter 名單的名稱，整輪每台都同一個），不是這台的證據。判 VMware 字樣時不看括號那段，
    不然名稱帶 vcenter／esxi 的那一輪，每台候選都會被永久當成 VMware。整句要完全是這個格式才拿掉；
    ESXi 候選的 DNS 列另有 platform=esxi 認得出來（audit_row_is_vmware）。"""
    pre = f"{DNS_UNHEALTHY_ERROR}（解析不到 "
    if s.startswith(pre) and s.endswith("）") and "）" not in s[len(pre):-1] and "（" not in s[len(pre):-1]:
        return DNS_UNHEALTHY_ERROR
    return s


def audit_row_is_vmware(stage, message, platform=None, ok=0) -> bool:
    """W-FIX-U136b：**一筆**納管稽核算不算「VMware 拒絕」（單一來源 audit_vmware 用的逐列判斷）。
      · 成功的列（ok=1）→ 不是
      · platform 欄是 esxi／VMware 類（舊版 DNS 異常時 ESXi 候選寫 platform=esxi、stage=refused、訊息是 DNS）→ 是
      · stage＝refused → audit_refusal_is_vmware（認不得的照舊當 VMware）
      · stage＝refused_auto（排程自己的不登入；VMware 的不會寫這個階段）→ 只有確定是 VMware 的字樣才算（is_vmware_text）
      · 其他階段（execute、verify、平台白名單…）→ 不是（主線也不從這些階段判 VMware）"""
    if ok:
        return False
    plat = str(platform or "").strip().lower()
    if any(w in plat for w in _AUDIT_VMWARE_WORDS):
        return True
    st = str(stage or "").strip()
    if st == "refused":
        return audit_refusal_is_vmware(st, message)
    if st == "refused_auto":
        return is_vmware_text(_drop_dns_probe_name(str(message or "")))
    return False


_WIN_VM_HEADS: list = []


def _windows_vmware_heads() -> tuple[tuple[str, ...], str]:
    """W-FIX-U136d（D3）：關卡（與引擎）真的會寫進 Windows 列的 VMware 拒絕句——固定開頭（用程式裡的常數組，常數改了跟著改）。
    對照表 tests/asset_module/test_u136c_refusal_catalog.py 判成 VMware 的格式：
      VM_ENGINE、VM_VCSA（/api/onboard platform=windows 的引擎結果）、VM_LOGIN（_login_gate）、VM_PLATFORM、VM_DISPATCH、
      VM_AUDIT_HISTORY、VM_OVERRIDE_ESXI（win_onboard.refusal／platform_refusal）；VM_WIN_BLOCK 另用開頭＋結尾認（中間是依據）。
    回 (固定開頭們, VM_WIN_BLOCK 的結尾)。"""
    if not _WIN_VM_HEADS:
        import collect_dispatch as _cd
        import onboard_engine as _eng
        nok = _cd.NOT_ONBOARDABLE_TEXT
        heads = (_eng.ESXI_REFUSED_MESSAGE,                                   # VM_ENGINE
                 _eng.VCSA_REFUSED_MESSAGE,                                   # VM_VCSA
                 "VMware 設備不可納管，沒有登入：",                              # VM_LOGIN
                 "VMware 平台（ESXi／vCenter）——",                              # VM_PLATFORM
                 f"2-1 收集判定這台是 VMware——{nok}；不登入、不納管",              # VM_DISPATCH
                 "VMware——依據：此位址曾在納管時被判定為 VMware 並拒絕（",          # VM_AUDIT_HISTORY（audit_vmware_why）
                 f"人工指定為「{_cd.TAB_LABEL[_cd.TAB_ESXI]}」——{nok}，不走 ")     # VM_OVERRIDE_ESXI
        _WIN_VM_HEADS.append((heads, f"）——{nok}；不登入、不納管"))
    return _WIN_VM_HEADS[0]


def windows_row_is_vmware(stage, message) -> bool:
    """Windows 那套的納管稽核（platform=windows）一筆算不算 VMware 拒絕。
    W-FIX-U136d（D3，主管裁定）：只認「關卡自己寫的 VMware 拒絕句」——整句以固定開頭起頭（_windows_vmware_heads），
    或是 VM_WIN_BLOCK「VMware（依據）——另有納管方式；不登入、不納管」那一句；判不出來那幾種不算。
    **任意位置出現 vmware／esxi／vcenter／vcsa／vmkernel 字樣不算**——訊息裡帶到操作人帳號（vcenter-admin）、主機名
    （ocp-esxi-w1）、機型（VxRail (VMware vSAN)、VMware tools）會誤中、而且永久沒有解除方式（W-FIX-U136c 那版的問題；
    主線完全不讀 Windows 列）。非 Windows 列的判法（audit_row_is_vmware）不動。"""
    if str(stage or "").strip() not in ("refused", "refused_auto"):
        return False
    s = str(message or "")
    if is_vmware_unknown_text(s):
        return False
    try:
        heads, block_tail = _windows_vmware_heads()
    except Exception:  # noqa: BLE001 - 格式表組不出來＝判不出來：Windows 的拒絕列當 VMware（寧可多擋，關卡不登入）
        return True
    if s.startswith(heads):
        return True
    return s.startswith("VMware（") and block_tail in s


import sqlite3 as _sqlite3  # noqa: E402

#: audit_vmware 讀取出錯時回的那一筆（error=True）。關卡照樣不登入（fail-closed），但原因講「判不出來」（AUDIT_READ_ERROR_WHY），
#: 不講成 VMware——寫進稽核之後讀回來不算 VMware 證據（W-FIX-U136c N1）。顯示用的呼叫端（6.1、失敗清單、批次分類）用 vmware_only 濾掉。
AUDIT_VMWARE_ERROR = {"id": None, "stage": "refused", "platform": None, "created_at": "（不詳）",
                      "message": AUDIT_READ_ERROR_WHY, "error": True}


#: 由「同一台其他登記」「人工指定」推得的關卡依據（probed_vmware 組的句子）——一律不當成日後的 VMware 證據
SIBLING_VMWARE_WHY = "依據：同一台的其他登記是 VMware 設備"
OVERRIDE_ESXI_WHY_HEAD = "依據：人工指定為 ESXi（"


def audit_refusal_is_derived(message, platform=None) -> bool:
    """這筆 VMware 拒絕是不是**由登記／人工指定推得的**（不是連上去探測到的）。只在讀取時判，不改寫資料。
    給「只認探測到的」的讀法用（登入／連線關卡、只 ping）；認不得的句子不算推得（照舊當證據）。"""
    import collect_dispatch as cd
    import onboard_engine as eng

    s = str(message or "")
    marks = (SIBLING_VMWARE_WHY, OVERRIDE_ESXI_WHY_HEAD,
             "VMware 設備不可納管，沒有登入：",
             "VMware 平台（ESXi／vCenter）——",
             "2-1 收集判定這台是 VMware——",
             "VMware——依據：此位址曾在納管時被判定為 VMware 並拒絕（",
             f"人工指定為「{cd.TAB_LABEL[cd.TAB_ESXI]}」——",
             VMWARE_CONNECT_WHY)
    if any(m in s for m in marks):
        return True
    if "VMware（" in s and f"）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管" in s:
        return True
    # 排程自動納管的 ESXi 候選（platform=esxi）是照資產登記／vCenter 名單挑的、沒有連線
    if str(platform or "").strip().lower() == "esxi":
        if s.startswith(DNS_UNHEALTHY_ERROR):
            return True
        head = f"{eng.ESXI_REFUSED_MESSAGE}｜"
        return s.startswith(head) and not s[len(head):].startswith(eng.ROOT_KEY_OPT_OUT_NOTE)
    return False


def audit_vmware_map(conn, ips, *, probed_only: bool = False) -> dict[str, dict]:
    """W-FIX-U136b **單一來源**：這些位址的納管稽核歷史裡**曾經**探測到 VMware 而拒絕 → {位址: 最後一筆}。
    「同一台其他登記」「人工指定」那兩句關卡依據一律不算（改正了就放開）。probed_only（登入／連線關卡、只 ping）：
    其他由登記／人工指定推得的拒絕也不算（audit_refusal_is_derived）——那些情形即時判定還在擋，改正了就不該再黏住。
    所有「從納管稽核判 VMware」的地方（收集分派 _credential_outcome／讀取重判、win_onboard.refusal→platform_refusal、
    批次分類、排程、納管失敗短標籤）一律問這支，不各自讀「最新一筆」。

    規則（主管 W-FIX-U136b；第 (2) 點檢查後拿掉「最後一次成功之後才算」的例外，理由見交回）：
      · 看這個位址**全部**歷史，任何一筆 audit_row_is_vmware 為真 → 是 VMware。後面再來幾筆 refused_auto、
        非 VMware 的 refused、execute 失敗、成功……都**洗不掉**。
      · Windows 那套的紀錄（platform=windows）只認關卡自己寫的 VMware 拒絕句（windows_row_is_vmware，固定開頭；W-FIX-U136d D3）——
        Windows 納管擋下「另有納管方式」的也寫 refused，那些不是 VMware；碰巧帶到 VMware 類字樣的也不算。
    只讀。舊庫沒有 onboard_audit → 空（沒有歷史）；其他讀取錯誤 → 每個位址都回 AUDIT_VMWARE_ERROR（fail-closed）。
    onboard_audit 沒有輪替清理（只有整庫「清空業務資料」的 clean_data.py 會整張清，那時資產也一起清掉）。"""
    want = list(dict.fromkeys(str(i).strip() for i in (ips or []) if i and str(i).strip()))
    out: dict[str, dict] = {}
    _memo: dict = {}
    for k in range(0, len(want), 400):          # SQLite 參數上限分批
        part = want[k:k + 400]
        qs = ",".join("?" * len(part))
        try:
            rows = conn.execute(
                f"SELECT id, target_ip, platform, ok, stage, message, created_at FROM onboard_audit "
                f"WHERE target_ip IN ({qs}) AND COALESCE(ok, 0) = 0 "
                f"AND (stage IN ('refused', 'refused_auto') OR lower(COALESCE(platform, '')) LIKE '%esxi%' "
                f"OR lower(COALESCE(platform, '')) LIKE '%vmware%' OR lower(COALESCE(platform, '')) LIKE '%vcenter%' "
                f"OR lower(COALESCE(platform, '')) LIKE '%vcsa%' OR lower(COALESCE(platform, '')) LIKE '%vmkernel%') "
                f"ORDER BY id", part).fetchall()
        except _sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return {}
            return {ip: dict(AUDIT_VMWARE_ERROR) for ip in want}
        except Exception:  # noqa: BLE001 - 讀不到＝判不出來＝當 VMware（fail-closed）；細節進日誌
            import logging
            logging.getLogger("onboard_eligibility").exception("讀納管稽核判 VMware 出錯（fail-closed）")
            return {ip: dict(AUDIT_VMWARE_ERROR) for ip in want}
        for r in rows:
            # W-FIX-U136c 速度：同一次呼叫裡同樣的（平台、階段、訊息）只判一次（稽核訊息大多是同幾句；判定只看這幾欄，結果一樣）
            _key = (r["platform"], r["stage"], r["message"], r["ok"])
            hit = _memo.get(_key)
            if hit is None:
                plat = str(r["platform"] or "").strip().lower()
                if plat == "windows":
                    hit = windows_row_is_vmware(r["stage"], r["message"])
                else:
                    hit = audit_row_is_vmware(r["stage"], r["message"], r["platform"], r["ok"])
                _msg = str(r["message"] or "")
                hit = hit and not (SIBLING_VMWARE_WHY in _msg or OVERRIDE_ESXI_WHY_HEAD in _msg
                                   or (probed_only and audit_refusal_is_derived(_msg, r["platform"])))
                _memo[_key] = hit
            if hit:
                out[r["target_ip"]] = {"id": r["id"], "stage": r["stage"], "platform": r["platform"],
                                       "created_at": r["created_at"], "message": (r["message"] or "")[:200]}
    return out


def audit_vmware(conn, ip) -> dict | None:
    """W-FIX-U136b 單一來源（單一位址版）：曾有 VMware 拒絕 → 最後那一筆；沒有 → None。見 audit_vmware_map。"""
    if not ip:
        return None
    return audit_vmware_map(conn, [ip]).get(str(ip).strip())


def audit_vmware_why(vm: dict) -> str:
    """關卡（win_onboard.refusal）用的拒絕原因。
      · 歷史裡有 VMware 拒絕：一定含「VMware」、不含判不出來的字樣（排程據此寫 ESXI_REFUSED_STAGE）
      · 讀取出錯（error）：AUDIT_READ_ERROR_WHY——判不出來那一類（is_vmware_unknown_text），排程寫 refused_auto、
        人工入口寫 refused 也不會被讀回成 VMware（W-FIX-U136c N1）；這一次照樣不登入"""
    if vm.get("error"):
        return AUDIT_READ_ERROR_WHY
    return f"VMware——依據：此位址曾在納管時被判定為 VMware 並拒絕（{vm.get('created_at') or '時間不詳'}）；不登入、不納管"


def vmware_only(avm: dict) -> dict:
    """audit_vmware_map 的結果只留「真的有 VMware 拒絕」的位址（拿掉讀取出錯那種）——給顯示／分類用（6.1 改判、失敗清單、
    批次分類的 VMware 桶）。關卡（win_onboard.refusal）不濾：讀取出錯照樣不登入，只是原因講判不出來。"""
    return {k: v for k, v in (avm or {}).items() if not v.get("error")}


def refusal_entry(row, ref: tuple[str, str]) -> dict:
    """W-B122-BE-R9（S1）：單台路徑被 vmware_connect_refusal 擋下時，寫進 skipped／unsupported 的那一筆。
    「是 VMware」與「判不出來」分得出來（vmware／vmware_unknown 兩個旗標，reason 照 R8 白話）。"""
    r = dict(row) if row is not None else {}
    kind, why = ref
    return {"asset_serial": r.get("asset_serial"), "ip": r.get("ip"), "reason": why,
            # W-FIX-U136（3）：疑似設備（vmware_connect_refusal 回 "appliance"）自成一類，不寫成 VMware 不明
            "vmware": kind == "vmware", "vmware_unknown": kind not in ("vmware", "appliance"),
            "suspect": kind == "appliance"}


def split_vmware_unknown(found: dict) -> tuple[dict, dict]:
    """R8（P4a）：vmware_targets 的結果拆成 (確定是 VMware, 判不出來)。判不出來＝原因是 CELL_TOO_MANY_WHY
    （一格段數超過上限）或 PTR_UNKNOWN_WHY（W-FIX-U136c B-1：人在場的入口反查失敗）。**兩種都不准連**；
    只是畫面、統計、紀錄不可以把判不出來寫成 VMware。"""
    vm = {k: v for k, v in (found or {}).items() if v not in _TARGET_UNKNOWN_WHYS}
    unknown = {k: v for k, v in (found or {}).items() if v in _TARGET_UNKNOWN_WHYS}
    return vm, unknown


#: 客體 VM 的機型寫法（確定是跑在虛擬化上面的虛擬機，不是虛擬化平台本身）
_GUEST_MODEL = _re.compile(r"vmware\s*virtual|vmware\d+,\d+|vmware\s*vm\b|virtual machine|^\(?vm\)?$", _re.I)


def _platform_text_targets(ips, ocpx) -> dict[str, str]:
    """同一台現役登記的作業系統、資產名稱或機型寫「虛擬化平台」、機型又看不出是客體 VM → {位址: 依據}。
    這種只用在「只 ping」（掃描不碰埠、不讀歡迎字）；登入與連線關卡照舊。"""
    from system_stats import is_retired_row

    out: dict[str, str] = {}
    for ip in ips:
        keys = {machine_group_key(r) for r in ocpx.rows_at(ip) if not is_retired_row(r)}
        if any("虛擬化平台" in " ".join(str(_field(x, k) or "") for k in ("os", "asset_name", "device_model"))
               and not _GUEST_MODEL.search(str(_field(x, "device_model") or "").strip())
               for g in keys for x in ocpx._groups.get(g, [])):
            out[ip] = "依據：資產登記寫「虛擬化平台」"
    return out


def ping_only_targets(conn, ips, *, reverse: bool = False, ocpx=None) -> dict[str, str]:
    """資產登記或探測**已確認**是 VMware（ESXi／vCenter）的位址 → {位址: 依據}。這些位址除了 ping 以外都不碰
    （不探任何埠、不讀歡迎字）。判定全部沿用既有的共用判定，這裡只是併起來：vmware_targets（登記、vCenter 名單）、
    納管稽核曾拒絕（探測到的）、人工指定成 ESXi、OcpIndex.ip_vmware（同一台其他登記）。
    「判不出來」的（split_vmware_unknown 的 unknown、稽核讀取出錯）不算——那些維持原本做法。
    reverse=True：單台指名的工具另外反解名稱去比 vCenter 名單（跟單台連線關卡一致）；整批掃描不反解。"""
    want = list(dict.fromkeys(str(i).strip() for i in (ips or []) if i and str(i).strip()))
    if not want:
        return {}
    vm, _unknown = split_vmware_unknown(vmware_targets(conn, want, reverse=reverse, resolve=reverse))
    out = dict(vm)
    if ocpx is None:
        ocpx = _full_ocp_index(conn)
    for ip, why in probed_vmware(conn, want, ocpx=ocpx).items():
        out.setdefault(ip, why)
    for ip, why in _platform_text_targets(want, ocpx).items():
        out.setdefault(ip, why)
    return out


def _full_ocp_index(conn) -> "OcpIndex":
    """整列讀（不用 from_conn 的固定欄位清單）：少欄的舊庫／精簡庫不可以因此整批「判不出來」，
    CIA 作業系統（os_cia）這類清單外的欄也要看得到。"""
    import os_override

    return OcpIndex(conn.execute("SELECT * FROM hardware").fetchall(), esxi_names_or_empty(conn),
                    os_override.active_map(conn))


class AuditReadError(RuntimeError):
    """登入／連線關卡讀不到納管稽核：判不出來（不是 VMware），這次不連。"""


def probed_vmware(conn, ips, *, ocpx=None, strict: bool = False) -> dict[str, str]:
    """登記本身（vmware_targets）看不出來、但**已確認**是 VMware 的位址 → {位址: 依據}：納管稽核曾拒絕、
    同一台的其他登記是 VMware 設備、人工指定成 ESXi。只讀、不查 DNS。ping_only_targets（只 ping）與登入／連線
    關卡（login_targets、vmware_connect_refusal）共用這一份。
    「同一台的其他登記」用 judge_for_asset 判（納管、收集同一個入口）——不用 row_vmware_signal 那種「有 VMware 字樣」
    的寬鬆跡象：客體 VM 的機型就寫 VMware，會整批被當成不可連。
    strict（登入／連線關卡用）：納管稽核讀不到就往上丟，呼叫端當「判不出來」不連；不給＝讀不到那一項略過。"""
    want = list(dict.fromkeys(str(i).strip() for i in (ips or []) if i and str(i).strip()))
    if not want:
        return {}
    out: dict[str, str] = {}
    raw = audit_vmware_map(conn, want)
    if strict and any(v.get("error") for v in raw.values()):
        raise AuditReadError(AUDIT_READ_ERROR_WHY)
    avm = vmware_only(raw)
    # 最後一筆是推得的那幾個位址，再問一次「只認探測到的」（前面可能還有探測到的那一筆）
    derived = [ip for ip, v in avm.items() if audit_refusal_is_derived(v.get("message"), v.get("platform"))]
    if derived:
        probed = vmware_only(audit_vmware_map(conn, derived, probed_only=True))
        avm = {**{ip: v for ip, v in avm.items() if ip not in derived}, **probed}
    for ip, v in avm.items():
        out.setdefault(ip, f"依據：上次納管時系統探測到 VMware 並拒絕（{v.get('created_at') or '時間不詳'}）")
    import collect_dispatch as cd
    import os_override
    ov_map = os_override.active_map(conn)
    if ocpx is None:
        ocpx = _full_ocp_index(conn)
    for ip in want:
        if ip in out:
            continue
        rows = ocpx.rows_at(ip)
        if ocpx.ip_vmware_device(conn, ip):
            out[ip] = SIBLING_VMWARE_WHY
            continue
        for r in (rows or [None]):
            ov = cd.override_of(ov_map, {"ip": ip, "hostname": _field(r, "hostname") if r is not None else None,
                                         "asset_serial": _field(r, "asset_serial") if r is not None else None})
            if ov and ov["tab"] == cd.TAB_ESXI:
                out[ip] = f"{OVERRIDE_ESXI_WHY_HEAD}{ov.get('by') or '不詳'} 於 {ov.get('at') or '不詳'}）"
                break
    return out


def _cell_segments(h) -> list[str]:
    """一格（全形轉半形後）用分隔字元切開的段落（不含空段）。拆法跟 _split_cell_target 同一組分隔字元。"""
    import unicodedata

    return [t for t in _re.split(r"[,;／/、\s]+", unicodedata.normalize("NFKC", str(h or ""))) if t]


def _cell_too_many(h) -> bool:
    return len(_cell_segments(h)) > CELL_MAX_PARTS


def _cell_resolvable(h) -> set[str]:
    """R6（中 1）：這一格裡**可以拿去做名稱解析**的名字（小寫）——每段去掉前後包裝、結尾 `:埠號`、結尾句點之後，
    **整段**完全符合主機名格式（至少一個英文字母）的才算。
    從段內切出來的子字串（`root@srv-app01` 的 root、`srv-app01:ssh` 的 ssh、`主機esx-n1` 的 esx-n1）
    只比名單與登記、不解析——公司 DNS 的搜尋尾碼可能把 root、ssh 這種短詞解析到某台 ESXi，
    那筆主機就會整週不被收集；名單與登記照比，不會少擋。"""
    out: set[str] = set()
    for t in _cell_segments(h):
        c = _CELL_PORT.sub("", t.strip(_CELL_WRAP)).strip(_CELL_WRAP).rstrip(".")
        if c and _CELL_NAME.fullmatch(c) and _re.search(r"[A-Za-z]", c):
            out.add(c.lower())
    return out


def _split_cell_target(h) -> list[str]:
    """W-B122-BE-R2／R3／R4（複審 H2～H5，天條）：目標是不是「一格多值」——**任何**分隔字元都算，不只逗號；
    拆出來的**位址與主機名**，加上**原字串整串**，都拿去比 vCenter ESXi 名單與資產登記（寧可多擋）。
    - H2：以前只有含逗號才拆；H3：以前只留位址、丟掉主機名（`esx-n1, 10.99.9.50` 不擋）。
    - H4（R4）：3484bf89 只回片段、不再比整串 → 登記主機名或名單本身就寫 `ESX Host 01`、`esx01/esx02` 時
      修前擋得住、修後放行。所以一律在最後附上原字串（不重複、順序：位址 → 主機名 → 整串）。
      整串含分隔字元，**只比名單與登記，不做名稱解析**（vmware_targets 那邊略過含分隔字元的片段），解析次數不變多。
    - H5（R4）：整串先做 NFKC（全形英數、全形逗號分號斜線 → 半形）再拆；數字開頭但含英文字母的也算主機名（`9300sw-esx`）。
    - W-B123-M1：每段改找**所有**像主機名的子字串（_cell_names），括號、引號、`:埠號`、`root@`、中文標註都切得開；
      沒有分隔字元的單一目標也全形轉半形，回「原字串＋半形」（兩者不同時）。
    - 主機名片段的正規化跟 vmware_targets 其他目標同一套——呼叫端先 strip()／rstrip(".")，
      找登記用 _norm_name（去網域、小寫），比名單用 judge_for_asset → _name_keys（大寫＋去網域短名），
      所以 `esx-n1.example.local` 對得到名單上的 `esx-n1`，反之亦然。
    - 含空白的設備型號名（`Cisco Catalyst 9300`）會拆成 Cisco、Catalyst 去比名單：名單沒有同名就不擋，多擋方向可接受。
    - 沒有分隔字元、也沒有包裝／埠號／全形（單一位址、單一主機名、空字串）→ 照舊整串一個。"""
    import unicodedata

    import manage_state

    s = unicodedata.normalize("NFKC", str(h or ""))
    if _CELL_SEP.search(s.strip()):
        ips = manage_state.ips_of(s)
        names: list[str] = []
        for t in _re.split(r"[,;／/、\s]+", s):
            a, n = _cell_parts(t)
            ips, names = [*ips, *a], [*names, *n]
        return list(dict.fromkeys([*ips, *names, h]))
    # W-B123-M1／W-B122-BE-R5 (4)：單一目標也脫殼——全形轉半形、去括號引號、去 `:埠號`、`root@` 切開後的
    # 位址與主機名子字串一起比（`esx-n1:443`、`(esx-n1)`、`ｅｓｘ－ｎ１`）；原字串照舊在第一個。本身就是位址的不拆。
    if not isinstance(h, str) or canon_ip(h.strip()) is not None:
        return [h]
    a, n = _cell_parts(s)
    base = h.strip()
    return list(dict.fromkeys([h, *(x for x in [s.strip(), *a, *n] if x and x != base)]))


#: W-B122-BE-R7（M-2／M-3）：一個請求或一輪（一台的納管後收集、一批帳號探測）之內，**只有名稱正解、反解**的結果共用。
#: 只在 judge_scope() 裡有效；出了範圍就丟掉——**不跨輪、不跨請求**沿用。
#: R8（P3）：不再快取「可不可以連」的結論——登記與 vCenter 名單在一輪中途也會變，每次判斷都重新比登記與名單（本地、毫秒級）。
_JUDGE_SCOPE: _contextvars.ContextVar = _contextvars.ContextVar("onboard_eligibility_judge_scope", default=None)


class NotResolvedInScope(LookupError):
    """R8（P2）：resolve="cached" 時要的名稱查詢結果不在這次範圍裡（＝登記內容跟先前查詢時不一樣）——判不出來，不連線。"""


class judge_scope:
    """``with onboard_eligibility.judge_scope(): ...``：範圍內名稱解析（正解、反解）重用；判斷結論每次重算。
    巢狀使用時沿用外層那一份。執行緒池的工作執行緒不會繼承（各自照常解析，不會變少擋）。"""

    def __enter__(self):
        self._tok = _JUDGE_SCOPE.set({}) if _JUDGE_SCOPE.get() is None else None
        return self

    def __exit__(self, *exc):
        if self._tok is not None:
            _JUDGE_SCOPE.reset(self._tok)
        return False


def _scoped(kind: str, key, fn, cached_only: bool = False):
    """範圍內同一個 (kind, key) 只算一次；不在範圍內就直接算。
    cached_only（R8 P2）：只拿範圍裡已經查過的結果，沒有就丟 NotResolvedInScope（不另外查）。"""
    box = _JUDGE_SCOPE.get()
    k = (kind, key)
    if cached_only:
        if box is None or k not in box:
            raise NotResolvedInScope(f"{kind}:{key}")
        return box[k]
    if box is None:
        return fn()
    if k not in box:
        box[k] = fn()
    return box[k]


#: W-WK2：只有 use_vmware_index 範圍內才有——每週「試算」逐位址叫 vmware_targets 時共用同一份登記索引與 ESXi 名單。
#: 沒設的（收集當下、納管、連線前判斷、其他呼叫端）照舊每次重讀。
_VM_INDEX: _contextvars.ContextVar = _contextvars.ContextVar("onboard_eligibility_vm_index", default=None)


class _VmIndex:
    def __init__(self, conn):
        self.conn = conn
        self._got = None

    def get(self):
        """(ESXi 名單, 登記索引)。第一次用到才建；建不起來照樣往上拋、不留半套，下一次再試。
        名單每次回一份拷貝；登記索引裡的列是唯讀的 sqlite3.Row，_vmware_targets 只查不改。"""
        if self._got is None:
            self._got = (esxi_host_names(self.conn), _hw_index(self.conn))
        return set(self._got[0]), self._got[1]


class use_vmware_index:
    """with use_vmware_index(conn): 這段裡同一條連線的 vmware_targets 共用一份索引。
    只給**期間不改登記、不改 vCenter 名單**的一次性唯讀計算用（每週自動範圍的建議排除段判定）。"""

    def __init__(self, conn):
        self._conn = conn
        self._tok = None

    def __enter__(self):
        self._tok = _VM_INDEX.set(_VmIndex(self._conn))
        return self

    def __exit__(self, *exc):
        _VM_INDEX.reset(self._tok)
        return False


def vmware_targets(conn, hosts: list[str], reverse: bool = False, ptr_strict: bool = False,
                   resolve: bool | str = True, ptr_fail_closed: bool = False) -> dict[str, str]:
    """見 _vmware_targets。W-U131-FIX2：整次呼叫共用一份「已納管」索引（字樣命中時第一次用到才建；外層已有同一條
    連線的範圍就沿用），排程刷新、批次收集整批判也不逐台查。"""
    with use_identity_exempt_scope(conn):
        return _vmware_targets(conn, hosts, reverse=reverse, ptr_strict=ptr_strict, resolve=resolve,
                               ptr_fail_closed=ptr_fail_closed)


def _vmware_targets(conn, hosts: list[str], reverse: bool = False, ptr_strict: bool = False,
                    resolve: bool | str = True, ptr_fail_closed: bool = False) -> dict[str, str]:
    """哪些目標是 VMware 設備（ESXi／vCenter）：回 {目標: 依據}。判定＝onboard_eligibility.judge_for_asset
    （納管、收集同一個入口），ESXi 名單只查一次。
    審查 H1（天條）：目標寫 FQDN、結尾帶點、或是別名時，用短名稱比、並用 DNS 解析出的每一個 IP 比；
    任何一個名稱／IP 對到 VMware 登記或 vCenter ESXi 名單就跳過（寧可漏測，不可對 VMware 發 SSH）。
    審查 N2：目標是「a, b」這種多 IP 字串時逐一拆開（manage_state.ips_of）。
    resolve=False（R7 M-2）：只比登記與名單、字面位址，不做任何名稱正解或反解。
    resolve="cached"（R8 P2）：照完整流程比（含正解、反解出的名稱與位址），但名稱查詢結果**只拿 judge_scope 裡已查過的**，
    不另外查；要的結果不在範圍裡就丟 NotResolvedInScope（呼叫端當判不出來、不連線）。給全域鎖內重驗用：
    鎖外在同一個範圍裡先做過完整判斷，鎖內零次名稱查詢，但鎖外查到的名稱與位址照樣拿去比鎖內讀到的名單與登記。
    judge_scope() 範圍內，同一個名字／位址的正解、反解只做一次。
    ptr_fail_closed（W-FIX-U136c B-1；reverse=True、ptr_strict=False 時才有作用）：某個位址 PTR 反查失敗或逾時、
    而且其他依據都沒判成 VMware → 這個目標回 PTR_UNKNOWN_WHY（判不出來、不連）。不多查（同一次查詢的失敗旗標）。
    沒開＝照舊把失敗當成沒有名稱（全機隊、收集等不登入建帳號的路徑）。"""
    cached_only = resolve == "cached"
    import unicodedata

    batch = _VM_INDEX.get()
    if batch is not None and batch.conn is conn:
        esxi_names, index = batch.get()                 # 每週試算：整次共用一份（W-WK2）
    else:
        esxi_names = esxi_host_names(conn)
        index = _hw_index(conn)
    judged: dict = {}          # 同一筆登記在一次呼叫裡只判一次
    resolved: dict[str, set[str]] = {}   # R5 (2)：本次呼叫的名稱解析結果（鍵＝小寫），同一個名字只解析一次
    out: dict[str, str] = {}

    def _verdict(parts: list[str], ips: set[str]) -> str | None:
        assets = list(_hw_rows_for(conn, set(parts), ips, index))
        # W-U131-FIX2：打進來／反解出的名字（主機名欄字樣規則會看）要判「已納管」時看這個目標的位址——解析出的位址
        # ＋名字對到的登記的位址（目標是已納管主機時照改前、不因名字含字樣就擋；沒有位址可看＝照擋）
        ctx = ",".join(sorted(set(ips) | {i for a in assets for i in _cell_ips(_field(a, "ip"))}))
        for part in parts:
            assets += [{"ip": part, "hostname": part, "_ctx_ips": ctx},
                       {"ip": part, "hostname": _norm_name(part), "_ctx_ips": ctx}]
        assets += [{"ip": ip, "hostname": None} for ip in sorted(ips)]
        for a in assets:
            # 以「值」當鍵（審查 R1：用 id() 會在物件回收後被重用，拿到別的目標的判定）
            key = (("d", a.get("ip"), a.get("hostname"), a.get("_ctx_ips"))
                   if isinstance(a, dict) else ("row", a["asset_serial"]))
            if key not in judged:
                judged[key] = judge_for_asset(conn, a, ip=None, esxi_names=esxi_names)
            got = judged[key]
            if got and got[0] == "esxi":
                return got[2]
        # W-B122-BE-R1（審查 H1）：這些登記（含退役）同一格的其他位址／主機名在名單上也算——用上面已撈的列，不另查
        return cell_vmware_reason([a for a in assets if not isinstance(a, dict)], esxi_names)

    for h in hosts:
        if is_blank_name(h):                   # R11：佔位字（N/A…）不是目標：不比登記、不比名單、不解析（等同空字串）
            continue
        if _cell_too_many(h):                  # R6（中 3）：段數超過上限＝判不出來，直接擋、不解析
            out[h] = CELL_TOO_MANY_WHY
            continue
        resolvable = _cell_resolvable(h)       # R6（中 1）：只有整段乾淨的主機名才解析
        parts = [x.strip().rstrip(".") for x in _split_cell_target(h)
                 if x and x.strip() and not is_blank_name(x)]   # R11：格子裡的佔位字片段也不當名字
        # 審查 P1（2.058.13）：IP 寫法不同（IPv4-mapped、大小寫）也當同一個——標準寫法一起拿去比
        parts += [c for c in (canon_ip(x) for x in list(parts)) if c and c not in parts]
        # R5 (2)：先比本地（名單、登記、字面位址；不解析）——已判成 VMware 就不必再解析
        local_ips = {c for c in (canon_ip(x) for x in parts) if c}
        why = _verdict(parts, local_ips)
        if why:
            out[h] = why
            continue
        if not resolve:
            continue                            # R7 M-2：鎖內重驗只比本地，解析在鎖外已做過
        # 沒命中本地：照舊解析（不可因為省解析而漏擋；不設總時間上限，逾時放行等於漏擋）
        ips = set(local_ips)
        n_parts = len(parts)
        for part in parts:
            # R4／R5：含分隔字元的整串只比名單與登記，不解析——先全形轉半形再判斷（`a，b` 也算）
            if _CELL_SEP.search(unicodedata.normalize("NFKC", part)):
                continue
            k = part.lower()
            if k not in resolvable and canon_ip(part) is None:
                continue                        # R6（中 1）：段內切出的子字串只比名單與登記，不解析
            if k not in resolved:
                if cached_only and canon_ip(part) is not None:
                    resolved[k] = {canon_ip(part)}      # 字面位址不必查（_resolve_ips 對位址也是直接回自己）
                else:
                    resolved[k] = _scoped("fwd", k, lambda p=part: _resolve_ips(p), cached_only)
            ips |= resolved[k]
        ptr_failed = False
        if reverse:
            # 單台指名（驗證、指名收集）：IP 反解出的名稱也拿去比（vCenter ESXi 名單常寫 FQDN，資產庫只有 IP 的 AUTO 登記）
            for ip in sorted(ips):
                if ptr_strict:
                    got = _ptr_lookup(ip)
                    if got is None or (ptr_strict == "all" and not got):
                        raise PtrLookupFailed(ip)
                    parts += sorted(got)
                else:
                    # W-FIX-U136c（B-1）：同一次反查順便帶回「是不是失敗」（範圍內共用，失敗也跟著共用）
                    got, failed = _scoped("rev", ip, lambda i=ip: _reverse_names_checked(i), cached_only)
                    ptr_failed = ptr_failed or failed
                    parts += sorted(got)
        if ips != local_ips or len(parts) != n_parts:
            why = _verdict(parts, ips)
            if why:
                out[h] = why
                continue
        if ptr_failed and ptr_fail_closed:
            out[h] = PTR_UNKNOWN_WHY       # 判不出來（VMware 依據都沒中、但有位址反查失敗）：這次不連
    return out


#: 跟 manage_state._explicit_target 的 VMware 拒絕同一句（指名收集、收集帳號探測／切換、組態檢核、納管後步驟共用）
VMWARE_CONNECT_WHY = "VMware 設備（ESXi／vCenter）不經 SSH 收集，資料來源：vCenter／RVTools"


def vmware_connect_refusal(conn, asset_serial: str | None = None, *, row=None, ips=(),
                           hostname: str | None = None, resolve: bool | str = True) -> tuple[str, str] | None:
    """W-B122-BE-R6（必修 1／2，天條）：**任何會連線（或發金鑰）的單台動作之前**都走這支。
    判定跟 manage_state._explicit_target 的 VMware 那段同一套：這一筆 judge_for_asset ＋
    vmware_targets（這筆的位址欄、呼叫端另給的位址、主機名；reverse=True 反解名稱也比）——
    同一位址另一筆是 ESXi、位址格混寫而名單上有那個主機名、登記格全形／帶埠號，都在 vmware_targets 裡判。
    回 None＝可以連；("vmware", 說明)＝是 VMware；("error", 說明)＝判不出來或判斷出錯——**兩種都不准連**。
    R8（P4a）：一格段數超過上限（CELL_TOO_MANY_WHY）是「判不出來」，回 ("error", 原因)，不是 VMware。
    resolve=False：不做名稱正反解，只比登記、名單、字面位址。
    resolve="cached"（R8 P2）：名稱查詢結果只用 judge_scope 裡已查過的（鎖內重驗用），沒有就回 ("error", …)。
    R8（P3）：判斷結論不快取——每次都重新比登記與名單；judge_scope 只重用名稱正解、反解。"""
    r: dict = {}
    try:
        if row is None and asset_serial:
            row = conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (asset_serial,)).fetchone()
        r = dict(row) if row is not None else {}
        # R11b（審查中級 1）：位址欄寫的也是佔位字（-、N/A…）＝沒有位址；主機名也沒有就是判不出來，不可回「可連」
        cand = [str(x).strip() for x in [r.get("ip"), *ips]
                if x is not None and str(x).strip() and not is_blank_name(x)]
        host = str(hostname if hostname is not None else (r.get("hostname") or "")).strip()
        if is_blank_name(host):
            # R11：主機名是佔位字（N/A…）＝沒有主機名——只看位址與這一筆登記本身；位址也沒有就是判不出來（下一行）
            host = ""
        if not cand and not host:
            return "error", NO_TARGET_WHY
        if r:
            got = judge_for_asset(conn, r)
            if got and got[0] == "esxi":
                return "vmware", VMWARE_CONNECT_WHY
        found = vmware_targets(conn, list(dict.fromkeys(cand + ([host] if host else []))), reverse=True,
                               resolve=resolve)
        vm, unknown = split_vmware_unknown(found)
        if vm:
            return "vmware", VMWARE_CONNECT_WHY
        if unknown:
            return "error", CELL_TOO_MANY_WHY
        # 登記看不出來、但已確認是 VMware 的（稽核曾拒絕、同一台其他登記、人工指定 ESXi）
        import manage_state
        if probed_vmware(conn, [i for c in cand for i in (manage_state.ips_of(c) or [c])], strict=True):
            return "vmware", VMWARE_CONNECT_WHY
        # W-U136：疑似設備（VMware 之後判）。回 ("appliance", 原因)；判斷出錯回 ("error", …)——兩種都不准連
        import appliance_suspect
        _sw = appliance_suspect.suspect_reason(conn, cand, [r.get("asset_serial")] if r.get("asset_serial") else [])
        if _sw:
            return ("error" if _sw == appliance_suspect.ERROR_WHY else "appliance"), _sw
        return None
    except Exception as exc:  # noqa: BLE001 - 判斷出錯＝不連線；例外細節只進後端日誌，給人看的只講觀測事實
        import logging
        logging.getLogger("onboard_eligibility").warning(
            "連線前的 VMware 判斷出錯，不連線：序號=%s 位址=%s 主機名=%s 例外=%s: %s",
            r.get("asset_serial") or asset_serial, (r.get("ip") or ",".join(map(str, ips or ())) or "-"),
            hostname or r.get("hostname") or "-", type(exc).__name__, exc)
        return "error", JUDGE_ERROR_WHY


# ===== 資產層拒絕判定（獨立審查 #2：從 routers/onboard.py 搬來，全部入口共用）=====

def assets_for_target(conn, target: str | None, raw) -> list[dict]:
    """這次要登入的那台對到哪些資產登記：先用檢查過的 IPv4 找（全站同一把尺 serial_for_ip）；
    打的是主機名稱時，再用 hardware.hostname（不分大小寫，短名／FQDN 都對）找——只用 IP 找，
    打主機名稱就會找不到登記、繞過資產層的天條／退役／豁免檢查（2.100.0 檢核 #5）。"""
    import win_onboard

    out: dict[str, dict] = {}
    a = win_onboard._asset_for_ip(conn, target) if target else None
    if a:
        out[a["asset_serial"]] = a
    s = str(raw or "").strip().lower()
    if s and not onboard_ipv4(s) and not is_blank_name(s):   # R11：打的是佔位字（N/A…）不拿去找同名登記
        short = s.split(".")[0]
        for r in conn.execute(
                # W-U131-FIX／FIX2：多撈字樣規則會看的欄（資產名稱、CIA 作業系統；is_vmware_platform 用）＋
                # 建立時間（判「已納管」的位址證據要比這筆登記建立之後）。不加業務系統（group_name）：
                # 它會改變作業系統大類的判法（大類規則有看業務系統的條目），可能把原本判成虛擬化平台的改判成別類＝少擋
                "SELECT asset_serial, hostname, ip, os, os_cia, device_model, asset_purpose, asset_name, "
                "asset_status, created_at FROM hardware "
                "WHERE lower(trim(hostname)) IN (?, ?) OR lower(trim(hostname)) LIKE ?", (s, short, short + ".%")):
            out.setdefault(r["asset_serial"], dict(r))
    return list(out.values())


def shared_ocp_index(conn):
    """U95-R1：同一個請求內要對很多台連續呼叫 platform_refusal 時，先建一次 OcpIndex 共用。
    建不起來回 None——各台改回自己建，建不起來就各自 fail-closed（不登入），不讓整個請求變 500 也不放行。
    只給同一個請求內用；長時間批次每台登入前不要拿這份（中途人工指定改了會看不到）。"""
    try:
        return OcpIndex.from_conn(conn, with_overrides=True)
    except Exception:  # noqa: BLE001 - 退回每台自己建（建不起來各自 fail-closed）；細節進伺服器 log
        import logging
        logging.getLogger("onboard_eligibility").exception("共用 OCP 索引建立失敗，改每台各自判定")
        return None


def platform_refusal(conn, target: str | None, raw, platform: str = "linux", ocpx=None) -> str | None:
    """**所有**登入目標機的納管入口共用的資產層拒絕判定（2.100.0 檢核 #5；獨立審查 #2 擴到全部入口）：
    /api/onboard、預覽、批次自動納管（啟動時＋背景每台登入前）、batch-probe、預檢、排程自動納管。
    要在 login_target_refusal／login_targets **之後、登入之前**呼叫。批次／試密碼／自動納管登入前不知道平台，
    傳 'linux'（Linux／AIX 版，沒有 WinRM 放行）。
    原本只有單台與預覽呼叫，批次勾進來的「未登記但 2-1 已判 VMware」（collect_dispatch_result.not_onboardable_kind=esxi）
    會真的登入（獨立審查 #2）。
    以下為原說明：——預覽說可以、按下去卻被擋
    （或反過來）就是兩套數字。登入前的位址／VMware 名稱／退役 IP 判定由 login_target_refusal 先做，這裡補資產層：
      · VMware（ESXi／vCenter）登記：天條，一律拒。
      · 主機名稱對到的登記整台都退役／報廢：拒（用 IP 找的那份 login_target_refusal 已判）。
      · 對到的登記全部標成「非納管設備」（豁免）：拒，要納管先取消豁免。
      · 平台判定：windows 走 win_onboard.refusal；linux／aix 走同一支的 Linux／AIX 版（沒有 WinRM 放行）。
    判定本身出錯＝不登入（fail-closed）。
    ocpx（U95-R1）：同一個請求內對很多台連續判定時，呼叫端先建一次 OcpIndex（with_overrides=True）傳進來共用；
    沒給＝這次呼叫自己建一次（同一台多筆登記共用這一份）。長時間批次「每台登入前」那次不傳，每次重建，不用舊索引放行。"""
    import win_onboard

    try:
        assets = assets_for_target(conn, target, raw)
        for a in assets:
            if is_vmware_platform(a, conn):
                return "VMware 平台（ESXi／vCenter）——不登入、不納管"
        # W-B122-BE-R1（審查 H1）：同一格的其他位址／主機名在 vCenter 名單上（含退役那筆）也擋；
        # 名單或登記讀不到 → 例外 → 下面 fail-closed
        _cell = vmware_cell_reason(conn, [target] if target else [], assets)
        if _cell == CELL_TOO_MANY_WHY:            # R8（P4a）：判不出來——照樣不登入，但不寫成 VMware
            return _cell
        if _cell:
            return f"VMware 平台（ESXi／vCenter）——不登入、不納管。{_cell}"
        # W-U136：疑似設備（打主機名稱時用名稱對到的登記序號也判）；VMware 已在上面先判
        import appliance_suspect
        _sw = appliance_suspect.suspect_reason(conn, [target] if target else [],
                                               [a.get("asset_serial") for a in assets])
        if _sw:
            return _sw
        for a in assets:
            why = asset_retired_reason(conn, a["asset_serial"])
            if why:
                return why
        if assets:
            import onboard_exempt
            ex = onboard_exempt.active_serials(conn)
            if all(a["asset_serial"] in ex for a in assets):
                return EXEMPT_REFUSAL
        if ocpx is None and target:
            ocpx = OcpIndex.from_conn(conn, with_overrides=True)
        for a in (assets or [None]):
            why = win_onboard.refusal(conn, target, a, platform=platform, ocpx=ocpx)
            if why:
                return why
        # 2027-01-01：只納管 Red Hat／CentOS／Rocky／Debian——登記的作業系統明確是別種系統就不連線
        # W6：不分畫面選哪個平台都擋（取消納管不走這支）
        import onboard_scope

        for a in assets:
            why = onboard_scope.asset_refusal(a)
            if why:
                return why
        blocked = onboard_scope.windows_blocked(conn)
        if blocked and (platform == "windows" or any(
                onboard_scope.os_scope(onboard_scope.asset_text(a)) == onboard_scope.WINDOWS for a in assets)):
            return blocked
    except Exception:  # noqa: BLE001 - 判不出來＝不登入；細節只進伺服器 log
        import logging
        logging.getLogger("onboard_eligibility").exception("納管資格判定出錯（fail-closed）")
        return ELIGIBILITY_FAIL_ERROR
    return None
