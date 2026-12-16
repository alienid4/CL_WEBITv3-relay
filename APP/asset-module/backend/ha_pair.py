"""G8 HA 對（2.108.0，U41 批 2）：業務系統底下哪兩台 AIX 互為 HA／DR。只在 G7 影響分析的「業務系統層」用。

設計：AI/設計_U41_G8HA對_G9資料新鮮度與例外_2026-12-11.md（Antigravity 15 點檢核、判斷寫在檔尾）。
- 主機鍵一律 system_stats.machine_key（不自寫去重）；同時存序號，machine_key 變了（改名、換 IP）能認回來，認不回＝孤兒進「要你處理」（檢核 9）。
- 角色：正式／HA／DR。只有 HA 對觸發「HA 接手」；DR 對要人工切換，照舊中斷、只加註（檢核 1）。
- 軟刪除（closed_by／closed_at）＋每次異動寫稽核表（改前改後全文）（檢核 14）。
- 兩台都要是同一個業務系統底下的現役 AIX；不是就拒收並講原因。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

ROLES = ("正式", "HA", "DR")
# 業務系統層排序（檢核 2）：中斷 > HA 接手 > 資料不足 > 降級 > 不受影響
SYS_RANK = {"中斷": 4, "HA 接手": 3, "資料不足": 2, "降級": 1, "不受影響": 0}

TABLE_SQL = """CREATE TABLE IF NOT EXISTS biz_ha_pair (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    api_id TEXT NOT NULL,
    key_a TEXT NOT NULL, key_b TEXT NOT NULL,
    serial_a TEXT, serial_b TEXT,
    name_a TEXT, name_b TEXT,
    role_a TEXT NOT NULL, role_b TEXT NOT NULL,
    note TEXT,
    updated_by TEXT, updated_at TEXT NOT NULL,
    closed_by TEXT, closed_at TEXT
)"""
AUDIT_SQL = """CREATE TABLE IF NOT EXISTS biz_ha_pair_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id INTEGER, action TEXT NOT NULL, before_json TEXT, after_json TEXT,
    actor TEXT, ip TEXT, at TEXT NOT NULL
)"""


class PairError(ValueError):
    """給使用者看的拒收原因。"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(TABLE_SQL)
    conn.execute(AUDIT_SQL)
    # 同一對只能有一筆有效的（兩台排序後唯一；關掉的不算）
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_biz_ha_pair_open ON biz_ha_pair(api_id, key_a, key_b) WHERE closed_at IS NULL")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _aix_hosts(conn) -> dict[str, dict]:
    """現役 AIX（依 machine_key 折疊）：{machine_key: {hostname, ip, serials, api_ids}}。跟 san_impact._hosts 同一份。"""
    import san_impact
    return san_impact._hosts(conn)


def _row(r) -> dict:
    return {k: r[k] for k in r.keys()}


def _has_table(conn) -> bool:
    """讀取路徑不建表（4.1／1.3／verify_numbers 可能是唯讀連線；審查 3）。"""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'biz_ha_pair'").fetchone() is not None


def list_pairs(conn, api_id: str | None = None, include_closed: bool = False) -> list[dict]:
    if not _has_table(conn):
        return []
    sql = "SELECT * FROM biz_ha_pair WHERE 1=1"
    args: list = []
    if api_id:
        sql += " AND api_id = ?"
        args.append(api_id)
    if not include_closed:
        sql += " AND closed_at IS NULL"
    return [_row(r) for r in conn.execute(sql + " ORDER BY api_id, name_a, name_b", args)]


def resolve(conn, pairs: list[dict], hosts: dict[str, dict] | None = None) -> list[dict]:
    """每對套上「現在」的主機：key 還在＝原樣；key 不在但序號找得到＝認回（標 drift）；都找不到、退役、移出系統＝孤兒。"""
    hosts = hosts if hosts is not None else _aix_hosts(conn)
    by_serial = {s: k for k, h in hosts.items() for s in h["serials"]}
    out = []
    for p in pairs:
        q = dict(p)
        problems = []
        for side in ("a", "b"):
            k = p[f"key_{side}"]
            if k not in hosts and p.get(f"serial_{side}") in by_serial:
                k = by_serial[p[f"serial_{side}"]]
                q[f"drift_{side}"] = True
            q[f"cur_{side}"] = k if k in hosts else None
            ser = p.get(f"serial_{side}")
            if k in hosts and ser and ser not in hosts[k]["serials"] and not q.get(f"drift_{side}"):
                problems.append(f"{hosts[k]['hostname']} 的序號已不是登記時的 {ser}（主機名可能被新機器重用），請重新確認")
            if k not in hosts:
                problems.append(f"{p.get(f'name_{side}') or p[f'key_{side}']} 已不是現役 AIX（退役、改名或刪除）")
            elif p["api_id"] not in hosts[k]["api_ids"]:
                problems.append(f"{hosts[k]['hostname']} 已不在業務系統 {p['api_id']} 底下")
        q["problems"] = problems
        out.append(q)
    return out


