"""IBM FlashSystem（FS5300 等）唯讀收集 API（G1，2026-12-10）。⚠ 危險區 D2：送到設備執行的指令只走 flash_collector 白名單。

- GET  /api/flash/systems        清單（資產庫裡的 FlashSystem＋收集過的），附狀態（正常／過期／失敗／只收到一半／沒收到）
- GET  /api/flash/systems/{ip}   單台明細：控制器、儲存埠 WWPN、主機（含 WWPN）、主機→LUN（vdisk_UID）、LUN
- POST /api/flash/collect        收集（管理員；盤中靜默窗內要二次確認＝manual_diag；登入前過 VMware／IPv4 關卡）

帳密：當場輸入（只在記憶體、不留存）或選收集憑證庫裡 kind=storage 的一筆（管理員、IP 在適用範圍內、留稽核），
跟 SAN／HMC 收集同一個 resolve_storage_login。
"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()

__all__ = ["flash_systems_endpoint", "flash_system_detail_endpoint", "flash_collect_endpoint"]


@router.get("/api/flash/systems")
def flash_systems_endpoint(
    session: sqlite3.Row = Depends(require_auth),
    conn: sqlite3.Connection = Depends(get_db),
):
    import flash_collector

    items = flash_collector.list_systems(conn)
    return {"items": items, "total": len(items), "collected": sum(1 for i in items if i["collected"])}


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
    return d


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
    login_ip, refused = onboard_eligibility.login_target_refusal(conn, body.ip)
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

    try:
        inv = flash_collector.collect(body.ip, s_user, s_pw, gate=gate)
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
