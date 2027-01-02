"""納管防鎖死：同一台、同一組密碼只試一次（2027-01-01 使用者：「如果被改過了我就不會知道，
所以我也會擔心 root 密碼會被我鎖死」）。

規則：
  · 目標機拒絕了某組密碼 → 記「密碼已改（待負責人）」與時間；之後**同一組密碼不再連線**。
  · 換一組密碼可以再試一次；或管理員在畫面上「解除」。
  · 登入成功 → 該台該帳號的紀錄自動解除。
  · 連不上（網路、埠、連線逾時）不算，不記。
  · 認證逾時（密碼已送出、主機沒回對不對）→ 記「認證逾時」，同一組密碼同樣不再自動連線。
  · 連線**之前**先寫一筆「嘗試中」；寫不進去就不連（寧可不試）。

怎麼認得「同一組」而不存密碼：
  用收集端上的一把隨機金鑰（資料庫旁的 onboard_pwguard.key，不進資料庫、不進備份匯出）對
  「帳號＋密碼」做 HMAC-SHA256，**只留前 16 個位元**。指紋**不含位址**：同一組密碼用在很多台，
  每台存的是同一個值，拿多台紀錄不能累加出更多位元。16 位元對應到無數組密碼，
  就算資料庫和金鑰一起被拿走也推不回密碼（只能當「大概不是這組」的篩子）。
  代價：換了新密碼仍有 1/65536 的機率被當成舊的那組而擋下——管理員按「解除」即可。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

#: 存下來的 HMAC 長度（位元組）。2＝16 位元，刻意不夠長到能反推密碼。
TAG_BYTES = 2
STATE_LOCKED = "密碼已改（待負責人）"
BLOCKED_PREFIX = "密碼已改（待負責人），沒有連線"
TIMEOUT_PREFIX = "認證逾時（不知道密碼對不對），沒有連線"
#: 暫時不能連（資料庫忙碌、紀錄或金鑰檔有問題、同一台正在試）——跟密碼對不對無關
RETRY_PREFIX = "沒有連線，稍後再試"
#: 紀錄種類 → 清單上的狀態字
_STATES = {"rejected": STATE_LOCKED, "timeout": "認證逾時（不知道對不對）", "pending": "嘗試中（結果還沒記到）"}

_KEY_LOCK = threading.Lock()
_BUSY_LOCK = threading.Lock()
#: 正在嘗試中的（位址, 帳號）——兩個人同時按，不可以對同一台打兩次
_BUSY: set[tuple[str, str]] = set()

_DDL = """
CREATE TABLE IF NOT EXISTS onboard_pwguard (
    ip TEXT NOT NULL,
    username TEXT NOT NULL,
    tag TEXT NOT NULL,              -- 截短的 HMAC（見模組說明），不是密碼、推不回密碼
    first_failed_at TEXT NOT NULL,
    last_failed_at TEXT NOT NULL,
    released_at TEXT,               -- 有值＝這一筆不再擋（登入成功或管理員解除）
    released_by TEXT,
    kind TEXT NOT NULL DEFAULT 'rejected',  -- pending／rejected／timeout
    PRIMARY KEY (ip, username, tag)
)
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(_DDL)
    if "kind" not in {r[1] for r in conn.execute("PRAGMA table_info(onboard_pwguard)")}:
        conn.execute("ALTER TABLE onboard_pwguard ADD COLUMN kind TEXT NOT NULL DEFAULT 'rejected'")


def _key_path() -> Path:
    import db

    return Path(db.get_db_path()).with_name("onboard_pwguard.key")


def _key() -> bytes:
    p = _key_path()
    with _KEY_LOCK:
        if not p.exists():
            try:
                fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as f:
                    f.write(os.urandom(32))
        data = p.read_bytes()
    if len(data) < 16:
        raise RuntimeError(f"密碼嘗試紀錄的金鑰檔 {p} 是空的或不完整（{len(data)} 位元組；多半是寫到一半斷電或磁碟滿）。"
                           "處理：確認磁碟有空間，把這個檔改名移開後再試（系統會產生新的；舊的「不再重試」紀錄會失效）")
    return data


def _tag(username: str, password: str) -> str:
    msg = f"{username}\0{password}".encode("utf-8", "surrogatepass")
    return hmac.new(_key(), msg, hashlib.sha256).digest()[:TAG_BYTES].hex()


def _open():
    import db

    conn = db.get_connection()
    ensure_table(conn)
    return conn


