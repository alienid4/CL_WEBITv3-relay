"""2.x 新版畫面（A1 首頁、A2 病歷表）的 API（2026-10-27）。只讀；邏輯都在 v2_views.py（組裝既有計算）。"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間
from pydantic import Field

router = _RouteCollector()

__all__ = ["v2_search_endpoint", "v2_machine_endpoint", "v2_connections_endpoint", "v2_registrations_endpoint",
           "v2_history_endpoint", "v2_home_endpoint", "v2_home_week_endpoint", "v2_summary_endpoint", "v2_collect_summary_endpoint", "v2_section_endpoint",
           "v2_sections_endpoint", "v2_export_endpoint", "v2_hosts_endpoint", "v2_incident_notify_endpoint",
           "v2_incident_contacts_csv_endpoint", "v2_inv_tasks_endpoint", "v2_inv_create_endpoint", "v2_inv_result_endpoint",
           "v2_inv_diffs_endpoint", "v2_inv_status_endpoint", "v2_inv_report_endpoint", "v2_inv_report_xlsx_endpoint",
           "v2_onboard_new_devices", "v2_onboard_pending", "v2_onboard_progress", "v2_onboard_progress_drill",
           "v2_systems_endpoint", "v2_dist_endpoint", "v2_dist_drill_endpoint",
           "v2_host_monthly_endpoint", "v2_host_monthly_note_endpoint", "v2_host_monthly_nmon_endpoint",
           "v2_hosts_batch_lookup_endpoint", "v2_hosts_duplicates_endpoint",
           "v2_hosts_alive_run_endpoint", "v2_hosts_alive_runs_endpoint", "v2_hosts_alive_report_endpoint",
           "v2_hosts_release_preview_endpoint", "v2_hosts_release_endpoint", "v2_hosts_release_restore_endpoint",
           "v2_hosts_releases_endpoint"]


def _call(fn, *a, **kw):
    """所有 v2 讀取端點的共同入口：第一個參數是連線時，整個請求共用一份全機隊計算快照
    （fleet_cache.request_scope；同一頁十幾次全機隊計算只算一次，不再被收集的寫入逼得每次重算）。"""
    import fleet_cache
    try:
        if a and isinstance(a[0], sqlite3.Connection):
            with fleet_cache.request_scope(a[0]):
                return fn(*a, **kw)
        return fn(*a, **kw)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


def _call_host(fn, *a, **kw):
    """主機履歷頁端點（summary／profile／section）的入口：同 _call，外加「限時舊值」（fleet_cache.stale_ok）——
    正式機收集一直在寫庫，全機隊計算每次都重算要 6 秒。（預設關閉；開啟時由 WEBIT3_HOST_PAGE_STALE_S 決定秒數，上限 600）接受限時內算好的機隊結果，
    回應有用到時帶 fleet_as_of／fleet_age_s 明講；沒用到（照舊即時算）時回應跟 _call 完全一樣。
    任何非 GET 請求都會清空這一層（api.py 的 middleware），使用者改了東西立刻看得到。"""
    import fleet_cache
    with fleet_cache.stale_ok() as rep:
        out = _call(fn, *a, **kw)
    if rep["used"] and isinstance(out, dict):
        out = {**out, "fleet_as_of": datetime.fromtimestamp(rep["oldest_built"]).strftime("%Y-%m-%d %H:%M:%S"),
               "fleet_age_s": rep["max_age_s"]}
    return out


@router.get("/api/v2/search")
def v2_search_endpoint(q: str = "", session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """首頁搜尋框：打字就出（機器／系統分組＋最可能那一筆）。比對規則＝值班卡同一套。"""
    import v2_views
    return v2_views.search(conn, q)


@router.get("/api/v2/machine")
def v2_machine_endpoint(q: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """病歷表：q＝代號／資產序號／IP／主機名。"""
    import v2_views
    out = _call(v2_views.machine, conn, q)
    # 收集帳號名只給「一般」以上（只能看的帳號不給：跟納管清冊匯出、憑證一樣不外露帳號，審查 25）
    try:
        import auth as _auth
        if session is not None and _auth.session_level(session) == "viewer" and isinstance(out, dict) and out.get("alive"):
            out["alive"] = {**out["alive"], "account": None}
    except Exception:  # noqa: BLE001 - 判不出等級就不給帳號
        if isinstance(out, dict) and out.get("alive"):
            out["alive"] = {**out["alive"], "account": None}
    return out


@router.get("/api/v2/machine/connections")
def v2_connections_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import v2_views
    return _call(v2_views.connections, conn, key)


@router.get("/api/v2/machine/registrations")
def v2_registrations_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import v2_views
    return _call(v2_views.registrations, conn, key)


@router.get("/api/v2/machine/history")
def v2_history_endpoint(key: str, days: int = 90, session: sqlite3.Row = Depends(require_auth),
                        conn: sqlite3.Connection = Depends(get_db)):
    import v2_views
    return _call(v2_views.history, conn, key, max(1, min(days, 365)))


@router.get("/api/v2/home")
def v2_home_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """首頁：今天要處理＋實體設備／主機兩個數字。"""
    import v2_views
    return v2_views.home(conn)


@router.get("/api/v2/home/week")
def v2_home_week_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """1.1「本週異動」：最近 7 天每天的每日異動筆數（1.2 同一份計算）。唯讀。"""
    import v2_views
    return v2_views.week_changes(conn)


@router.get("/api/v2/machine/summary")
def v2_summary_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """病歷表下方五組頁簽＋重建用資料：每一段的筆數或「不知道（原因）」。"""
    import v2_sections
    return _call_host(v2_sections.summary, conn, key)


@router.get("/api/v2/machine/profile")
def v2_profile_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """概要頁補充（2.060.x，舊 1.x 資產頁的落差）：CIA 登記卡、體檢、EOS 徽章、RVTools 證人、待 CIA 異動、分類。唯讀。"""
    import v2_sections
    return _call_host(v2_sections.profile, conn, key)


@router.get("/api/v2/machine/san-path")
def v2_san_path_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """主機履歷「SAN 路徑」（G5）：每張 HBA 從主機到儲存的每一段（有／缺什麼＋怎麼補＋項次）、每顆 SAN hdisk 對到哪顆 vdisk。唯讀。"""
    import v2_sections
    return _call_host(v2_sections.san_path, conn, key)


@router.get("/api/v2/san-impact/devices")
def v2_san_impact_devices_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """G7：可以模擬的設備（SAN 交換器、VIOS、儲存節點、整台儲存）＋每台掛幾台 AIX。唯讀。"""
    import san_impact
    invd = san_impact.inventory(conn)
    return {"devices": san_impact.devices(invd), "aix_total": invd["aix_total"], "scope_note": san_impact.SCOPE_NOTE,
            "oldest": invd["oldest"], "ms": invd["ms"]}


@router.get("/api/v2/san-impact")
def v2_san_impact_endpoint(device: list[str] = Query(default=[]), session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    """G7：模擬 device（可多個，同時壞）→ 每台 AIX 中斷／降級／資料不足／不受影響＋業務系統。唯讀。"""
    import san_impact
    if not device:
        raise HTTPException(400, "請選要模擬的設備")
    return san_impact.simulate(san_impact.inventory(conn), device[:10])


class SanStaleBody(BaseModel):
    online: int = Field(ge=1, le=3650)
    offline: int = Field(ge=1, le=3650)


@router.get("/api/v2/san-impact/settings")
def v2_san_stale_settings_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """G9 資料過舊門檻（天）：線上收集／離線匯入。讀：登入即可。"""
    import san_path
    return {"settings": san_path.stale_days(conn), "defaults": {k: v[1] for k, v in san_path.STALE_KEYS.items()},
            "can_edit": bool(_can_edit_nav(session, conn))}


@router.put("/api/v2/san-impact/settings")
def v2_san_stale_settings_save(body: SanStaleBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                               conn: sqlite3.Connection = Depends(get_db)):
    """存門檻（管理員）；操作紀錄跟設定同一個交易，寫改前→改後。"""
    import san_path
    from routers.overlaps import _actor
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以修改")
    before = san_path.stale_days(conn)
    after = {"online": body.online, "offline": body.offline}
    try:
        for k, (key, _d) in san_path.STALE_KEYS.items():
            conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                         (key, str(after[k])))
        activity.log(conn, username=_actor(session, request), ip=activity.client_ip(request), method="PUT", status=200,
                     action="san_stale_settings", commit=False,
                     path=f"SAN 資料過舊門檻：線上 {before['online']}→{after['online']} 天、離線 {before['offline']}→{after['offline']} 天")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"settings": san_path.stale_days(conn)}


class HaPairBody(BaseModel):
    api_id: str = Field(min_length=1, max_length=100)
    key_a: str = Field(min_length=1, max_length=300)
    key_b: str = Field(min_length=1, max_length=300)
    role_a: str = Field(max_length=10)
    role_b: str = Field(max_length=10)
    note: str | None = Field(default=None, max_length=300)


def _ha_shared(conn, items: list[dict], hosts: dict) -> dict:
    """只對有登記 HA 對的主機算 SAN 活路徑用到哪些儲存與 Fabric（不跑整庫；審查 7）。
    兩台共用同一台儲存／同一個 Fabric＝那個壞了兩台一起倒，HA 擋不住（檢核 11）。"""
    import san_impact
    import san_path
    keys = {k for p in items for k in (p.get("cur_a"), p.get("cur_b")) if k}
    src = san_path.MemSource(conn)
    names = {"names": san_impact._names(conn)}
    out = {}
    for k in keys:
        st, fb = set(), set()
        for serial in sorted(hosts[k]["serials"]):
            for d in san_path.build(conn, serial, src)["hdisks"]:
                for p in d["paths"]:
                    if not p.get("alive"):
                        continue
                    L = p.get("layers") or {}
                    if L.get("storage") and L["storage"] != "-":
                        st.add(san_impact.label(names, L["storage"]))
                    if L.get("fabric") is not None:
                        fb.add(f"Fabric {L['fabric']}")
        out[k] = (st, fb)
    return out


@router.get("/api/v2/ha-pairs")
def v2_ha_pairs_endpoint(api_id: str = "", session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """G8 HA 對清單（可只看一個業務系統）＋該系統可選的現役 AIX。讀：登入即可。"""
    import ha_pair
    import san_impact
    hosts = san_impact._hosts(conn)
    items = ha_pair.resolve(conn, ha_pair.list_pairs(conn, api_id or None), hosts)
    shared_err, st = "", {}
    if items:
        try:
            st = _ha_shared(conn, items, hosts)
        except Exception as exc:  # noqa: BLE001 - 共用判斷失敗不擋清單：標「判不出」並把原因帶給畫面
            shared_err = f"共用儲存判斷失敗：{exc}"
    for p in items:
        a, b = st.get(p.get("cur_a")), st.get(p.get("cur_b"))
        p["shared"] = None if a is None or b is None else sorted(a[0] & b[0]) + sorted(a[1] & b[1])
        p["kind"] = ha_pair._pair_kind(p)
    cand = [{"key": k, "hostname": h["hostname"], "ip": h["ip"], "api_ids": sorted(h["api_ids"])}
            for k, h in hosts.items() if not api_id or api_id in h["api_ids"]]
    return {"items": items, "hosts": sorted(cand, key=lambda x: x["hostname"] or ""), "roles": list(ha_pair.ROLES),
            "shared_err": shared_err, "can_edit": bool(_can_edit_nav(session, conn))}


def _ha_write(fn, request, session, conn):
    import ha_pair
    from routers.overlaps import _actor, _guard
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以修改")
    _guard(conn, request)          # 登入停用時要管理密碼（428），跟其他管理員寫入一致（審查 6）
    try:
        return fn(ha_pair, _actor(session, request), activity.client_ip(request))
    except ha_pair.PairError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/v2/ha-pairs")
def v2_ha_pair_add(body: HaPairBody, request: Request, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    return _ha_write(lambda m, who, ip: m.save(conn, body.model_dump(), who, ip), request, session, conn)


@router.put("/api/v2/ha-pairs/{pair_id}")
def v2_ha_pair_edit(pair_id: int, body: HaPairBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                    conn: sqlite3.Connection = Depends(get_db)):
    return _ha_write(lambda m, who, ip: m.save(conn, body.model_dump(), who, ip, pair_id), request, session, conn)


@router.delete("/api/v2/ha-pairs/{pair_id}")
def v2_ha_pair_close(pair_id: int, request: Request, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    return _ha_write(lambda m, who, ip: m.close(conn, pair_id, who, ip), request, session, conn)


@router.get("/api/v2/ha-pairs/audit")
def v2_ha_pair_audit(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """HA 對異動紀錄（改前改後全文）：管理員。"""
    import ha_pair
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以看")
    return {"items": ha_pair.audit_log(conn)}


class SanExcBody(BaseModel):
    machine_key: str | None = Field(default=None, max_length=300)
    device_key: str | None = Field(default=None, max_length=300)
    kind: str = Field(max_length=20)
    ticket: str | None = Field(default=None, max_length=100)
    basis: str = Field(max_length=200)
    until: str = Field(max_length=10)
    reason: str = Field(max_length=500)


class SanExcClose(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


def _exc_write(fn, request, session, conn):
    import san_exception
    from routers.overlaps import _actor, _guard
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以列例外")
    _guard(conn, request)
    try:
        return fn(san_exception, _actor(session, request), activity.client_ip(request))
    except san_exception.ExcError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/v2/san-exceptions")
def v2_san_exc_add(body: SanExcBody, request: Request, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """G9-R13 列例外：只能對現在清單上真的有的單點（管理員；稽核同交易）。"""
    import san_impact
    return _exc_write(lambda m, who, ip: m.add(conn, body.model_dump(), san_impact.inventory(conn), who, ip), request, session, conn)


@router.put("/api/v2/san-exceptions/{exc_id}")
def v2_san_exc_edit(exc_id: int, body: SanExcBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                    conn: sqlite3.Connection = Depends(get_db)):
    return _exc_write(lambda m, who, ip: m.edit(conn, exc_id, body.model_dump(), who, ip), request, session, conn)


@router.post("/api/v2/san-exceptions/{exc_id}/close")
def v2_san_exc_close(exc_id: int, body: SanExcClose, request: Request, session: sqlite3.Row = Depends(require_auth),
                     conn: sqlite3.Connection = Depends(get_db)):
    return _exc_write(lambda m, who, ip: m.close(conn, exc_id, body.reason or "", who, ip), request, session, conn)


@router.get("/api/v2/san-exceptions/audit")
def v2_san_exc_audit(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """例外異動紀錄（改前改後全文）：管理員。"""
    import san_exception
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以看")
    return {"items": san_exception.audit_log(conn)}


@router.get("/api/v2/san-impact/spof")
def v2_san_impact_spof_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """G7：現況 SAN 單點清單＋R14 三個數字（核心系統零單點達成率、高風險單點數、覆蓋率）。唯讀。"""
    import san_impact
    return san_impact.spof(san_impact.inventory(conn))


@router.get("/api/v2/machine/hw-overview")
def v2_hw_overview_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """主機履歷「硬體與位置 › 總覽」：身分與分類、規格與健康（網卡／HBA／電源摘要）、硬體生命週期。唯讀。"""
    import v2_sections
    return _call_host(v2_sections.hw_overview, conn, key)


@router.get("/api/v2/machine/same-value")
def v2_same_value_endpoint(field: str, value: str, limit: int = 50, session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    """CIA 登記卡的值下鑽：同欄位同值的登記（白名單欄位）。limit 預設 50、最多 2000（「匯出全部」用）。唯讀。"""
    import v2_sections
    return _call(v2_sections.same_value, conn, field, value, limit)


@router.get("/api/v2/machine/collect-summary")
def v2_collect_summary_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """收集摘要：每一類收集最後成功時間、距今天數、是否過期（門檻 app_settings.collect_stale_days，預設 8 天）。唯讀。"""
    import v2_collect_summary
    return _call(v2_collect_summary.summary, conn, key)


@router.get("/api/v2/machine/section")
def v2_section_endpoint(key: str, name: str, session: sqlite3.Row = Depends(require_auth),
                        conn: sqlite3.Connection = Depends(get_db)):
    """一段的資料（點了才載）。資料來源＝舊資產頁同一支計算。"""
    import v2_sections
    return _call_host(v2_sections.section, conn, key, name)


@router.get("/api/v2/machine/sections")
def v2_sections_endpoint(key: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """完整病歷（全部展開）：每一段一次給齊。"""
    import v2_sections
    return {"sections": _call(v2_sections.all_sections, conn, key)}


@router.get("/api/v2/machine/export.xlsx")
def v2_export_endpoint(key: str, only: str | None = None, session: sqlite3.Row = Depends(require_auth),
                       conn: sqlite3.Connection = Depends(get_db)):
    """匯出完整病歷（一段一張工作表）；only=rebuild 只匯重建用資料。"""
    import v2_sections
    from urllib.parse import quote
    buf, fname = _call(v2_sections.export_xlsx, conn, key, only or None)
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


@router.get("/api/v2/hosts")
def v2_hosts_endpoint(tab: str = "all", per_record: bool = False, q: str | None = None, page: int = 1, size: int = 100,
                      sort: str = "no", desc: bool = False,
                      os_source: str | None = None, os_class: str | None = None,
                      sites: str | None = None, envs: str | None = None, multi: bool = False, detail: bool = False,
                      session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """2.1 主機查詢：頁籤筆數＋目前頁籤這一頁的列（一台一列；per_record＝顯示每筆登記）。
    伺服器端分頁排序（size=0＝全部，匯出用）。sites／envs＝機房／環境複選（逗號分隔），multi＝只看多筆登記（N13）；
    detail＝每列附舊 /hosts 13 欄匯出要的欄（機房、環境、虛實、OS、系統數、VIP、服務、帳號、AP ID、多重登記）。"""
    import v2_hosts
    return _call(v2_hosts.listing, conn, tab, per_record, q, page, max(0, min(size, 100000)), sort, desc,
                 os_source, os_class, sites, envs, multi, detail)


class HostsBatchLookupBody(BaseModel):
    terms: list[str] = Field(max_length=5000)      # 先在解析層擋過大的請求（後端 _check_limits 仍會逐項檢查）
    partial: bool = False       # True＝也做部分字串比對（結果標「部分命中」）；預設精確


@router.post("/api/v2/hosts/batch-lookup")
def v2_hosts_batch_lookup_endpoint(body: HostsBatchLookupBody, session: sqlite3.Row = Depends(require_auth),
                                   conn: sqlite3.Connection = Depends(get_db)):
    """2.1 貼多筆批次查詢（唯讀；用 POST 只因為輸入很長，VIEWER_WRITE 登記）。查無的每一筆都回一列。"""
    import host_lookup
    return _call(host_lookup.batch, conn, body.terms, body.partial)


@router.get("/api/v2/hosts/duplicates")
def v2_hosts_duplicates_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """2.1 重複登記唯讀清單（分組＝machine_key 同一把尺；不含釋放／刪除）。"""
    import host_lookup
    return host_lookup.duplicates(conn)


class HostsAliveBody(BaseModel):
    serials: list[str] = Field(max_length=5000)      # 解析層先擋過大的請求；實際上限 v2_alive.MAX_SERIALS 在下面給清楚的訊息


@router.post("/api/v2/hosts/alive-check", dependencies=[Depends(__import__("quiet_deps").gate("manual_diag"))])
def v2_hosts_alive_run_endpoint(body: HostsAliveBody, session: sqlite3.Row = Depends(require_auth),
                                conn: sqlite3.Connection = Depends(get_db)):
    """2.1 批次偵測存活：只收資產序號；伺服器端只認現役已登記的主機、排除 VMware 設備（ESXi／vCenter）。
    只做連線嘗試，不登入、不送指令。盤中靜默窗內要先確認（manual_diag：沒帶 confirm_in_window 回 409）。"""
    import v2_alive
    if not body.serials:
        raise HTTPException(400, "沒有選任何主機")
    if len(body.serials) > v2_alive.MAX_SERIALS:
        raise HTTPException(400, f"一次最多偵測 {v2_alive.MAX_SERIALS} 台，這次選了 {len(body.serials)} 台——請分批")
    try:
        return _call(v2_alive.run, conn, body.serials, session["username"] if session else None)
    except v2_alive.Busy as exc:
        raise HTTPException(409, str(exc))


@router.get("/api/v2/hosts/alive-runs")
def v2_hosts_alive_runs_endpoint(limit: int = 20, session: sqlite3.Row = Depends(require_auth),
                                 conn: sqlite3.Connection = Depends(get_db)):
    """2.1 偵測報告清單（最近 N 份，唯讀）。"""
    import v2_alive
    return {"items": v2_alive.list_reports(conn, limit)}


@router.get("/api/v2/hosts/alive-runs/{run_id}")
def v2_hosts_alive_report_endpoint(run_id: int, session: sqlite3.Row = Depends(require_auth),
                                   conn: sqlite3.Connection = Depends(get_db)):
    """2.1 單份偵測報告（含已排除、略過；唯讀）。"""
    import v2_alive
    rep = v2_alive.get_report(conn, run_id)
    if rep is None:
        raise HTTPException(404, "查無這份偵測報告")
    return rep


class HostsReleaseBody(BaseModel):
    key: str                        # 重複組的 machine_key（後端用它重算現在的成員）
    release_serials: list[str] = Field(max_length=200)
    confirm: str | None = None      # 輸入「釋放」或要釋放的序號
    fingerprint: str | None = None  # 預覽回傳的指紋；預覽之後資料有變就拒絕


class HostsRestoreBody(BaseModel):
    audit_id: int


@router.post("/api/v2/hosts/duplicates/release-preview")
def v2_hosts_release_preview_endpoint(body: HostsReleaseBody, session: sqlite3.Row = Depends(require_auth),
                                      conn: sqlite3.Connection = Depends(get_db)):
    """重複登記「釋放序號」預覽（只讀；管理員限定，登入停用時拒絕）：將刪哪些序號、各表筆數、哪些來自 CIA。"""
    import host_release
    try:
        host_release.gate(conn, session)
        return host_release.preview(conn, body.key, body.release_serials)
    except host_release.ReleaseError as exc:
        raise HTTPException(exc.status, exc.message)


@router.post("/api/v2/hosts/duplicates/release")
def v2_hosts_release_endpoint(body: HostsReleaseBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    """重複登記「釋放序號」（硬刪除，D4）：管理員限定；快照＋刪除＋稽核同一交易，失敗全回滾；可還原。"""
    import host_release
    try:
        actor = host_release.gate(conn, session)
        return host_release.release(conn, body.key, body.release_serials, actor=actor, confirm=body.confirm,
                                    fingerprint=body.fingerprint, client_ip=activity.client_ip(request))
    except host_release.ReleaseError as exc:
        raise HTTPException(exc.status, exc.message)


@router.post("/api/v2/hosts/duplicates/restore")
def v2_hosts_release_restore_endpoint(body: HostsRestoreBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                      conn: sqlite3.Connection = Depends(get_db)):
    """把一筆釋放紀錄的快照寫回（管理員限定）；序號已被占用或與現有資料衝突就拒絕，整筆不動。"""
    import host_release
    try:
        actor = host_release.gate(conn, session)
        return host_release.restore(conn, body.audit_id, actor=actor, client_ip=activity.client_ip(request))
    except host_release.ReleaseError as exc:
        raise HTTPException(exc.status, exc.message)


@router.get("/api/v2/hosts/duplicates/releases")
def v2_hosts_releases_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """釋放紀錄（含可還原與否）。管理員限定（access_policy ADMIN_READ_EXACT）。"""
    import host_release
    return host_release.list_releases(conn)


@router.get("/api/v2/incident/{eid}/notify")
def v2_incident_notify_endpoint(eid: int, session: sqlite3.Row = Depends(require_auth),
                                conn: sqlite3.Connection = Depends(get_db)):
    """4.1 單一事件「通報聯絡」：聯絡名單＋通知信草稿（只產生文字，系統不寄信）。"""
    import v2_incident
    return _call(v2_incident.notify, conn, eid)


@router.get("/api/v2/incident/{eid}/contacts.csv")
def v2_incident_contacts_csv_endpoint(eid: int, session: sqlite3.Row = Depends(require_auth),
                                      conn: sqlite3.Connection = Depends(get_db)):
    import v2_incident
    from urllib.parse import quote
    from fastapi.responses import Response
    text = _call(v2_incident.contacts_csv, conn, eid)
    return Response(text.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'事件{eid}_聯絡名單.csv')}"})


# ===== 7 盤點作業（四種盤點共用一條流程，inventory_flow.py）=====

class InvCreateBody(BaseModel):
    title: str | None = None
    room: str | None = None
    racks: list[dict] | None = None


class InvStatusBody(BaseModel):
    diff_key: str
    status: str
    reason: str | None = None


def _kind(kind: str) -> str:
    import inventory_flow
    if kind not in inventory_flow.KINDS:
        raise HTTPException(404, f"不認得的盤點：{kind}")
    return kind


@router.get("/api/v2/onboard/new-devices")
def v2_onboard_new_devices(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """6.1 新設備上線：逐台 5 步（CIA 登記 → 上架 → 網路偵測 → 納管 → 上線檢查）。唯讀。"""
    import v2_onboard
    return v2_onboard.new_devices(conn)


@router.get("/api/v2/onboard/pending")
def v2_onboard_pending(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """6.1 待納管（計算在 v2_onboard.pending，verify_numbers 用同一支）：可處理路線（SSH／WinRM／Agent）且還沒收到資料的列；
    U95（2.117.0）起 OpenShift 節點另歸「OCP 收集」、不給納管。唯讀。
    U109：包在請求範圍裡（同 _call，但不改錯誤碼）——同一請求的重複全機隊計算（業務系統對照表等）只算一次。"""
    import fleet_cache
    import v2_onboard
    with fleet_cache.request_scope(conn):
        return raw_mask.guard(conn, v2_onboard.pending(conn), "results.message", "results.win.last_message", "results.ocp.message", "not_actionable_rows.message")


@router.get("/api/v2/onboard/onboarded-count")
def v2_onboard_onboarded_count(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """6.1 頁首「已納管 N」：只算這個數字（跟「已納管」頁籤列數同一套判定），不為它算整個頁籤。唯讀。"""
    import fleet_cache
    import v2_hosts
    with fleet_cache.request_scope(conn):
        return {"total": v2_hosts.onboarded_count(conn)}


class OnboardReleaseBody(BaseModel):
    ip: str
    username: str


@router.get("/api/v2/onboard/lists")
def v2_onboard_lists(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """6.1「清單」分頁：防火牆待開清單（依網段）與找負責人清單。不含任何訊息原文與密碼。唯讀。"""
    import fleet_cache
    import onboard_lists

    with fleet_cache.request_scope(conn):
        network, owner = onboard_lists.network_rows(conn), onboard_lists.owner_rows(conn)
    if not _can_edit_nav(session, conn):        # 登入帳號跟稽核的 login_user 同一類：只回給管理員
        for r in owner:
            r["username"] = "（管理員可見）"
    return {"network": network, "owner": owner}


@router.get("/api/v2/onboard/lists/{kind}/export")
def v2_onboard_list_export(kind: str, request: Request, session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    """三份清單匯出 Excel（限管理員；留操作紀錄）。"""
    import io
    from datetime import datetime
    from urllib.parse import quote

    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook

    import activity
    import export_safe
    import onboard_lists

    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以匯出")
    if kind not in onboard_lists.HEADERS:
        raise HTTPException(404, "沒有這份清單")
    rows = onboard_lists.rows_of(conn, kind)
    wb = Workbook()
    ws = wb.active
    ws.title = onboard_lists.TITLES[kind]
    cols = onboard_lists.HEADERS[kind]
    ws.append([label for _k, label in cols])
    for r in rows:
        ws.append(["" if r.get(k) is None else r.get(k) for k, _label in cols])
    export_safe.neutralize_workbook(wb)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    activity.log(conn, username=session["username"] if session else None, ip=activity.client_ip(request),
                 method="GET", path=f"/api/v2/onboard/lists/{kind}/export?rows={len(rows)}", status=200, action="export")
    fname = f"{onboard_lists.TITLES[kind]}_{datetime.now():%Y-%m-%d}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


@router.post("/api/v2/onboard/lists/owner/release")
def v2_onboard_release(body: OnboardReleaseBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                       conn: sqlite3.Connection = Depends(get_db)):
    """管理員確認密碼沒問題，解除「同一組密碼不再試」。留操作紀錄。"""
    import activity
    import onboard_pwguard

    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以解除")
    n = onboard_pwguard.release(conn, body.ip.strip(), body.username.strip(), session["username"] if session else "（登入停用）")
    activity.log(conn, username=session["username"] if session else None, ip=activity.client_ip(request),
                 method="POST", path=f"/api/v2/onboard/lists/owner/release?ip={body.ip.strip()}", status=200)
    return {"released": n}


class OnboardHostInfoBody(BaseModel):
    ips: list[str] = Field(max_length=20000)


@router.post("/api/v2/onboard/host-info")
def v2_onboard_host_info(body: OnboardHostInfoBody, session: sqlite3.Row = Depends(require_auth),
                         conn: sqlite3.Connection = Depends(get_db)):
    """N18／N19：6.1 已納管每列的業務系統、等級 L1～L3、納管時間與納管人。唯讀（POST 只是因為 IP 清單長）。"""
    import v2_onboard
    return v2_onboard.host_info(conn, body.ips)


@router.get("/api/v2/brief")
def v2_brief_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """0 長官總覽（WR-N2／N3）：燈號＋要你決定＋本季立即處理／本年規劃。唯讀；口徑全部呼叫既有計算。"""
    import brief
    return brief.build(conn)


@router.get("/api/v2/onboard/progress")
def v2_onboard_progress(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """6.1 納管進度：納管覆蓋率（依作業系統大類，對目標百分比）＋連線涵蓋率。唯讀。"""
    import v2_onboard
    return v2_onboard.progress(conn)


@router.get("/api/v2/onboard/progress/drill")
def v2_onboard_progress_drill(family: str, kind: str, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    import v2_onboard
    return _call(v2_onboard.drill, conn, family, kind)


@router.get("/api/v2/systems")
def v2_systems_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """3.1 業務系統清單（台數＝系統履歷同一套）。唯讀。"""
    import v2_systems
    return v2_systems.listing(conn)


@router.get("/api/v2/dist")
def v2_dist_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """10.2 分布統計：只放台數（所在地／作業系統／環境別＝2.1 同一份；業務系統排行＝3.1 同一份）。唯讀。"""
    import v2_dist
    return v2_dist.summary(conn)


@router.get("/api/v2/dist/drill")
def v2_dist_drill_endpoint(dim: str, value: str, kind: str = "all", env: str | None = None,
                           session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """env：機房×環境的格子（dim＝site 時再限環境別）。"""
    import v2_dist
    return _call(v2_dist.drill, conn, dim, value, kind, env=env)


@router.get("/api/v2/dist/lookup")
def v2_dist_lookup_endpoint(q: str = "", session: sqlite3.Row = Depends(require_auth),
                            conn: sqlite3.Connection = Depends(get_db)):
    """10.2 快速查詢：打主機名／IP／序號／業務系統，看它落在各維度哪一格。唯讀。"""
    import v2_dist
    return v2_dist.lookup(conn, q)


@router.get("/api/v2/inv/{kind}/tasks")
def v2_inv_tasks_endpoint(kind: str, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import inventory_flow
    return {"items": inventory_flow.list_tasks(conn, _kind(kind)), "kind_label": inventory_flow.KINDS[kind],
            "can_edit": _can_edit_nav(session, conn), "data_time": inventory_flow.data_time(conn, kind)}


@router.post("/api/v2/inv/{kind}/tasks")
def v2_inv_create_endpoint(kind: str, body: InvCreateBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    """建立盤點任務。機櫃＝開始盤點（凍結機櫃帳）；帳號／軟體／服務＝凍結當下已收集的結果。限管理員＋寫入守門。"""
    import inventory_flow
    from routers.rackaudit import _writer
    by = _writer(session, conn, request)
    if _kind(kind) == "rack":
        import rack_inventory
        return _call(rack_inventory.start_audit, conn, body.room, body.racks, by, body.title)
    return _call(inventory_flow.create_task, conn, kind, by, body.title)


@router.get("/api/v2/inv/{kind}/tasks/{tid}/result")
def v2_inv_result_endpoint(kind: str, tid: int, host: str | None = None, q: str | None = None,
                           session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import inventory_flow
    return _call(inventory_flow.result, conn, _kind(kind), tid, host, q)


@router.get("/api/v2/inv/{kind}/tasks/{tid}/diffs")
def v2_inv_diffs_endpoint(kind: str, tid: int, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import inventory_flow
    return {**_call(inventory_flow.diffs, conn, _kind(kind), tid), "can_edit": _can_edit_nav(session, conn)}


@router.post("/api/v2/inv/{kind}/tasks/{tid}/diffs/status")
def v2_inv_status_endpoint(kind: str, tid: int, body: InvStatusBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    import inventory_flow
    from routers.rackaudit import _writer
    by = _writer(session, conn, request)
    return _call(inventory_flow.set_status, conn, _kind(kind), tid, body.diff_key, body.status, body.reason, by)


@router.get("/api/v2/inv/{kind}/tasks/{tid}/report")
def v2_inv_report_endpoint(kind: str, tid: int, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import inventory_flow
    return _call(inventory_flow.report, conn, _kind(kind), tid)


@router.get("/api/v2/inv/{kind}/tasks/{tid}/report.xlsx")
def v2_inv_report_xlsx_endpoint(kind: str, tid: int, session: sqlite3.Row = Depends(require_auth),
                                conn: sqlite3.Connection = Depends(get_db)):
    import inventory_flow
    from urllib.parse import quote
    buf, fname = _call(inventory_flow.report_xlsx, conn, _kind(kind), tid)
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


# ===== 10.1 主機組月報（2.007.13）=====
class HostMonthlyNoteBody(BaseModel):
    month: str
    data: dict


@router.get("/api/v2/host-monthly")
def v2_host_monthly_endpoint(month: str | None = None, session: sqlite3.Row = Depends(require_auth),
                             conn: sqlite3.Connection = Depends(get_db)):
    """主機組月報：生命週期、規模、事件、NMON 效能（自動算）＋管理判斷（人填）。"""
    import host_monthly
    return host_monthly.report(conn, month)


@router.put("/api/v2/host-monthly/note")
def v2_host_monthly_note_endpoint(body: HostMonthlyNoteBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                  conn: sqlite3.Connection = Depends(get_db)):
    """存當月的管理判斷（風險追蹤、未來 3–6 個月、關注事項、整體判定）。"""
    import host_monthly
    from routers.overlaps import _actor, _guard
    _guard(conn, request)
    try:
        return host_monthly.save_note(conn, body.month, body.data, _actor(session, request))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/v2/nmon/hosts")
def v2_nmon_hosts_endpoint(month: str | None = None, session: sqlite3.Row = Depends(require_auth),
                           conn: sqlite3.Connection = Depends(get_db)):
    """有逐分鐘資料的主機（10.1 效能圖表的主機清單）。"""
    import nmon_series
    return {"hosts": nmon_series.hosts(conn, month), "months": nmon_series.months(conn),
            "files": nmon_series.files(conn, month), "thresholds": nmon_series.THRESHOLDS}


@router.get("/api/v2/nmon/series")
def v2_nmon_series_endpoint(host: str, month: str, grain: str = "hour", day: str | None = None, keys: str | None = None,
                            session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """畫圖資料。grain：day／hour／raw（raw 要帶 day）。每點 [時間, 平均, 尖峰, 尖峰時間]。"""
    import nmon_series
    try:
        return nmon_series.series(conn, host, month, grain, day, [k for k in (keys or "").split(",") if k] or None)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/v2/nmon/summary")
def v2_nmon_summary_endpoint(host: str, month: str, session: sqlite3.Row = Depends(require_auth),
                             conn: sqlite3.Connection = Depends(get_db)):
    """每個指標的平均／尖峰（含時間）／超過門檻次數與時段；沒收集的指標不出現。"""
    import nmon_series
    return nmon_series.summary(conn, host, month)


@router.get("/api/v2/nmon/top")
def v2_nmon_top_endpoint(host: str, ts: str, session: sqlite3.Row = Depends(require_auth),
                         conn: sqlite3.Connection = Depends(get_db)):
    """某個時間點最吃 CPU 的程式（取最接近的 TOP 快照；有收才有）。"""
    import nmon_series
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", ts or ""):
        raise HTTPException(400, "ts 格式要是 YYYY-MM-DD HH:MM:SS")
    return nmon_series.top_at(conn, host, ts)


@router.get("/api/v2/nmon/raw")
def v2_nmon_raw_endpoint(host: str, filename: str, session: sqlite3.Row = Depends(require_auth),
                         conn: sqlite3.Connection = Depends(get_db)):
    """下載原始 NMON 檔（只有管理員；檔案存在資料庫旁的 nmon_raw/，不接受路徑跳脫）。"""
    import nmon_series
    from fastapi.responses import FileResponse
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以下載原始 NMON 檔")
    p = nmon_series.raw_file(conn, host, filename)
    if p is None:
        raise HTTPException(404, "沒有這個原始檔（上傳時間早於 2.007.19，或已被清掉）")
    return FileResponse(str(p), filename=filename)


@router.post("/api/v2/host-monthly/nmon")
def v2_host_monthly_nmon_endpoint(request: Request, file: UploadFile = File(...),
                                  session: sqlite3.Row = Depends(require_auth),
                                  conn: sqlite3.Connection = Depends(get_db)):
    """上傳一個 NMON 檔（一台一段時間）；同一台同一時間點再傳一次＝覆蓋。"""
    import host_monthly
    from routers.overlaps import _actor, _guard
    _guard(conn, request)
    data = file.file.read(50 * 1024 * 1024 + 1)         # 同步函式＋限量讀：解壓與解析是純 Python 的 CPU 工作，不能占住事件迴圈
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(400, "檔案超過 50 MB")
    try:
        return host_monthly.import_nmon(conn, data, file.filename or "upload.nmon", _actor(session, request))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ===== 單機維運記錄本（ACT-01/05/02，2.041.38）：邏輯都在 host_ops.py =====
__all__ += ["v2_ops_endpoint", "v2_ops_md_endpoint", "v2_ops_note_add_endpoint", "v2_ops_note_correct_endpoint",
            "v2_ops_note_void_endpoint", "v2_ops_note_audit_endpoint"]

_OPS_OP_LABEL = {"create": "新增", "correct": "更正", "void": "作廢"}


def _ops_call(fn, *a, **kw):
    """host_ops 的呼叫：資料庫被別的寫入佔住（database is locked）時回 503 請重試，不要 500。"""
    try:
        return _call(fn, *a, **kw)
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            raise HTTPException(503, "資料庫忙碌中（database is locked），請稍後重試", headers={"Retry-After": "3"}) from exc
        raise


class OpsNoteBody(BaseModel):
    key: str
    event_id: str
    kind: str
    text: str
    client_key: str | None = None      # client 端冪等鍵：同一請求重送只新增一次


class OpsCorrectBody(BaseModel):
    key: str
    text: str
    reason: str | None = None


class OpsVoidBody(BaseModel):
    key: str
    reason: str


def _ops_hook(request, session):
    """處理紀錄的稽核（activity_log）與資料同一個交易：稽核寫失敗＝整筆回滾。只寫做了什麼，不寫處理內容。"""
    from routers.overlaps import _actor
    uname, ip = _actor(session, request), activity.client_ip(request)

    def hook(c, info):
        activity.log(c, username=uname, ip=ip, method="OPS", status=200, action="host_ops_" + info["op"], commit=False,
                     path=f"主機維運記錄：{_OPS_OP_LABEL[info['op']]}（{info['kind']}）{info['event_id']}"[:280])
    return hook


@router.get("/api/v2/machine/ops")
def v2_ops_endpoint(key: str, period: str = "30d", session: sqlite3.Row = Depends(require_auth),
                    conn: sqlite3.Connection = Depends(get_db)):
    """主機履歷「事件與維運紀錄」：期間內的事件（多來源並列）、計次、處理紀錄、來源涵蓋、待核、未來 30 天已知排程。只讀。"""
    import host_ops
    full = auth.level_rank(auth.session_level(session)) >= auth.level_rank("user")      # 只能看的帳號：只給現行有效版處理紀錄
    return _ops_call(host_ops.build, conn, key, period, full_history=full)


@router.get("/api/v2/machine/ops.md")
def v2_ops_md_endpoint(key: str, period: str = "30d", batch: str | None = None, session: sqlite3.Row = Depends(require_auth),
                       conn: sqlite3.Connection = Depends(get_db)):
    """單機維運記錄 MD（按需產生，不落檔；與畫面同範圍同批次；公司內部版，不含密碼／金鑰／token／Webhook；不接模型）。"""
    import host_ops
    from urllib.parse import quote
    from fastapi.responses import Response
    text, d = _ops_call(host_ops.md, conn, key, period, None, batch)
    fname = f"單機維運記錄_{d['machine']['name']}_{d['window']['label']}_{d['batch']}.md"
    return Response(text.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


@router.post("/api/v2/machine/ops/notes")
def v2_ops_note_add_endpoint(body: OpsNoteBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                             conn: sqlite3.Connection = Depends(get_db)):
    """新增處理措施／已確認根因／改善結果（掛在某個事件上；原始告警不動）。一般帳號以上。"""
    import host_ops
    from routers.overlaps import _actor, _guard
    _guard(conn, request)
    return _ops_call(host_ops.add_note, conn, body.key, body.event_id, body.kind, body.text, _actor(session, request),
                 audit_hook=_ops_hook(request, session), client_key=body.client_key)


@router.post("/api/v2/machine/ops/notes/{note_id}/correct")
def v2_ops_note_correct_endpoint(note_id: int, body: OpsCorrectBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                 conn: sqlite3.Connection = Depends(get_db)):
    """更正：舊版保留（標已更正），新增新版；改前改後進稽核。"""
    import host_ops
    from routers.overlaps import _actor, _guard
    _guard(conn, request)
    return _ops_call(host_ops.correct_note, conn, body.key, note_id, body.text, body.reason, _actor(session, request),
                 audit_hook=_ops_hook(request, session))


@router.post("/api/v2/machine/ops/notes/{note_id}/void")
def v2_ops_note_void_endpoint(note_id: int, body: OpsVoidBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    """作廢（原因必填）：標記作廢，原文與原始告警都不刪。"""
    import host_ops
    from routers.overlaps import _actor, _guard
    _guard(conn, request)
    return _ops_call(host_ops.void_note, conn, body.key, note_id, body.reason, _actor(session, request),
                 audit_hook=_ops_hook(request, session))


@router.get("/api/v2/machine/ops/notes/{note_id}/audit")
def v2_ops_note_audit_endpoint(note_id: int, key: str, session: sqlite3.Row = Depends(require_level("user")),
                               conn: sqlite3.Connection = Depends(get_db)):
    """一筆處理紀錄的稽核軌跡（誰、何時、改前改後，含舊版原文與原因）。一般帳號以上；只能看的帳號只讀現行內容。"""
    import host_ops
    _call(host_ops._owned, conn, key, note_id)
    return {"rows": host_ops.note_audit(conn, note_id)}


@router.get("/api/v2/coverage")
def v2_data_coverage_endpoint(kind: str, state: str | None = None, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    """「只涵蓋已納管主機」類頁面的頁首覆蓋率（同步碼 ESJE 第 2 點）：有資料／資料過期／收集失敗／已納管尚無資料／未納管，
    範圍外的不支援／排除另列。沒帶 state＝只回彙總；帶 state（或 scope／out）＝那一格的清單，與格子同一份計算。"""
    import data_coverage
    return _call(data_coverage.drill, conn, kind, state)