def _pair_kind(p: dict) -> str:
    """HA／DR：任一邊是 DR＝DR 對（要人工切換，不算自動接手）；否則 HA 對。"""
    return "DR" if "DR" in (p.get("role_a"), p.get("role_b")) else "HA"


def _validate(conn, body: dict, hosts: dict) -> dict:
    api = str(body.get("api_id") or "").strip()
    ka, kb = str(body.get("key_a") or "").strip(), str(body.get("key_b") or "").strip()
    ra, rb = str(body.get("role_a") or "").strip(), str(body.get("role_b") or "").strip()
    note = str(body.get("note") or "").strip()[:300]
    if not api:
        raise PairError("請選業務系統")
    if not ka or not kb:
        raise PairError("兩台主機都要選")
    if ka == kb:
        raise PairError("兩台不能是同一台")
    if ra not in ROLES or rb not in ROLES:
        raise PairError(f"角色只能是 {'／'.join(ROLES)}")
    if "HA" not in (ra, rb) and "DR" not in (ra, rb):
        raise PairError("至少一台要是 HA 或 DR")
    for k in (ka, kb):
        if k not in hosts:
            raise PairError(f"{k} 不是現役 AIX")
        if api not in hosts[k]["api_ids"]:
            raise PairError(f"{hosts[k]['hostname']} 不在業務系統 {api} 底下")
    if ka > kb:                                    # 兩台排序後存，同一對不會因為 A、B 順序不同存兩筆
        ka, kb, ra, rb = kb, ka, rb, ra
    return {"api_id": api, "key_a": ka, "key_b": kb, "role_a": ra, "role_b": rb, "note": note or None,
            "serial_a": sorted(hosts[ka]["serials"])[0] if hosts[ka]["serials"] else None,
            "serial_b": sorted(hosts[kb]["serials"])[0] if hosts[kb]["serials"] else None,
            "name_a": hosts[ka]["hostname"], "name_b": hosts[kb]["hostname"]}


def _audit(conn, pair_id, action, before, after, actor, ip) -> None:
    conn.execute("INSERT INTO biz_ha_pair_audit (pair_id, action, before_json, after_json, actor, ip, at) VALUES (?,?,?,?,?,?,?)",
                 (pair_id, action, json.dumps(before, ensure_ascii=False) if before else None,
                  json.dumps(after, ensure_ascii=False) if after else None, actor, ip, _now()))


def save(conn, body: dict, actor: str, ip: str | None, pair_id: int | None = None) -> dict:
    """新增（pair_id=None）或修改。資料與稽核同一個交易。"""
    ensure_tables(conn)
    v = _validate(conn, body, _aix_hosts(conn))
    now = _now()
    try:
        if pair_id is None:
            dup = conn.execute("SELECT id FROM biz_ha_pair WHERE api_id=? AND key_a=? AND key_b=? AND closed_at IS NULL",
                               (v["api_id"], v["key_a"], v["key_b"])).fetchone()
            if dup:
                raise PairError(f"這一對已經登記過（#{dup[0]}）")
            cur = conn.execute("INSERT INTO biz_ha_pair (api_id, key_a, key_b, serial_a, serial_b, name_a, name_b, role_a, role_b, "
                               "note, updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                               (v["api_id"], v["key_a"], v["key_b"], v["serial_a"], v["serial_b"], v["name_a"], v["name_b"],
                                v["role_a"], v["role_b"], v["note"], actor, now))
            pid = cur.lastrowid
            _audit(conn, pid, "新增", None, v, actor, ip)
        else:
            old = conn.execute("SELECT * FROM biz_ha_pair WHERE id = ? AND closed_at IS NULL", (pair_id,)).fetchone()
            if not old:
                raise PairError("找不到這一對（可能已刪除）")
            dup = conn.execute("SELECT id FROM biz_ha_pair WHERE api_id=? AND key_a=? AND key_b=? AND closed_at IS NULL AND id <> ?",
                               (v["api_id"], v["key_a"], v["key_b"], pair_id)).fetchone()
            if dup:
                raise PairError(f"這一對已經登記過（#{dup[0]}）")
            conn.execute("UPDATE biz_ha_pair SET api_id=?, key_a=?, key_b=?, serial_a=?, serial_b=?, name_a=?, name_b=?, role_a=?, "
                         "role_b=?, note=?, updated_by=?, updated_at=? WHERE id=?",
                         (v["api_id"], v["key_a"], v["key_b"], v["serial_a"], v["serial_b"], v["name_a"], v["name_b"],
                          v["role_a"], v["role_b"], v["note"], actor, now, pair_id))
            pid = pair_id
            _audit(conn, pid, "修改", _row(old), v, actor, ip)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"id": pid, **v}