def begin(ip: str, username: str, password: str) -> str | None:
    """嘗試登入**之前**呼叫。回 None＝可以連（呼叫端之後一定要呼叫 finish）；回字串＝不可以連的原因。
    紀錄讀不到＝不連線（寧可不試，不可以冒鎖帳號的險）。"""
    slot = (ip, username)
    with _BUSY_LOCK:
        if slot in _BUSY:
            return f"{RETRY_PREFIX}：這台正在嘗試中，等它結束再看結果"
        _BUSY.add(slot)
    why = None
    try:
        tag = _tag(username, password)
        conn = _open()
        try:
            row = conn.execute(
                "SELECT last_failed_at, kind FROM onboard_pwguard WHERE ip = ? AND username = ? AND tag = ? "
                "AND released_at IS NULL", (ip, username, tag)).fetchone()
            if not row:
                _mark_pending(conn, ip, username, tag)
        finally:
            conn.close()
        if row and row[1] == "rejected":
            why = (f"{BLOCKED_PREFIX}：這組密碼 {row[0]} 已被這台拒絕過，不再重試（避免帳號被鎖）。"
                   "向負責人要到新密碼後直接輸入即可；確定密碼沒錯請管理員在「找負責人清單」解除")
        elif row:
            what = "認證逾時" if row[1] == "timeout" else "嘗試到一半沒有記到結果"
            why = (f"{TIMEOUT_PREFIX}：這組密碼 {row[0]} 對這台{what}，不自動重試。"
                   "確認主機正常後，請管理員在「找負責人清單」解除再手動試")
    except RuntimeError as exc:
        why = f"{RETRY_PREFIX}：{exc}"
    except Exception as exc:  # noqa: BLE001 - 讀不到、寫不進紀錄就不連線
        busy = isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc) or "busy" in str(exc))
        what = "資料庫忙碌，密碼嘗試紀錄寫不進去" if busy else f"讀不到或寫不進密碼嘗試紀錄（{type(exc).__name__}）"
        why = f"{RETRY_PREFIX}：{what}，為避免鎖帳號這次先不試"
    if why:
        _done(ip, username)
    return why


def _mark_pending(conn: sqlite3.Connection, ip: str, username: str, tag: str) -> None:
    now = _now()
    conn.execute(
        "INSERT INTO onboard_pwguard (ip, username, tag, first_failed_at, last_failed_at, kind) VALUES (?,?,?,?,?,'pending') "
        "ON CONFLICT(ip, username, tag) DO UPDATE SET last_failed_at = excluded.last_failed_at, kind = 'pending', "
        "released_at = NULL, released_by = NULL", (ip, username, tag, now, now))
    conn.commit()


def _done(ip: str, username: str) -> None:
    with _BUSY_LOCK:
        _BUSY.discard((ip, username))


def finish(ip: str, username: str, password: str, outcome: str) -> None:
    """outcome：'ok'＝登入成功（解除）、'rejected'＝目標機拒絕這組帳密、'timeout'＝認證逾時、
    其他＝沒碰到認證（把「嘗試中」那筆拿掉）。寫不進去時「嘗試中」留著＝之後不自動重試。"""
    try:
        tag = _tag(username, password)
        conn = _open()
        try:
            now = _now()
            if outcome in ("rejected", "timeout"):
                conn.execute(
                    "INSERT INTO onboard_pwguard (ip, username, tag, first_failed_at, last_failed_at, kind) VALUES (?,?,?,?,?,?) "
                    "ON CONFLICT(ip, username, tag) DO UPDATE SET last_failed_at = excluded.last_failed_at, "
                    "kind = excluded.kind, released_at = NULL, released_by = NULL", (ip, username, tag, now, now, outcome))
            elif outcome == "ok":
                # 成功的密碼不留指紋：把這次「嘗試中」那筆刪掉，其他舊的被拒紀錄標解除
                conn.execute("DELETE FROM onboard_pwguard WHERE ip = ? AND username = ? AND tag = ?", (ip, username, tag))
                conn.execute("UPDATE onboard_pwguard SET released_at = ?, released_by = ? "
                             "WHERE ip = ? AND username = ? AND released_at IS NULL", (now, "登入成功", ip, username))
            else:
                conn.execute("DELETE FROM onboard_pwguard WHERE ip = ? AND username = ? AND tag = ? AND kind = 'pending'",
                             (ip, username, tag))
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - 記不下來不可蓋掉原本的登入結果；留伺服器紀錄
        import logging

        logging.getLogger("onboard_pwguard").exception("密碼嘗試紀錄寫入失敗 %s", ip)
    finally:
        _done(ip, username)


def locked_rows(conn: sqlite3.Connection) -> list[dict]:
    """找負責人清單：一台一帳號一列（被拒過幾組密碼、第一次與最後一次時間）。唯讀。"""
    sql = ("SELECT ip, username, COUNT(*) AS tried, MIN(first_failed_at) AS first_at, MAX(last_failed_at) AS last_at, MIN(kind) AS kind "
           "FROM onboard_pwguard WHERE released_at IS NULL GROUP BY ip, username ORDER BY last_at DESC, ip")
    try:
        try:
            rows = conn.execute(sql).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such column" not in str(exc):
                raise
            ensure_table(conn)          # 舊版表缺 kind 欄：補上再讀
            conn.commit()
            rows = conn.execute(sql).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return []
    return [{"ip": r[0], "username": r[1], "tried": r[2], "first_at": r[3], "last_at": r[4],
             "state": _STATES.get(r[5], STATE_LOCKED)}
            for r in rows]


def release(conn: sqlite3.Connection, ip: str, username: str, who: str) -> int:
    ensure_table(conn)
    cur = conn.execute("UPDATE onboard_pwguard SET released_at = ?, released_by = ? "
                       "WHERE ip = ? AND username = ? AND released_at IS NULL", (_now(), who, ip, username))
    conn.commit()
    return cur.rowcount
