"""主機自我檢查——健康基準（批次 2，2026-09-22）。

grill 定案：
- **純排程、每週六**（離峰）對已納管主機收一份健康基準，存進 health_snapshot。
- 保留最近 N 份，看**序列變化點**（解掉「週六那份剛好已經半殘」的問題）。
- 事發時的即時健檢跟**最近一份 baseline** 比，做**方向性 diff**：
  baseline 有、現在**消失**的監聽 port＝紅（服務掉了）；**新增**＝只提示（多半合法上線）。
  絕對閾值（磁碟/記憶體/load…）獨立於 baseline，已在批次 1 的 health_probe 判過。
- 報告標明「基準取自 上週六 HH:MM」（新鮮度）。

刻意獨立成一支模組，不塞進 health_probe.py（那支批次 1/3 已很滿、且多人在動）。
"""
from __future__ import annotations

import json

import db

SNAP_KEEP = 8                      # 每台留最近幾份（≈ 兩個月的週快照）
SAT_HOUR = 3                       # 週六幾點跑（離峰）
DISK_JUMP = 10                     # 磁碟使用率跨基準漲多少個百分點才標出來
_LAST_RUN_KEY = "health_baseline_last_run"     # app_settings：上次週基準跑完的日期
#: R9（S4）：整份主機名單讀不到（資料庫鎖住、查詢或 VMware 判斷出錯）——照實講，這一輪全部略過、不當成功
LIST_READ_FAIL_WHY = "讀不到要收的主機名單，無法確認哪些是 VMware 設備，這一輪全部略過、沒有連線；下一輪會再試"
#: R10（T1）：整批判斷出錯、而且判斷要用的共用資料（vCenter 名單、登記表）也讀不到——整份判斷做不了
SHARED_READ_FAIL_WHY = "讀不到判斷 VMware 設備要用的資料（vCenter 名單或資產登記），這一輪全部略過、沒有連線；下一輪會再試"
#: R10（T1）：沒有任何一台可以收、而且有判不出來的台——這一輪其實什麼都沒做成，不算跑過
ALL_UNJUDGED_WHY = "要收的主機都判不出來是不是 VMware 設備（或其餘是 VMware），這一輪沒有連線、不算跑過；下一輪會再試"

#: R10（T3）：同一天同一個原因的 warning 只記一次（記憶體旗標；重啟後重新開始算）——{原因鍵: 日期}
_WARNED: dict[str, str] = {}


def _warn_once(key: str, msg: str, *args) -> None:
    """週基準的 warning：同一天同一個原因只記一次，避免排程每輪洗版。不改重試頻率。"""
    import logging

    day = db._now_local()[:10]
    if _WARNED.get(key) == day:
        return
    _WARNED[key] = day
    logging.getLogger("health_baseline").warning(msg, *args)


def _shared_data_error(conn, oe) -> str | None:
    """R10（T1）：判斷 VMware 要用的共用資料各做一次最小的讀取（vCenter 名單、登記表）。讀得到回 None，讀不到回哪一份＋例外。"""
    for label, fn in (("vCenter 名單", lambda: oe.esxi_host_names(conn)),
                      ("資產登記", lambda: conn.execute("SELECT asset_serial FROM hardware LIMIT 1").fetchone())):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - 讀不到就回哪一份，呼叫端整輪略過
            return f"{label}：{type(exc).__name__}"
    return None


def _ports_of(result: dict) -> list[int]:
    """健檢結果裡的監聽 port 清單（去重排序）。這是穩態、適合跟基準硬比。"""
    ports = set()
    for p in result.get("ports") or []:
        try:
            ports.add(int(p.get("port")))
        except (TypeError, ValueError):
            continue
    return sorted(ports)


def _disks_of(result: dict) -> dict:
    """{掛載點: 使用率%}，看跨基準的漲幅（絕對閾值批次 1 已判，這裡只看趨勢）。"""
    import optical_media
    return {d["mount"]: d["use_pct"] for d in (result.get("disks") or [])
            if "mount" in d and not optical_media.is_optical(d["mount"])}


