"""首頁「全系統資料來源」的狀態分類（U225）。

畫面只用固定六種狀態：正常／過期／失敗／只收到一半／沒收到／待設定。「待設定」＝這個來源沒啟用或沒設定，不算沒收到、不算異常。
畫面端的同一張對照在 frontend/utils/todayFocus.ts（SOURCE_BUCKET），兩邊一致由 tests/asset_module/test_u225_source_state.py 釘住。
只讀。
"""
from __future__ import annotations

STATES = ("正常", "過期", "失敗", "只收到一半", "沒收到", "待設定")
EXPECTED = ("休市", "尚未匯入")                      # 預期中的狀態，算正常
BUCKET = {"過期": "過期", "資料中斷": "過期", "來源未更新": "過期", "失敗": "失敗", "無法計算": "失敗", "讀不到": "失敗",
          "只收到一半": "只收到一半", "沒收到": "沒收到", "未收集": "沒收到", "待設定": "待設定", "未啟用": "待設定"}
_RELAY = {"ok": None, "stale": "過期", "partial": "只收到一半", "never": "沒收到"}


def bucket(state: str | None) -> str | None:
    """畫面上的原始狀態字 → 六種之一；不認得的回 None（對帳會紅）。"""
    if not state or state in EXPECTED:
        return "正常"
    return BUCKET.get(state)


def relay_state(v: dict) -> str | None:
    """中繼來源（relay_import.sources_view 的一列）在首頁的狀態字。"""
    if v.get("status") == "never" and v.get("unconfigured"):
        return "待設定"
    return _RELAY.get(v.get("status"), v.get("status_label") or "沒收到")


def count(rows: list[dict]) -> dict[str, int]:
    out = {s: 0 for s in STATES}
    for r in rows:
        b = bucket(r.get("state"))
        if b is not None:
            out[b] += 1
    return out


def home_rows(conn) -> list[dict]:
    """首頁「全系統資料來源」的清單：今日概況的來源＋中繼匯入已實作的來源（跟首頁畫面同一個組法）。"""
    import relay_import as ri
    import v2_today
    rows = [{"key": s["key"], "state": s.get("state")} for s in v2_today.today(conn, record=False)["sources"]]
    return rows + [{"key": f"relay:{v['source']}", "state": relay_state(v)} for v in ri.sources_view(conn) if v.get("implemented") is not False]
