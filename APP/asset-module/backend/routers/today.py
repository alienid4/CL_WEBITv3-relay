"""1.1 今日（R9）、1.4 追蹤處理（R10）、告警聯絡資訊（R15）、告警一鍵通知（R16）的 API（2.044.x）。

  GET  /api/v2/today                               今日：現在的告警、今天的事件、今天的資產異動、開盤尖峰（未啟用）、追蹤處理一行、各來源資料時間
  GET  /api/v2/local-disk                          本機根目錄與資料目錄的檔案系統使用率（>門檻列進 1.1「要你處理」）
  GET  /api/v2/opening                             今日開盤尖峰下鑽：某天範圍內全部 ESXi 主機（CPU 四欄、近 20 日基準、資產對應、AP 聯絡五欄）；demo=1＝示範假主機
  GET｜PUT /api/v2/opening/demo                     開盤尖峰示範開關（S06；假資料只在記憶體算、不寫任何 opening 表；PUT 管理員、留紀錄）
  GET  /api/v2/track                               追蹤處理：每一類的摘要（筆數＝下鑽列數）＋全部列（篩選／排序／匯出在畫面做）
  POST /api/v2/track/ack｜unack                    標已處理／取消（一般帳號以上；幾天後問題還在自動回到清單）
  POST /api/v2/track/recheck                       現在再檢查一項（重算追蹤清單：不見了＝轉綠結案、還在＝未轉綠）（一般帳號以上）
  GET  /api/v2/track/stats?days=                   處理時效：每類結案數、平均／中位小時、期限內比例、復發（下鑽＝closed／reopened 明細）
  GET｜PUT /api/v2/track/escalate-settings         逾期升級主管：開關（預設關）、工作日數、主管（PUT 管理員）
  GET  /api/v2/wug-alerts/frequent?days=&min=      經常出事主機（近 N 天、降噪後 ≥ min 次；前 10 名＋全部可匯出）
  GET  /api/v2/wug-alerts/frequent/events?key=     下鑽：一台在期間內的原始事件，標合併後第幾件
  GET  /api/v2/alert-contacts                      告警聯絡資訊：每個 APID 五欄＋來源（登入即可看）
  PUT  /api/v2/alert-contacts/{api_id}             管理員手動覆寫（值空白＝清掉覆寫）
  POST /api/v2/alert-contacts/import               從「資料匯入」頁匯入（confirm=0 預覽、1 寫入；管理員）
  GET  /api/v2/wug-alerts/events/{id}/notify       一鍵通知：送前預覽（收件人、內容、之前通知過幾次）（一般帳號以上）
  POST /api/v2/wug-alerts/events/{id}/notify       一鍵通知：確認送出（排進 Teams 佇列＋留紀錄；重送要 resend=true）
  GET  /api/v2/alert-notices                       人工通知紀錄（成功／失敗／不確定／處理中，帶事件 ID）
  GET  /api/v2/routine?key=                        一台的例行時段、異動紀錄、建議例行、需要注意門檻（2.066.x）
  GET  /api/v2/routine/suggestions                 全部的建議例行（管理員確認才生效）
  POST /api/v2/routine                             新增例行時段（管理員）；PUT／DELETE /api/v2/routine/{id} 修改／刪除（留紀錄）
  POST /api/v2/routine/decide                      建議例行確認或拒絕（管理員）
  PUT  /api/v2/routine-settings                    需要注意門檻分鐘數（管理員）
範例檔：GET /api/import/alert_contact/export-template（既有範例檔端點）。
"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()

__all__ = ["v2_track_recheck_endpoint", "v2_track_stats_endpoint", "v2_track_esc_get_endpoint", "v2_track_esc_put_endpoint",
           "wug_frequent_endpoint", "wug_frequent_events_endpoint", "v2_today_endpoint", "v2_local_disk_endpoint", "v2_opening_endpoint", "v2_opening_demo_get_endpoint", "v2_opening_demo_put_endpoint", "v2_track_endpoint", "v2_track_ack_endpoint", "v2_track_acks_endpoint", "v2_track_unack_endpoint", "alert_contacts_endpoint", "alert_contact_save_endpoint",
           "alert_contacts_import_endpoint", "alert_contacts_restore_endpoint", "alert_notify_preview_endpoint", "alert_notify_send_endpoint", "alert_notices_endpoint",
           "routine_get_endpoint", "routine_suggestions_endpoint", "routine_add_endpoint", "routine_update_endpoint",
           "routine_delete_endpoint", "routine_decide_endpoint", "routine_settings_endpoint"]


def _level(session) -> str:
    import auth
    return auth.session_level(session) if session is not None else ""


def _real_user(conn, session, need: str) -> str:
    """寫入要真實身分（登入停用時拒絕）；need＝user（一般以上）或 admin。回帳號名。"""
    if auth_disabled(conn) or session is None:
        raise HTTPException(403, "登入停用時不允許（需要真實身分才能留下紀錄）")
    lv = _level(session)
    if need == "admin" and lv != "admin":
        raise HTTPException(403, "只有管理員可以改")
    if lv not in ("user", "admin"):
        raise HTTPException(403, "只能看的帳號不能做這個動作")
    return session["username"]


@router.get("/api/v2/today")
def v2_today_endpoint(scope: str = "policy", session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """scope：policy（預設）＝告警只列跟 Teams 同一個主機組政策範圍；all＝看全部。"""
    import v2_today
    out = v2_today.today(conn, scope="all" if scope == "all" else "policy")
    out["can_notify"] = (not auth_disabled(conn)) and _level(session) in ("user", "admin")
    return out


@router.get("/api/v2/local-disk")
def v2_local_disk_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """戰情室本機根目錄與資料目錄所在檔案系統的使用率（1.1 今日概況「要你處理」用；門檻在系統設定，預設 85%）。"""
    import retention
    pct = retention.get_int(conn, retention.DISK_PCT_KEY)
    rows = retention.local_disk(get_db_path().parent, pct)
    return {"alert_pct": pct, "rows": rows, "high": sum(1 for r in rows if r["state"] == "high"),
            "can_edit": (not auth_disabled(conn)) and _level(session) == "admin"}


@router.get("/api/v2/opening")
def v2_opening_endpoint(day: str = "", demo: int = 0, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """今日開盤尖峰「看全部」：那天範圍內每台 ESXi 一列（跟首頁 Top10 同一份計算）。唯讀；day 空白＝今天。
    demo=1：示範假主機（開關沒開回 404；記憶體內計算，不讀也不寫 opening 表）。"""
    import opening_peak as op
    import re as _re
    d = (day or op._now().strftime("%Y-%m-%d")).strip()
    if not _re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        raise HTTPException(400, "day 要是 YYYY-MM-DD")
    try:
        _dd = datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "day 不是有效日期")
    if demo == 1:
        import opening_demo
        if not opening_demo.enabled(conn):
            raise HTTPException(404, "開盤尖峰示範沒有開")
        if opening_demo.has_real(conn):
            raise HTTPException(404, "已有真的開盤尖峰資料，示範不再顯示")
        if _dd.year < 2000:
            raise HTTPException(400, "day 不是有效日期")
        rs = opening_demo.rows(d)
        return {"day": d, "rows": rs, "total": len(rs), "demo": True}
    rs = op.attach_contacts(conn, op.rows(conn, d))
    return {"day": d, "rows": rs, "total": len(rs)}


class OpeningDemoBody(BaseModel):
    on: bool


@router.get("/api/v2/opening/demo")
def v2_opening_demo_get_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """開盤尖峰示範開關目前狀態（誰、何時改的）。"""
    import opening_demo
    return {**opening_demo.state(conn), "can_edit": (not auth_disabled(conn)) and _level(session) == "admin"}


@router.put("/api/v2/opening/demo")
def v2_opening_demo_put_endpoint(body: OpeningDemoBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                 conn: sqlite3.Connection = Depends(get_db)):
    """開／關開盤尖峰示範（管理員）。關掉＝清除：假資料本來就只在記憶體，沒有殘留要刪。"""
    import opening_demo
    from routers.overlaps import _guard
    user = _real_user(conn, session, "admin")
    _guard(conn, request)
    r = opening_demo.save(conn, body.on, user)
    if not r["changed"]:
        return {**r["after"], "can_edit": True}
    activity.log(conn, username=user, ip=activity.client_ip(request), method="OPENINGDEMO",
                 path=f"開盤尖峰示範：{'開' if r['before']['on'] else '關'} → {'開' if body.on else '關'}", status=200, action="opening_demo")
    conn.commit()
    return {**r["after"], "can_edit": True}


@router.get("/api/v2/track")
def v2_track_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import v2_today
    return v2_today.track(conn)


class TrackAckBody(BaseModel):
    item: str
    note: str | None = None
    days: int | None = None
    mode: str | None = None          # verify（處理完，請系統再檢查；預設）／observe（延遲生效，觀察中 N 天）
    cat: str | None = None
    target: str | None = None


def _ack_guard(conn, session, request: Request) -> None:
    import auth
    from routers.overlaps import _guard
    if auth_disabled(conn):
        raise HTTPException(403, "登入停用時不能標已處理（要記是誰標的）")
    if session is None or auth.session_level(session) == "viewer":
        raise HTTPException(403, "只能看的帳號不能標已處理")
    _guard(conn, request)


@router.get("/api/v2/track/acks")
def v2_track_acks_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """目前有效的「已處理」標記（1.3 設備風險用；1.4 直接在 /api/v2/track 每列帶 acked）。"""
    import track_ack
    return {"items": track_ack.active(conn)}


@router.post("/api/v2/track/ack")
def v2_track_ack_endpoint(body: TrackAckBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                          conn: sqlite3.Connection = Depends(get_db)):
    import track_ack
    import v2_today
    _ack_guard(conn, session, request)
    # GPT 審 11-15：只能標「現在清單上真的有」的項目；類別、對象用伺服器算的，不採信前端
    cur = next((r for r in v2_today._compute(conn, v2_today._now())["rows"] if r["id"] == body.item), None)
    if cur is None:
        raise HTTPException(404, "這一項現在不在追蹤清單上（可能已經解除），重新整理後再看")
    try:
        row = track_ack.mark(conn, body.item, session["username"], body.note, body.days, cur.get("cat"), str(cur.get("target") or ""),
                             mode=body.mode or "verify")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    activity.log(conn, username=session["username"], ip=activity.client_ip(request), method="TRACKACK",
                 path=f"標已處理（{'待系統再檢查' if row['mode'] == 'verify' else '觀察中'}）：{body.item}（到 {row['until']}）", status=200, action="track_ack")
    conn.commit()
    return row


@router.post("/api/v2/track/unack")
def v2_track_unack_endpoint(body: TrackAckBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                            conn: sqlite3.Connection = Depends(get_db)):
    import track_ack
    _ack_guard(conn, session, request)
    n = track_ack.clear(conn, body.item, session["username"])
    activity.log(conn, username=session["username"], ip=activity.client_ip(request), method="TRACKACK",
                 path=f"取消已處理：{body.item}", status=200, action="track_unack")
    conn.commit()
    return {"ok": True, "cleared": n}


class TrackRecheckBody(BaseModel):
    item: str


@router.post("/api/v2/track/recheck")
def v2_track_recheck_endpoint(body: TrackRecheckBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    """現在就重算追蹤清單、判這一項（不等每小時排程）：不見了＝轉綠結案；還在＝未轉綠，回到清單。結案只能由系統判，不能人工結案。
    權限給一般帳號：只判 body.item 這一項（不動別人的標記、不寫時間軸，時間軸交給每小時排程），登入停用時 _ack_guard 擋（fail-closed）。
    有任何一類算不出來（來源異常）就不判，免得把算不出來的誤當轉綠。"""
    import track_ack
    import v2_today
    _ack_guard(conn, session, request)
    item = (body.item or "").strip()
    if not track_ack._ID_RE.match(item):
        raise HTTPException(400, "項目代號不正確")
    now = v2_today._now()
    t = v2_today._compute(conn, now)
    hold = {c["key"] for c in t["categories"] if c.get("status", "ok") != "ok"}     # 跟每小時排程（v2_today.write_snapshot）同一個定義
    if item.split(":", 1)[0] in hold:
        raise HTTPException(409, "這一類現在算不出來或沒有資料，暫時不能再檢查（避免誤判轉綠），請稍後再試")
    rows = t["rows"]
    track_ack.ensure(conn)
    rc = track_ack.recheck(conn, {r["id"] for r in rows}, now, wait=False, only=item, hold=hold)
    res = "green" if item in rc["green"] else ("still" if item in rc["still"] or any(r["id"] == item for r in rows) else "gone")
    activity.log(conn, username=session["username"], ip=activity.client_ip(request), method="TRACKACK",
                 path=f"現在再檢查：{item}（{ {'green': '已轉綠結案', 'still': '仍未轉綠', 'gone': '不在清單'}[res] }）", status=200, action="track_recheck")
    conn.commit()
    return {"item": item, "result": res}


@router.get("/api/v2/track/stats")
def v2_track_stats_endpoint(days: int = 30, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import track_follow
    try:
        return track_follow.stats(conn, days)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class TrackEscBody(BaseModel):
    enabled: bool = False
    workdays: int = 2
    supervisor: str | None = None


@router.get("/api/v2/track/escalate-settings")
def v2_track_esc_get_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import track_follow
    out = track_follow.load_settings(conn)
    out["can_edit"] = (not auth_disabled(conn)) and _level(session) == "admin"
    return out


@router.put("/api/v2/track/escalate-settings")
def v2_track_esc_put_endpoint(body: TrackEscBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    import track_follow
    from routers.overlaps import _guard
    who = _real_user(conn, session, "admin")
    _guard(conn, request)
    before = track_follow.load_settings(conn)
    try:
        track_follow.ensure(conn)
        cfg = track_follow.save_settings(conn, body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    activity.log(conn, username=who, ip=activity.client_ip(request), method="SETTINGS",
                 path=f"追蹤逾期升級設定：{json.dumps(before, ensure_ascii=False)} → {json.dumps(cfg, ensure_ascii=False)}", status=200,
                 action="track_escalate_settings")
    conn.commit()
    return cfg


@router.get("/api/v2/wug-alerts/frequent")
def wug_frequent_endpoint(days: int = 7, min: int = 5, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):  # noqa: A002
    import alert_frequent
    try:
        return alert_frequent.frequent(conn, days, min)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/v2/wug-alerts/frequent/events")
def wug_frequent_events_endpoint(key: str = "", days: int = 7, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_frequent
    try:
        return alert_frequent.events(conn, key, days)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ── R15 告警聯絡資訊 ───────────────────────────────────────────────────
class AlertContactBody(BaseModel):
    ap_team: str | None = None
    unit: str | None = None
    system_name: str | None = None
    sys_class: str | None = None
    email: str | None = None


@router.get("/api/v2/alert-contacts")
def alert_contacts_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_contact
    out = alert_contact.listing(conn)
    out["can_edit"] = (not auth_disabled(conn)) and _level(session) == "admin"
    return out


@router.put("/api/v2/alert-contacts/{api_id}")
def alert_contact_save_endpoint(api_id: str, body: AlertContactBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                conn: sqlite3.Connection = Depends(get_db)):
    import alert_contact
    from routers.overlaps import _guard
    user = _real_user(conn, session, "admin")
    _guard(conn, request)
    data = body.model_dump() if hasattr(body, "model_dump") else body.dict()
    try:
        row = alert_contact.save_override(conn, api_id, data, user)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    activity.log(conn, username=user, ip=activity.client_ip(request), method="ALERTCONTACT",
                 path=f"告警聯絡資訊：{api_id} 人工覆寫", status=200, action="alert_contact_override")
    conn.commit()
    return row


@router.post("/api/v2/alert-contacts/import")
def alert_contacts_import_endpoint(request: Request, file: UploadFile = File(...), confirm: bool = Form(False), plan_digest: str = Form(""),
                                   session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """confirm=false：只預覽（不寫）；true：整份取代匯入資料（人工覆寫不碰）。
    確認要帶預覽回的 plan_digest；有任何錯誤（can_confirm=false）或預覽過期一律 409、一筆都不動。"""
    import alert_contact
    import daily_risk
    user = _real_user(conn, session, "admin")
    name = daily_risk.clean_filename(file.filename)
    try:
        data = daily_risk.read_limited(file.file)
        if not confirm:
            out = alert_contact.plan(conn, name, data)
            out.pop("_rows", None)
            return out
        from routers.overlaps import _guard
        _guard(conn, request)
        out = alert_contact.apply(conn, name, data, user, plan_digest)
    except alert_contact.ImportBlocked as exc:
        conn.rollback()
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        conn.rollback()
        raise HTTPException(400, str(exc))
    activity.log(conn, username=user, ip=activity.client_ip(request), method="ALERTCONTACT",
                 path=f"告警聯絡資訊：匯入 {name}（{out['total']} 筆，新增 {out['new']}、修改 {out['changed']}、移除 {out['removed']}）",
                 status=200, action="alert_contact_import")
    conn.commit()
    import import_export   # 2.068.0：確認寫入成功才留原始檔（預覽不留）
    import_export.keep_original("alert_contact", name, data)
    return out


@router.post("/api/v2/alert-contacts/restore/{snapshot_id}")
def alert_contacts_restore_endpoint(snapshot_id: int, request: Request, session: sqlite3.Row = Depends(require_auth),
                                    conn: sqlite3.Connection = Depends(get_db)):
    """把匯入資料還原成某一份匯入前快照（還原前也存一份）。管理員。"""
    import alert_contact
    from routers.overlaps import _guard
    user = _real_user(conn, session, "admin")
    _guard(conn, request)
    try:
        out = alert_contact.restore(conn, snapshot_id, user)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    activity.log(conn, username=user, ip=activity.client_ip(request), method="ALERTCONTACT",
                 path=f"告警聯絡資訊：還原快照 #{snapshot_id}（{out['restored']} 筆）", status=200, action="alert_contact_restore")
    conn.commit()
    return out


# ── R16 一鍵通知 ─────────────────────────────────────────────────────
class AlertNotifyBody(BaseModel):
    resend: bool = False
    preview_hash: str = ""


@router.get("/api/v2/wug-alerts/events/{event_id}/notify")
def alert_notify_preview_endpoint(event_id: int, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_notify
    user = _real_user(conn, session, "user")
    try:
        return alert_notify.preview(conn, event_id, user)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


@router.post("/api/v2/wug-alerts/events/{event_id}/notify")
def alert_notify_send_endpoint(event_id: int, body: AlertNotifyBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                               conn: sqlite3.Connection = Depends(get_db)):
    import alert_notify
    from routers.overlaps import _guard
    user = _real_user(conn, session, "user")
    _guard(conn, request)
    try:
        out = alert_notify.send(conn, event_id, user, resend=body.resend, preview_hash=body.preview_hash)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except alert_notify.NotifyRefused as exc:
        raise HTTPException(409, str(exc))
    activity.log(conn, username=user, ip=activity.client_ip(request), method="ALERTNOTIFY",
                 path=f"告警一鍵通知：事件 #{event_id} 第 {out['seq']} 次{'（重送）' if out['is_resend'] else ''} → {out['recipient']}",
                 status=200, action="alert_notify")
    conn.commit()
    return out


@router.get("/api/v2/alert-notices")
def alert_notices_endpoint(event_id: int | None = None, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_notify
    return {"rows": alert_notify.history(conn, event_id)}


# ── 2.066.x 需要注意／例行時段 ───────────────────────────────────────────
class RoutineBody(BaseModel):
    key: str = ""
    start: str = ""
    end: str = ""
    expires_on: str | None = None
    note: str | None = None


class RoutineDecideBody(BaseModel):
    key: str = ""
    start: str = ""
    end: str = ""
    decision: str = ""


class RoutineSettingsBody(BaseModel):
    attention_min: int
    attention_open_min: int | None = None
    longterm_hours: int | None = None


def _routine_key(conn, key: str) -> str:
    """主機頁的 key（machine key／IP／主機名）→ 例行時段用的同一把鍵（alert_attention.host_key：machine key；對不到資產用 ip:<IP>）。"""
    k = (key or "").strip()
    if not k:
        raise HTTPException(400, "缺主機")
    if k.startswith(("ip:", "wug:")):
        return k
    import v2_sections
    try:
        return v2_sections.Ctx(conn, k).mkey
    except LookupError:
        raise HTTPException(404, "找不到這台主機")


def _now_local():
    import v2_today
    return v2_today._now()


@router.get("/api/v2/routine")
def routine_get_endpoint(key: str = "", session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    hk = _routine_key(conn, key)
    now = _now_local()
    ws = aa.windows(conn, hk)
    today = now.strftime("%Y-%m-%d")
    for i, w in enumerate(ws, 1):
        w["__no"] = i
        w["expired"] = bool(w["expires_on"] and w["expires_on"] < today)
    return {"host_key": hk, "windows": ws, "log": aa.window_log(conn, hk), "suggestions": aa.suggestions(conn, now, hk),
            "attention_min": aa.threshold(conn), "attention_open_min": aa.thresholds(conn)["open"],
            "longterm_hours": aa.thresholds(conn)["long_h"], "can_edit": (not auth_disabled(conn)) and _level(session) == "admin"}


@router.get("/api/v2/routine/suggestions")
def routine_suggestions_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    return {"rows": aa.suggestions(conn, _now_local()), "can_edit": (not auth_disabled(conn)) and _level(session) == "admin"}


def _routine_write(conn, request, session):
    from routers.overlaps import _guard
    user = _real_user(conn, session, "admin")
    _guard(conn, request)
    return user


@router.post("/api/v2/routine")
def routine_add_endpoint(body: RoutineBody, request: Request, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    user = _routine_write(conn, request, session)
    try:
        row = aa.add_window(conn, _routine_key(conn, body.key), body.start, body.end, body.expires_on, body.note or "", user, _now_local())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    conn.commit()
    return row


@router.put("/api/v2/routine/{window_id}")
def routine_update_endpoint(window_id: int, body: RoutineBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                            conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    user = _routine_write(conn, request, session)
    try:
        row = aa.update_window(conn, window_id, body.start, body.end, body.expires_on, body.note or "", user, _now_local())
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    conn.commit()
    return row


@router.delete("/api/v2/routine/{window_id}")
def routine_delete_endpoint(window_id: int, request: Request, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    user = _routine_write(conn, request, session)
    try:
        aa.delete_window(conn, window_id, user, _now_local())
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    conn.commit()
    return {"ok": True}


@router.post("/api/v2/routine/decide")
def routine_decide_endpoint(body: RoutineDecideBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                            conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    user = _routine_write(conn, request, session)
    try:
        out = aa.decide(conn, _routine_key(conn, body.key), body.start, body.end, body.decision, user, _now_local())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    conn.commit()
    return out


@router.get("/api/v2/routine-settings")
def routine_settings_get_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """全站「需要注意」門檻（2.084.12 三層分離 H4：⚙ 系統設定 › 通知 › 告警門檻 讀這支；原本只在主機頁例行時段裡）。"""
    import alert_attention as aa
    th = aa.thresholds(conn)
    return {"attention_min": th["min"], "attention_open_min": th["open"], "longterm_hours": th["long_h"],
            "can_edit": (not auth_disabled(conn)) and _level(session) == "admin"}


@router.put("/api/v2/routine-settings")
def routine_settings_endpoint(body: RoutineSettingsBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    import alert_attention as aa
    import daily_risk
    user = _routine_write(conn, request, session)
    th = aa.thresholds(conn)
    before = {"attention_min": th["min"], "attention_open_min": th["open"], "longterm_hours": th["long_h"]}
    try:
        th = aa.save_threshold(conn, body.attention_min, body.attention_open_min, body.longterm_hours)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    daily_risk._audit(conn, "alert_attention", "setting", aa.K_MIN, before, {"attention_min": th["min"], "attention_open_min": th["open"], "longterm_hours": th["long_h"]}, user)
    conn.commit()
    return {"attention_min": th["min"], "attention_open_min": th["open"], "longterm_hours": th["long_h"]}
