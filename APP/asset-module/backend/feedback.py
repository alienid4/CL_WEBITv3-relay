"""意見回饋：BUG 回報＋許願池（2.088.0，使用者 2026-12-07：「Project App 有許願池及 BUG 回報，本系統也要有」）。

照 Project App（GPT_ProjectApp 2.003.0 feedback.py）的骨架，改成本系統的帳號等級（viewer／user／admin）：
- 兩類：bug 系統 BUG（管理員直接處理）、wish 系統許願（提案：管理員先評估，結果可能不採納或暫緩）。
- 狀態一步一步走，不能跳（TRANSITIONS）；不處理／重複／不採納／暫緩一定要寫理由，提出人看得到。
- 誰都能提（只能看的帳號也可以：回報問題不該受權限限制）；同一個人對一筆「我也要」一票，可收回，提出人自己算 1 票不能收回。
- 「含機密畫面」：只有提出人與管理員看得到（含截圖），設了就不能改回公開。
- 截圖只收 PNG／JPG（看檔頭，不信副檔名），每張 ≤3 MB、每筆 ≤5 張，存在資料庫（跟著備份走）。
- 每個動作都進處理紀錄（誰、何時、做了什麼、理由）；不刪資料。
- 只記本系統的回饋，不動任何資產資料。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
import sqlite3
from datetime import date, datetime

KINDS = {"bug": "系統 BUG", "wish": "系統許願"}
STATUS_TEXT = {
    "bug": {"new": "新回報", "doing": "處理中", "fixed": "已修好", "wontfix": "不處理", "duplicate": "重複"},
    "wish": {"new": "新提案", "reviewing": "評估中", "adopted": "採納", "rejected": "不採納", "deferred": "暫緩",
             "planned": "排入版本", "released": "已上線", "duplicate": "重複"},
}
TRANSITIONS = {
    "bug": {"new": {"doing", "fixed", "wontfix", "duplicate"}, "doing": {"fixed", "wontfix", "duplicate"},
            "fixed": {"doing"}, "wontfix": {"doing"}, "duplicate": {"doing"}},
    "wish": {"new": {"reviewing", "duplicate"}, "reviewing": {"adopted", "rejected", "deferred", "duplicate"},
             "deferred": {"reviewing"}, "rejected": {"reviewing"}, "adopted": {"planned", "reviewing", "deferred", "rejected"},
             "planned": {"released", "adopted", "deferred"},
             "released": set(), "duplicate": {"reviewing"}},
}
NEEDS_REASON = {"wontfix", "duplicate", "rejected", "deferred"}
HANDLED = {"fixed", "wontfix", "duplicate", "rejected", "released"}
POPULAR_VOTES = 3
DAILY_LIMIT = 30                       # 一個人一天最多提幾筆（檢核 H3：防灌爆資料庫）
TOTAL_IMAGE_BYTES = 300 * 1024 * 1024  # 全部截圖合計上限，超過就只能文字回報
MAX_PIXELS = 10000                     # 截圖寬、高上限（檢核 H7：擋小檔大解析度的解壓炸彈）
_PAGE_RE = re.compile(r"^/(?![/\\])\S*$")
MAX_IMAGES = 5
MAX_IMAGE_BYTES = 3 * 1024 * 1024
VERSION_RE = re.compile(r"^[0-9]{1,3}\.[0-9]{3}\.[0-9]{1,3}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
ACTION_TEXT = {"created": "提出", "comment": "留言", "vote": "我也要", "unvote": "收回我也要", "status": "改狀態",
               "reason": "改理由", "confidential": "設為含機密畫面"}

SQL = [
    """CREATE TABLE IF NOT EXISTS feedback_item (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT, suggestion TEXT,
        reporter TEXT NOT NULL, status TEXT NOT NULL, resolution TEXT, review_on TEXT, planned_version TEXT, fixed_version TEXT,
        confidential INTEGER NOT NULL DEFAULT 0, page TEXT, app_version TEXT, browser TEXT, result_unseen INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS feedback_vote (
        item_id INTEGER NOT NULL, username TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (item_id, username))""",
    """CREATE TABLE IF NOT EXISTS feedback_comment (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS feedback_image (
        item_id INTEGER NOT NULL, position INTEGER NOT NULL, section TEXT NOT NULL, filename TEXT, mime TEXT NOT NULL,
        size INTEGER NOT NULL, sha256 TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY (item_id, position))""",
    """CREATE TABLE IF NOT EXISTS feedback_event (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
        before_status TEXT, after_status TEXT, reason TEXT, at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_feedback_event_item ON feedback_event(item_id)",
    "CREATE INDEX IF NOT EXISTS ix_feedback_comment_item ON feedback_comment(item_id)",
]


_ENSURED: set[str] = set()


class Forbidden(Exception):
    pass


class Conflict(Exception):
    pass


def ensure(conn: sqlite3.Connection) -> None:
    """建表只做一次（每個資料庫檔、每個行程）；GET 不再每次跑 DDL（檢核 M10）。"""
    key = str(conn.execute("PRAGMA database_list").fetchone()[2] or id(conn))
    if key in _ENSURED and conn.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_item'").fetchone():
        return
    for q in SQL:
        conn.execute(q)
    _ENSURED.add(key)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _text(v, name: str, maximum: int, required: bool = False) -> str:
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ValueError(f"{name}格式不對")
    v = v.strip()
    if len(v) > maximum:
        raise ValueError(f"{name}最多 {maximum} 字")
    if required and not v:
        raise ValueError(f"請填{name}")
    if _CTRL.search(v):
        raise ValueError(f"{name}含有不允許的字元")
    return v


def _visible_sql(user: str, admin: bool) -> tuple[str, list]:
    return ("1=1", []) if admin else ("(confidential = 0 OR reporter = ?)", [user])


def _image(raw: dict) -> dict:
    """前端送 {section, filename, data: base64}；看檔頭判斷 PNG／JPG，不信副檔名與宣告的型態。"""
    if not isinstance(raw, dict):
        raise ValueError("截圖格式不對")
    section = raw.get("section") or "body"
    if section not in ("body", "suggestion"):
        raise ValueError("截圖位置不對")
    b64 = raw.get("data") or ""
    if isinstance(b64, str) and b64.startswith("data:"):
        b64 = b64.split(",", 1)[-1]                     # 先拿掉 data: 前綴再量長度（檢核 H7）
    if not isinstance(b64, str) or len(b64) > (MAX_IMAGE_BYTES * 4) // 3 + 8:
        raise ValueError(f"每張截圖最大 {MAX_IMAGE_BYTES // 1048576} MB")
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("截圖內容讀不出來") from None
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"每張截圖最大 {MAX_IMAGE_BYTES // 1048576} MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    else:
        raise ValueError("截圖只收 PNG、JPG")
    w, h = _dims(data, mime)
    if not w or not h:
        raise ValueError("截圖檔案不完整，讀不到寬高")
    if w > MAX_PIXELS or h > MAX_PIXELS:
        raise ValueError(f"截圖太大（{w}×{h}），寬高最多 {MAX_PIXELS}")
    name = _text(str(raw.get("filename") or ""), "檔名", 200)
    return {"section": section, "filename": name, "mime": mime, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "data": data}


def _dims(data: bytes, mime: str) -> tuple[int, int]:
    """不靠影像函式庫讀寬高：PNG 看 IHDR；JPEG 找 SOF 標記。讀不到回 (0, 0)。"""
    if mime == "image/png":
        if len(data) >= 24 and data[12:16] == b"IHDR":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        return 0, 0
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            return 0, 0
        m = data[i + 1]
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        seg = int.from_bytes(data[i + 2:i + 4], "big")
        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        if seg < 2:
            return 0, 0
        i += 2 + seg
    return 0, 0


def _page(v) -> str:
    """回報時所在頁面：只收站內路徑（/ 開頭、不是 // 或 /\\），其他一律不存（檢核 H2：擋外部轉址）。"""
    v = _text(v, "頁面", 300)
    return v if _PAGE_RE.match(v) else ""


def _event(conn, item_id: int, actor: str, action: str, before=None, after=None, reason: str = "") -> None:
    conn.execute("INSERT INTO feedback_event (item_id, actor, action, before_status, after_status, reason, at) VALUES (?,?,?,?,?,?,?)",
                 (item_id, actor, action, before, after, reason or None, _now()))


def status_text(r: dict) -> str:
    t = STATUS_TEXT[r["kind"]].get(r["status"], r["status"])
    if r["status"] == "deferred" and r.get("review_on"):
        t += f"（{r['review_on']} 重新評估）"
    if r["status"] == "planned" and r.get("planned_version"):
        t += f"（預計 {r['planned_version']}）"
    if r["status"] in ("fixed", "released") and r.get("fixed_version"):
        t += f"（{r['fixed_version']}）"
    return t


def _pending(i: dict) -> bool:
    """管理員待跟進：新回報、評估中、處理中、已採納未排版本、已排版本未上線、暫緩到了重新評估日（檢核 H5）。"""
    if i["status"] in ("new", "reviewing", "doing", "adopted", "planned"):
        return True
    return i["status"] == "deferred" and bool(i.get("review_on")) and str(i["review_on"]) <= date.today().isoformat()


def _rows(conn, user: str, admin: bool, where: str = "1=1", args: list | None = None) -> list[dict]:
    ensure(conn)
    vis, vargs = _visible_sql(user, admin)
    items = [dict(zip([c[0] for c in cur.description], row)) for cur in [conn.execute(
        f"SELECT id, kind, title, reporter, status, resolution, review_on, planned_version, fixed_version, confidential, "
        f"result_unseen, created_at, updated_at FROM feedback_item WHERE {vis} AND {where} ORDER BY id DESC", vargs + (args or []))]
        for row in cur.fetchall()]
    if not items:
        return []
    ids = [i["id"] for i in items]
    ph = ",".join("?" * len(ids))
    votes: dict[int, list[str]] = {}
    for iid, u in conn.execute(f"SELECT item_id, username FROM feedback_vote WHERE item_id IN ({ph}) ORDER BY created_at", ids):
        votes.setdefault(iid, []).append(u)
    imgs = dict(conn.execute(f"SELECT item_id, COUNT(*) FROM feedback_image WHERE item_id IN ({ph}) GROUP BY item_id", ids).fetchall())
    cmts = dict(conn.execute(f"SELECT item_id, COUNT(*) FROM feedback_comment WHERE item_id IN ({ph}) GROUP BY item_id", ids).fetchall())
    out = []
    for i in items:
        vs = votes.get(i["id"], [])
        conf = bool(i["confidential"])
        out.append({**i, "code": f"F{i['id']}", "confidential": conf, "kind_text": KINDS.get(i["kind"], i["kind"]),
                    "status_text": status_text(i), "handled": i["status"] in HANDLED,
                    "pending": _pending(i),
                    "votes": len(vs), "voted": user in vs, "popular": len(vs) >= POPULAR_VOTES,
                    "voters": None if conf else vs, "images": imgs.get(i["id"], 0), "comments": cmts.get(i["id"], 0),
                    "result_unseen": bool(i["result_unseen"]) and i["reporter"] == user})
    return out


def summary(conn, user: str, admin: bool) -> dict:
    """頂端小數字每次換頁都會呼叫：直接用資料庫計數，不撈整份清單（裁判 3：各對一半，接受改 COUNT）。
    口徑跟 _summ（清單頁）一樣，test_feedback 釘住兩邊相等。"""
    ensure(conn)
    vis, vargs = _visible_sql(user, admin)
    today = date.today().isoformat()
    r = conn.execute(
        f"SELECT SUM(kind = 'bug' AND status = 'new'), SUM(kind = 'wish' AND status = 'new'), "
        f"SUM(reporter = ? AND result_unseen = 1), "
        f"SUM(status IN ('new','reviewing','doing','adopted','planned') OR (status = 'deferred' AND review_on IS NOT NULL AND review_on <= ?)) "
        f"FROM feedback_item WHERE {vis}", [user, today] + vargs).fetchone()
    bug, wish, mine, pend = (int(x or 0) for x in r)
    return {"new": {"bug": bug, "wish": wish, "total": bug + wish}, "my_results": mine, "pending": pend if admin else None}


def _summ(rows: list[dict], admin: bool) -> dict:
    new = {k: sum(1 for r in rows if r["kind"] == k and r["status"] == "new") for k in KINDS}
    return {"new": {**new, "total": sum(new.values())}, "my_results": sum(1 for r in rows if r["result_unseen"]),
            "pending": sum(1 for r in rows if r["pending"]) if admin else None}


def listing(conn, user: str, admin: bool) -> dict:
    rows = _rows(conn, user, admin)
    return {"items": rows, **_summ(rows, admin), "kinds": KINDS, "status_text": STATUS_TEXT,
            "popular_votes": POPULAR_VOTES, "handler": admin, "max_images": MAX_IMAGES, "max_image_mb": MAX_IMAGE_BYTES // 1048576}


def _get(conn, item_id: int, user: str, admin: bool) -> dict:
    rows = _rows(conn, user, admin, "id = ?", [int(item_id)])
    if not rows:
        raise LookupError("查不到這筆回饋，或你沒有權限看")
    return rows[0]


def _next(r: dict, admin: bool) -> list[dict]:
    if not admin:
        return []
    return [{"status": s, "text": STATUS_TEXT[r["kind"]][s], "needs_reason": s in NEEDS_REASON}
            for s in sorted(TRANSITIONS[r["kind"]].get(r["status"], set()))]


def detail(conn, item_id: int, user: str, admin: bool) -> dict:
    r = _get(conn, item_id, user, admin)
    full = conn.execute("SELECT body, suggestion, page, app_version, browser FROM feedback_item WHERE id = ?", (r["id"],)).fetchone()
    imgs = conn.execute("SELECT position, section, filename, size FROM feedback_image WHERE item_id = ? ORDER BY position", (r["id"],)).fetchall()
    cmts = conn.execute("SELECT author, body, created_at FROM feedback_comment WHERE item_id = ? ORDER BY id", (r["id"],)).fetchall()
    evs = conn.execute("SELECT actor, action, before_status, after_status, reason, at FROM feedback_event WHERE item_id = ? ORDER BY id",
                       (r["id"],)).fetchall()
    st = STATUS_TEXT[r["kind"]]
    hist = []
    for n, (actor, action, b, a, reason, at) in enumerate(evs, 1):
        if r["confidential"] and action in ("vote", "unvote"):
            actor = "（機密：不列名單）"
        what = ACTION_TEXT.get(action, action)
        if action == "status":
            what = f"{st.get(b, b)} → {st.get(a, a)}"
        hist.append({"no": f"H{n}", "at": at, "actor": actor, "action": what, "reason": reason or ""})
    return {**r, "body": full[0] or "", "suggestion": full[1] or "", "page": full[2] or "", "app_version": full[3] or "",
            "browser": full[4] or "",
            "image_list": [{"position": p, "section": s, "filename": f, "size": z} for p, s, f, z in imgs],
            "comment_list": [{"no": f"C{n}", "author": a, "body": b, "at": t} for n, (a, b, t) in enumerate(cmts, 1)],
            "history": hist, "next": _next(r, admin),
            "can_mark_confidential": (r["reporter"] == user or admin) and not r["confidential"]}


def create(conn, user: str, admin: bool, data: dict) -> dict:
    ensure(conn)
    kind = data.get("kind")
    if kind not in KINDS:
        raise ValueError("請選類型（系統 BUG／系統許願）")
    title = _text(data.get("title"), "標題", 200, True)
    body = _text(data.get("body"), "說明", 5000)
    suggestion = _text(data.get("suggestion"), "希望怎麼做", 5000) if kind == "wish" else ""
    raw_imgs = data.get("images") or []
    if not isinstance(raw_imgs, list):
        raise ValueError("截圖格式不對")
    if len(raw_imgs) > MAX_IMAGES:
        raise ValueError(f"截圖最多 {MAX_IMAGES} 張")
    n_today = conn.execute("SELECT COUNT(*) FROM feedback_item WHERE reporter = ? AND created_at >= ?",
                           (user, date.today().isoformat())).fetchone()[0]
    if n_today >= DAILY_LIMIT:
        raise ValueError(f"今天已經提了 {n_today} 筆，一天最多 {DAILY_LIMIT} 筆；同一件事可以在原本那筆留言補充")
    pics = [_image(x) for x in raw_imgs]
    if pics:
        used = conn.execute("SELECT COALESCE(SUM(size), 0) FROM feedback_image").fetchone()[0]
        if used + sum(p["size"] for p in pics) > TOTAL_IMAGE_BYTES:
            raise ValueError("截圖總容量已滿，這次請先不附截圖、用文字描述，並通知管理員清理")
    if kind == "bug" and any(p["section"] == "suggestion" for p in pics):
        raise ValueError("系統 BUG 沒有「希望怎麼做」欄位")
    now = _now()
    cur = conn.execute(
        "INSERT INTO feedback_item (kind, title, body, suggestion, reporter, status, confidential, page, app_version, browser, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (kind, title, body, suggestion, user, "new", 1 if data.get("confidential") else 0,
         _page(data.get("page")), _text(data.get("app_version"), "版本", 40), _text(data.get("browser"), "瀏覽器", 300), now, now))
    iid = cur.lastrowid
    for pos, p in enumerate(pics, 1):
        conn.execute("INSERT INTO feedback_image (item_id, position, section, filename, mime, size, sha256, data) VALUES (?,?,?,?,?,?,?,?)",
                     (iid, pos, p["section"], p["filename"], p["mime"], p["size"], p["sha256"], p["data"]))
    conn.execute("INSERT INTO feedback_vote (item_id, username, created_at) VALUES (?,?,?)", (iid, user, now))   # 提出人自己算 1 票
    _event(conn, iid, user, "created", after="new")
    return detail(conn, iid, user, admin)


def image(conn, item_id: int, position: int, user: str, admin: bool) -> tuple[bytes, str]:
    r = _get(conn, item_id, user, admin)            # 看不到那一筆，就看不到它的截圖
    row = conn.execute("SELECT data, mime, sha256 FROM feedback_image WHERE item_id = ? AND position = ?", (r["id"], int(position))).fetchone()
    if row is None:
        raise LookupError("查不到這張截圖")
    data = bytes(row[0])
    if hashlib.sha256(data).hexdigest() != row[2]:
        raise Conflict("截圖已損毀")
    return data, row[1]


def comment(conn, item_id: int, user: str, admin: bool, text) -> dict:
    r = _get(conn, item_id, user, admin)
    body = _text(text, "留言", 2000, True)
    conn.execute("INSERT INTO feedback_comment (item_id, author, body, created_at) VALUES (?,?,?,?)", (r["id"], user, body, _now()))
    # 別人留言＝提出人有新消息（檢核 M11：雙方追問不漏看）
    conn.execute("UPDATE feedback_item SET updated_at = ?, result_unseen = CASE WHEN reporter <> ? THEN 1 ELSE result_unseen END "
                 "WHERE id = ?", (_now(), user, r["id"]))
    _event(conn, r["id"], user, "comment", reason=body[:200])
    return detail(conn, r["id"], user, admin)


def vote(conn, item_id: int, user: str, admin: bool, want: bool) -> dict:
    r = _get(conn, item_id, user, admin)
    if want and not r["voted"]:
        cur = conn.execute("INSERT OR IGNORE INTO feedback_vote (item_id, username, created_at) VALUES (?,?,?)", (r["id"], user, _now()))
        if cur.rowcount > 0:                      # 連點兩下只記一次（檢核 M14）
            _event(conn, r["id"], user, "vote")
    elif not want and r["voted"]:
        if r["reporter"] == user:
            raise Conflict("提出人自己的那一票不能收回")
        cur = conn.execute("DELETE FROM feedback_vote WHERE item_id = ? AND username = ?", (r["id"], user))
        if cur.rowcount > 0:
            _event(conn, r["id"], user, "unvote")
    return detail(conn, r["id"], user, admin)


def seen(conn, item_id: int, user: str, admin: bool) -> dict:
    r = _get(conn, item_id, user, admin)
    if r["reporter"] == user:
        conn.execute("UPDATE feedback_item SET result_unseen = 0 WHERE id = ?", (r["id"],))
    return summary(conn, user, admin)


def mark_confidential(conn, item_id: int, user: str, admin: bool) -> dict:
    r = _get(conn, item_id, user, admin)
    if r["reporter"] != user and not admin:
        raise Forbidden("只有提出人或管理員可以設為含機密畫面")
    if not r["confidential"]:
        conn.execute("UPDATE feedback_item SET confidential = 1, updated_at = ? WHERE id = ?", (_now(), r["id"]))
        _event(conn, r["id"], user, "confidential")
    return detail(conn, r["id"], user, admin)


def handle(conn, item_id: int, user: str, admin: bool, data: dict) -> dict:
    if not admin:
        raise Forbidden("只有管理員可以處理回饋")
    r = _get(conn, item_id, user, admin)
    status = data.get("status")
    reason = _text(data.get("reason"), "理由", 2000)
    if status is None:
        if not reason:
            raise ValueError("請選要改成的狀態，或填理由")
        conn.execute("UPDATE feedback_item SET resolution = ?, updated_at = ?, "
                     "result_unseen = CASE WHEN reporter <> ? THEN 1 ELSE result_unseen END WHERE id = ?", (reason, _now(), user, r["id"]))
        _event(conn, r["id"], user, "reason", reason=reason)
        return detail(conn, r["id"], user, admin)
    st = STATUS_TEXT[r["kind"]]
    if status not in st:
        raise ValueError("狀態不對")
    if status not in TRANSITIONS[r["kind"]].get(r["status"], set()):
        raise Conflict(f"不能從「{st[r['status']]}」直接改成「{st[status]}」")
    if status in NEEDS_REASON and not reason:
        raise ValueError(f"改成「{st[status]}」要寫理由（提出人看得到）")
    review_on = planned = fixed = None
    if status == "deferred":
        try:
            d = date.fromisoformat(str(data.get("review_on") or ""))
        except ValueError:
            raise ValueError("暫緩要填重新評估日") from None
        if d <= date.today():
            raise ValueError("重新評估日要晚於今天")
        review_on = d.isoformat()
    if status == "planned":
        planned = _text(data.get("planned_version"), "預計版本", 20)
        if planned and not VERSION_RE.match(planned):
            raise ValueError("版本號格式像 2.088.0")
    if status in ("fixed", "released"):
        fixed = _text(data.get("fixed_version"), "版本", 20)
        if fixed and not VERSION_RE.match(fixed):
            raise ValueError("版本號格式像 2.088.0")
        if status == "released" and not fixed:
            raise ValueError("「已上線」要填上線的版本號")
    cur = conn.execute(
        "UPDATE feedback_item SET status = ?, resolution = ?, review_on = ?, planned_version = COALESCE(?, planned_version), "
        "fixed_version = ?, result_unseen = CASE WHEN reporter <> ? THEN 1 ELSE result_unseen END, updated_at = ? WHERE id = ? AND status = ?",
        (status, reason or None, review_on, planned, fixed, user, _now(), r["id"], r["status"]))
    if cur.rowcount == 0:                         # 兩個管理員同時處理：後到的不覆蓋（檢核 M11）
        raise Conflict("這一筆剛被別人改過狀態，重新打開看最新狀態再處理")
    _event(conn, r["id"], user, "status", before=r["status"], after=status, reason=reason)
    return detail(conn, r["id"], user, admin)
