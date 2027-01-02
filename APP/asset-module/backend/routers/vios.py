"""VIOS NPIV／vSCSI 對應（G3 線 B，2026-12-10）：線上收集＋離線匯入，進同一組表（見 vios_collector）。

- 讀：登入即可（清單、單台明細、離線指令說明）；**原始輸出（/raw）只給管理員**（Antigravity 檢核第 3 點：
  離線檔是人貼的終端機紀錄，雖然只存通過驗證的行，仍不給一般帳號看）。
- 收集：管理員（access_policy ADMIN_WRITE）＋盤中人為確認（manual_diag，同 HMC／SAN）；
  確認後拿到的票證開一個 Run，**每條 SSH 指令送出前都重查**（08:28 按下、跨過 08:30 沒確認的就停，不再連）；
  登入前過 onboard_eligibility.login_target_refusal（VMware 拒絕、判不出來不登入）；
  憑證走 resolve_storage_login（選已存 storage 憑證留稽核，或當場輸入不留存）。
- 離線匯入：管理員；只解析上傳的文字，**不連任何設備**。
- 線上收集失敗（2026-12-11 審查第 10 點，比照 flash）：連不上／認證失敗／權限不足等寫「上次嘗試」三欄＋收集紀錄
  （vios_collect）；進盤中停止回 409、只留收集紀錄、不改上次狀態。
"""
from __future__ import annotations

import ipaddress

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()

__all__ = ["vios_hosts_endpoint", "vios_host_detail_endpoint", "vios_host_raw_endpoint", "vios_offline_guide_endpoint",
           "vios_collect_endpoint", "vios_import_endpoint", "ViosCollectBody", "ViosImportBody"]

QUIET_ENTRY = "manual_diag"


class ViosCollectBody(BaseModel):
    ip: str
    username: str = ""
    password: str = ""
    credential: str | None = None      # 收集憑證名稱（kind=storage）；有填就不用帳密


class ViosImportBody(BaseModel):
    ip: str
    text: str
    name: str = ""                     # VIOS 名稱（選填；資產庫有登記的會自己帶出主機名）


#: 離線檔大小上限（VIOS 對應輸出通常幾十 KB；擋掉誤傳的大檔）
_MAX_IMPORT = 2_000_000


@router.get("/api/vios/hosts")
def vios_hosts_endpoint(scope: str = "all", session: sqlite3.Row = Depends(require_auth),
                        conn: sqlite3.Connection = Depends(get_db)):
    import device_reach
    import device_scope
    import vios_collector

    items = device_reach.attach(conn, "vios", vios_collector.list_hosts(conn))
    if device_scope.layers_enabled(conn):        # U139：新母體＋三層（開關預設開（U204）；明確設成關時下面照舊）
        try:
            r = device_scope.apply(conn, "vios", items, scope)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return raw_mask.guard(conn, {**r, "connect_timeout_s": device_reach.DEVICE_CONNECT_TIMEOUT_S, "port": device_reach.port_for("vios")}, "**.last_message", "**.failed")
    return raw_mask.guard(conn, {"items": items, "total": len(items), "collected": sum(1 for i in items if i["collected"]),
            "connect_timeout_s": device_reach.DEVICE_CONNECT_TIMEOUT_S, "port": device_reach.port_for("vios")}, "**.last_message", "**.failed")


