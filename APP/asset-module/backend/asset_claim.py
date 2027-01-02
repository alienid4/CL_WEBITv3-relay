"""資產差異＋負責人認領清單（2.079.0，戰情室 60 天項目 F）。

定位討論（AI/戰情室定位討論_收集中心預防中心_2026-12-04.md 補充第 5、6 點）：
  · CIA 是唯一主檔：戰情室只產出差異清單與補登單，**不直接寫回 CIA**。
  · 沒人認領的主機標「待釐清」，不能直接當殭屍機；要有仲裁。本清單**不可作為下線依據**。

差異來源（全部重用既有判定，不另寫第二套）：
  unregistered   未登錄 CIA 但確實存在（existence 分桶 cia_pending）
  mismatch       實測與 CIA 不符、要 CIA 改（measured_mismatch.corrections 裡 needs＝CIA 的列，同一筆登記合成一列）
  offline        CIA 有登記、近期各來源都沒看到（existence 分桶 suspect_offline 且 has_cia）
一列＝一筆差異（同一台可能同時有「不符」與「近期沒看到」兩筆），畫面用「筆」不用「台」。

認領：是我的（必填負責單位）／不是我的（必填原因）／待釐清（必填原因）；存在本系統 asset_claim（不動 CIA）。
Antigravity 檢核（2026-12-05）後：
  · 認領綁「差異內容簽章」diff_sig：差異內容變了（新欄位不符、再次離線）就回到未認領，舊歷程保留。
  · 改別人標的列只限原標記人或管理員；清除時連單位、備註一起清。
  · 歷程記改前改後的狀態、單位、備註＋當時的差異內容；內容完全沒變的寫入略過。
資料函式不 commit：路由把寫入與稽核放同一個交易。
"""
from __future__ import annotations

import hashlib
from datetime import datetime

KIND_LABEL = {"unregistered": "未登錄 CIA", "mismatch": "實測與 CIA 不符", "offline": "CIA 有、近期沒看到",
              "uncovered": "不算差異：掃描沒涵蓋", "vip": "不算差異：叢集虛擬 IP"}
# U26（2026-12-08）：實查 221（公司 10/31 副本）——「CIA 有、近期沒看到」845 筆裡 490 筆的 IP 從來沒有任何掃描涵蓋過
# （網路設備、AP 這類我們沒掃的網段），不是 CIA 錯；「未登錄 CIA」裡 27 筆的 IP 是 CIA 已登記主機的 BIG-IP／叢集 VIP，
# 不是另一台機器。兩種另列、點得進去，但不算差異、不進「要你處理」。
NOT_DIFF = ("uncovered", "vip")
STATUS_LABEL = {"": "未認領", "mine": "是我的", "not_mine": "不是我的", "unclear": "待釐清"}
NEEDS_ACTION = ("", "not_mine", "unclear")          # 要你處理：沒人認領、有人否認、待釐清（都要仲裁）
MAX_KEYS = 500
MAX_TEXT = 200
HISTORY_LIMIT = 200

SQL = [
    """CREATE TABLE IF NOT EXISTS asset_claim (
        item_key TEXT PRIMARY KEY,           -- ex:<existence key>／mm:<asset_serial>
        status TEXT NOT NULL DEFAULT '',     -- mine／not_mine／unclear；空＝未認領（清除）
        unit TEXT, note TEXT, updated_by TEXT, updated_at TEXT,
        diff_sig TEXT)                       -- 認領當下差異內容的簽章；內容變了＝回到未認領""",
    """CREATE TABLE IF NOT EXISTS asset_claim_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_key TEXT NOT NULL,
        before_status TEXT, after_status TEXT, unit TEXT, note TEXT, by TEXT, at TEXT NOT NULL,
        before_unit TEXT, before_note TEXT, diff TEXT)""",
    "CREATE INDEX IF NOT EXISTS ix_asset_claim_log_key ON asset_claim_log(item_key)",
]


def ensure(conn) -> None:
    for s in SQL:
        conn.execute(s)


