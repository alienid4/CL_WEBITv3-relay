"""1.6 到期預警的 API（2026-12-04 戰情室預防中心第 4 線）。邏輯都在 expiry_watch.py，這裡只接線。

讀：登入即可（憑證人名非管理員遮罩，同 7.5）。寫（門檻）：管理員（_can_edit_nav，跟選單編輯同一把尺），操作紀錄同一個交易。
"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()

__all__ = ["expiry_overview_endpoint", "expiry_settings_endpoint", "expiry_settings_save_endpoint"]


def _user(session) -> str | None:
    try:
        return session["username"]
    except (KeyError, IndexError, TypeError):
        return None


class ExpirySettingsBody(BaseModel):
    eos: dict | None = None
    cert: dict | None = None
    contract: dict | None = None


@router.get("/api/expiry")
def expiry_overview_endpoint(session: sqlite3.Row = Depends(require_auth),
                             conn: sqlite3.Connection = Depends(get_db)):
    """到期預警主清單＋缺到期日清單＋數字卡（同一份計算）。唯讀。"""
    import expiry_watch
    can = bool(_can_edit_nav(session, conn))
    out = expiry_watch.overview(conn, see_people=can)
    out["can_edit"] = can
    return out


@router.get("/api/expiry/settings")
def expiry_settings_endpoint(session: sqlite3.Row = Depends(require_auth),
                             conn: sqlite3.Connection = Depends(get_db)):
    import expiry_watch
    return {"settings": expiry_watch.load_settings(conn), "defaults": expiry_watch.DEFAULTS,
            "can_edit": bool(_can_edit_nav(session, conn))}


@router.put("/api/expiry/settings")
def expiry_settings_save_endpoint(body: ExpirySettingsBody, request: Request,
                                  session: sqlite3.Row = Depends(require_auth),
                                  conn: sqlite3.Connection = Depends(get_db)):
    """門檻存檔（管理員）；操作紀錄跟設定寫在同一個交易。"""
    import expiry_watch
    if not _can_edit_nav(session, conn):
        raise HTTPException(403, "只有管理員可以修改")
    uname, ip = _user(session), activity.client_ip(request)

    def hook(c, before, after):
        activity.log(c, username=uname, ip=ip, method="PUT", status=200, action="expiry_settings", commit=False,
                     path=("到期預警門檻：" + json.dumps(before, ensure_ascii=False) + " → " + json.dumps(after, ensure_ascii=False))[:300])
    try:
        cfg = expiry_watch.save_settings(conn, body.model_dump(exclude_none=True), audit_hook=hook)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"settings": cfg}
