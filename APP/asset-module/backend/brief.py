"""0 長官總覽（WR-N2＋WR-N3，2.084.0）：長官 30 秒看完——燈號＋一行結論、要你決定、這一季（立即處理／本年規劃）。

設計：AI/設計_N2長官版首頁_N3季報_2026-12-06.md（Antigravity 以部長／處長角度審 12 點，10 接受、2 部分接受）。
口徑一律呼叫既有計算，不另算第二套（加總＝下鑽）：
  - 已過 EOS／一年內 EOS：8.3 的 /api/eos/summary（作業系統，逐台 machine_key）
  - 單點風險（系統）、硬體故障（台）：1.3 的 daily_risk.risk_overview
  - 納管覆蓋率：6.1 的 v2_onboard.progress（伺服器類、運作中）
  - 要你決定：1.4 追蹤處理裡已逾期升級、還開著的項目（track_follow，升級門檻＝系統設定那一份，不另訂）
  - 容量：還沒有每日開盤尖峰的監控彙總 → None（畫面寫「尚無監控資料」，不寫 0）
不同單位不相加（審查第 4 點）；已過 EOS 與一年內到期分開放（第 5 點）。
趨勢：brief_snapshot 每月第一次排程存一筆（＝上月底的值）；卡片顯示「較本季初」（本季第一個月那筆），沒有就不顯示。
讀取（build）只讀不寫、不建表。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

METRICS = ("eos_expired", "spof", "hw_fault", "eos_upcoming", "onboard_pct")


def _quarter(d: datetime) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def _prev_quarter(q: str) -> str:
    y, n = int(q[:4]), int(q[-1])
    return f"{y - 1}Q4" if n == 1 else f"{y}Q{n - 1}"


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS brief_snapshot (
        month TEXT NOT NULL, metric TEXT NOT NULL, value REAL, taken_at TEXT NOT NULL,
        PRIMARY KEY (month, metric))""")


def _eos_counts(conn, summary: dict | None = None) -> dict:
    from routers.vulns import eos_summary_data      # 裁判 12-06：不直接叫路由函式
    s = summary if summary is not None else eos_summary_data(conn)
    st = (s.get("host_os") or {}).get("by_status") or {}
    return {"expired": int(st.get("expired") or 0), "upcoming": int(st.get("upcoming") or 0)}


def roadmap(summary: dict, now: datetime, years: int = 3) -> dict:
    """WR-N7 汰換路線圖：8.3 同一份 EOS 項目（作業系統＋硬體），依原廠支援結束年份分組。
    列：已過 EOS、今年、明年…（共 years＋1 年）；更遠的與查不到日期的另計，不混進路線圖。台數＝8.3 的去重台數。"""
    buckets = {"expired": "已過 EOS", **{str(now.year + i): f"{now.year + i} 年" for i in range(years + 1)}}
    rows = {k: {"key": k, "label": lab, "os": 0, "hw": 0, "items": []} for k, lab in buckets.items()}
    later = unknown = 0
    for grp, col in (("host_os", "os"), ("hardware", "hw")):
        for it in (summary.get(grp) or {}).get("items") or []:
            n = int(it.get("count") or 0)
            if not n:
                continue
            d = str(it.get("eos_date") or "")[:10]
            if it.get("status") == "expired":
                k = "expired"
            elif d[:4].isdigit():
                k = d[:4]
            else:
                unknown += n
                continue
            if k not in rows:
                if k > max(x for x in rows if x != "expired"):
                    later += n
                continue
            rows[k][col] += n
            rows[k]["items"].append({"name": it.get("name"), "eos_date": d, "count": n, "kind": "作業系統" if col == "os" else "硬體"})
    for r in rows.values():
        r["items"].sort(key=lambda x: (x["eos_date"], -x["count"]))
    return {"rows": list(rows.values()), "later": later, "unknown": unknown}


def metrics(conn) -> dict:
    """各指標的目前值；算不出來的放 None 並把原因放 errors（畫面寫讀不到，不寫 0）。"""
    vals: dict = {}
    errors: dict = {}
    try:
        from routers.vulns import eos_summary_data
        summary = eos_summary_data(conn)
        e = _eos_counts(conn, summary)
        vals["eos_expired"], vals["eos_upcoming"] = e["expired"], e["upcoming"]
        vals["_eos_summary"] = summary
    except Exception as exc:  # noqa: BLE001 - 單一指標壞掉不能讓整頁空白；原因上畫面
        vals["eos_expired"] = vals["eos_upcoming"] = None
        errors["eos"] = type(exc).__name__
    try:
        import daily_risk
        r = daily_risk.risk_overview(conn)
        vals["spof"] = int((r.get("spof") or {}).get("count") or 0)
        vals["spof_first"] = int((r.get("spof") or {}).get("first_class_count") or 0)   # WR-N8：其中第一類系統
        vals["hw_fault"] = sum(1 for x in (r.get("hardware") or {}).get("rows") or [] if x.get("faults"))
    except Exception as exc:  # noqa: BLE001
        vals["spof"] = vals["hw_fault"] = None
        errors["risk"] = type(exc).__name__
    try:
        import v2_onboard
        p = v2_onboard.progress(conn)
        vals["onboard_pct"] = (p.get("server") or {}).get("pct")
        vals["onboard_den"] = (p.get("server") or {}).get("online")
        vals["onboard_num"] = (p.get("server") or {}).get("onboarded")
    except Exception as exc:  # noqa: BLE001
        vals["onboard_pct"] = None
        errors["onboard"] = type(exc).__name__
    vals["capacity"] = None          # 尚無每日開盤尖峰的監控彙總（見模組說明）
    return {"values": vals, "errors": errors}


