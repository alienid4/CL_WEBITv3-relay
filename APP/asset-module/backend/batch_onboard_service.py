"""一鍵批次自動納管——背景執行版（500 台不能卡畫面）。

模式沿用 scan_service：模組級 _running 旗標防並發、背景執行緒做事、結果寫進 DB
持久化、畫面輪詢 status()。

⚠️ 密碼只活在這次 start() 傳進來的參數與背景執行緒的閉包裡，**絕不寫進 DB**——
batch_onboard_result 只存「用第幾組（password_index）」與結果，沒有任何密碼字串。
（設計理由見 AI/計畫_一鍵批次自動納管.md）
"""
from __future__ import annotations

import ipaddress

import onboard_eligibility
import threading
import time

import manage_state
import onboard_engine
from db import _now_local, get_connection

_lock = threading.Lock()
_running = False
_HOST_PAUSE_SEC = 0.5   # 每台之間停一下——別瞬間對很多台開連線（也讓失敗不會擠成噴灑的形狀）


#: 連續幾台帳密被拒就整批停（2027-01-01 防鎖死）
CONSECUTIVE_AUTH_LIMIT = 3


def _auth_rejected(reason) -> bool:
    """這台是不是「帳密被目標機拒絕」。防鎖死擋下的（沒有連線）不算。"""
    text = str(reason or "")
    if "沒有連線" in text:
        return False
    return "登入被拒" in text or "密碼都不對" in text or "permission denied" in text.lower()


def is_running() -> bool:
    return _running


def _ip_int(ip: str) -> int | None:
    try:
        return int(ipaddress.ip_address(ip.strip()))
    except ValueError:
        return None


def _segment_env(conn, ip: str) -> str | None:
    """這個 IP 落在哪個網段、那個網段是測試還是正式。

    未登記的機器沒有自己的環境別，但網段配置表（network_segment）有——一個
    測試網段裡掃到的機器，就算還沒登記，也能靠網段判定是測試。挑最小（最精確）
    的那一段。"""
    v = _ip_int(ip)
    if v is None:
        return None
    row = conn.execute(
        "SELECT environment FROM network_segment WHERE net_start IS NOT NULL "
        "AND net_start <= ? AND net_end >= ? ORDER BY (net_end - net_start) ASC LIMIT 1",
        (v, v)).fetchone()
    return manage_state.group_environment(row["environment"]) if row and row["environment"] else None


def _env_of(conn, ip: str) -> tuple[str | None, bool, str | None, str | None]:
    """回 (環境別, 是否已登記, 作業系統, 矛盾說明)。

    作業系統一起撈回來，是因為 2026-09-08 之後它是**能不能納管的門檻**
    （見 onboard_eligibility）。分成兩次查詢只會讓同一台機器被查兩遍。
    沒登記的機器沒有 os 可言，回 None——那本身就是「不確認就不碰」的理由。

    ## 為什麼不能用 `LIMIT 1`（2026-09-08 查 221 真實資料才發現）

    資產表裡同一個 IP 有多筆的，共 410 組、933 筆。

    ⚠️ **多筆不等於重複登記**（2026-09-09 更正，原本判斷是錯的）：CIA 清冊的單位
    其實是「**每個服務／VIP 一筆**」，所以同一台實體機跑三個服務就會有三筆，
    `asset_name`／`asset_purpose`／`big_ip_vip` 各不相同——那是正常資料，不能刪。
    真正「連名稱、用途、VIP 都一樣」的重複只有約 145 組。

    **但不論是不是重複，這裡的問題都一樣**：同一台機器只會有一個環境別、一種
    作業系統。這兩項在多筆之間對不起來，就是資料有問題：

        環境別互相矛盾 20 組（15 組 備援/正式、**5 組 正式/測試**）
        作業系統不一致 58 組

    原本這裡是 `WHERE ip = ? LIMIT 1` **而且沒有 ORDER BY**——SQLite 回哪一列
    不保證，等於隨機挑。挑到「測試」那一列，**正式機就會被自動納管**；換個時間
    又變成不能跑。兩種都錯，而且是隨機的，最難查。

    改成：多筆而且互相矛盾時回一個矛盾說明，呼叫端丟進「要你確認」。
    使用者 2026-09-08 拍板：「第一個答案就是人要確認」。
    **資料自己在打架的時候，系統挑一個等於幫忙猜。**

    註：欄位一致的多筆（同一台的多個服務）**照樣可以納管**——那不是矛盾。
    """
    rows = conn.execute(
        "SELECT environment, os FROM hardware WHERE ip = ?", (ip,)).fetchall()
    if not rows:
        return _segment_env(conn, ip), False, None, None

    envs = {manage_state.group_environment(r["environment"]) or "" for r in rows}
    # os 比對走「分類後」的結果：同一台機器寫成 "RedHat 8.5" 與
    # "Red Hat Enterprise Linux 8 (64-bit)" 不算矛盾，那只是填法不同。
    kinds = {onboard_eligibility.classify_os(r["os"])[0] for r in rows}

    if len(rows) > 1 and len(envs) > 1:
        return None, True, None, (
            f"資產表裡這個 IP 有 {len(rows)} 筆登記，**環境別不一致**"
            f"（{'／'.join(sorted(x or '空白' for x in envs))}）——"
            "無法確認是不是測試機，不自動納管")
    if len(rows) > 1 and len(kinds) > 1:
        return None, True, None, (
            f"資產表裡這個 IP 有 {len(rows)} 筆登記，**作業系統不一致**"
            f"（{'／'.join(sorted(kinds))}）——無法確認這台是什麼，不自動納管")

    r = rows[0]
    return manage_state.group_environment(r["environment"]) or None, True, r["os"], None


