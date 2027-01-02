"""系統使用概況：每人每月用了幾天、幾次、多久、最常用哪些功能（U68，2026-12-11）。

使用者原話：「加一個功能，看登入的人每個月使用幾次、使用多久？我想分析」。
設計與 Antigravity 檢核紀錄：AI/設計草稿_U68_使用分析_2026-12-11.md。

## 口徑（畫面上的算式只寫一句，細節在這裡）

- 時間切成 5 分鐘一格（一天 288 格，伺服器本地時間）。某人在某一格送過任何 API 請求＝那一格「有在用」。
  - 頁面自動刷新也算（戰情室常掛在大螢幕上看）；**左上「在線人數」每分鐘的自動查詢不算**（EXCLUDE_PATHS），
    不然分頁開著不動也會一直累加。
- 使用時間＝有在用的格數 × 5 分鐘。
- 使用次數＝連續使用算一次；兩格之間停 30 分鐘以上（中間空 6 格以上）再回來算下一次。跨午夜照樣接續，
  這一次算在「開始那天」——所以每天的次數加起來＝當月次數（加總＝下鑽）。月初一律重新起算（跨月夜班在新月份
  也算一次），不然新月份會出現「有時間、0 次」（Antigravity 檢核第 7 點）。
- 使用天數＝當月有任一格在用的天數。
- 登入次數＝操作紀錄（activity_log）的 login 筆數，只當參考（登入一次可用 8 小時、會自動延長）。
- 功能＝前端在請求標頭帶的「目前在哪個選單」（X-Webit-Page，只收 /v2/hosts 這種路徑，不收網址參數），
  每個功能也是算格數，所以功能時間加起來可能大於總時間（同一格開兩個分頁在不同功能）。

## 不記什麼

不記查了哪台主機、輸入什麼、逐分鐘軌跡：資料庫只存「每人每天」一列（哪幾格有用、每個功能用了哪幾格）。

## 寫入方式（Antigravity 設計檢核第 5 點、程式檢核第 1、3、6 點）

每次請求只在記憶體記一筆（加鎖、不碰資料庫，不拖慢請求）。寫資料庫只有三個時機，都自己開連線、不用請求那條：
① 正式服務（ASSET_SCHEDULER=1）啟動時開一條背景執行緒，每 FLUSH_SECONDS 寫一次；② 看使用概況頁時先寫一次；
③ 服務停止前寫一次（也只在正式服務）。測試與開發不開①③，免得測試產生的帳號被寫進預設資料庫。
寫入整段用 _flush_lock 排隊、BEGIN IMMEDIATE 先拿寫鎖；失敗就把資料放回記憶體下次再寫。服務異常中止最多丟最後 5 分鐘。
同一人同一天最多記 MAX_PAGES 種功能，其餘歸「其他」（標頭是前端帶的，擋亂填撐大資料）。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

BUCKET_MIN = 5
BUCKETS_PER_DAY = 24 * 60 // BUCKET_MIN          # 288
GAP_MIN = 30
#: 兩格「格號差」大於這個值＝中間空了 30 分鐘以上＝新的一次
GAP_BUCKETS = GAP_MIN // BUCKET_MIN               # 6 → 差 ≥ 7 才算新的一次
FLUSH_SECONDS = 300
RETAIN_DAYS = 400
#: 不算「有在用」的請求（背景自動查詢）
EXCLUDE_PATHS = frozenset({"/api/online"})
SETTING_EXCLUDE = "usage_exclude_users"
MAX_PAGES = 60
OTHER_PAGE = "其他"
PAGE_RE = re.compile(r"^/[A-Za-z0-9/_-]{0,80}$")

_lock = threading.Lock()          # 保護 _pending（記憶體）
_flush_lock = threading.Lock()    # 寫資料庫排隊（背景、看頁面、停止前可能同時）
#: (username, day) -> {"b": set[int], "p": {page: set[int]}}
_pending: dict[tuple[str, str], dict] = {}
_last_purge_day = ""
_thread: threading.Thread | None = None


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS usage_daily ("
        " username TEXT NOT NULL,"
        " day TEXT NOT NULL,"            # YYYY-MM-DD（伺服器本地）
        " buckets TEXT NOT NULL,"        # 288 個 0/1
        " pages TEXT NOT NULL DEFAULT '{}',"   # {"/v2/hosts": [格號, ...]}
        " updated_at TEXT,"
        " PRIMARY KEY (username, day))")


def clean_page(page: str | None) -> str:
    """只收選單路徑（/v2/hosts）；其他一律空字串（不記網址參數、不收奇怪的值）。"""
    p = (page or "").strip()
    return p if PAGE_RE.match(p) else ""


def record(username: str | None, path: str, page: str | None = None, now: datetime | None = None) -> None:
    """記一次請求（只進記憶體）。"""
    # 登入停用時的假帳號「(未登入·登入已停用)」不算人
    if not username or username.startswith("(") or path in EXCLUDE_PATHS:
        return
    now = now or datetime.now()
    day = now.strftime("%Y-%m-%d")
    b = (now.hour * 60 + now.minute) // BUCKET_MIN
    pg = clean_page(page)
    with _lock:
        ent = _pending.setdefault((username, day), {"b": set(), "p": {}})
        ent["b"].add(b)
        if pg:
            if pg not in ent["p"] and len(ent["p"]) >= MAX_PAGES:
                pg = OTHER_PAGE
            ent["p"].setdefault(pg, set()).add(b)


def _merge_row(old_bits: str | None, old_pages: str | None, ent: dict) -> tuple[str, str]:
    bits = list(old_bits if old_bits and len(old_bits) == BUCKETS_PER_DAY else "0" * BUCKETS_PER_DAY)
    for b in ent["b"]:
        if 0 <= b < BUCKETS_PER_DAY:
            bits[b] = "1"
    try:
        pages = {k: set(v) for k, v in json.loads(old_pages or "{}").items()}
    except (ValueError, AttributeError):
        pages = {}
    for pg, bs in ent["p"].items():
        if pg not in pages and len(pages) >= MAX_PAGES:
            pg = OTHER_PAGE
        pages.setdefault(pg, set()).update(bs)
    return "".join(bits), json.dumps({k: sorted(v) for k, v in sorted(pages.items())}, ensure_ascii=False)


def flush(conn: sqlite3.Connection) -> int:
    """把記憶體裡的寫進資料庫，回傳寫了幾列。失敗就放回記憶體再丟出例外。conn 要是專用連線（不可是請求那條）。"""
    global _last_purge_day
    with _flush_lock:
        with _lock:
            batch = dict(_pending)
            _pending.clear()
        try:
            ensure_schema(conn)
            if not batch and _last_purge_day == date.today().isoformat():
                return 0
            conn.execute("BEGIN IMMEDIATE")
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for (user, day), ent in batch.items():
                row = conn.execute("SELECT buckets, pages FROM usage_daily WHERE username = ? AND day = ?",
                                   (user, day)).fetchone()
                bits, pages = _merge_row(row[0] if row else None, row[1] if row else None, ent)
                conn.execute(
                    "INSERT INTO usage_daily (username, day, buckets, pages, updated_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(username, day) DO UPDATE SET buckets = excluded.buckets, pages = excluded.pages, "
                    "updated_at = excluded.updated_at", (user, day, bits, pages, stamp))
            today = date.today().isoformat()
            if _last_purge_day != today:      # 清舊資料一天一次就好
                conn.execute("DELETE FROM usage_daily WHERE day < ?",
                             ((date.today() - timedelta(days=RETAIN_DAYS)).isoformat(),))
            conn.commit()
            _last_purge_day = today
        except Exception:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001 - 回滾失敗不影響「放回記憶體」
                pass
            with _lock:   # 放回去，下次再寫（跟這段期間新進來的合併）
                for k, ent in batch.items():
                    cur = _pending.setdefault(k, {"b": set(), "p": {}})
                    cur["b"] |= ent["b"]
                    for pg, bs in ent["p"].items():
                        cur["p"].setdefault(pg, set()).update(bs)
            raise
        return len(batch)


def flush_with(connect) -> None:
    """開一條專用連線寫一次；失敗吞掉（資料已放回記憶體，下次再寫）。"""
    conn = None
    try:
        conn = connect()
        flush(conn)
    except Exception:  # noqa: BLE001 - 統計是附加功能
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def start_background(connect) -> None:
    """正式服務啟動時呼叫一次：背景每 FLUSH_SECONDS 寫一次。"""
    global _thread
    if _thread is not None and _thread.is_alive():
        return

    def _loop():
        while True:
            time.sleep(FLUSH_SECONDS)
            flush_with(connect)

    _thread = threading.Thread(target=_loop, name="usage_stats_flush", daemon=True)
    _thread.start()


# ---------------- 查詢 ----------------

def excluded_users(conn: sqlite3.Connection) -> list[str]:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (SETTING_EXCLUDE,)).fetchone()
    try:
        v = json.loads(row[0]) if row and row[0] else []
    except ValueError:
        v = []
    return sorted({str(x).strip() for x in v if str(x).strip()}) if isinstance(v, list) else []


def set_excluded_users(conn: sqlite3.Connection, users: list[str]) -> list[str]:
    clean = sorted({str(x).strip() for x in users if str(x).strip()})[:200]
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (SETTING_EXCLUDE, json.dumps(clean, ensure_ascii=False)))
    conn.commit()
    return clean


def _month_ok(month: str | None) -> str:
    """只收 2020-01～2100-12 的合法月份；其他（含 2026-13、0001-01）一律當本月，不讓查詢 500。"""
    try:
        d = datetime.strptime(month or "", "%Y-%m")
        if 2020 <= d.year <= 2100 and re.fullmatch(r"\d{4}-\d{2}", month or ""):
            return month  # type: ignore[return-value]
    except ValueError:
        pass
    return datetime.now().strftime("%Y-%m")


def _hhmm(b: int) -> str:
    m = b * BUCKET_MIN
    return f"{m // 60:02d}:{m % 60:02d}"


def _user_days(rows) -> dict:
    """一個人當月的每天：{day: {"bits": [...格號], "pages": {page: n}}}"""
    out = {}
    for r in rows:
        bits = [i for i, c in enumerate(r["buckets"] or "") if c == "1"]
        try:
            pages = {k: len(v) for k, v in json.loads(r["pages"] or "{}").items()}
        except ValueError:
            pages = {}
        out[r["day"]] = {"bits": bits, "pages": pages}
    return out


def _sessions_by_day(days: dict) -> dict[str, int]:
    """每一次（連續使用）算在開始那天。全月接起來算：跨午夜沒停 30 分鐘就是同一次；月初重新起算。"""
    out: dict[str, int] = {}
    last: int | None = None
    for d in sorted(days):
        base = date.fromisoformat(d).toordinal() * BUCKETS_PER_DAY
        for b in days[d]["bits"]:
            g = base + b
            if last is None or g - last > GAP_BUCKETS:
                out[d] = out.get(d, 0) + 1
            last = g
    return out


def _logins(conn, month: str, username: str | None = None) -> dict[tuple[str, str], int]:
    """(帳號, 日) -> 登入次數"""
    sql = ("SELECT username, substr(at, 1, 10) AS d, COUNT(*) AS n FROM activity_log "
           "WHERE action = 'login' AND at LIKE ? AND username IS NOT NULL")
    args: list = [month + "-%"]
    if username:
        sql += " AND username = ?"
        args.append(username)
    sql += " GROUP BY username, d"
    return {(r["username"], r["d"]): r["n"] for r in conn.execute(sql, args)}


def _activity_retain() -> int:
    try:
        import activity
        return int(activity.RETAIN_DAYS)
    except Exception:  # noqa: BLE001 - 只用在畫面說明
        return 180


def month_stats(conn: sqlite3.Connection, month: str | None = None) -> dict:
    ensure_schema(conn)
    month = _month_ok(month)
    excl = set(excluded_users(conn))
    rows = conn.execute("SELECT username, day, buckets, pages FROM usage_daily WHERE day LIKE ? ORDER BY username, day",
                        (month + "-%",)).fetchall()
    by_user: dict[str, list] = {}
    for r in rows:
        if r["username"] not in excl:
            by_user.setdefault(r["username"], []).append(r)
    logins = _logins(conn, month)
    login_by_user: dict[str, int] = {}
    for (u, _d), n in logins.items():
        if u not in excl:
            login_by_user[u] = login_by_user.get(u, 0) + n
    users = []
    page_tot: dict[str, dict] = {}
    for u in sorted(set(by_user) | set(login_by_user)):
        days = _user_days(by_user.get(u, []))
        sess = _sessions_by_day(days)
        mins = sum(len(v["bits"]) for v in days.values()) * BUCKET_MIN
        pages: dict[str, int] = {}
        for v in days.values():
            for pg, n in v["pages"].items():
                pages[pg] = pages.get(pg, 0) + n
        for pg, n in pages.items():
            t = page_tot.setdefault(pg, {"page": pg, "minutes": 0, "users": 0})
            t["minutes"] += n * BUCKET_MIN
            t["users"] += 1
        top = sorted(pages.items(), key=lambda x: (-x[1], x[0]))[:3]
        users.append({
            "username": u,
            "days": sum(1 for v in days.values() if v["bits"]),
            "sessions": sum(sess.values()),
            "minutes": mins,
            "logins": login_by_user.get(u, 0),
            "last_day": max((d for d, v in days.items() if v["bits"]), default=None),
            "top_pages": [{"page": pg, "minutes": n * BUCKET_MIN} for pg, n in top],
        })
    since_row = conn.execute("SELECT MIN(day) FROM usage_daily").fetchone()
    months = {r[0] for r in conn.execute("SELECT DISTINCT substr(day, 1, 7) FROM usage_daily")}
    months |= {r[0] for r in conn.execute("SELECT DISTINCT substr(at, 1, 7) FROM activity_log WHERE action = 'login'")}
    months.add(month)
    active = [x for x in users if x["minutes"] > 0]
    return {
        "month": month,
        "since": since_row[0] if since_row else None,
        "months": sorted((m for m in months if m), reverse=True),
        "excluded": sorted(excl),
        "rule": {"bucket_min": BUCKET_MIN, "gap_min": GAP_MIN, "retain_days": RETAIN_DAYS, "login_retain_days": _activity_retain()},
        "totals": {
            "users": len(active),
            "login_users": sum(1 for x in users if x["logins"] > 0),
            "minutes": sum(x["minutes"] for x in users),
            "days": sum(x["days"] for x in users),
            "sessions": sum(x["sessions"] for x in users),
            "logins": sum(x["logins"] for x in users),
        },
        "users": users,
        "pages": sorted(page_tot.values(), key=lambda x: (-x["minutes"], x["page"])),
    }


def user_month(conn: sqlite3.Connection, username: str, month: str | None = None) -> dict:
    ensure_schema(conn)
    month = _month_ok(month)
    rows = conn.execute("SELECT username, day, buckets, pages FROM usage_daily WHERE username = ? AND day LIKE ? ORDER BY day",
                        (username, month + "-%")).fetchall()
    days = _user_days(rows)
    sess = _sessions_by_day(days)
    logins = _logins(conn, month, username)
    out = []
    for d in sorted(set(days) | {dd for (_u, dd) in logins}):
        v = days.get(d, {"bits": [], "pages": {}})
        top = sorted(v["pages"].items(), key=lambda x: (-x[1], x[0]))[:3]
        out.append({
            "day": d,
            "minutes": len(v["bits"]) * BUCKET_MIN,
            "sessions": sess.get(d, 0),
            "first": _hhmm(v["bits"][0]) if v["bits"] else None,
            "last": _hhmm(v["bits"][-1] + 1) if v["bits"] else None,
            "logins": logins.get((username, d), 0),
            "top_pages": [{"page": pg, "minutes": n * BUCKET_MIN} for pg, n in top],
        })
    return {"username": username, "month": month, "excluded": username in set(excluded_users(conn)), "days": out,
            "totals": {"minutes": sum(x["minutes"] for x in out), "sessions": sum(x["sessions"] for x in out),
                       "days": sum(1 for x in out if x["minutes"] > 0), "logins": sum(x["logins"] for x in out)}}