@router.get("/api/vios/hosts/{ip}")
def vios_host_detail_endpoint(ip: str, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    import vios_collector

    d = vios_collector.detail(conn, ip)
    if d is None:
        raise HTTPException(404, "這台 VIOS 還沒收集或匯入過")
    return raw_mask.guard(conn, d, "last_message", "failed", "data.failed")


@router.get("/api/vios/hosts/{ip}/raw")
def vios_host_raw_endpoint(ip: str, session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    import vios_collector

    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "原始輸出只有管理員能看")
    t = vios_collector.raw_text(conn, ip)
    if t is None:
        raise HTTPException(404, "這台 VIOS 沒有留下原始輸出")
    return {"ip": ip, "text": t}


@router.get("/api/vios/offline-guide")
def vios_offline_guide_endpoint(session: sqlite3.Row = Depends(require_auth)):
    import vios_collector

    return vios_collector.offline_guide()


def quiet_gate(conn, run):
    """每條 SSH 指令送出前的盤中檢查：人為確認過（窗內票證）或現在不在盤中才放行；否則丟 ViosCollectError(paused)（不標待補跑）。"""
    import vios_collector

    def _g():
        if not run.ok(conn):
            raise vios_collector.ViosCollectError(
                "paused", "已進入盤中靜默時段，停止送出新的 VIOS 指令（保留上次結果）；請在盤中確認後再收，或收盤後再收")
    return _g


@router.post("/api/vios/collect")
def vios_collect_endpoint(body: ViosCollectBody, request: Request, confirm_in_window: bool = False,
                          session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import onboard_eligibility
    import quiet_window
    import vios_collector

    tk = quiet_window.confirm_from_request(conn, QUIET_ENTRY, confirm_in_window, session["username"] if session else None, request)
    run = quiet_window.begin(conn, QUIET_ENTRY, tk)
    if run is None:
        raise HTTPException(409, "盤中靜默時段，未執行；請確認後再收")
    login_ip, refused = onboard_eligibility.login_target_refusal(conn, body.ip, device_ok=True)   # W-U136：VIOS 唯讀收集
    if refused:
        raise HTTPException(400, refused)
    body.ip = login_ip
    v_user, v_pw = resolve_storage_login(conn, body, session)
    by = session["username"] if session else None
    import collect_log
    import onboard_engine

    def fail(kind: str, safe: str, status: int, record: bool = True):
        label = vios_collector.KIND_LABEL.get(kind, kind)
        if record:                     # 進盤中停止不算設備失敗：不改上次嘗試狀態，只留收集紀錄
            try:
                vios_collector.record_failure(conn, body.ip, kind, f"{label}：{safe}", by)
            except Exception as rec_exc:  # noqa: BLE001 - 狀態寫不進去也要回錯誤；原因寫進收集紀錄
                safe = f"{safe}（上次嘗試狀態寫不進庫：{type(rec_exc).__name__}）"
        collect_log.record(conn, "vios_collect", body.ip, False, f"{label}：{safe}", actor=by, exc=RuntimeError(safe),
                           extra={"kind": kind,
                                  "connect_traceback": scrub_secret(onboard_engine.last_connect_trace(body.ip) or "", v_pw)})
        return HTTPException(status, f"{label}：{safe}")

    import device_reach

    try:
        with device_reach.busy("vios", body.ip), quiet_window.use(run):    # U121：同一台同時只收一次（程序內的鎖，重啟就清空）
            inv = vios_collector.collect(body.ip, v_user, v_pw, gate=quiet_gate(conn, run))
    except device_reach.DeviceBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except vios_collector.ViosCollectError as exc:
        raise fail(exc.kind, scrub_secret(str(exc), v_pw), 409 if exc.kind == "paused" else 502,
                   record=exc.kind != "paused") from None
    except Exception as exc:  # noqa: BLE001 - 未預期的：密碼先遮掉、留證據，不把原例外（可能含密碼）往上丟
        raise fail("error", scrub_secret(f"{type(exc).__name__}: {exc}", v_pw), 500) from None
    try:
        res = vios_collector.store(conn, body.ip, inv, by, "online")     # store 自己是一個交易（with conn），失敗已 rollback
    except ValueError as exc:
        raise fail("parse", scrub_secret(str(exc), v_pw), 502) from None
    except Exception as exc:  # noqa: BLE001 - 同上
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001 - 連線已壞也要回錯誤
            pass
        raise fail("error", "寫入資料庫失敗：" + scrub_secret(f"{type(exc).__name__}: {exc}", v_pw), 500) from None
    collect_log.record(conn, "vios_collect", body.ip, True,
                       f"{res['message']}：NPIV {res['npiv_count']}、vSCSI {res['vscsi_count']}、FC 埠 {res['port_count']}",
                       actor=by)
    return {"ok": True, **res}


@router.post("/api/vios/import")
def vios_import_endpoint(body: ViosImportBody, session: sqlite3.Row = Depends(require_auth),
                         conn: sqlite3.Connection = Depends(get_db)):
    import vios_collector
    import vios_parse

    ip = (body.ip or "").strip()
    try:
        if ipaddress.ip_address(ip).version != 4:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "VIOS 的 IP 格式不對（只收 IPv4）")
    if not (body.text or "").strip():
        raise HTTPException(400, "檔案是空的")
    if len(body.text) > _MAX_IMPORT:
        raise HTTPException(400, "檔案太大（上限 2MB），請只放 VIOS 指令輸出")
    inv = vios_parse.parse_offline(body.text)
    by = session["username"] if session else None
    try:
        res = vios_collector.store(conn, ip, inv, by, "offline", vios_name=body.name)
    except ValueError as exc:
        bad = "；".join(f"{vios_parse.LABELS.get(k, k)}：{v}" for k, v in (inv.get("failed") or {}).items())
        raise HTTPException(400, f"{exc}。{bad + '。' if bad else ''}檔案要用「### <指令>」分段，或是 PuTTY 紀錄檔（$ 提示字元後接指令）")
    return {"ok": True, **res, "unknown_sections": inv.get("unknown_sections") or []}