def expand_targets(conn, tokens: list[str]) -> list[dict]:
    """把使用者輸入的一批 token（IP 或網段 CIDR）攤成一台一台，帶上開放埠。

    網段（如 10.99.1.0/24）**不是硬展開成 254 個 IP 去盲試**——那會對一堆空 IP
    連線、又像密碼噴灑（使用者 2026-09-06 選的方案 B）。改成只取「最近一次掃描
    有掃到、活著」而且落在這個網段內的機器。純 IP 就直接用（也帶上掃到的埠）。
    """
    latest = conn.execute("SELECT MAX(scan_time) AS t FROM scan_history").fetchone()
    scan_time = latest["t"] if latest else None
    alive = {}
    if scan_time:
        for r in conn.execute(
            "SELECT ip, open_ports FROM scan_history WHERE scan_time = ? AND scan_ok = 1",
                (scan_time,)):
            alive[r["ip"]] = r["open_ports"]

    out: list[dict] = []
    seen: set[str] = set()
    for tok in tokens:
        tok = (tok or "").strip()
        if not tok:
            continue
        if "/" in tok:   # 網段：取這段裡「掃到活著」的機器
            try:
                net = ipaddress.ip_network(tok, strict=False)
            except ValueError:
                continue
            lo, hi = int(net.network_address), int(net.broadcast_address)
            for ip, ports in alive.items():
                v = _ip_int(ip)
                if v is not None and lo <= v <= hi and ip not in seen:
                    seen.add(ip)
                    out.append({"ip": ip, "open_ports": ports, "from_segment": tok})
        else:            # 純 IP：直接用，順帶帶上掃到的埠（有的話）
            # 只接受 IPv4、一律標準寫法（2.058.14 審查 P1）：`::ffff:10.99.0.11` 這種用原字串查資產會查不到 ESXi 登記
            v4 = onboard_eligibility.onboard_ipv4(tok)
            if v4 is None:
                out.append({"ip": tok, "invalid": True, "from_segment": None})
                continue
            tok = v4
            if tok not in seen:
                seen.add(tok)
                out.append({"ip": tok, "open_ports": alive.get(tok), "from_segment": None})
    return out


def _os_route(open_ports) -> str:
    """從開放埠判 OS 路線：ssh(Linux)／winrm(Windows)／other。沿用 collect_dispatch 的判法。"""
    from collect_dispatch import choose_route
    ports = []
    for p in str(open_ports or "").replace(" ", "").split(","):
        if p.isdigit():
            ports.append(int(p))
    return choose_route(alive=True, open_ports=ports)