def _rows(conn, sql: str, args=()) -> list[dict]:
    """不依賴 row_factory：用欄名組 dict（審查第 7 點）。"""
    cur = conn.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def decisions(conn, limit: int = 20) -> dict:
    """要你決定：1.4 追蹤處理已逾期升級、還開著的項目（基線舊積案不算升級，同 track_follow.is_escalated）。只讀，不建表。"""
    try:
        import track_follow
        if not _has(conn, "track_follow"):
            return {"total": 0, "items": [], "error": None}
        rows = _rows(conn, "SELECT item, cat_label, level, target, first_seen, escalated_at, esc_notice FROM track_follow "
                           "WHERE open = 1 AND escalated_at IS NOT NULL ORDER BY escalated_at")
        rows = [r for r in rows if track_follow.is_escalated(r)]
        return {"total": len(rows), "items": rows[:limit], "error": None}
    except Exception as exc:  # noqa: BLE001
        return {"total": None, "items": [], "error": type(exc).__name__}


def _trend(conn, metric: str, now: datetime, cur) -> dict | None:
    """較本季初：本季第一個月的快照（每月第一次排程時存，＝上一季結束時的值）。
    審查第 4 點：不拿任意月份冒充「較上季」；本季初沒有快照就 None（不畫假趨勢）。只讀；表不在＝None。"""
    if cur is None or not _has(conn, "brief_snapshot"):
        return None
    q = _quarter(now)
    first = f"{now.year}-{3 * (int(q[-1]) - 1) + 1:02d}"
    row = conn.execute("SELECT value, taken_at FROM brief_snapshot WHERE metric = ? AND month = ? AND value IS NOT NULL",
                       (metric, first)).fetchone()
    if row is None:
        return None
    return {"since": str(row[1])[:10], "prev": row[0], "delta": round(cur - row[0], 1)}


def build(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    m = metrics(conn)
    v = m["values"]
    summary = v.pop("_eos_summary", None)
    rm = roadmap(summary, now) if summary is not None else None
    d = decisions(conn)
    tr = {k: _trend(conn, k, now, v.get(k)) for k in METRICS}
    # 燈號：有要你決定或硬體故障＝紅；有已過 EOS 或單點＝黃；其他綠。讀不到的指標＝至少黃（不能說沒事）
    if (d["total"] or 0) > 0 or (v.get("hw_fault") or 0) > 0:
        light = "red"
    elif ((v.get("eos_expired") or 0) > 0 or (v.get("spof") or 0) > 0 or m["errors"] or d["error"]
          or not v.get("onboard_den")):          # 審查第 8 點：沒有任何運作中伺服器（空庫）不能亮綠燈
        light = "yellow"
    else:
        light = "green"
    return {"updated_at": now.strftime("%Y-%m-%d %H:%M"), "quarter": _quarter(now), "light": light,
            "values": v, "errors": m["errors"], "decisions": d, "trend": tr, "roadmap": rm}


def snapshot(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    """每月存一筆（同月已存就不再存）；排程每小時呼叫也只寫一次。回傳這次有沒有寫。自己 commit。"""
    now = now or datetime.now()
    ensure(conn)
    month = now.strftime("%Y-%m")
    have = {r[0] for r in conn.execute("SELECT metric FROM brief_snapshot WHERE month = ? AND value IS NOT NULL", (month,))}
    if have >= set(METRICS):
        return False
    v = metrics(conn)["values"]
    v.pop("_eos_summary", None)
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    # 審查第 3 點：算不出來的不寫（不把 NULL 鎖死整月），下一輪再補；已有值的不覆蓋
    rows = [(month, k, v[k], ts) for k in METRICS if k not in have and v.get(k) is not None]
    conn.executemany("INSERT OR REPLACE INTO brief_snapshot (month, metric, value, taken_at) VALUES (?,?,?,?)", rows)
    conn.commit()
    return bool(rows)
