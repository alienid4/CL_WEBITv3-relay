"""原文只給管理員：資料庫讀取層遮罩（第一步，2026-12-31）。

做法：非管理員的「讀取」請求，在共用連線上裝 SQLite authorizer，名單上的欄讀出來是 NULL。
欄名、其他欄、列數都不變。身分判斷在 require_auth（先看登入是否停用，再看總開關，再看是不是管理員）；
只裝不拆——管理員的連線從頭到尾不裝。背景工作、排程、匯入、verify_numbers 不經過 require_auth，不受影響。
寫入型請求（POST／PUT…）不裝：它們要讀原文做重判讀、重建衍生表，裝了會把資料寫壞；
那些回應裡會帶原文的要在端點自己擋（見 scrub）。

名單只能放：整份主機／設備指令輸出，或沒有任何程式讀它來判斷、分類、去重、統計、重試、定狀態的純錯誤欄。
不能直接拿 tests 的分類檔當名單（裡面有設定值與狀態字）。
"""
from __future__ import annotations

import sqlite3

#: {表: 欄}
MASKED: dict[str, frozenset[str]] = {
    "config_audit_run": frozenset({"raw"}),            # 組態稽核單筆的整份主機輸出
    "san_switch": frozenset({"raw_json"}),             # SAN 交換器整份指令輸出
    "san_import_archive": frozenset({"content"}),      # SAN 匯入／收集的整段原文存檔
    "service_collect_runs": frozenset({"error"}),      # 服務清單收集整輪的錯誤
    "software_collect_runs": frozenset({"error"}),     # 軟體清單收集整輪的錯誤
    "ci_graph_runs": frozenset({"error"}),             # 關聯圖重建的錯誤
}
#: 系統設定鍵；值 "1" ＝關掉遮罩（預設沒有這一列＝遮罩開）
SWITCH_KEY = "raw_mask_disabled"
NOTICE = "僅管理員可看"
#: 資產列裡的收集錯誤：這一版不在遮罩名單（多處拿它判斷），只在指定端點的回應換字
_REVOKED = "取消納管"


def enabled(conn: sqlite3.Connection) -> bool:
    """總開關。讀不到一律當開（寧可遮）。"""
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (SWITCH_KEY,)).fetchone()
    except sqlite3.Error:
        return True
    return not row or str(row[0]).strip() != "1"


def _authorize(action, arg1, arg2, _db, _trigger):
    if action == sqlite3.SQLITE_READ and arg2 in MASKED.get(arg1, ()):
        return sqlite3.SQLITE_IGNORE
    return sqlite3.SQLITE_OK


#: 只有裝了遮罩的連線上才有的 SQL 函式（用來分辨「這欄是空的」跟「這欄被遮掉」）
_MARKER = "_webit3_raw_masked"


def apply(conn: sqlite3.Connection) -> None:
    conn.create_function(_MARKER, 0, lambda: 1)
    conn.set_authorizer(_authorize)


def is_applied(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute(f"SELECT {_MARKER}()").fetchone()
    except sqlite3.OperationalError:      # 沒有這個函式＝沒裝遮罩
        return False
    return True


def scrub(row: dict) -> dict:
    """非管理員的回應裡，資產列的收集錯誤原文換成固定句（欄位照舊存在；沒有值的維持沒有值）。
    「取消納管」是系統自己的狀態字，保留讓畫面仍認得出來。"""
    text = row.get("collect_error")
    if text:
        row["collect_error"] = f"已{_REVOKED}（詳情{NOTICE}）" if _REVOKED in str(text) else NOTICE
    return row
