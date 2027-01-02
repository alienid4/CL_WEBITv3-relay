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

import re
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
#: 系統自己組的固定句（只含數字與時間，沒有例外／主機回來的字）：非管理員照樣看得到。一律整句比對
_STALL = (r"(?:可能已中斷（超過 \d+ 分鐘沒有動靜）：(?:停在第 \d+/\d+ 批|\d+/\d+ 批都做完、停在收尾)"
          r"（已寫入 \d+/\d+ 台），最後動靜 [0-9 :\-]+|已中斷（服務重啟）|已中斷（人工標記）)")
_SYSTEM_SENTENCE = re.compile("|".join((
    _STALL,
    r"這週每週收集開跑後沒有跑完（interrupted：" + _STALL + "）",
    r"延後：開跑當下進入盤中靜默時段，會在靜默時段結束後補跑",
    r"每週範圍是空白（來源：手動），未執行——請手動跑一次整片網段或到設定填範圍",
    # WhatsUp 上次輪循直連
    r"上次執行沒有結束（服務重啟？）",
    r"1\.5 每日檢查沒有設定任何 WhatsUp 群組",
    r"上次輪循：\d+ 個群組、\d+ 台、\d+ 筆",
)))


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


def hide_value(value):
    """把原文換成固定句，形狀照舊：字串換固定句（「取消納管」保留認得出來的字樣）、
    dict／list 逐項換、空值與數字、布林不動。回新的物件。"""
    if isinstance(value, str):
        if not value.strip() or _SYSTEM_SENTENCE.fullmatch(value):
            return value
        return f"已{_REVOKED}（詳情{NOTICE}）" if _REVOKED in value else NOTICE
    if isinstance(value, dict):
        return {k: hide_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [hide_value(v) for v in value]
    return value


def _hide(obj, parts: list[str]):
    if isinstance(obj, (list, tuple)):
        return [_hide(x, parts) for x in obj]
    if not isinstance(obj, dict):
        return obj
    head, rest = parts[0], parts[1:]
    if head == "**":
        return {k: hide_value(v) if [k] == rest else _hide(v, parts) for k, v in obj.items()}
    out = dict(obj)
    for key in (list(out) if head == "*" else [head]):
        if key in out:
            out[key] = _hide(out[key], rest) if rest else hide_value(out[key])
    return out


def hide(obj, *paths: str):
    """回一份新的回應，paths 指到的值換成固定句。路徑用 . 分段，* ＝任一鍵，**.鍵 ＝任何深度的那個鍵，
    list 自動逐項走。不改原物件（有些回應直接來自全機隊快取，管理員下一次還要用同一份）。"""
    for path in paths:
        obj = _hide(obj, path.split("."))
    return obj


def guard(conn: sqlite3.Connection, obj, *paths: str):
    """GET 端點用：這條連線有裝遮罩（＝看的人不是管理員、總開關開著）才換字，否則原樣回。"""
    return hide(obj, *paths) if is_applied(conn) else obj


def scrub_asset(row: dict) -> dict:
    """資產列（含體檢清單 health_issues）的收集錯誤換固定句。回新的 dict。"""
    err = str(row.get("collect_error") or "").strip()
    out = scrub(dict(row))
    if err and out.get("health_issues"):
        out["health_issues"] = scrub_issues(out["health_issues"], err)
    return out


def scrub_issues(issues: list, err: str) -> list:
    """體檢問題清單裡直接拿收集錯誤當說明的那幾項換固定句（其他項是系統自己寫的說明，不動）。"""
    err = (err or "").strip()
    return [{**i, "detail": hide_value(err)} if err and err in str(i.get("detail") or "") else i for i in issues]


def scrub_detail(out: dict) -> dict:
    """主機明細（asset_detail 的回應，或主機履歷精簡路線那一份）裡的收集／納管原文換固定句。回新的 dict。"""
    out = hide(out, "software.collect_error", "onboard_history.message")
    trace = out.get("collect_trace")
    if trace:
        out["collect_trace"] = scrub_trace(trace, trace.get("transport_error"))
    hw = out.get("hardware")
    if hw:
        err = str(hw.get("collect_error") or "")
        out["hardware"] = scrub(dict(hw))
        health = out.get("health")
        if health and health.get("issues"):
            out["health"] = {**health, "issues": scrub_issues(health["issues"], err)}
    return out


def scrub_trace(trace: dict | None, raw_error: str | None) -> dict | None:
    """收集診斷：SSH 原始訊息、組在結論句裡的那一段、各指令的輸出開頭與 stderr。
    送出去的指令是我們自己的字、離開碼與長度是數字，照舊給。"""
    if not trace:
        return trace
    out = dict(trace)
    if raw_error:
        out["transport_error"] = NOTICE
        if out.get("text"):
            out["text"] = out["text"].replace(raw_error, NOTICE)
    samples = out.get("samples")
    if isinstance(samples, list):
        out["samples"] = [{k: v if k in ("cmd", "exit_code", "out_len", "ms") else hide_value(v) for k, v in s.items()}
                          if isinstance(s, dict) else hide_value(s) for s in samples]
    else:
        out["samples"] = hide_value(samples)
    return out


def scrub(row: dict) -> dict:
    """非管理員的回應裡，資產列的收集錯誤原文換成固定句（欄位照舊存在；沒有值的維持沒有值）。
    「取消納管」是系統自己的狀態字，保留讓畫面仍認得出來。"""
    text = row.get("collect_error")
    if text:
        row["collect_error"] = f"已{_REVOKED}（詳情{NOTICE}）" if _REVOKED in str(text) else NOTICE
    return row