def classify_targets(conn, ips: list[str]) -> dict:
    """把目標分堆——只有「Linux＋測試」能自動跑，其餘各自歸類講清楚為什麼。

    使用者 2026-09-06 定案（方案 B）：
    - 網段只取掃到活著的機器（expand_targets），不盲試整段
    - 先分 OS：Windows 另外歸一堆（走 WinRM，不是這支能做的），不硬拿 Linux 的
      方式去打它、也不會被誤判成「密碼不對」
    - 再看環境別（自己的或網段的）：正式/備援擋掉；判不出來的當未知
    """
    hosts = expand_targets(conn, ips)
    run, windows, other, blocked, unknown, excluded = [], [], [], [], [], []
    # 整批只預載一次（U91 檢核 #9）：vCenter 名單、OCP 節點索引（同一台的全部登記、單欄多 IP）。
    # 索引帶人工指定，但人工指定只影響 OCP 名稱／用途這一層（指定成 OpenShift＝多擋、指定成別的＝不因名稱／用途擋）；
    # 下面的白名單照舊只讀資產登記的作業系統——人工指定不會讓白名單外的機器變成可納管。
    esxi = onboard_eligibility.esxi_names_or_empty(conn)
    ocpx = onboard_eligibility.OcpIndex.from_conn(conn, esxi, with_overrides=True)
    # W-U136：疑似設備（作業系統只寫虛擬平台泛稱類型）與 E2（作業系統分組「Linux（版本不明）」「未登記」不自動納管）
    # 整批各算一次（只讀）。兩種都歸 excluded——不進 unknown，所以 include_ips 也勾不回來。
    import appliance_suspect
    _ssh_ips = [h["ip"] for h in hosts if not h.get("invalid") and _os_route(h.get("open_ports")) == "ssh"]
    _sus = appliance_suspect.suspect_map(conn, _ssh_ips)
    _e2 = appliance_suspect.auto_os_skip(conn, [{"ip": i} for i in _ssh_ips])
    # W-FIX-U136b：納管歷史裡曾有 VMware 拒絕（連上後探測才認出來、登記寫 Linux 的那種）——單一來源 audit_vmware_map
    _avm = onboard_eligibility.audit_vmware_map(conn, _ssh_ips)

    # 登記看不出來、但已確認是 VMware 的整批判一次（稽核、人工指定、同一台其他登記）
    _vmw = onboard_eligibility.probed_vmware(conn, [h["ip"] for h in hosts if not h.get("invalid")], ocpx=ocpx)

    def _vm_confirmed(ip):
        """已確認是 VMware → 既有的不納管那句；不是回 None。沒有任何登記的位址，用位址本身比 vCenter 名單。"""
        got = _vm_reason(ip)
        if got is None and not ocpx.rows_at(ip):
            g = onboard_eligibility.judge_for_asset(conn, {"ip": ip, "hostname": ip}, esxi_names=esxi)
            got = g if g and g[0] == "esxi" else None
        basis = got[2] if got else _vmw.get(ip)
        return f"VMware 設備不可納管，沒有登入：{basis}" if basis else None

    def _vm_reason(ip):
        got = next((g for a in ocpx.rows_at(ip)
                    if (g := onboard_eligibility.judge_for_asset(conn, a, ip=ip, esxi_names=esxi)) and g[0] == "esxi"),
                   None)
        if got is None and ip in _avm and not _avm[ip].get("error"):
            got = ("esxi", onboard_eligibility.NOT_ONBOARDABLE_LABEL["esxi"], onboard_eligibility.audit_vmware_why(_avm[ip]))
        return got

    import actionable_filter
    _na = actionable_filter.build(conn) if actionable_filter.enabled(conn) else None   # 開關預設關＝None＝不查 existence、行為同改前
    for h in hosts:
        ip = h["ip"]
        if h.get("invalid"):
            excluded.append({"ip": ip, "environment": None, "kind": "invalid", "os": None,
                             "reason": onboard_eligibility.IPV4_ONLY_ERROR})
            continue
        route = _os_route(h.get("open_ports"))
        env, registered, os_text, conflict = _env_of(conn, ip)
        # OpenShift 節點（2026-10-22 名稱、2.114.1 U91 用途）：這個 IP（含單欄多 IP、同一台其他登記）的
        # 登記 OS 是 CoreOS／RHCOS、用途寫明 OCP Master／Worker／Infra、或主機名稱有 OCP 字樣，就擋——
        # 即使登記 OS 寫 RHEL 或 Windows，也不分開 22 還是 5985（不歸進 Windows 那堆）。
        # 判定只有 OcpIndex.ip_ocp 一份：VMware 天條最先（有 VMware 跡象就不在這裡擋，往下照 VMware 排除）、
        # 設備類不改判、人工指定最後說了算（指定成 Linux 就不因用途／名稱擋；指定成 OpenShift 就擋）。
        ocp = ocpx.ip_ocp(ip)
        if ocp and ocp[0]:
            excluded.append({"ip": ip, "environment": env, "kind": "immutable", "os": os_text, "reason": ocp[1]})
            continue

        # VMware 先判：它不探埠（沒有開放埠紀錄），不先判會被講成「沒開 22」
        if route != "ssh" and (why_vm := _vm_confirmed(ip)):
            excluded.append({"ip": ip, "environment": env, "kind": "esxi", "os": os_text, "reason": why_vm})
            continue
        if route == "winrm":
            windows.append({"ip": ip, "environment": env,
                            "reason": "Windows（開 445/5985）——要走 WinRM 流程，這支不做"})
            continue
        if route != "ssh":
            other.append({"ip": ip, "environment": env,
                          "reason": "沒開 22（SSH）——這支只能納管走 SSH 的機器"})
            continue
        # 走到這＝開著 22。但**開 22 不等於是伺服器**——交換器、儲存設備、F5、
        # iDRAC 管理卡都吃 SSH，banner 還常自報 Linux。所以先問資產庫登記的
        # 作業系統是什麼，白名單擋一層（2026-09-08 使用者拍板，見 onboard_eligibility）。
        if ip in _avm:
            # W-FIX-U136b：納管歷史裡曾有 VMware 拒絕——VMware 優先（疑似設備、E2、未登記、資料矛盾都在後面；
            # 不進 unknown，include_ips 勾不回來；E2 那條靠 platform_refusal 判 VMware，判斷出錯會講成別的）
            # W-FIX-U136c（N1）：讀稽核出錯＝判不出來——照樣排除（不跑），但不歸 VMware、原因講讀取出錯
            excluded.append({"ip": ip, "environment": env,
                             "kind": "judge_error" if _avm[ip].get("error") else "esxi", "os": os_text,
                             "reason": onboard_eligibility.audit_vmware_why(_avm[ip])})
            continue
        if ip in _sus:                          # W-U136：VMware 優先（兩者都命中寫 VMware）
            vm = _vm_reason(ip)
            excluded.append({"ip": ip, "environment": env, "kind": "esxi" if vm else appliance_suspect.KIND,
                             "os": os_text, "reason": vm[2] if vm else _sus[ip]})
            continue
        if ip in _e2:                           # W-U136 E2：只有人工單台納管才走（登入後還有平台白名單）
            # VMware 優先講（未登記的位址，2-1 判成 VMware 那種只有共用的資產層判定看得到）
            _pr = onboard_eligibility.platform_refusal(conn, ip, ip, "linux", ocpx=ocpx)
            _vm = _pr if _pr and onboard_eligibility.is_vmware_text(_pr) else None
            excluded.append({"ip": ip, "environment": env or "（不明）", "kind": "esxi" if _vm else "os_unknown",
                             "os": os_text, "reason": _vm or _e2[ip]})
            continue
        if _na is not None and _na.reason_for(ip=ip):    # U140 W-B（X12）：疑似下線／叢集 VIP／全退役不跑（VMware、疑似設備優先講，在它們之後）
            _why = _na.reason_for(ip=ip)
            excluded.append({"ip": ip, "environment": env, "kind": "not_actionable", "os": os_text,
                             "reason": f"{actionable_filter.REASON_LABEL[_why]}——不自動納管"})
            continue
        if not registered:
            unknown.append({"ip": ip, "environment": env or "（不明）",
                            "reason": "資產庫查無這個 IP——無從確認它是伺服器還是網通設備，不自動納管"})
            continue
        if conflict:
            # 資產表自己在打架。挑一列等於幫忙猜，猜錯就是在正式機上建帳號。
            unknown.append({"ip": ip, "environment": "（資料矛盾）", "reason": conflict})
            continue
        kind, why = onboard_eligibility.eligibility_os(os_text)
        if kind == "windows":
            windows.append({"ip": ip, "environment": env, "reason": why})
            continue
        if kind == "unknown":
            unknown.append({"ip": ip, "environment": env or "（不明）", "reason": why})
            continue
        if kind != "linux":
            excluded.append({"ip": ip, "environment": env, "kind": kind,
                             "os": os_text, "reason": why})
            continue
        # VMware 天條第二道（獨立審查 2026-10-22）：OS 登記成 Linux、但 vCenter 名單／大類判成 VMware 的
        vm = _vm_reason(ip)
        if vm or ip in _vmw:
            excluded.append({"ip": ip, "environment": env, "kind": "esxi", "os": os_text,
                             "reason": vm[2] if vm else _vm_confirmed(ip)})
            continue

        # 走到這＝已登記、而且確定是伺服器 Linux。最後才看環境別。
        if env == "測試":
            run.append({"ip": ip, "environment": env, "registered": registered})
        elif env in ("正式", "備援"):
            blocked.append({"ip": ip, "environment": env,
                            "reason": f"環境別＝{env}，不自動納管（正式/備援要走 PAM＋金鑰）"})
        else:
            unknown.append({"ip": ip, "environment": env or "（不明）",
                            "reason": "查不到環境別（資產沒登記、網段表也沒對到）——無法確認是測試機"})
    # W-FIX-U136（3）：歸 VMware（kind=esxi）的原因一律寫得出 VMware（例：Photon 只寫「虛擬化平台本身」）
    for x in excluded:
        if x.get("kind") == "esxi" and "VMware" not in str(x.get("reason") or ""):
            x["reason"] = f"VMware 平台（ESXi／vCenter／Photon）——{x.get('reason') or '不登入、不納管'}"
    return {"run": run, "windows": windows, "other": other,
            "blocked_production": blocked, "unknown": unknown,
            "excluded": excluded}


