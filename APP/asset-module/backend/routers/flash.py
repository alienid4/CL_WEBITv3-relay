"""IBM FlashSystem（FS5300 等）唯讀收集 API（G1，2026-12-10）。⚠ 危險區 D2：送到設備執行的指令只走 flash_collector 白名單。

- GET  /api/flash/systems        清單（資產庫裡的 FlashSystem＋收集過的），附狀態（正常／過期／失敗／只收到一半／沒收到）
- GET  /api/flash/systems/{ip}   單台明細：控制器、儲存埠 WWPN、主機（含 WWPN）、主機→LUN（vdisk_UID）、LUN
- POST /api/flash/collect        收集（管理員；盤中靜默窗內要二次確認＝manual_diag；登入前過 VMware／IPv4 關卡）
- POST /api/device-reach/test    6.2 四個頁籤共用的「測連線」（U121；只做 TCP 連線、不登入；管理員＋manual_diag）

帳密：當場輸入（只在記憶體、不留存）或選收集憑證庫裡 kind=storage 的一筆（管理員、IP 在適用範圍內、留稽核），
跟 SAN／HMC 收集同一個 resolve_storage_login。
"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()

__all__ = ["flash_systems_endpoint", "flash_system_detail_endpoint", "flash_collect_endpoint",
           "device_reach_test_endpoint", "DeviceReachBody", "device_scope_settings_get_endpoint",
           "device_scope_settings_put_endpoint", "device_scope_marks_set_endpoint", "device_scope_marks_clear_endpoint",
           "device_scope_marks_history_endpoint", "DeviceScopeSettingsBody", "DeviceScopeMarkBody", "DeviceScopeClearBody"]


@router.get("/api/flash/systems")
def flash_systems_endpoint(
    scope: str = "all",
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import device_reach
    import device_scope
    import flash_collector

    items = device_reach.attach(conn, "flash", flash_collector.list_systems(conn))
    if device_scope.layers_enabled(conn):        # U139：新母體＋三層（開關預設開（U204）；明確設成關時下面照舊）
        try:
            r = device_scope.apply(conn, "flash", items, scope)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return raw_mask.guard(conn, {**r, "connect_timeout_s": device_reach.DEVICE_CONNECT_TIMEOUT_S, "port": device_reach.port_for("flash")}, "**.last_message")
    return raw_mask.guard(conn, {"items": items, "total": len(items), "collected": sum(1 for i in items if i["collected"]),
            "connect_timeout_s": device_reach.DEVICE_CONNECT_TIMEOUT_S, "port": device_reach.port_for("flash")}, "**.last_message")


@router.get("/api/flash/systems/{ip}")
def flash_system_detail_endpoint(
    ip: str,
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import flash_collector

    d = flash_collector.detail(conn, ip)
    if d is None:
        raise HTTPException(404, "這台還沒收集過")
    return raw_mask.guard(conn, d, "last_message", "data.failed", "data.problems")


@router.post("/api/flash/collect", dependencies=[Depends(__import__("quiet_deps").gate("manual_diag"))])
def flash_collect_endpoint(
    body: SanCollectBody,
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import collect_log
    import flash_collector
    import onboard_engine
    import onboard_eligibility

    # 天條：密碼 SSH 登入前同一道關卡（只收 IPv4、VMware 拒絕、判不出來不登入）
    login_ip, refused = onboard_eligibility.login_target_refusal(conn, body.ip, device_ok=True)   # W-U136：Flash 設備唯讀收集
    if refused:
        raise HTTPException(400, refused)
    body.ip = login_ip
    s_user, s_pw = resolve_storage_login(conn, body, session)
    by = session["username"] if session else None
    # 盤中守門（檢核 #5）：開始時不在盤中（沒經過窗內確認）、途中進了盤中 → 每一條新連線前都擋下。開始時就在窗內＝人已確認過，照跑。
    import quiet_window

    started_in_window = quiet_window.in_quiet_window(conn)

    def gate() -> None:
        if not started_in_window and quiet_window.in_quiet_window(conn):
            raise quiet_window.QuietWindowBlocked("盤中靜默時段開始")

    def fail(kind: str, safe: str, status: int, record: bool = True):
        label = flash_collector.KIND_LABEL.get(kind, kind)
        if record:
            flash_collector.record_failure(conn, body.ip, kind, f"{label}：{safe}", by)
        collect_log.record(conn, "flash_collect", body.ip, False, f"{label}：{safe}", actor=by, exc=RuntimeError(safe),
                           extra={"kind": kind,
                                  "connect_traceback": scrub_secret(onboard_engine.last_connect_trace(body.ip) or "", s_pw)})
        return HTTPException(status, f"{label}：{safe}")

    import device_reach

    try:
        with device_reach.busy("flash", body.ip):        # U121：同一台同時只收一次（程序內的鎖，重啟就清空）
            inv = flash_collector.collect(body.ip, s_user, s_pw, gate=gate)
    except device_reach.DeviceBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except flash_collector.FlashCollectError as exc:
        # 進盤中停止＝沒有收到任何東西也不算設備失敗：不改上次嘗試狀態，只留收集紀錄
        raise fail(exc.kind, scrub_secret(str(exc), s_pw), 409 if exc.kind == "paused" else 502,
                   record=exc.kind != "paused") from None
    except Exception as exc:  # noqa: BLE001 - 未預期的：密碼先遮掉、留證據，不把原例外（可能含密碼）往上丟
        raise fail("error", scrub_secret(f"{type(exc).__name__}: {exc}", s_pw), 500) from None
    try:
        result = flash_collector.store(conn, body.ip, inv, by)     # store 自己是一個交易，失敗已 rollback
    except Exception as exc:  # noqa: BLE001 - 同上
        raise fail("error", "寫入資料庫失敗：" + scrub_secret(f"{type(exc).__name__}: {exc}", s_pw), 500) from None
    collect_log.record(conn, "flash_collect", body.ip, True,
                       f"{result['message']}：控制器 {result['node_count']}、儲存埠 {result['port_count']}、主機 {result['host_count']}、"
                       f"主機→LUN {result['map_count']} 筆", actor=by)
    return {"ok": True, **result}


# ===== 6.2 設備收集共用：測連線（U121，2026-12-17）=====
# 放在這個檔是為了不動 api.py 的路由登記（共用檔）；四個頁籤（SAN／FlashSystem／HMC／VIOS）共用這一支。
# 只對收集用的那個埠做一次 TCP 連線（device_reach.tcp_check）：不登入、不送指令、不做 SSH 交握。
# 盤中＝人為連線主機，跟「收集」同一個入口（manual_diag）：要本人輸入 Y、留稽核。管理員（ADMIN_WRITE，跟收集一樣）。


class DeviceReachBody(BaseModel):
    kind: str
    ips: list[str]


@router.post("/api/device-reach/test", dependencies=[Depends(__import__("quiet_deps").gate("manual_diag"))])
def device_reach_test_endpoint(
    body: DeviceReachBody,
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import collect_log
    import device_reach
    import onboard_eligibility

    import quiet_window

    if body.kind not in device_reach.KINDS:
        raise HTTPException(400, f"不認得的設備種類：{body.kind}")
    ips = list(dict.fromkeys(str(i).strip() for i in body.ips if str(i).strip()))
    if not ips:
        raise HTTPException(400, "沒有要測的設備")
    if len(ips) > device_reach.REACH_MAX_TARGETS:
        raise HTTPException(400, f"一次最多測 {device_reach.REACH_MAX_TARGETS} 台（這次 {len(ips)} 台），請分批")
    # R1 M1：只測這種設備清單上的位址（含別名）＋曾嘗試收集過的；有一個不在範圍內就整批不測（零次連線）
    allowed = device_reach.allowed_targets(conn, body.kind)
    outside = [ip for ip in ips if device_reach.norm_ip(ip) not in allowed]
    if outside:
        raise HTTPException(400, f"這些位址不在{device_reach.KINDS[body.kind]}清單上，整批沒有測：" + "、".join(outside[:20])
                            + ("…" if len(outside) > 20 else ""))
    by = session["username"] if session else None
    # 跟登入前同一道關卡（只收 IPv4、VMware 不碰、退役不碰、判不出來不連）：被擋的不發任何封包，回原因
    targets: list[str] = []
    skipped: list[dict] = []
    for ip in ips:
        login_ip, refused = onboard_eligibility.login_target_refusal(conn, ip, device_ok=True)   # W-U136：Flash 設備唯讀收集
        if refused:
            skipped.append({"ip": ip, "reason": refused})
        elif login_ip not in targets:
            targets.append(login_ip)        # R1 小 1：存的就是連線用的那個正規化位址，一定掛得回清單那列
    # R1 小 2：開始時不在盤中、測到一半進了盤中 → 不再派新的（比照四支收集的 gate）；開始就在窗內＝人已輸入 Y，照跑
    started_in_window = quiet_window.in_quiet_window(conn)

    def stop() -> bool:
        return not started_in_window and quiet_window.in_quiet_window(conn)

    rows = device_reach.check_many(body.kind, targets, stop=stop)
    stopped = len(rows) < len(targets)
    device_reach.save_results(conn, body.kind, rows, by)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["label"]] = counts.get(r["label"], 0) + 1
    collect_log.record(conn, "device_reach", ",".join(ips)[:200], not stopped,
                       f"{device_reach.KINDS[body.kind]} 測連線（埠 {device_reach.port_for(body.kind)}、上限 "
                       f"{device_reach.DEVICE_CONNECT_TIMEOUT_S} 秒）：" + "、".join(f"{k} {v}" for k, v in counts.items())
                       + (f"；沒測 {len(skipped)} 台" if skipped else "")
                       + (f"；進盤中停止，已測 {len(rows)}／{len(targets)} 台" if stopped else ""), actor=by)
    return {"items": rows, "skipped": skipped, "port": device_reach.port_for(body.kind),
            "timeout_s": device_reach.DEVICE_CONNECT_TIMEOUT_S,
            "stopped": ({"reason": "盤中靜默時段開始", "tested": len(rows), "total": len(targets)} if stopped else None)}


# ===== U139（2026-12-20）6.2 沒在用的設備三層：開關與人工確認 =====
# 都只動資料庫（app_settings、device_scope_mark／_history），不連任何主機。管理員；寫入前記改前、寫入後讀回確認、留操作紀錄。
# 開關鍵名：device_scope_layers（6.2 清單改用新母體＋三層）、existence_device_evidence（全站存在性納入設備證據）；沒有設定值＝開。


class DeviceScopeSettingsBody(BaseModel):
    device_scope_layers: bool | None = None
    existence_device_evidence: bool | None = None


class DeviceScopeMarkBody(BaseModel):
    kind: str
    keys: list[str]                    # 機器鍵（清單每列的 scope_key）
    state: str                         # in_use（確定在用）／not_in_use（確認沒在用）
    note: str = ""


class DeviceScopeClearBody(BaseModel):
    kind: str
    keys: list[str]
    orphan: bool = False        # True＝從「對不到機器的確認」取消：只清那一筆（用標記實際存的鍵）；False＝從設備列取消：清掉這一組的全部確認


@router.get("/api/device-scope/settings")
def device_scope_settings_get_endpoint(session: sqlite3.Row = Depends(require_auth),
                                       conn: sqlite3.Connection = Depends(get_db)):
    import device_scope

    return device_scope.settings(conn)


@router.put("/api/device-scope/settings")
def device_scope_settings_put_endpoint(
    body: DeviceScopeSettingsBody,
    request: Request,
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import activity
    import db as _db
    import device_scope
    import fleet_cache

    want = {k: v for k, v in (("device_scope_layers", body.device_scope_layers),
                              ("existence_device_evidence", body.existence_device_evidence)) if v is not None}
    if not want:
        raise HTTPException(400, "沒有要改的開關")
    before = device_scope.settings(conn)
    try:
        for k, v in want.items():
            _db.set_setting(conn, k, "1" if v else "0", commit=False)
        activity.log(conn, username=session["username"] if session else None, ip=activity.client_ip(request), method="PUT",
                     path="/api/device-scope/settings", status=200, duration_ms=0,
                     action="6.2 設備三層開關：" + "、".join(f"{k} {before[k]}→{v}" for k, v in want.items()), commit=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    after = device_scope.settings(conn)
    if any(after[k] != v for k, v in want.items()):
        raise HTTPException(500, "開關寫入後讀回不一致，請重新整理確認")
    fleet_cache.clear()                  # 全機隊快取：開關改了立刻重算（快取鍵也含開關值，這是保險）
    return {"ok": True, "before": before, "after": after}


DEVICE_SCOPE_MAX_KEYS = 500      # 一次最多勾幾台（W-U139-A2 新訂的保護上限；四類全部現役加起來才約五千台）


@router.post("/api/device-scope/marks")
def device_scope_marks_set_endpoint(
    body: DeviceScopeMarkBody,
    request: Request,
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import activity
    import device_scope

    by = session["username"] if session else None
    if len(body.keys) > DEVICE_SCOPE_MAX_KEYS:
        raise HTTPException(400, f"一次最多 {DEVICE_SCOPE_MAX_KEYS} 台，這次送了 {len(body.keys)} 台")
    try:
        r = device_scope.set_marks(conn, body.kind, body.keys, body.state, (body.note or "").strip()[:500] or None, by)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except device_scope.MarkConflictError:
        raise HTTPException(409, device_scope.CONFLICT_TEXT) from None
    activity.log(conn, username=by, ip=activity.client_ip(request), method="POST", path="/api/device-scope/marks",
                 status=200, duration_ms=0,
                 action=f"6.2 設備人工確認（{body.kind}）：{device_scope.MARK_STATES[body.state]} {r['affected']} 台", commit=True)
    return {"ok": True, **r}


@router.post("/api/device-scope/marks/clear")
def device_scope_marks_clear_endpoint(
    body: DeviceScopeClearBody,
    request: Request,
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import activity
    import device_scope

    by = session["username"] if session else None
    if len(body.keys) > DEVICE_SCOPE_MAX_KEYS:
        raise HTTPException(400, f"一次最多 {DEVICE_SCOPE_MAX_KEYS} 台，這次送了 {len(body.keys)} 台")
    try:
        r = device_scope.clear_marks(conn, body.kind, body.keys, by, orphan=body.orphan)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except device_scope.MarkConflictError:
        raise HTTPException(409, device_scope.CONFLICT_TEXT) from None
    activity.log(conn, username=by, ip=activity.client_ip(request), method="POST", path="/api/device-scope/marks/clear",
                 status=200, duration_ms=0, action=f"6.2 設備取消人工確認（{body.kind}）：{r['affected']} 台", commit=True)
    return {"ok": True, **r}


@router.get("/api/device-scope/marks/history")
def device_scope_marks_history_endpoint(kind: str = "", key: str = "", limit: int = 200,
                                        session: sqlite3.Row = Depends(require_auth),
                                        conn: sqlite3.Connection = Depends(get_db)):
    import device_scope

    return {"items": device_scope.mark_history(conn, kind or None, key or None, limit)}