def ensure_swap_col(conn) -> None:
    """2.060.20（S8）：舊庫的 health_snapshot 補 swap_pct 欄（只加欄、可為空，不動舊資料）。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(health_snapshot)")}
    if cols and "swap_pct" not in cols:
        conn.execute("ALTER TABLE health_snapshot ADD COLUMN swap_pct REAL")


def _swap_of(result: dict):
    """有 SWAP 才回使用率；沒設 SWAP（swap_total_kb=0）或 Windows／AIX 沒給總量＝None（不知道，不是 0）。"""
    m = result.get("mem") or {}
    return m.get("swap_pct") if m.get("swap_total_kb") else None


def save_snapshot(conn, result: dict, source: str = "weekly") -> None:
    """存一筆快照並修剪到每台最多 SNAP_KEEP 份。只存穩態＋數值。"""
    ip = result.get("ip")
    if not ip:
        return
    ensure_swap_col(conn)
    conn.execute(
        "INSERT INTO health_snapshot (ip, taken_at, source, overall, reachable, "
        "ports_json, disks_json, mem_pct, load_per, swap_pct) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (ip, db._now_local(), source, result.get("overall"),
         1 if result.get("reachable") else 0,
         json.dumps(_ports_of(result)), json.dumps(_disks_of(result)),
         (result.get("mem") or {}).get("used_pct"),
         (result.get("load") or {}).get("per_cpu"), _swap_of(result)),
    )
    # 修剪：留最新的 SNAP_KEEP 份，其餘刪掉（用 id 由大到小，跨天也穩）
    conn.execute(
        "DELETE FROM health_snapshot WHERE ip = ? AND id NOT IN ("
        "SELECT id FROM health_snapshot WHERE ip = ? ORDER BY id DESC LIMIT ?)",
        (ip, ip, SNAP_KEEP),
    )
    conn.commit()


def latest_baseline(conn, ip: str) -> dict | None:
    """某台最近一份快照（不分 source；週基準與手動釘的都算）。"""
    # Codex 1059：連不上／沒去探測的快照（監聽空的）不能當基準——拿它比會把「真的少了 443」算成綠。取最近一份「連得上」的。
    r = conn.execute(
        "SELECT taken_at, source, overall, reachable, ports_json, disks_json, mem_pct, load_per "
        "FROM health_snapshot WHERE ip = ? AND reachable = 1 ORDER BY id DESC LIMIT 1", (ip,)
    ).fetchone()
    return dict(r) if r else None


def _ports_unknown(current: dict) -> bool:
    """這次即時健檢「監聽埠」有沒有真的拿到（沒拿到≠全部消失）。"""
    if current.get("not_probed") or not current.get("reachable"):
        return True
    cov = current.get("coverage") or {}
    return any((m.get("key") if isinstance(m, dict) else m) == "ports" for m in (cov.get("missing") or []))


def history(conn, ip: str, limit: int = SNAP_KEEP) -> list[dict]:
    """某台的快照序列（舊→新），給趨勢/變化點用。"""
    rows = conn.execute(
        "SELECT taken_at, source, overall, reachable, mem_pct, load_per, ports_json "
        "FROM health_snapshot WHERE ip = ? ORDER BY id DESC LIMIT ?", (ip, limit)
    ).fetchall()
    out = []
    for r in reversed(rows):
        d = dict(r)
        try:
            d["port_count"] = len(json.loads(d.pop("ports_json") or "[]"))
        except (ValueError, TypeError):
            d["port_count"] = None
        out.append(d)
    return out


def diff(baseline: dict | None, current: dict) -> dict | None:
    """把即時健檢跟最近基準比，回方向性 diff。沒有基準回 None（畫面顯示「尚無基準」）。

    **方向性**：baseline 有、現在消失的 port＝紅（服務可能掉了）；新增＝只提示。
    磁碟只回漲幅（絕對紅黃在批次 1 已判，這裡不重複判燈，避免基準太舊生假紅）。
    """
    if not baseline:
        return None
    try:
        base_ports = set(json.loads(baseline.get("ports_json") or "[]"))
        base_disks = json.loads(baseline.get("disks_json") or "{}")
    except (ValueError, TypeError):
        base_ports, base_disks = set(), {}
    cur_ports = set(_ports_of(current))
    cur_disks = _disks_of(current)
    if _ports_unknown(current):
        # Codex 1059：這次監聽埠沒取得——不知道，不是「全部消失」；不判紅、不列少了哪些
        return {"baseline_at": baseline.get("taken_at"), "baseline_source": baseline.get("source"),
                "missing_ports": [], "new_ports": [], "disk_jumps": [], "level": "unknown",
                "ports_unknown": True}
    missing = sorted(base_ports - cur_ports)      # 消失＝可疑（紅）
    added = sorted(cur_ports - base_ports)         # 新增＝提示
    disk_jumps = []
    for mount, base_pct in base_disks.items():
        cur_pct = cur_disks.get(mount)
        if cur_pct is not None and cur_pct - base_pct >= DISK_JUMP:
            disk_jumps.append({"mount": mount, "from": base_pct, "to": cur_pct,
                               "delta": cur_pct - base_pct})
    # 方向性判燈：只有「消失的 port」才升級成紅（服務掉了）；新增/漲幅不升級
    level = "red" if missing else "green"
    return {
        "baseline_at": baseline.get("taken_at"),
        "baseline_source": baseline.get("source"),
        "missing_ports": missing, "new_ports": added,
        "disk_jumps": disk_jumps, "level": level,
    }


# ---------- 週六排程 ----------
def winrm_creds_of(conn, used: list | None = None):
    """Windows 走 WinRM 要帳密：沿用既有的收集憑證（即時健檢與週基準共用這一份，Codex 1061）。查不到回 None。

    used（獨立審查 #5）：每次真的交出帳密就記一筆 (憑證名稱, IP)。探測完由呼叫端在**主執行緒**呼叫
    audit_winrm_uses 寫憑證使用稽核——這個 closure 會在 check_batch 的工作執行緒裡被呼叫，
    不在這裡直接寫 DB（同一條連線多執行緒各自 commit 會互相把別人的交易提交掉）。"""
    def _creds_of(ip: str):
        import credential_store

        try:
            name = credential_store.pick_for_host(conn, ip, kind="winrm")
            if not name:
                return None
            got = credential_store.get_for_use(conn, name)
            if got is not None and used is not None:
                used.append((name, ip))
            return got
        except Exception:  # noqa: BLE001 - 取不到憑證就當沒有，錯誤訊息由 health_probe 講（顯示「沒有可用的 WinRM 收集憑證」）
            return None
    return _creds_of


def audit_winrm_uses(conn, used: list, results, purpose: str) -> int:
    """把 winrm_creds_of 記下的 (憑證, IP) 寫進憑證使用稽核（credential_store.audit_use，**不含密碼**）；
    成不成功看這台的探測結果（連得上、沒有錯誤＝成功）。寫不進去只印出來，不打斷健檢。回寫了幾筆。"""
    import credential_store

    by_ip = {r.get("ip"): r for r in (results or []) if isinstance(r, dict)}
    n = 0
    for name, ip in dict.fromkeys(used or []):
        r = by_ip.get(ip) or {}
        ok = bool(r.get("reachable")) and not r.get("error")
        msg = f"{purpose}：WinRM 登入" + ("成功" if ok else f"失敗（{str(r.get('error') or '沒有結果')[:150]}）")
        try:
            credential_store.audit_use(conn, name, ip, ok, msg)
            n += 1
        except Exception as exc:  # noqa: BLE001 - 稽核寫不進去不打斷健檢，但要留痕
            print(f"[health_baseline] credential audit failed {name}@{ip}: {exc}")
    return n


def _inactive_ips(conn) -> set[str]:
    """登記狀態是停用／退役／報廢的 IP（同一個 IP 只要有一筆現役登記就不算）。Codex 1063。"""
    import manage_state
    import lifecycle

    active, inactive = set(), set()
    for ip_raw, st in conn.execute("SELECT ip, COALESCE(asset_status, '') FROM hardware WHERE ip IS NOT NULL AND ip != ''"):
        st = (st or "").strip()
        dead = st in manage_state.RETIRED_STATUS or lifecycle.is_retired_value(st) or st == "停用"
        for ip in manage_state.ips_of(ip_raw):
            (inactive if dead else active).add(ip)
    return inactive - active


def _target_ips(conn) -> list[str]:
    """已納管、可收集的主機 IP（單一來源：account_inventory.list_collectable_hosts）。

    Codex 1063：停用／退役的資產就算還帶 collect_ok=1 也不派週基準（每週六去登入一台已停用的機器沒有意義、也不該）。"""
    import account_inventory
    dead = _inactive_ips(conn)
    return [h["ip"] for h in account_inventory.list_collectable_hosts(conn)
            if h.get("ip") and not h.get("excluded") and h["ip"] not in dead]


@__import__("quiet_window").guarded("health_baseline_weekly")
def run_weekly_baseline(conn, key_path: str | None = None, _check_batch=None) -> dict:
    """對已納管主機收一輪、每台存一份 source='weekly'。回摘要。"""
    import health_probe
    import manage_state

    try:
        ips = _target_ips(conn)
    except Exception as exc:  # noqa: BLE001 - R9（S4）：整份名單讀不到＝全部略過、照實講；不當成功（不記本週跑過，下一輪重試）
        _warn_once(f"list:{type(exc).__name__}", "週基準：讀不到要收的主機名單，這一輪全部略過、沒有連線：%s: %s",
                   type(exc).__name__, exc)
        return {"targets": 0, "saved": 0, "failed": True, "error": LIST_READ_FAIL_WHY}
    if not ips:
        db.set_setting(conn, _LAST_RUN_KEY, db._now_local()[:10])
        return {"targets": 0, "saved": 0}
    # 天條（審查 M4）：已納管清單（collect_ok=1）可能含天條前就納管的 ESXi／vCenter——週基準不可以每週六 SSH 它們。
    # 判定＝onboard_eligibility.vmware_targets（即時檢測同一支；ESXi 名單只查一次）
    # R7（守門測試嚴格版抓到）：原本先做下面的平台判斷（collect_platform_of 沒有 os 時會實問 uname＝用收集金鑰 SSH 過去），
    # 才判 VMware——ESXi 會先被問一次 uname。改成**先判 VMware、剔除後才判平台**。
    # R9（S4）：整批判斷出錯不再讓整支中斷——改逐台判，出錯的那幾台略過並寫明原因（留 warning），其他台照跑。
    import onboard_eligibility
    judge_err: dict[str, str] = {}
    try:
        vmware = onboard_eligibility.vmware_targets(conn, ips)
    except Exception as exc:  # noqa: BLE001 - 整批出錯：先確認共用資料讀得到，讀得到才逐台重判
        # R10（T1）：共用資料（vCenter 名單、登記表）讀不到＝整份判斷做不了——不逐台重試（同一個鎖庫錯誤重試 N 次、等 N 次鎖），
        # 直接回失敗、不記本週跑過
        shared_err = _shared_data_error(conn, onboard_eligibility)
        if shared_err is not None:
            _warn_once(f"shared:{shared_err}", "週基準：整批 VMware 判斷出錯（%s: %s），共用資料也讀不到（%s），"
                       "這一輪全部略過、沒有連線", type(exc).__name__, exc, shared_err)
            return {"targets": 0, "saved": 0, "failed": True, "error": SHARED_READ_FAIL_WHY}
        _warn_once(f"batch:{type(exc).__name__}", "週基準：整批 VMware 判斷出錯，改逐台判：%s: %s", type(exc).__name__, exc)
        vmware = {}
        for ip in ips:
            try:
                vmware.update(onboard_eligibility.vmware_targets(conn, [ip]))
            except Exception as exc1:  # noqa: BLE001 - 這台判不出來＝不連，原因寫進結果
                _warn_once(f"ip:{ip}:{type(exc1).__name__}",
                           "週基準：%s 判斷是不是 VMware 設備時出錯，這台略過、沒有連線：%s: %s", ip, type(exc1).__name__, exc1)
                judge_err[ip] = onboard_eligibility.JUDGE_ERROR_WHY
    vm_sure, vm_unknown = onboard_eligibility.split_vmware_unknown(vmware)
    skipped_unjudged = [{"ip": ip, "reason": why} for ip, why in sorted({**vm_unknown, **judge_err}.items())]
    ips = [ip for ip in ips if ip not in vmware and ip not in judge_err]
    check_batch = _check_batch or health_probe.check_batch     # 判完 VMware 才拿探測函式

    def _platform_of(ip: str) -> str:
        try:
            return manage_state.collect_platform_of(conn, ip)
        except Exception:  # noqa: BLE001
            return "linux"

    # Windows 勾選才收（2026-10-22）：沒納管的 Windows 不登入（週基準也一樣）
    import win_onboard

    ips = [ip for ip in ips if _platform_of(ip) != "windows" or win_onboard.is_opted_in(conn, ip)]
    if not ips and skipped_unjudged:
        # R10（T1）：沒有任何一台可探測（其餘是 VMware 或沒勾選的 Windows）、而且有判不出來的台＝這一輪其實什麼都沒做成——
        # 算失敗、不記本週跑過（原本走下面的 if not ips 寫了本週跑過，排程就標「已依排程執行」、整週不再補跑）
        _warn_once("all_unjudged", "週基準：%d 台判不出來是不是 VMware 設備，其餘不需要收，這一輪沒有連線、不算跑過",
                   len(skipped_unjudged))
        return {"targets": 0, "saved": 0, "failed": True, "error": ALL_UNJUDGED_WHY,
                "skipped_vmware": len(vm_sure), "skipped_unjudged": skipped_unjudged}
    if not ips:
        db.set_setting(conn, _LAST_RUN_KEY, db._now_local()[:10])
        return {"targets": 0, "saved": 0, "skipped_vmware": len(vm_sure), "skipped_unjudged": skipped_unjudged}
    import quiet_window as qw

    results = []
    stopped = False
    for _i in range(0, len(ips), 8):      # AUD-02：每 8 台一批（check_batch 預設並行 8），每批連線前重查靜默窗（進窗就不再派下一批）
        if not qw.checkpoint(conn, "health_baseline_weekly"):
            stopped = True
            break
        # Codex 1061：Windows 要把 WinRM 憑證交給探測（以前沒傳，Windows 分支一律略過、存成一筆「不可達、監聽 0」的假基準）
        _used: list = []
        r = check_batch(ips[_i:_i + 8], platform_of=_platform_of, key_path=key_path, creds_of=winrm_creds_of(conn, _used))
        r = r if isinstance(r, list) else list(r)
        audit_winrm_uses(conn, _used, r, "週基準")      # 獨立審查 #5：WinRM 登入要留憑證使用稽核
        results.extend(r)
    saved = 0
    not_probed = 0
    for r in results:
        if r.get("not_probed"):
            not_probed += 1          # 我們根本沒去成（沒憑證／沒金鑰）：不是這台的狀態，不存成基準
            continue
        save_snapshot(conn, r, source="weekly")
        saved += 1
    if stopped or (qw.current() is not None and qw.current().paused):
        return {"targets": len(ips), "saved": saved, "not_probed": not_probed, "skipped_vmware": len(vm_sure), "skipped_unjudged": skipped_unjudged, "paused": True}   # 沒收完：不記『本週跑過』，由補跑重做
    db.set_setting(conn, _LAST_RUN_KEY, db._now_local()[:10])
    return {"targets": len(ips), "saved": saved, "not_probed": not_probed, "skipped_vmware": len(vm_sure), "skipped_unjudged": skipped_unjudged}


def baseline_due(conn, now) -> bool:
    """週六、過了 SAT_HOUR、且本 ISO 週還沒跑過 → 該跑了。"""
    if now.weekday() != 5 or now.hour < SAT_HOUR:      # 5 = 週六
        return False
    last = db.get_setting(conn, _LAST_RUN_KEY, "") or ""
    if not last:
        return True
    try:
        import datetime as _dt
        last_d = _dt.date.fromisoformat(last[:10])
    except ValueError:
        return True
    # 同一 ISO 週（年＋週號）就算跑過了，不重跑
    return last_d.isocalendar()[:2] != now.date().isocalendar()[:2]