def start(conn, ips: list[str], username: str, passwords: list[str],
          unify_password: bool, triggered_by: str,
          include_ips: list[str] | None = None, deploy_root_key: bool = True) -> dict:
    """啟動一次批次自動納管。回 {run_id, will_run, blocked_production, unknown}。

    只跑「環境別＝測試」的（classify_targets）。include_ips 是使用者在畫面上
    明確勾選要納入的未登記/未知機器（他自己確認過是測試機）——沒有就不跑那些。

    ⚠️ passwords 只往背景執行緒的閉包傳，不寫 DB、不寫 log、不回傳。

    deploy_root_key=False（U44 ③）：這批每台都不佈 root 收集金鑰；記在目標清單（targets_json，不改表結構），
    成功的每台另寫一筆納管稽核寫明「這次選了不佈 root 收集金鑰」。
    """
    global _running
    if not username:
        raise ValueError("缺少登入帳號")
    if not passwords or not any(passwords):
        raise ValueError("至少要給一組密碼")
    passwords = [p for p in passwords if p]

    buckets = classify_targets(conn, ips)
    run_targets = list(buckets["run"])
    # W-U136：勾進 include_ips、但分堆已排除的（疑似設備、作業系統版本不明／未登記、VMware）——不跑，原因照列
    _excl = {x["ip"]: x["reason"] for x in buckets["excluded"]}
    pre_refused = [{"ip": i, "reason": _excl[i]} for i in dict.fromkeys(include_ips or []) if i in _excl]
    # 使用者明確勾選要納入的未知機器（他確認過是測試）才加進來
    if include_ips:
        inc = set(include_ips)
        for u in buckets["unknown"]:
            if u["ip"] in inc:
                run_targets.append({"ip": u["ip"], "environment": u.get("environment") or "（人工確認）"})

    # 天條（2.058.14 審查 P1）：登入前每一台再過一次共用關卡（VMware 含反解名稱、判不出來＝不登入）
    refused = list(pre_refused)
    _ret = onboard_eligibility.retired_targets(conn, [t["ip"] for t in run_targets])   # 退役／報廢整批一次判（O(批次數) 次 SQL，不是每台各查）
    _ocpx = onboard_eligibility.shared_ocp_index(conn)   # U95-R1：啟動這一次整批共用一份 OCP 索引（同一個請求內）
    # W-U136 E2：作業系統分組「Linux（版本不明）」「未登記」不自動納管——含 include_ips 勾進來的（classify_targets 已排除，
    # 這裡是第二道：分堆與啟動之間登記可能變了）。疑似設備在 login_target_refusal／platform_refusal 裡擋。
    import appliance_suspect
    _e2 = appliance_suspect.auto_os_skip(conn, run_targets)
    # W-FIX-U136d（D1）：反查失敗＝判不出來那道只在系統設定開的時候（預設關＝主線）；啟動這一次讀一次
    _ptr_fc = onboard_eligibility.ptr_fail_closed_enabled(conn)
    for t in list(run_targets):
        _t, why = onboard_eligibility.login_target_refusal(conn, t["ip"], retired_map=_ret, ptr_fail_closed=_ptr_fc)
        if not why:
            # 獨立審查 #2：資產層判定（2-1 判 VMware／另有納管方式、豁免…）跟單台納管同一支——
            # 勾進 include_ips 的未登記機原本只過 login_target_refusal，2-1 判成 VMware 的也會登入
            why = onboard_eligibility.platform_refusal(conn, t["ip"], t["ip"], "linux", ocpx=_ocpx)
        if not why:
            why = _e2.get(t["ip"])
        if why:
            run_targets.remove(t)
            refused.append({"ip": t["ip"], "reason": why})
    if not run_targets:
        raise ValueError("沒有可自動納管的目標——都是正式/備援、未確認或不可登入的機器"
                         + (f"（{refused[0]['ip']}：{refused[0]['reason']}）" if refused else ""))

    with _lock:
        if _running:
            raise ValueError("已經有一批在跑，等它跑完再啟動下一批")
        _running = True

    now = _now_local()
    # 存這批的目標清單：中斷後（process 重啟）才算得出「還剩哪幾台」並讓人繼續。只存 ip/環境，無密碼。
    import json as _json
    targets_json = _json.dumps(
        [{"ip": t["ip"], "environment": t.get("environment"),
          **({} if deploy_root_key else {"no_root_key": True})} for t in run_targets],
        ensure_ascii=False)
    cur = conn.execute(
        "INSERT INTO batch_onboard_run (triggered_by, target_count, unify, status, started_at, targets_json) "
        "VALUES (?,?,?,?,?,?)",
        (triggered_by, len(run_targets), 1 if unify_password else 0, "running", now, targets_json))
    run_id = cur.lastrowid
    conn.commit()

    from db import get_db_path
    db_path = get_db_path()
    threading.Thread(
        target=_do_batch,
        args=(db_path, run_id, run_targets, username, passwords, unify_password),
        kwargs={"deploy_root_key": deploy_root_key, "triggered_by": triggered_by},
        daemon=True).start()

    return {"run_id": run_id, "will_run": [t["ip"] for t in run_targets],
            "blocked_production": buckets["blocked_production"], "unknown": buckets["unknown"],
            "refused": refused, "deploy_root_key": deploy_root_key}