def close(conn, pair_id: int, actor: str, ip: str | None) -> dict:
    """刪除＝軟刪除（closed_by／closed_at），稽核留全文，可從稽核還原。"""
    ensure_tables(conn)
    old = conn.execute("SELECT * FROM biz_ha_pair WHERE id = ? AND closed_at IS NULL", (pair_id,)).fetchone()
    if not old:
        raise PairError("找不到這一對（可能已刪除）")
    try:
        conn.execute("UPDATE biz_ha_pair SET closed_by = ?, closed_at = ? WHERE id = ?", (actor, _now(), pair_id))
        _audit(conn, pair_id, "刪除", _row(old), None, actor, ip)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"id": pair_id, "closed": True}


def audit_log(conn, limit: int = 500) -> list[dict]:
    if not _has_table(conn):
        return []
    return [_row(r) for r in conn.execute("SELECT * FROM biz_ha_pair_audit ORDER BY id DESC LIMIT ?", (limit,))]


# ---------------------------------------------------------------- G7 影響分析的業務系統層
def apply_to_systems(systems: list[dict], host_rows: list[dict], pairs: list[dict]) -> None:
    """就地改 simulate() 的業務系統列：主機判定不動（count 四類不變），只改業務系統的結論。
    規則（檢核 1～3、11）：
    - 中斷的主機，有一組 HA 對、對方是同系統現役 AIX、路徑收齊且判「不受影響／降級」→ 這台在系統層算「HA 接手」；
      對方「降級」→「HA 接手（對方已無備援）」；對方資料不足／中斷／找不到 →「無法確認對方狀態」，維持中斷。
    - DR 對：維持中斷，只註「有 DR，需人工切換」。
    - 業務系統＝套完後最差：中斷 > HA 接手 > 資料不足 > 降級 > 不受影響。
    """
    rank = SYS_RANK
    by_key = {h["machine_key"]: h for h in host_rows}
    by_api: dict[str, list[dict]] = {}
    broken: dict[tuple, str] = {}           # (api_id, machine_key) → 有登記但主機已不在／退役：不採用，備註寫出來
    for p in pairs:
        if not p.get("problems"):
            by_api.setdefault(p["api_id"], []).append(p)
        else:
            for k in (p.get("cur_a"), p.get("cur_b"), p["key_a"], p["key_b"]):
                if k:
                    broken[(p["api_id"], k)] = "；".join(p["problems"])
    def can_take_over(o) -> bool:
        """對方要「收齊、現在沒有斷掉的碟、至少一顆 SAN 碟、模擬後不受影響或降級」才算能接手（審查 1；檢核 3：沒有 SAN 碟不算接手）。"""
        return bool(o and o.get("complete") and not o.get("now_down") and (o.get("disks_total") or 0) >= 1
                    and o["verdict"] in ("不受影響", "降級"))

    for s in systems:
        hosts = [h for h in host_rows if s["api_id"] in h["api_ids"]]
        notes, eff, warn_any = [], [], False
        for h in hosts:
            v = h["verdict"]
            if v != "中斷":
                eff.append(v)
                continue
            took, fail, dr = None, [], []
            for p in by_api.get(s["api_id"], []):
                if h["machine_key"] not in (p["cur_a"], p["cur_b"]):
                    continue
                mine_a = h["machine_key"] == p["cur_a"]
                other = p["cur_b"] if mine_a else p["cur_a"]
                my_role, o_role = (p["role_a"], p["role_b"]) if mine_a else (p["role_b"], p["role_a"])
                o = by_key.get(other)
                oname = o["hostname"] if o else other
                if _pair_kind(p) == "DR":
                    dr.append(f"有 DR（{oname}），需人工切換")
                    continue
                if can_take_over(o):
                    no_spare = o["verdict"] == "降級"
                    if my_role != "正式" and o_role == "正式":       # 審查 5：備機倒了，正式機本來就在跑，不叫「接手」
                        cand = (f"{h['hostname']}（備機）中斷，正式機 {oname} 仍在、已無備援", True)
                    else:
                        cand = (f"{h['hostname']} 中斷 → {oname} 接手" + ("（對方已無備援）" if no_spare else ""), no_spare)
                    if took is None or (took[1] and not cand[1]):
                        took = cand
                else:
                    why = o["verdict"] if o and o["verdict"] not in ("不受影響", "降級") else "路徑沒收齊或沒有 SAN 碟"
                    fail.append(f"HA 對方 {oname} {why if o else '找不到'}")
            if took:
                eff.append("HA 接手")
                warn_any = warn_any or took[1]
                notes.append(took[0] + ("；" + "；".join(dr) if dr else ""))
                continue
            eff.append("中斷")
            parts = [f"{x}，無法確認對方狀態" for x in fail] + dr          # 審查 4：DR 註記不被蓋掉
            if not parts:
                b = broken.get((s["api_id"], h["machine_key"]))
                parts = [f"HA 對登記有問題（{b}），未採用" if b else "HA 對未填"]
            notes.append(f"{h['hostname']} 中斷：" + "；".join(parts))
        s["down_hosts"] = sum(1 for h in hosts if h["verdict"] == "中斷")
        s["verdict"] = max(eff, key=lambda x: rank[x]) if eff else s["verdict"]
        s["ha_note"] = "；".join(notes) or None
        s["ha_warn"] = warn_any