def _has(conn, t: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None


def sig(diff: str) -> str:
    return hashlib.sha1((diff or "").encode("utf-8")).hexdigest()[:16]


def _claims(conn) -> dict[str, dict]:
    if not _has(conn, "asset_claim"):
        return {}
    return {r["item_key"]: dict(r) for r in conn.execute("SELECT * FROM asset_claim")}


def _hw(conn, serials: list[str]) -> dict[str, dict]:
    out = {}
    for i in range(0, len(serials), 500):
        part = serials[i:i + 500]
        ph = ",".join("?" for _ in part)
        for r in conn.execute(f"SELECT asset_serial, hostname, ip, usage_unit, owner, custodian FROM hardware WHERE asset_serial IN ({ph})", part):
            out[r["asset_serial"]] = dict(r)
    return out


def _suggest(h: dict | None) -> str:
    if not h:
        return ""
    return (h.get("usage_unit") or h.get("owner") or "").strip()


def _offline_diff(m: dict) -> str:
    # 只用到「從沒看到／看到過」的分界，不放日期——日期每天變會讓簽章每天變、認領每天被清掉
    return "CIA 有登記，近期各來源都沒看到" + ("（從沒看到過）" if not m.get("last_seen_any") else "")


def _ipv4s(v) -> list[str]:
    """字串裡合法的 IPv4（0–255、不是 0.0.0.0／廣播）；用 ipaddress 驗，不只看長相。"""
    import ipaddress
    import re
    out = []
    for t in re.split(r"[\s,;、/|]+", str(v or "")):
        try:
            a = ipaddress.IPv4Address(t.strip())
        except ValueError:
            continue
        if not (a.is_unspecified or a == ipaddress.IPv4Address("255.255.255.255")):
            out.append(str(a))
    return out


def _in_segments(conn) -> list:
    """公司網段配置表（network_segment）解析得出的網段；表不在或空＝[]（不判「沒涵蓋」）。"""
    import ipaddress
    nets = []
    try:
        for (cidr,) in conn.execute("SELECT cidr FROM network_segment WHERE cidr IS NOT NULL AND TRIM(cidr) <> ''"):
            try:
                nets.append(ipaddress.ip_network(str(cidr).strip(), strict=False))
            except ValueError:
                continue
    except Exception:  # noqa: BLE001 - 舊庫沒有網段表：不判「沒涵蓋」，照舊列成近期沒看到
        return []
    return nets


def raw_items(conn, now: datetime | None = None) -> list[dict]:
    """目前所有差異列（不含認領）。項次依預設排序固定（種類 → 主機名 → IP）。"""
    import existence
    import measured_mismatch

    import scan_gaps
    import scan_scope

    rows: list[dict] = []
    import ipaddress
    cov = scan_scope.recent_coverage(conn, days=3650, now=now)       # 「曾經掃過」：任何時候有涵蓋過就算（保守：掃過就留在差異）
    segs = _in_segments(conn)
    # U209：逐段比要把同一個位址解析幾百次（本庫 22 萬次）；改用掃不到網段那支索引，「有沒有落在任何一段」答案相同
    seg_ix = scan_gaps._NetIndex([(str(n), n) for n in segs])
    for m in existence.compute(conn, now=now)["machines"]:
        if m.get("cluster_vip"):                                # U26：全站同一份判定（existence），9.2 台數也不算它
            kind = "vip"
            diff = f"IP 是 CIA 已登記主機的 BIG-IP／叢集 VIP（{m.get('vip_of')}），不是另一台機器"
        elif existence.in_bucket(m, "cia_pending"):
            kind = "unregistered"
            diff = "實際存在（" + "、".join(existence._EV_LABEL.get(e, e) for e in (m.get("evidence") or [])) + "），未登錄 CIA"
        elif m.get("suspect_offline") and m.get("has_cia"):
            kind, diff = "offline", _offline_diff(m)
            ips = _ipv4s(m.get("ip"))
            if (not m.get("last_seen_any") and cov["has_evidence"] and ips and segs
                    and all(seg_ix.find(ipaddress.IPv4Address(i)) is not None for i in ips)
                    and not scan_scope.is_recently_covered(ips, cov)):
                kind, diff = "uncovered", "CIA 有登記；這個 IP 所在網段從來沒有掃描涵蓋過，看不到不代表下線"
        else:
            continue
        hint = (m.get("suggested_owner") or "").split("；")[0]
        rows.append({"key": f"ex:{m['key']}", "kind": kind, "hostname": m.get("hostname") or "", "ip": m.get("ip") or "",
                     "serial": m.get("asset_serial") or "", "diff": diff, "last_seen": m.get("last_seen_any") or "",
                     "suggest": hint.split("：")[-1] if hint else ""})
    by_serial: dict[str, list[dict]] = {}
    for c in measured_mismatch.corrections(conn):
        if c.get("needs") == "CIA" and c.get("asset_serial"):
            by_serial.setdefault(c["asset_serial"], []).append(c)
    hw = _hw(conn, list(by_serial))
    for serial, cs in by_serial.items():
        h = hw.get(serial) or {}
        cs = sorted(cs, key=lambda c: str(c.get("field") or ""))
        rows.append({"key": f"mm:{serial}", "kind": "mismatch", "hostname": cs[0].get("hostname") or h.get("hostname") or "",
                     "ip": h.get("ip") or "", "serial": serial, "last_seen": "",
                     "diff": "；".join(f"{c['field']}：CIA「{c['cia'] or '空'}」→ 實測「{c['measured'] or '空'}」" for c in cs),
                     "suggest": _suggest(h)})
    order = {"unregistered": 0, "mismatch": 1, "offline": 2, "uncovered": 3, "vip": 4}
    rows.sort(key=lambda r: (order[r["kind"]], r["hostname"].lower(), r["ip"], r["key"]))
    return rows


def items(conn, now: datetime | None = None) -> list[dict]:
    rows = raw_items(conn, now)
    cl = _claims(conn)
    for i, r in enumerate(rows, 1):
        c = cl.get(r["key"]) or {}
        st = c.get("status") or ""
        changed = bool(st) and (c.get("diff_sig") or "") != sig(r["diff"])
        if changed:                                     # 差異內容變了：回到未認領，舊認領留在歷程
            st = ""
        r.update({"__no": i, "kind_label": KIND_LABEL[r["kind"]], "status": st, "status_label": STATUS_LABEL[st],
                  "unit": "" if changed else (c.get("unit") or ""), "note": "" if changed else (c.get("note") or ""),
                  "claimed_by": "" if changed else (c.get("updated_by") or ""),
                  "claimed_at": "" if changed else (c.get("updated_at") or ""),
                  "reopened": changed, "has_history": bool(c)})
    return rows


def view(conn, now: datetime | None = None) -> dict:
    rows = items(conn, now)
    diff = [r for r in rows if r["kind"] not in NOT_DIFF]          # 差異＝扣掉「不算差異」的兩種
    return {"rows": rows, "kinds": [{"k": k, "label": v} for k, v in KIND_LABEL.items()],
            "statuses": [{"k": k, "label": v} for k, v in STATUS_LABEL.items()],
            "max_keys": MAX_KEYS, "max_text": MAX_TEXT,
            "not_diff": list(NOT_DIFF),
            "summary": {"total": len(diff), "machines": len({r["serial"] or r["key"] for r in diff}),
                        "not_diff": len(rows) - len(diff),
                        "by_kind": {k: sum(1 for r in rows if r["kind"] == k) for k in KIND_LABEL},
                        "by_status": {k: sum(1 for r in diff if r["status"] == k) for k in STATUS_LABEL},
                        "needs_action": sum(1 for r in diff if r["status"] in NEEDS_ACTION),
                        "reopened": sum(1 for r in diff if r["reopened"])}}


def _text(v, name: str) -> str:
    t = str(v or "").strip()
    if len(t) > MAX_TEXT:
        raise ValueError(f"{name}最多 {MAX_TEXT} 字（目前 {len(t)} 字）")
    return t


def set_claims(conn, keys: list[str], status: str, unit: str = "", note: str = "", by: str | None = None,
               is_admin: bool = False, now: datetime | None = None) -> dict:
    """批次標認領（不 commit）。只接受目前清單上有的列；status 空字串＝清除（連單位、備註）。
    別人標過、而且差異沒變的列，只有原標記人或管理員能改。"""
    if status not in STATUS_LABEL:
        raise ValueError(f"不認得的認領狀態：{status}（可選：是我的、不是我的、待釐清，或空白＝清除）")
    if not (by or "").strip():
        raise ValueError("認不出是誰在標記（登入狀態不明），不寫入")
    keys = [k for k in dict.fromkeys(str(k).strip() for k in (keys or [])) if k]
    if not keys:
        raise ValueError("沒有選任何一列")
    if len(keys) > MAX_KEYS:
        raise ValueError(f"一次最多 {MAX_KEYS} 列")
    unit, note = _text(unit, "負責單位"), _text(note, "備註")
    if status == "mine" and not unit:
        raise ValueError("標「是我的」要填負責單位")
    if status in ("not_mine", "unclear") and not note:
        raise ValueError(f"標「{STATUS_LABEL[status]}」要寫原因（之後仲裁用）")
    if status == "":
        unit, note = "", ""
    cur = {r["key"]: r for r in items(conn, now)}
    bad = [k for k in keys if k not in cur or cur[k]["kind"] in NOT_DIFF]
    if bad:
        raise ValueError(f"有 {len(bad)} 列已不在差異清單上（可能剛被處理掉），請重新整理後再選：{bad[0][:60]}")
    if not is_admin:
        others = [k for k in keys if cur[k]["status"] and cur[k]["claimed_by"] and cur[k]["claimed_by"] != by]
        if others:
            r = cur[others[0]]
            raise ValueError(f"有 {len(others)} 列已由別人標記（例：{r['hostname'] or r['ip']} 由 {r['claimed_by']} 標「{r['status_label']}」），"
                             "只有原標記人或管理員能改")
    ensure(conn)
    at = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    changed = 0
    for k in keys:
        r = cur[k]
        if (r["status"], r["unit"], r["note"]) == (status, unit, note):
            continue                                    # 完全沒變：不寫、不洗歷程
        conn.execute("INSERT INTO asset_claim (item_key, status, unit, note, updated_by, updated_at, diff_sig) VALUES (?,?,?,?,?,?,?) "
                     "ON CONFLICT(item_key) DO UPDATE SET status = excluded.status, unit = excluded.unit, note = excluded.note, "
                     "updated_by = excluded.updated_by, updated_at = excluded.updated_at, diff_sig = excluded.diff_sig",
                     (k, status, unit, note, by, at, sig(r["diff"])))
        conn.execute("INSERT INTO asset_claim_log (item_key, before_status, after_status, unit, note, by, at, before_unit, before_note, diff) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)", (k, r["status"], status, unit, note, by, at, r["unit"], r["note"], r["diff"]))
        changed += 1
    return {"updated": changed, "skipped": len(keys) - changed, "status": status, "at": at}


def history(conn, key: str) -> dict:
    if not _has(conn, "asset_claim_log"):
        return {"items": [], "total": 0, "truncated": False}
    total = conn.execute("SELECT COUNT(*) FROM asset_claim_log WHERE item_key = ?", (key,)).fetchone()[0]
    out = []
    for r in conn.execute("SELECT * FROM asset_claim_log WHERE item_key = ? ORDER BY id DESC LIMIT ?", (key, HISTORY_LIMIT)):
        d = dict(r)
        d["before_label"] = STATUS_LABEL.get(d["before_status"] or "", d["before_status"])
        d["after_label"] = STATUS_LABEL.get(d["after_status"] or "", d["after_status"])
        out.append(d)
    return {"items": out, "total": total, "truncated": total > HISTORY_LIMIT}
