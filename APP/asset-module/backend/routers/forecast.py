"""趨勢預警（影子，2026-12-04 戰情室預防中心第 2 線）的 API：磁碟預估幾天滿＋CPU／記憶體持續吃緊。
邏輯在 disk_notice_shadow.py（forecast*）與 perf_pressure_shadow.py，這裡只接線。

權限（access_policy）：看、改設定、試算＝管理員。寫入過 write_guard 並記「誰」；設定改動寫進每日檢查設定稽核表。
只記錄、不寄信、不送 Teams。
"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()


class ForecastBody(BaseModel):
    disk_enabled: bool | None = None
    perf_enabled: bool | None = None
    perf_threshold: float | None = None


def _w(conn, request, session) -> str:
    from routers.overlaps import _actor, _guard

    _guard(conn, request)
    return _actor(session, request)


@router.get("/api/daily-check/forecast")
def forecast_get(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """磁碟預估幾天滿＋CPU／記憶體持續吃緊（管理員才能看；只記錄、不寄信、不送 Teams）。"""
    import auth as _auth
    import disk_notice_shadow as dns
    import perf_pressure_shadow as pps
    if not (_auth.is_admin(session) or auth_disabled(conn)):
        raise HTTPException(403, "只有管理員能看趨勢預警（影子模式）")
    return {"disk": dns.forecast_view(conn), "perf": pps.view(conn)}


@router.put("/api/daily-check/forecast/settings")
def forecast_put(body: ForecastBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                 conn: sqlite3.Connection = Depends(get_db)):
    """開關與門檻（管理員）；每一項改動寫進每日檢查設定稽核表。"""
    import daily_check as dc
    import disk_notice_shadow as dns
    import perf_pressure_shadow as pps
    by = _w(conn, request, session)
    dc.ensure(conn)
    at = dc.now_local().strftime("%Y-%m-%d %H:%M:%S")
    changes = []
    if body.disk_enabled is not None:
        changes.append((dns.KEY_FC_ENABLED, dns.forecast_enabled(conn), dns.save_forecast_enabled(conn, body.disk_enabled)))
    if body.perf_enabled is not None:
        changes.append((pps.KEY_ENABLED, pps.is_enabled(conn), pps.save_enabled(conn, body.perf_enabled)))
    if body.perf_threshold is not None:
        before = pps.threshold(conn)
        try:
            changes.append((pps.KEY_THRESHOLD, before, pps.save_threshold(conn, body.perf_threshold)))
        except (ValueError, TypeError, OverflowError) as exc:
            conn.rollback()
            raise HTTPException(400, str(exc))
    for key, before, after in changes:
        conn.execute("INSERT INTO daily_check_setting_log (at, by, key, before_json, after_json) VALUES (?,?,?,?,?)",
                     (at, by, key, json.dumps(before), json.dumps(after)))
    conn.commit()
    return {"disk_enabled": dns.forecast_enabled(conn), "perf_enabled": pps.is_enabled(conn), "perf_threshold": pps.threshold(conn)}


@router.post("/api/daily-check/forecast/run")
def forecast_run(request: Request, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    """手動試算一次（只寫本機表、不寄信）；沒開的那一項回 disabled、什麼都不寫。"""
    import disk_notice_shadow as dns
    import perf_pressure_shadow as pps
    _w(conn, request, session)
    return {"disk": dns.run_forecast(conn), "perf": pps.run(conn)}
