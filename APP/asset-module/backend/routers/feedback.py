"""意見回饋（BUG 回報＋許願池，2.088.0）的 API。邏輯都在 feedback.py，這裡只接線。

  GET  /api/v2/feedback                     清單＋摘要（看得到的才列：含機密畫面的只有提出人與管理員看得到）
  GET  /api/v2/feedback/summary             頂端「回報問題」旁的小數字：新回報幾件、你的回報有新結果幾件、管理員待處理幾件
  GET  /api/v2/feedback/{id}                明細（內容、截圖清單、留言、處理紀錄、管理員可改成的下一步狀態）
  GET  /api/v2/feedback/{id}/images/{pos}   截圖（看得到那一筆才看得到圖）
  POST /api/v2/feedback                     提出（任何登入的人，含只能看的帳號）
  POST /api/v2/feedback/{id}/comments       留言（任何看得到的人）
  POST /api/v2/feedback/{id}/vote           我也要／收回（任何看得到的人；提出人那一票不能收回）
  POST /api/v2/feedback/{id}/seen           提出人看過新結果（數字歸零）
  POST /api/v2/feedback/{id}/confidential   設為含機密畫面（提出人或管理員；不能改回）
  PUT  /api/v2/feedback/{id}                改狀態／理由（管理員；狀態不能跳、不處理類要理由）
登入停用時不能寫（要記是誰提的）。
"""
from __future__ import annotations

from _app_shared import *  # noqa: F401,F403 - 還原原本模組命名空間

router = _RouteCollector()

__all__ = ["v2_feedback_list_endpoint", "v2_feedback_summary_endpoint", "v2_feedback_detail_endpoint", "v2_feedback_image_endpoint",
           "v2_feedback_create_endpoint", "v2_feedback_comment_endpoint", "v2_feedback_vote_endpoint", "v2_feedback_seen_endpoint",
           "v2_feedback_confidential_endpoint", "v2_feedback_handle_endpoint"]


class FeedbackBody(BaseModel):
    kind: str
    title: str
    body: str | None = None
    suggestion: str | None = None
    confidential: bool = False
    page: str | None = None
    app_version: str | None = None
    browser: str | None = None
    images: list[dict] | None = None


class FeedbackCommentBody(BaseModel):
    body: str


class FeedbackVoteBody(BaseModel):
    vote: bool


class FeedbackHandleBody(BaseModel):
    status: str | None = None
    reason: str | None = None
    review_on: str | None = None
    planned_version: str | None = None
    fixed_version: str | None = None


def _who(session, conn) -> tuple[str, bool]:
    import auth
    user = None
    try:
        user = session["username"]
    except (KeyError, IndexError, TypeError):
        user = None
    if auth_disabled(conn):
        return "", True          # 登入停用＝全站本來就以管理員開放（access_policy 同一規則）；寫入另擋（要記是誰）
    if not user:
        raise HTTPException(401, "請先登入")   # 檢核 H1：有 session 卻讀不到帳號名，不可以當管理員
    return user, auth.session_level(session) == "admin"


def _actor_of(session, conn, request: Request) -> tuple[str, bool]:
    user, admin = _who(session, conn)
    if not user:
        raise HTTPException(403, "登入停用時不能回報（要記是誰提的）")
    from routers.overlaps import _guard
    _guard(conn, request)
    return user, admin


def _call(fn, *a, **kw):
    import feedback
    try:
        return fn(*a, **kw)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except feedback.Forbidden as exc:
        raise HTTPException(403, str(exc))
    except feedback.Conflict as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


def _log(conn, request, user: str, text: str) -> None:
    activity.log(conn, username=user, ip=activity.client_ip(request), method="FEEDBACK", path=text[:280], status=200, action="feedback")


@router.get("/api/v2/feedback")
def v2_feedback_list_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _who(session, conn)
    out = feedback.listing(conn, user, admin)
    conn.commit()           # 第一次用時建表
    return {**out, "me": user, "can_write": bool(user)}


@router.get("/api/v2/feedback/summary")
def v2_feedback_summary_endpoint(session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _who(session, conn)
    out = feedback.summary(conn, user, admin)
    conn.commit()
    return out


@router.get("/api/v2/feedback/{item_id}")
def v2_feedback_detail_endpoint(item_id: int, session: sqlite3.Row = Depends(require_auth), conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _who(session, conn)
    return _call(feedback.detail, conn, item_id, user, admin)


@router.get("/api/v2/feedback/{item_id}/images/{position}")
def v2_feedback_image_endpoint(item_id: int, position: int, session: sqlite3.Row = Depends(require_auth),
                               conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _who(session, conn)
    data, mime = _call(feedback.image, conn, item_id, position, user, admin)
    return Response(content=data, media_type=mime, headers={
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox", "Cross-Origin-Resource-Policy": "same-site"})


@router.post("/api/v2/feedback")
def v2_feedback_create_endpoint(body: FeedbackBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _actor_of(session, conn, request)
    out = _call(feedback.create, conn, user, admin, body.model_dump())
    _log(conn, request, user, f"提出回饋 {out['code']}（{out['kind_text']}）")
    conn.commit()
    return out


@router.post("/api/v2/feedback/{item_id}/comments")
def v2_feedback_comment_endpoint(item_id: int, body: FeedbackCommentBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                 conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _actor_of(session, conn, request)
    out = _call(feedback.comment, conn, item_id, user, admin, body.body)
    conn.commit()
    return out


@router.post("/api/v2/feedback/{item_id}/vote")
def v2_feedback_vote_endpoint(item_id: int, body: FeedbackVoteBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _actor_of(session, conn, request)
    out = _call(feedback.vote, conn, item_id, user, admin, body.vote)
    conn.commit()
    return out


@router.post("/api/v2/feedback/{item_id}/seen")
def v2_feedback_seen_endpoint(item_id: int, request: Request, session: sqlite3.Row = Depends(require_auth),
                              conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _actor_of(session, conn, request)
    out = _call(feedback.seen, conn, item_id, user, admin)
    conn.commit()
    return out


@router.post("/api/v2/feedback/{item_id}/confidential")
def v2_feedback_confidential_endpoint(item_id: int, request: Request, session: sqlite3.Row = Depends(require_auth),
                                      conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _actor_of(session, conn, request)
    out = _call(feedback.mark_confidential, conn, item_id, user, admin)
    _log(conn, request, user, f"回饋 F{item_id} 設為含機密畫面")
    conn.commit()
    return out


@router.put("/api/v2/feedback/{item_id}")
def v2_feedback_handle_endpoint(item_id: int, body: FeedbackHandleBody, request: Request, session: sqlite3.Row = Depends(require_auth),
                                conn: sqlite3.Connection = Depends(get_db)):
    import feedback
    user, admin = _actor_of(session, conn, request)
    out = _call(feedback.handle, conn, item_id, user, admin, body.model_dump())
    _log(conn, request, user, f"處理回饋 F{item_id}：{out['status_text']}")
    conn.commit()
    return out