def _opt_out_audit(conn, ip: str, platform: str | None, username: str, triggered_by: str | None, run_id: int, *,
                   ok: bool, stage: str, detail: str | None = None, anomaly: bool = False) -> None:
    """批次選了「不佈 root 金鑰」：每台（成功、失敗、被擋）都寫一筆 onboard_audit，**不含密碼**。
    不 commit（跟 batch_onboard_result 同一個交易，由呼叫端 commit）；寫不進去只印出來，不可以讓一台的
    DB 例外打斷整批剩下的主機（2.100.0 檢核 #14）。"""
    msg = (f"批次自動納管（第 {run_id} 批）" + ("成功" if ok else f"失敗：{detail or '不明原因'}")
           + f"｜{onboard_engine.ROOT_KEY_OPT_OUT_NOTE}"
           + (f"｜{onboard_engine.ROOT_KEY_ANOMALY_NOTE}" if anomaly else ""))
    try:
        conn.execute(
            "INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, "
            "stage, message, output) VALUES (?,?,?,?,?,?,?,?,?)",
            (ip, platform or "linux", username, "batch_auto", triggered_by or username, 1 if ok else 0,
             stage, msg[:1000], None))
    except Exception as exc:  # noqa: BLE001 - 稽核寫不進去不打斷整批，但要留痕
        print(f"[batch_onboard] run {run_id} {ip}: onboard_audit insert failed: {exc}")


def _do_batch(db_path, run_id: int, targets: list[dict], username: str,
              passwords: list[str], unify_password: bool, *, deploy_root_key: bool = True,
              triggered_by: str | None = None) -> None:
    """背景執行緒：逐台納管、每台做完就寫一筆結果（畫面才有真進度）。

    ⚠️ 用自己的連線（背景執行緒不能用請求那條）。密碼只在這個函式的參數裡，
    寫 DB 時**只寫 result 的欄位，沒有密碼**。
    """
    global _running
    conn = get_connection(db_path)
    try:
        collector_ip = onboard_engine.resolve_collector_ip(conn)
        pubkey = onboard_engine.collector_pubkey()
        # 管理者在「盤點作業」頁設定的帳號備註（員工編號-姓名_部門_系統）。
        # 沒設就是中性預設值；實際值存 DB 不進版控（含個資）。
        comment = onboard_engine.resolve_account_comment(conn)

        def account_of(platform):
            # 舊名 webit3scan 一律建新名（重新納管＝遷移，2026-10-18）
            return manage_state.onboard_account(conn, platform)

        # ONBOARD-FLOW1：跟下載的 webit3_onboard.sh 逐位元組同一份
        import onboard_bundle

        bundle = onboard_bundle.bundle_for(conn)
        # W-FIX-U136d（D1）：反查失敗＝判不出來那道只在系統設定開的時候（預設關＝主線）；這一批背景執行讀一次
        _ptr_fc = onboard_eligibility.ptr_fail_closed_enabled(conn)

        streak = 0          # 連續幾台「帳密被拒」；到 CONSECUTIVE_AUTH_LIMIT 就整批停
        for t in targets:
            if streak >= CONSECUTIVE_AUTH_LIMIT:
                conn.execute(
                    "INSERT INTO batch_onboard_result (run_id, ip, environment, login_ok, "
                    "password_index, platform, onboarded, password_unified, fail_stage, fail_reason) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (run_id, t["ip"], t.get("environment"), 0, None, None, 0, 0, "stopped",
                     f"未執行：連續 {CONSECUTIVE_AUTH_LIMIT} 台帳密被拒，整批已停止（避免帳號被鎖）"))
                conn.commit()
                continue
            # 一台一台跑（不是並發轟）——安全考量：慢一點、不像攻擊、不會瞬間鎖一堆帳號
            # 天條（2.058.17 審查 P2-5）：啟動時過了關卡，連線前每台再過一次（中間可能隔很久、登記可能變了）
            try:
                _ok, why = onboard_eligibility.login_targets(conn, t["ip"], ptr_fail_closed=_ptr_fc)
                if not why:
                    # 獨立審查 #2：資產層判定每台登入前也再過一次（啟動後 2-1 可能才判成 VMware）
                    # U95-R1：這次刻意不傳共用的 OCP 索引——跑很久，中途人工指定可能改了，每台重建（寧可慢不用舊的放行）
                    why = onboard_eligibility.platform_refusal(conn, t["ip"], t["ip"], "linux")
            except Exception as exc:  # noqa: BLE001 - 判不出來＝不登入，原因寫進結果
                why = f"無法確認能不能登入（{type(exc).__name__}），不登入"
            if why or _ok != [t["ip"]]:
                conn.execute(
                    "INSERT INTO batch_onboard_result (run_id, ip, environment, login_ok, "
                    "password_index, platform, onboarded, password_unified, fail_stage, fail_reason) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (run_id, t["ip"], t.get("environment"), 0, None, None, 0, 0, "refused",
                     why or onboard_eligibility.IPV4_ONLY_ERROR))
                if not deploy_root_key:
                    _opt_out_audit(conn, t["ip"], None, username, triggered_by, run_id, ok=False, stage="refused",
                                   detail=why or onboard_eligibility.IPV4_ONLY_ERROR)
                conn.commit()
                continue
            rows = onboard_engine.batch_auto_onboard(
                [{"ip": t["ip"]}], username=username, passwords=passwords,
                collector_ip=collector_ip, account_of=account_of, pubkey=pubkey,
                unify_password=unify_password, comment=comment, script=bundle,
                deploy_root_key=deploy_root_key)
            r = rows[0]
            if r["login_ok"]:
                streak = 0
            elif r.get("auth_rejected") or _auth_rejected(r.get("fail_reason")):
                streak += 1
            conn.execute(
                "INSERT INTO batch_onboard_result (run_id, ip, environment, login_ok, "
                "password_index, platform, onboarded, password_unified, fail_stage, fail_reason) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (run_id, t["ip"], t.get("environment"),
                 1 if r["login_ok"] else 0, r["password_index"], r["platform"],
                 1 if r["onboarded"] else 0, 1 if r["password_unified"] else 0,
                 r["fail_stage"], r["fail_reason"]))
            if not deploy_root_key or r.get("root_key_anomaly"):
                # U44 ③：選了不佈 root 金鑰，成功、失敗都要留在納管稽核（誰、哪台、哪一批），跟結果同一個交易；
                # 寫不進去不可以打斷整批（2.100.0 檢核 #14）
                _opt_out_audit(conn, t["ip"], r["platform"], username, triggered_by, run_id,
                               ok=bool(r["onboarded"]), stage="execute" if r["onboarded"] else (r["fail_stage"] or "execute"),
                               detail=None if r["onboarded"] else r["fail_reason"],
                               anomaly=bool(r.get("root_key_anomaly")))
            conn.commit()

            # 納管成功的：補最小資產（未登記的才有）＋只刷這一台的收集狀態
            if r["onboarded"]:
                try:
                    # ROOTKEY1 標記自己一個 try：出事不可以擋住後面的試連與六樣收集
                    import root_key

                    root_key.record_after_onboard(conn, t["ip"], r["platform"] or "linux",
                                                  bool(r.get("root_key", False)),
                                                  old_present=bool(r.get("root_key_old", False)))
                except Exception as exc:  # noqa: BLE001 - 不可靜默
                    import collect_log
                    collect_log.record(conn, "post_onboard", t["ip"], False,
                                       f"root 收集金鑰標記失敗（照收集帳號繼續收）：{exc}",
                                       actor=username, exc=exc)
                try:
                    # 收集帳號換新：收集器用新帳號實際連一次，連得上才記（連不上要留紀錄）
                    import collect_account_migration as cam

                    st = cam.settle_after_onboard(conn, t["ip"], r["platform"] or "linux")
                    if st.get("ok") is False:
                        import collect_log
                        collect_log.record(conn, "post_onboard", t["ip"], False, st["error"],
                                           actor=username)
                except Exception as exc:  # noqa: BLE001 - 不可靜默
                    import collect_log
                    collect_log.record(conn, "post_onboard", t["ip"], False,
                                       f"收集帳號換新那步失敗：{exc}", actor=username, exc=exc)
                try:
                    _post_onboard(conn, t["ip"], by=username)
                except Exception as exc:  # noqa: BLE001 - 收尾失敗不影響「已納管」的事實
                    # 但**不可以靜默**（2026-10-18）：原本是 pass，補資產／試連一丟例外，
                    # 六樣收集就一樣都沒跑、也沒有任何紀錄，畫面只看到「尚未收集」。
                    import collect_log
                    collect_log.record(conn, "post_onboard", t["ip"], False,
                                       f"納管後自動收集沒有跑：{type(exc).__name__}: {exc}",
                                       actor=username, exc=exc)
            time.sleep(_HOST_PAUSE_SEC)

        conn.execute(
            "UPDATE batch_onboard_run SET status = 'ok', finished_at = ? WHERE id = ?",
            (_now_local(), run_id))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.execute(
            "UPDATE batch_onboard_run SET status = 'failed', error = ?, finished_at = ? "
            "WHERE id = ?", (str(exc)[:500], _now_local(), run_id))
        conn.commit()
    finally:
        conn.close()
        _running = False


def _post_onboard(conn, ip: str, *, by: str | None = None) -> None:
    """納管成功後：未登記的補一筆最小資產、刷這一台的收集狀態，
    並自動收一輪（規格／服務／軟體／帳號）。

    收集沿用 post_onboard.run_now——跟單台納管、「收集全部」按鈕同一條路徑（同一批
    *_inventory.collect_* 函式）。這裡刻意用**同步**跨：批次本身已經在背景執行緒裡
    逐台跑（_do_batch），不佔用 uvicorn 請求 worker；若改成再開 N 條背景執行緒（post_onboard.start），
    批次會在收集還沒跑完就標 'ok'，變成「說收了其實沒收」。
    每一樣的成敗各自寫進 collect_log(kind=post_onboard)，使用者重整就看得到；
    某一樣收不到**不會**把納管標成失敗（run_now 內部已把每樣的例外各自吃掉轉成說明）。
    """
    from api import insert_hardware
    if manage_state.serial_for_ip(conn, ip) is None:
        scan_hn = conn.execute(
            "SELECT hostname FROM scan_history WHERE ip = ? AND scan_ok = 1 "
            "ORDER BY scan_time DESC LIMIT 1", (ip,)).fetchone()
        insert_hardware(
            conn, asset_serial=f"AUTO-{ip}", ip=ip,
            hostname=(scan_hn["hostname"] if scan_hn and scan_hn["hostname"] else None),
            # 環境／資產狀態不替它填（2026-10-20：只有 CIA 匯入寫，見 lifecycle.py）
            )
    try:
        manage_state.refresh_collect_status(conn, only_ip=ip, trust_ips=(ip,))   # 剛納管成功（U105b）
    except Exception:  # noqa: BLE001 - 試連炸了照樣收：六樣各自會講出收不到的原因（不是靜默）
        pass
    # 試連之後才挑序號：同 IP 多筆時挑現役、已納管那筆（manage_state.serial_for_ip，全入口同一把尺）
    serial = manage_state.serial_for_ip(conn, ip)
    if serial:
        import post_onboard
        post_onboard.run_exclusive(conn, serial, by=by)   # 同一台已在收→跑完補一輪，不並行


def _no_root_key(run) -> bool:
    """這一批有沒有選「不佈 root 金鑰」（記在 targets_json 每台的 no_root_key；舊資料沒有＝會佈）。"""
    import json as _json

    try:
        ts = _json.loads(run["targets_json"]) if ("targets_json" in run.keys() and run["targets_json"]) else []
    except (ValueError, TypeError):
        return False      # 目標清單讀不出來：照預設（會佈）顯示，不猜
    return bool(ts) and all(t.get("no_root_key") for t in ts if isinstance(t, dict))


def status(conn) -> dict:
    """最近一批的狀態＋逐台結果。畫面輪詢這個；隔天回來也看得到上次跑到哪。"""
    run = conn.execute(
        "SELECT * FROM batch_onboard_run ORDER BY id DESC LIMIT 1").fetchone()
    if run is None:
        return {"running": False, "run": None, "results": [], "done": 0, "total": 0}
    results = conn.execute(
        "SELECT ip, environment, login_ok, password_index, platform, onboarded, "
        "password_unified, fail_stage, fail_reason FROM batch_onboard_result "
        "WHERE run_id = ? ORDER BY id", (run["id"],)).fetchall()
    # 中斷判定：DB 說 running，但這個 process 沒有在跑（重啟/當掉）→ 是「已停下」不是「還在等」。
    interrupted = (run["status"] == "running" and not is_running())
    # 還剩哪幾台（存的目標清單扣掉已有結果的）——給「繼續剩下的」用。
    remaining: list[dict] = []
    if interrupted:
        done_ips = {r["ip"] for r in results}
        try:
            import json as _json
            targets = _json.loads(run["targets_json"]) if ("targets_json" in run.keys() and run["targets_json"]) else []
        except (ValueError, TypeError):
            targets = []
        remaining = [t for t in targets if t.get("ip") not in done_ips]
    return {
        "running": is_running(),
        "interrupted": interrupted,
        "run": {"id": run["id"], "status": run["status"], "unify": run["unify"],
                "no_root_key": _no_root_key(run),
                "target_count": run["target_count"], "triggered_by": run["triggered_by"],
                "started_at": run["started_at"], "finished_at": run["finished_at"],
                "error": run["error"]},
        "total": run["target_count"],
        "done": len(results),
        "results": [dict(r) for r in results],
        "remaining": remaining,
    }
