"""U139：6.2 設備收集「沒在用的設備分三層」（SAN 交換器／HMC／FlashSystem／VIOS 四類共用一套）。⚠ 危險區 D3（台數／口徑）＋ D4。

使用者 2026-12-18：「CIA 登記有，但是盤點系統登記沒有……這樣會讓我誤以為是有機器、我沒有去申請。」
方案 AI/方案_U139_沒在用的設備分開列_2026-12-18.md v2 定稿；Antigravity 檢核全部接受。

全部**唯讀**（只有人工確認那兩張新表會寫）、不連任何主機、不改 6.1 納管、不動各 collector 送到設備的連線與指令。

開關（app_settings，沒有設定值＝開，2026-12-30；明確設成關＝四個清單端點與 U139 之前完全相同）：
  device_scope_layers           6.2 清單改用新母體＋三層
  existence_device_evidence     全站存在性納入設備證據（見 existence.py；6.2 三層分類一律用「含設備證據」那一份，不受它影響）

母體（四類同一套）：
  資產庫名稱符合該類字樣的登記列（字樣沿用各 collector 現值）＋收過但沒登記的；位址欄拆開；排除退役（備查、不計入）；
  同一台用 system_stats.machine_key 分組（另：兩列登記共用同一個位址視為同一台，跟舊清單的別名合併一致，列進「合併重複」）。
帳：改前列數 ＝ 現役共 N ＋ 退役 X ＋ 合併重複 Y － 新納入 Z（每個數都可列出是哪幾筆，list_for）。
  改前列數＝舊清單函式（list_switches／list_consoles／list_systems／list_hosts）原樣的列數；
  把每一列舊列對到新的一組：一組內多出來的舊列＝Y；一組也沒有舊列對到＝Z（收過但沒登記的新設備為主，其餘原因另記）。

分層（每台一個值，順序即優先序）：
  1. 人工確認在用 → in_use；人工確認沒在用 → suspect。
  2. 收過但沒登記 → in_use（沒成功收過、只嘗試過又沒有時效內的回應 → pending，寧可留在待辦）。
  3. 含設備證據的存在等級是 onboarded／inventory／collect_stale／scan／device → in_use。
  4. cia_only：這台每一個位址所在的網段都「近期掃過、而且那次掃描同網段有別台活著」→ suspect；其餘 → pending。
  5. none → suspect（以前有來源建檔、最新一次已沒看到）。
  「近期掃過」＝位址落在 scan_coverage（ok=1）的某個網段內，取涵蓋它的網段中最近一次掃完的那次（existence 的挑法），
  而且那次掃描要在時效內：天數沿用 2-1 的「幾天算舊」設定（collect_dispatch.stale_days，預設 30，跟 scan_scope.recent_coverage
  同一個數字、同一種讀法，讀不到用 30）。超過時效＝系統無法判斷 → pending（cia_only_segment_scan_stale）。
人工確認的對法（W-U139-A7：「確認沒在用」在結構上蓋不過任何活著的證據）：
  對法只有一條（兩種確認共用）：標記存的機器鍵在這一組的鍵裡，而且這一組現在的有效序號集合＝標記當時存的有效序號集合（序號先去空白與無效值，
  清單在 existence_rules.json 的 invalid_serials）。對不上一律列進「對不到機器的確認」（登記變了，請重新確認）。完全不靠位址、不靠序號對。
  「確認沒在用」另外有三條限制：① 只能標在有登記、而且有效序號不是空的設備（不然分不出是哪一台）；② 寫入當下系統自動判定已經是在用 → 拒絕；
  ③ 標了之後只要系統自動判定變成在用（existence 與 6.2 設備證據，現有時效口徑）→ 這筆不生效、conflict＝alive、照自動判定分層（一定是在用、留在待處理）。
  「自動判定是在用」只來自觀測或盤點來源（查證清單 seen 為真的那些）；資產登記（CIA）本身不算。「確定在用」不受活著證據影響。
  同一組同時對到在用與沒在用 → 都不生效、conflict＝contradict；狀態相同的多筆 → 最近一筆生效、其餘列 basis.mark.others。頁首 mark_conflicts＝有衝突旗標的台數。
  組鍵不看確認（固定取組內資料庫 id 最小那列的鍵；沒登記用自己的鍵）。
  讀清單（GET）一律不寫庫；寫入端點（確定／確認沒在用／取消）鎖外先 build、進 BEGIN IMMEDIATE 後只讀寫人工確認表並重讀目標列，
  跟鎖外看到的不同就整批放棄（MarkConflictError → 409）。取消：設備列＝清這一組全部對到的確認；孤兒（orphan=True 或鍵不是任何一組）＝只清那一筆。
  「看得到」只有一個判斷（W-U139-A8 seen_any）：查證清單六個來源任何一個在自己的有效時效內 seen 為真，就不能藏——不能標沒在用、已標的不生效（conflict＝alive）、
  自動分層不可以是疑似沒在用（原本疑似的改列待確認 seen_elsewhere）。涵蓋這一組全部的機器鍵（含同位址／同序號另一列併到的鍵）與全部位址。
  退役備查的列若任何位址（不屬於現役組的）在設備證據時效內 6.2 收集成功或測連線有主機回應 → 只標示（basis.retired_alive），不另算一台、不改任何台數。
"""
from __future__ import annotations

import ipaddress
import json
import sys
from datetime import datetime, timedelta

import device_proof
import device_reach
import existence
import lifecycle
import manage_state as ms
import system_stats

KINDS = tuple(device_reach.KINDS)            # san／flash／hmc／vios
SETTING_LAYERS = "device_scope_layers"
SETTING_EVIDENCE = existence.EVIDENCE_SETTING
LAYERS_DEFAULT = True

L_IN_USE, L_PENDING, L_SUSPECT = "in_use", "pending", "suspect"
LAYERS = (L_IN_USE, L_PENDING, L_SUSPECT)
LAYER_LABEL = {L_IN_USE: "在用", L_PENDING: "只有 CIA・待確認", L_SUSPECT: "疑似沒在用"}
MARK_STATES = {"in_use": "確定在用", "not_in_use": "確認沒在用"}
#: list_for 的範圍名稱。work＝待處理（在用＋待確認）：「未收集」「尚未測」只算它
SCOPES = ("all", "work", "in_use", "pending", "suspect", "retired", "merged", "new", "uncollected", "untested",
          "collected", "work_collected", "new_unregistered", "scan_stale", "orphan_marks", "mark_conflicts", "retired_alive")

#: 有這些存在等級＝在用（existence.LEVEL_ORDER_DEVICE 的前五級）
_IN_USE_LEVELS = (existence.L_ONBOARDED, existence.L_INVENTORY, existence.L_COLLECT_STALE, existence.L_SCAN, existence.L_DEVICE)

_DDL_MARK = """
CREATE TABLE IF NOT EXISTS device_scope_mark (
    machine_key TEXT NOT NULL,
    kind        TEXT NOT NULL,
    state       TEXT NOT NULL,
    note        TEXT,
    marked_by   TEXT,
    marked_at   TEXT NOT NULL,
    serials     TEXT,
    addrs       TEXT,
    PRIMARY KEY (machine_key, kind)
);
CREATE TABLE IF NOT EXISTS device_scope_mark_history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_key  TEXT NOT NULL,
    kind         TEXT NOT NULL,
    action       TEXT NOT NULL,
    state        TEXT,
    note         TEXT,
    before_state TEXT,
    before_note  TEXT,
    acted_by     TEXT,
    acted_at     TEXT NOT NULL
);
"""


# ============================================================ 開關
def layers_enabled(conn) -> bool:
    """6.2 三層顯示：沒有設定值＝開（2026-12-30 使用者「等01 同意」）。"""
    return existence.flag_setting(conn, SETTING_LAYERS, LAYERS_DEFAULT)


def settings(conn) -> dict:
    return {SETTING_LAYERS: layers_enabled(conn), SETTING_EVIDENCE: existence.device_evidence_enabled(conn)}


def ensure_mark_tables(conn) -> None:
    """建表；舊庫的 device_scope_mark 補 serials／addrs 兩欄（可重跑；人工確認表是 U139 才新增的，不存在沒有序號的舊標記）。"""
    conn.executescript(_DDL_MARK)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(device_scope_mark)")}
    for c in ("serials", "addrs"):
        if c not in cols:
            conn.execute(f"ALTER TABLE device_scope_mark ADD COLUMN {c} TEXT")


# ============================================================ 母體
def _blob(r, fields) -> str:
    return " ".join(str(r[k] or "") for k in fields)


def _matcher(kind: str):
    """該類設備在資產庫裡的字樣判斷——欄位與字樣沿用各 collector 現值（改前清單函式同一份）。"""
    if kind == "san":
        import san_collector
        hints = san_collector._SAN_HINTS
        return lambda r: any(h in _blob(r, ("device_model", "asset_name", "hostname", "os")).lower() for h in hints)
    if kind == "hmc":
        import hmc_collector
        hints = hmc_collector._HMC_HINTS
        return lambda r: any(h in _blob(r, ("device_model", "asset_name", "hostname")).lower() for h in hints)
    if kind == "flash":
        import flash_collector
        rx = flash_collector._FLASH_HINT
        return lambda r: bool(rx.search(_blob(r, ("device_model", "asset_name", "hostname"))))
    if kind == "vios":
        import vios_collector
        hints = vios_collector._VIOS_HINTS
        return lambda r: any(h in _blob(r, ("hostname", "asset_name", "device_model")).lower() for h in hints)
    raise ValueError(f"不認得的設備種類：{kind}")


_TABLE = {"san": "san_switch", "hmc": "hmc_console", "flash": "flash_system", "vios": "vios_host"}


def _norm(ip) -> str:
    return device_reach.norm_ip(ip)


def _invalid_serials() -> frozenset:
    """無效序號（空白、"-"、"N/A"…）清單：existence_rules.json 的 invalid_serials（設定檔，不寫死），大小寫不分。"""
    return frozenset(str(x).strip().upper() for x in (existence.load_rules().get("invalid_serials") or []))


def _norm_serial(v, bad: frozenset) -> str | None:
    s = str(v or "").strip().upper()
    return None if (not s or s in bad) else s


def _t19(v) -> str:
    """時間字串統一成 'YYYY-MM-DD HH:MM:SS' 好比先後（各來源有的帶 T）。"""
    return str(v or "").replace("T", " ")[:19]


def _table_rows(conn, kind: str) -> list[dict]:
    """收過（含只嘗試過）的設備列：san_switch／hmc_console／flash_system／vios_host。表不存在＝沒有（舊庫）。"""
    t = _TABLE[kind]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is None:
        return []
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
    sel = [c for c in ("ip", "collected_at", "last_attempt_at", "last_kind", "switch_name", "name", "vios_name",
                       "wwpn_count", "zone_count", "port_count") if c in cols]
    return [dict(r) for r in conn.execute(f"SELECT {', '.join(sel)} FROM {t}")]


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[max(a, b)] = min(a, b)


def build(conn, kind: str, now: datetime | None = None, legacy_items: list[dict] | None = None) -> dict:
    """某一類設備的完整三層模型（唯讀）。legacy_items：呼叫端已經取好的舊清單（端點用，省一次查詢）；沒給就現取。"""
    if kind not in KINDS:
        raise ValueError(f"不認得的設備種類：{kind}")
    now = now or datetime.now()
    match = _matcher(kind)
    marks = _marks(conn, kind)
    bad = _invalid_serials()

    # ── 1. 資產庫登記列（字樣符合、有位址欄）
    hw = [dict(r) for r in conn.execute(
        "SELECT id, asset_serial, hostname, ip, device_model, asset_name, os, asset_status, owner, custodian, user_name, usage_unit "
        "FROM hardware "
        "WHERE ip IS NOT NULL AND ip != ''")]
    reg: list[dict] = []
    for r in hw:
        if not match(r):
            continue
        r["ips"] = [_norm(i) for i in ms.ips_of(r["ip"])]
        if not r["ips"] and kind != "san":
            continue                                    # 舊 HMC／Flash／VIOS 清單不收沒有合法位址的列（SAN 舊清單收）
        r["retired"] = (r["asset_status"] or "").strip() in lifecycle.RETIRED_STATUS
        r["base_key"] = system_stats.machine_key(r["hostname"], r["ip"], r["asset_serial"])
        reg.append(r)
    # 位址／序號 → 資產庫裡（任何種類、現役）的機器鍵：查證時把「同 IP 或同序號另一列不符合種類比對、existence 併到別把鍵」的證據找回來
    keys_by_ip: dict[str, set] = {}
    keys_by_serial: dict[str, set] = {}
    for r in hw:
        if (r["asset_status"] or "").strip() in lifecycle.RETIRED_STATUS:
            continue
        kk = system_stats.machine_key(r["hostname"], r["ip"], r["asset_serial"])
        for a_ in ms.ips_of(r["ip"]):
            keys_by_ip.setdefault(_norm(a_), set()).add(kk)
        sn_ = _norm_serial(r["asset_serial"], bad)                                  # 無效字樣（-、N/A…）不進索引；大小寫與前後空白統一
        if sn_:
            keys_by_serial.setdefault(sn_, set()).add(kk)
    for r in conn.execute(                                                          # 現役但沒填位址的列：上面那段看不到，序號仍要能把它的鍵找回來
            "SELECT asset_serial, hostname, ip, asset_status FROM hardware WHERE ip IS NULL OR ip = ''"):
        if (r["asset_status"] or "").strip() in lifecycle.RETIRED_STATUS:
            continue
        sn_ = _norm_serial(r["asset_serial"], bad)
        if sn_:
            keys_by_serial.setdefault(sn_, set()).add(system_stats.machine_key(r["hostname"], r["ip"], r["asset_serial"]))

    # ── 2. 分組：同一台（machine_key；退役自成一組、不跟現役合併）＋共用位址視為同一台
    uf = _UF(len(reg))
    by_key: dict[tuple, int] = {}
    by_addr: dict[tuple, int] = {}
    for i, r in enumerate(reg):
        k = (r["retired"], r["base_key"])
        if k in by_key:
            uf.union(by_key[k], i)
        else:
            by_key[k] = i
        for a in r["ips"]:
            ak = (r["retired"], a)
            if ak in by_addr:
                uf.union(by_addr[ak], i)
            else:
                by_addr[ak] = i
    groups: dict[int, dict] = {}
    for i, r in enumerate(reg):
        root = uf.find(i)
        g = groups.setdefault(root, {"rows": [], "retired": r["retired"], "registered": True})
        g["rows"].append(r)
    glist: list[dict] = []
    for g in groups.values():
        rows = g["rows"]
        g["base_keys"] = sorted({r["base_key"] for r in rows})
        # 組鍵要對「多登記一列」穩定：用組內資料庫編號最小那列的鍵（新登記的列編號一定比較大，不會把既有組的鍵換掉；
        # 不用「排序後第一個」，那會因為多一列主機名排序較前就變）
        base = min(rows, key=lambda r: r["id"])["base_key"]                  # 不看人工確認：確認靠「存的鍵在這一組的鍵裡」對上，組鍵怎麼選不影響
        g["key"] = ("ret:" if g["retired"] else "") + base
        g["ips"] = list(dict.fromkeys(a for r in rows for a in r["ips"]))
        g["serials"] = [r["asset_serial"] for r in rows if r["asset_serial"]]
        g["serials_n"] = frozenset(x for x in (_norm_serial(r["asset_serial"], bad) for r in rows) if x)
        g["mark_keys"] = list(g["base_keys"])
        extra = set()
        for a_ in g["ips"]:
            extra |= keys_by_ip.get(a_, set())
        for sn_ in g["serials_n"]:
            extra |= keys_by_serial.get(sn_, set())
        g["extra_keys"] = sorted(extra - set(g["base_keys"]))
        g["hostnames"] = list(dict.fromkeys(r["hostname"] for r in rows if r["hostname"]))
        g["ip_raw"] = rows[0]["ip"]
        g["tbl"] = []
        g["legacy"] = []
        g["new_reason"] = None
        glist.append(g)

    addr_idx: dict[str, list[dict]] = {}
    for g in glist:
        for a in g["ips"]:
            addr_idx.setdefault(a, []).append(g)
    serial_idx: dict[str, dict] = {}
    for g in glist:
        for r in g["rows"]:
            if r["asset_serial"]:
                serial_idx[r["asset_serial"]] = g

    def _group_of(addr: str) -> dict | None:
        cands = addr_idx.get(addr) or []
        act = [g for g in cands if not g["retired"]]
        return (act or cands or [None])[0]

    ex = existence.compute(conn, now=None, device_evidence=True)
    reach = {_norm(ip): r for ip, r in device_reach._rows(conn, kind).items()}
    cut_dev = ex["cutoff_evidence"]                                     # 設備證據時效（沿用 existence 現值，不另訂）

    ev_by_ip: dict[str, list] = {}
    for e in device_proof.evidence(conn, cut_dev, (kind,)):                 # 設備證據（時效內的 6.2 收集成功／測連線有主機回應／收集嘗試進到登入層）
        ev_by_ip.setdefault(_norm(e["ip"]), []).append(e)

    # ── 3. 收過的設備列：對得到登記組就掛上去（只對得到退役登記的，留在退役備查，A6 以前的行為），對不到＝收過但沒登記（自成一組）
    for t in _table_rows(conn, kind):
        a = _norm(t["ip"])
        g = _group_of(a)
        if g is None:
            g = {"rows": [], "retired": False, "registered": False, "base_keys": [], "ips": [a], "serials": [],
                 "hostnames": [], "ip_raw": t["ip"], "tbl": [], "legacy": [], "new_reason": None,
                 "key": existence.extra_key(None, a), "serials_n": frozenset()}
            g["mark_keys"] = [g["key"]]                       # 沒登記的設備用它自己的鍵對人工確認（不然標了立刻變孤兒、取消不掉）
            glist.append(g)
            addr_idx[a] = [g]
        g["tbl"].append(t)

    # ── 4. 把舊清單的每一列對到新的一組
    legacy = legacy_items if legacy_items is not None else device_reach._list_items(conn, kind)
    unmapped: list[dict] = []
    for it in legacy:
        if it.get("unlisted"):
            continue                                    # HMC 補出來的「未登記」列本來就不算台數
        g = None
        if it.get("asset_serial") and it["asset_serial"] in serial_idx:
            g = serial_idx[it["asset_serial"]]
        if g is None:
            cand = [it.get("ip"), *(it.get("aliases") or [])]
            cand = [_norm(x) for x in cand if x] + [_norm(x) for x in ms.ips_of(it.get("ip"))]
            for a in cand:
                g = _group_of(a)
                if g:
                    break
        if g is None:
            unmapped.append(it)
        else:
            g["legacy"].append(it)

    # ── 5. 每組的位址／收集／測連線狀態
    for g in glist:
        ts = [t["collected_at"] for t in g["tbl"] if t.get("collected_at")]
        g["collected_at"] = max(ts) if ts else None
        g["collected"] = bool(ts)
        g["tested"] = any((reach.get(a) or {}).get("reach_status") for a in g["ips"])
        g["alive"] = max([(reach.get(a) or {}).get("alive_at") or "" for a in g["ips"]] or [""]) or None
        col_win = [t["collected_at"] for t in g["tbl"] if t.get("collected_at") and _t19(t["collected_at"]) >= cut_dev]
        g["collected_win_at"] = max(col_win) if col_win else None             # 設備證據時效內的收集成功（查證清單 device_collect 用）
        g["alive_win_at"] = g["alive"] if g["alive"] and _t19(g["alive"]) >= cut_dev else None
        if not g["legacy"]:
            g["new_reason"] = "collected_unregistered" if not g["registered"] else "no_legacy_row"

    active = [g for g in glist if not g["retired"]]
    retired = [g for g in glist if g["retired"]]
    # 退役備查的組：任何位址（不屬於現役組的）在設備證據時效內 6.2 收集成功或測連線有主機回應 → 只標示，不另算一台、不改任何台數
    active_addrs = {a for g in active for a in g["ips"]}
    for g in glist:
        g["retired_alive"] = None
    for g in retired:
        best = None
        for a in g["ips"]:
            if a in active_addrs:
                continue                                                      # 位址已改配給現役設備：現役組優先，不標在退役組上
            for e in ev_by_ip.get(a, []):
                if best is None or _t19(e["at"]) > _t19(best["at"]):
                    best = {"source": "device_collect" if e["src"] == "collect" else "device_reach", "at": e["at"], "ip": a}
        g["retired_alive"] = best

    # ── 6. 分層
    mach = {m["key"]: m for m in ex["machines"]}
    hits, orphans = _match_marks(active, marks, bad)
    scan = _ScanInfo(conn, now)
    ctx = _CheckedCtx(conn, ex, scan)
    ctx.mach_by_ip = {_norm(x["ip"]): x for x in ex["machines"] if not x["in_asset_db"] and x.get("ip")}   # 只有掃描／收集看到的機器：用位址找存在性證據
    for g in active:
        lst = sorted(hits.get(id(g), []), key=lambda x: (x[0].get("marked_at") or "", x[0]["machine_key"]), reverse=True)
        g["marks_all"] = [dict(m, matched_by=how) for m, how in lst]            # 對到這一組的全部確認（取消時一次清）
        g["mark_conflict"] = None
        if len({m["state"] for m in g["marks_all"]}) > 1:                       # 一筆在用、一筆沒在用：都不生效
            g["mark_raw"], g["mark_others"] = None, list(g["marks_all"])
            g["mark_conflict"] = {"kind": "contradict", "source": None, "at": None}
        else:
            g["mark_raw"] = g["marks_all"][0] if g["marks_all"] else None
            g["mark_others"] = g["marks_all"][1:]
        _layer(g, mach, scan, ex, ctx, reach)
    for g in retired:
        g["layer"], g["reason"], g["reason_text"], g["evidence"], g["segments"] = None, "retired", "資產狀態是停用／報廢／閒置（備查，不計入）", [], []
        g["mark"] = None
        g["mark_eff"] = None
        g["checked"] = []

    old_rows = sum(1 for it in legacy if not it.get("unlisted"))
    merged = []
    for g in glist:
        for extra in g["legacy"][1:]:
            merged.append({"group_key": g["key"], "ip": extra.get("ip"), "hostname": extra.get("hostname"),
                           "asset_serial": extra.get("asset_serial"), "into_hostname": (g["hostnames"] or [None])[0],
                           "into_ip": (g["ips"] or [g["ip_raw"]])[0]})
    return {"kind": kind, "groups": glist, "active": active, "retired": retired, "merged": merged,
            "old_rows": old_rows, "unmapped": unmapped, "as_of": now.strftime("%Y-%m-%d %H:%M:%S"),
            "legacy": legacy, "orphans": orphans, "marks_raw": marks,
            "stale_days": scan.days}


# ============================================================ 分層
class _ScanInfo:
    """近期掃描涵蓋的查詢（沿用 existence._scan_cover：位址所在網段最近一次掃完的那次；再加時效）。
    時效天數＝2-1 的「幾天算舊」（collect_dispatch.stale_days），讀法與 scan_scope.recent_coverage 相同。"""

    def __init__(self, conn, now: datetime | None = None):
        self.conn = conn
        _latest, cover = existence._scan_cover(conn)
        self.cover = cover
        self._alive_by_t: dict[str, list] = {}
        try:
            import collect_dispatch

            self.days = int(collect_dispatch.stale_days(conn))
        except Exception:  # noqa: BLE001 - 設定讀不到（舊庫）：用 2-1 的預設 30 天（同 scan_scope.recent_coverage）
            self.days = 30
        self.cutoff = ((now or datetime.now()) - timedelta(days=self.days)).strftime("%Y-%m-%d %H:%M:%S")

    def _alive(self, t: str) -> list:
        if t not in self._alive_by_t:
            out = []
            for (ip,) in self.conn.execute("SELECT ip FROM scan_history WHERE scan_ok = 1 AND scan_time = ?", (t,)):
                try:
                    out.append(ipaddress.ip_address(str(ip).strip()))
                except ValueError:
                    continue
            self._alive_by_t[t] = out
        return self._alive_by_t[t]

    def cover_for(self, ip: str):
        """(涵蓋這個位址的網段, 那段最近一次掃完的時間)；沒涵蓋＝None。挑法同 of()，不查掃描結果（只看已載入的涵蓋表）。"""
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        best = None
        for net, t in self.cover:
            if net.version == a.version and a in net:
                if best is None or (t, net.prefixlen) > (best[1], best[0].prefixlen):
                    best = (net, t)
        return best

    def of(self, ip: str, own: set[str]) -> dict:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return {"ip": ip, "covered": False, "net": None, "scanned_at": None, "alive_others": 0,
                    "fresh": None, "stale_days": self.days}
        best = None
        for net, t in self.cover:
            if net.version == a.version and a in net:
                if best is None or (t, net.prefixlen) > (best[1], best[0].prefixlen):
                    best = (net, t)
        if best is None:
            return {"ip": ip, "covered": False, "net": None, "scanned_at": None, "alive_others": 0,
                    "fresh": None, "stale_days": self.days}
        net, t = best
        others = sum(1 for x in self._alive(t) if x in net and str(x) not in own)
        return {"ip": ip, "covered": True, "net": str(net), "scanned_at": t, "alive_others": others,
                "fresh": bool(t) and str(t) >= self.cutoff, "stale_days": self.days}


def _marks(conn, kind: str) -> dict[str, dict]:
    try:
        return {r["machine_key"]: dict(r) for r in conn.execute("SELECT * FROM device_scope_mark WHERE kind = ?", (kind,))}
    except Exception as exc:  # noqa: BLE001 - 只有「沒有這張表」（舊庫）才當沒有人工確認
        if "no such table" in str(exc):
            return {}
        raise


def _jl(v) -> list[str]:
    """人工確認裡存的 JSON 清單（序號、位址）。空或壞掉＝沒有。"""
    try:
        out = json.loads(v) if v else []
    except (TypeError, ValueError):  # 欄位內容壞掉＝當作沒存序號／位址：只少一條重新對上的線索，標記照鍵仍然有效，不會被顯示成沒資料
        return []
    return [str(x) for x in out] if isinstance(out, list) else []


def _addr_owner(mk: dict, addr_idx: dict, skip: dict | None = None):
    """標記存的位址現在登記在哪一組（只用來讓畫面講得出來，不用來對人工確認）。"""
    for v in (_norm(x) for x in _jl(mk.get("addrs"))):
        for g in addr_idx.get(v, {}).values():
            if g is not skip:
                return g
    return None


def _match_marks(active: list[dict], marks: dict[str, dict], bad: frozenset):
    """把每一筆人工確認對到一組現役機器（只在記憶體算，不寫庫）。回 (組 id→[(確認, "key")], 孤兒清單)。
    唯一的條件：標記存的鍵在這一組的鍵裡，而且這一組現在的有效序號集合＝標記當時存的有效序號集合（兩種確認共用）。"""
    hits: dict[int, list[tuple[dict, str]]] = {}
    key_owner = {k: g for g in active for k in g["mark_keys"]}
    addr_idx: dict[str, dict[int, dict]] = {}
    for g in active:
        for a in g["ips"]:
            addr_idx.setdefault(a, {})[id(g)] = g
    orphans: list[dict] = []
    for mk in sorted(marks.values(), key=lambda m: (m.get("marked_at") or "", m["machine_key"]), reverse=True):
        ms_ = {x for x in (_norm_serial(v, bad) for v in _jl(mk.get("serials"))) if x}
        g = key_owner.get(mk["machine_key"])
        if g is not None and g["serials_n"] == ms_ and (ms_ or mk["state"] != "not_in_use"):    # 「確認沒在用」讀取端也要求有效序號非空
            hits.setdefault(id(g), []).append((mk, "key"))
        else:
            orphans.append(_orphan_item(mk, same_key=g, same_addr=_addr_owner(mk, addr_idx, g)))
    return hits, orphans


def _g_brief(g: dict | None):
    return ({"scope_key": g["key"], "hostname": (g["hostnames"] or [None])[0], "serials": list(g["serials"])} if g else None)


ORPHAN_CHANGED = "登記變了，請重新確認"
ORPHAN_NONE = "找不到對應的機器，請重新確認或取消"


def _orphan_item(mk: dict, same_key: dict | None = None, same_addr: dict | None = None) -> dict:
    """對不到機器的確認。same_key＝同一個鍵現在是哪一台；same_addr＝標記存的位址現在登記在哪一台（只供畫面講清楚，不用來對上）。"""
    changed = bool(same_key or same_addr)
    return {"scope_key": mk["machine_key"], "kind": mk.get("kind"), "state": mk["state"],
            "state_label": MARK_STATES.get(mk["state"], mk["state"]), "note": mk.get("note"), "by": mk.get("marked_by"),
            "at": mk.get("marked_at"), "serials": _jl(mk.get("serials")), "addrs": _jl(mk.get("addrs")),
            "reason": "registration_changed" if changed else "no_machine", "reason_text": ORPHAN_CHANGED if changed else ORPHAN_NONE,
            "same_key_now": _g_brief(same_key), "same_addr_now": _g_brief(same_addr)}


#: existence.last_seen 的鍵 → 這裡對外的來源代碼。existence 的收集帳號證據叫 "collect"，跟 6.2 設備收集成功（device_collect）
#: 同名會混，所以對外一律叫 account_collect；其餘沿用 existence 的鍵與標籤（existence._EV_LABEL）。
_EV_CODE = {"collect": "account_collect"}
_EV_TEXT = {"account_collect": "納管收集（收集帳號）"}


def _ev_list(g: dict) -> list[dict]:
    out = []
    for t in g["tbl"]:
        if t.get("collected_at"):
            out.append({"src": "device_collect", "label": "6.2 收集成功", "at": t["collected_at"]})
    if g.get("alive"):
        out.append({"src": "device_reach", "label": "測連線／收集嘗試有主機回應", "at": g["alive"]})
    for k, v in sorted((g.get("last_seen_all") or {}).items(), key=lambda kv: kv[1] or "", reverse=True):
        code = _EV_CODE.get(k, k)
        out.append({"src": code, "label": _EV_TEXT.get(code) or existence._EV_LABEL.get(k, k), "at": v})
    return out


class _CheckedCtx:
    """「查了哪些來源」要用的全域資料，每次建模只查一次（不逐台各查一次）。"""

    def __init__(self, conn, ex: dict, scan: _ScanInfo):
        rules = ex["rules"]
        self.scan = scan
        self.snap = {s["source"]: s for s in ex["summary"]["sources"]}
        self.inv_sources = tuple(rules.get("inventory_sources") or ())
        self.collect_latest = None
        srcs = tuple(rules.get("collect_service_sources") or ())
        queries = [("SELECT MAX(last_seen) FROM host_account", ()),
                   ("SELECT MAX(collect_checked_at) FROM hardware WHERE collect_ok = 1", ())]
        if srcs:
            queries.append((f"SELECT MAX(last_seen) FROM host_service WHERE source IN ({','.join('?' for _ in srcs)})", srcs))
        for sql, args in queries:
            try:
                v = conn.execute(sql, args).fetchone()[0]
            except Exception as exc:  # noqa: BLE001 - 只有「沒有這張表」（舊庫）才當沒有這種來源；其他錯誤要讓人看到
                if "no such table" in str(exc):
                    continue
                raise
            if v and str(v) > (self.collect_latest or ""):
                self.collect_latest = str(v)


def _checked(g: dict, ctx: _CheckedCtx, reach: dict) -> list[dict]:
    """這台「系統查過哪些來源、各自什麼時候查、有沒有看到」。不論有沒有看到都列；source_latest 是 null＝這個來源沒查過（沒資料），
    跟「查過沒看到」（source_latest 有值、seen false）分開。seen＝existence 算存在時採用的那個判斷（最新一次匯入／掃描涵蓋／時效內）；
    seen_at＝看到時的時間；以前看過但最新一次沒看到的，時間放 seen_before_at（seen_at 維持 null）。全部由 build 已算好的資料組出，不另外逐台查詢。"""
    ev, ls = g.get("ev_codes") or set(), g.get("last_seen_all") or {}
    out = []

    def add(source, label, latest, seen, seen_at, stale=False, before=None, **extra):
        out.append({"source": source, "label": label, "source_latest": latest, "seen": bool(seen),
                    "seen_at": seen_at if seen else None, "stale": bool(stale),
                    "seen_before_at": None if seen else (before or None), **extra})

    for src in ctx.inv_sources:
        sn = ctx.snap.get(src) or {}
        key = f"inv:{src}"
        seen = key in ev and bool(sn.get("latest"))
        add(src, existence.SOURCE_LABEL.get(src, src), sn.get("latest"), seen, ls.get(key), sn.get("stale"), before=ls.get(key))
    covered = [t for t in (ctx.scan.cover_for(a) for a in g["ips"]) if t]
    scan_latest = max((t for _n, t in covered), default=None)
    scan_seen = "scan" in ev
    if scan_seen and scan_latest is None:
        scan_latest = ls.get("scan")                 # 沒有涵蓋紀錄時 existence 退用最新一批掃描；被看到就代表這個來源查過
    add("scan", existence.SOURCE_LABEL["scan"], scan_latest, scan_seen, ls.get("scan"),
        (ctx.snap.get("scan") or {}).get("stale"), covered=bool(covered))
    acc_seen = bool({"onboarded", "collect_stale"} & ev)
    old_acc = acc_seen and "onboarded" not in ev                              # 只有較舊的收集紀錄（existence 一樣算在用）：照算 seen，但標出是舊的
    add("account_collect", _EV_TEXT["account_collect"] + ("（較舊的收集紀錄）" if old_acc else ""), ctx.collect_latest, acc_seen,
        ls.get("collect"), stale=old_acc, before=ls.get("collect"))
    tbl_ts = [x for t in g["tbl"] for x in (t.get("collected_at"), t.get("last_attempt_at")) if x]
    all_col = [t["collected_at"] for t in g["tbl"] if t.get("collected_at")]
    add("device_collect", "6.2 收集成功", max(tbl_ts, default=None), g["collected_win_at"], g["collected_win_at"],
        stale=bool(all_col) and not g["collected_win_at"], before=max(all_col, default=None))       # 過期的：seen 假，時間放 seen_before_at
    rr = [reach.get(a) or {} for a in g["ips"]]
    r_ts = [x for r in rr for x in (r.get("reach_at"), r.get("attempt_at")) if x]
    add("device_reach", "測連線／收集嘗試有主機回應", max(r_ts, default=None), g["alive_win_at"], g["alive_win_at"],
        stale=bool(g.get("alive")) and not g["alive_win_at"], before=g.get("alive"))
    return out


def _registered_as(g: dict) -> dict:
    """資產庫（CIA／DY）登記的資料：合併重複的多列全部列出，讓匯出的人知道要更正哪幾筆。"""
    rows = []
    for r in g["rows"]:
        d = {"asset_serial": r["asset_serial"], "hostname": r["hostname"], "ip": r["ip"]}
        for f in ("owner", "custodian", "user_name", "usage_unit"):
            if r.get(f):
                d[f] = r[f]
        rows.append(d)
    return {"serials": [x for x in g["serials"]], "hostnames": list(g["hostnames"]),
            "ips": list(dict.fromkeys(r["ip"] for r in g["rows"] if r["ip"])), "rows": rows}


_SRC_PHRASE = {
    "dynassets": "DY {d} 的匯入裡有這台", "vcenter": "vCenter／RVTools {d} 的匯入裡有這台", "scan": "掃描 {d} 看得到這台",
    "account_collect": "納管收集 {d} 連得上這台", "device_collect": "6.2 收集 {d} 成功收到這台", "device_reach": "測連線 {d} 有主機回應",
}


def _src_phrase(source: str, at) -> str:
    """把來源與時間講成人看得懂的一句（例：「DY 12-19 的匯入裡有這台」）。"""
    d = _t19(at)[5:10] if at else "?"
    return _SRC_PHRASE.get(source, source + " {d}").format(d=d)


def _alive_source(g: dict) -> tuple[str | None, str | None]:
    """讓這台算在用的那個證據（來源代碼, 時間）＝查證清單裡 seen 為真、時間最新的一筆；沒有回 (None, None)。"""
    seen = [(c["source"], c["seen_at"]) for c in g.get("checked") or [] if c["seen"]]
    timed = [x for x in seen if x[1]]
    if timed:
        return max(timed, key=lambda x: _t19(x[1]))
    return seen[0] if seen else (None, None)


def _src_addr(g: dict, source: str, reach: dict) -> str | None:
    """6.2 收集／測連線看到的是哪個位址；不是這台主位址時，說明裡要講「另一個位址」。"""
    if source == "device_collect":
        ts = [(t["collected_at"], _norm(t["ip"])) for t in g["tbl"] if t.get("collected_at") and t["collected_at"] == g.get("collected_win_at")]
    elif source == "device_reach":
        ts = [((reach.get(a) or {}).get("alive_at") or "", a) for a in g["ips"]]
        ts = [x for x in ts if x[0] and x[0] == g.get("alive_win_at")]
    else:
        return None
    a = ts[0][1] if ts else None
    return a if a and g["ips"] and a != g["ips"][0] else None


NO_SERIAL_TEXT = "這台沒有資產序號，無法確認是哪一台"
SKIPPED_TEXT = "找不到這台設備，請重新整理"


def _layer(g: dict, mach: dict, scan: _ScanInfo, ex: dict, ctx: "_CheckedCtx", reach: dict) -> None:
    m = None
    keys = g["base_keys"] or g["mark_keys"]                                     # 沒登記的設備用它自己的鍵查存在性證據
    base_cands = [mach[k] for k in keys if k in mach]
    cands = list(base_cands)
    for k in g.get("extra_keys") or []:                                        # 同位址／同序號另一列併到的鍵（只用來查證，不改自動分層）
        if k in mach and mach[k] not in cands:
            cands.append(mach[k])
    for a in g["ips"]:
        x = ctx.mach_by_ip.get(a)
        if x is not None and x not in cands:
            cands.append(x)
    if base_cands:
        m = max(base_cands, key=lambda x: x["score"])
    elif cands and not g["registered"]:
        m = max(cands, key=lambda x: x["score"])
    g["level"] = m["level"] if m else None
    g["level_label"] = m["level_label"] if m else None
    g["score"] = m["score"] if m else None
    g["ev_codes"] = {e for x in cands for e in x["evidence"]}                  # 查證清單（checked）也用這兩份，依據與查證不會互相矛盾
    g["last_seen_all"] = {}
    for x in cands:
        for k, v in (x.get("last_seen") or {}).items():
            if v and v > (g["last_seen_all"].get(k) or ""):
                g["last_seen_all"][k] = v
    g["evidence"] = _ev_list(g)
    g["checked"] = _checked(g, ctx, reach)
    g["segments"] = []

    def put(layer, code, text):
        g["layer"], g["reason"], g["reason_text"] = layer, code, text

    def _auto():
        if not g["registered"]:
            if g["collected"]:
                return put(L_IN_USE, "collected_unregistered", "收過但資產庫沒登記（實際看到的設備）")
            if g.get("alive"):
                return put(L_IN_USE, "alive_unregistered", f"資產庫沒登記；{g['alive']} 有主機回應")
            return put(L_PENDING, "unregistered_attempt_only", "資產庫沒登記，只嘗試收集過、沒有成功也沒有主機回應；先留在待處理")
        if m is None:
            return put(L_PENDING, "no_existence_record", "找不到這台的存在性紀錄，先留在待處理")
        lv = m["level"]
        if lv in _IN_USE_LEVELS:
            return put(L_IN_USE, f"level_{lv}", f"存在證據：{m['level_label']}")
        own = set(g["ips"])
        if lv == existence.L_CIA_ONLY:
            segs = [scan.of(a, own) for a in g["ips"]]
            g["segments"] = segs
            if not segs:
                return put(L_PENDING, "cia_only_no_address", "只有 CIA 登記，沒有合法位址可判斷網段，先留在待處理")
            if any(not s["covered"] for s in segs):
                bad = "、".join(s["ip"] for s in segs if not s["covered"])
                return put(L_PENDING, "cia_only_segment_unscanned",
                           f"只有 CIA 登記；位址 {bad} 所在網段近期沒有掃描涵蓋，系統無法判斷在不在，先留在待處理")
            stale = [s for s in segs if not s["fresh"]]
            if stale:
                s0 = stale[0]
                return put(L_PENDING, "cia_only_segment_scan_stale",
                           f"只有 CIA 登記；位址 {s0['ip']} 所在網段最近一次掃描是 {str(s0['scanned_at'])[:10]}，"
                           f"已超過 {s0['stale_days']} 天，系統無法判斷在不在，先留在待處理")
            if any(s["alive_others"] <= 0 for s in segs):
                return put(L_PENDING, "cia_only_segment_no_other_alive",
                           "只有 CIA 登記；所在網段掃過，但那次掃描整段沒有別台活著（可能是整段沒開放探測），先留在待處理")
            return put(L_SUSPECT, "cia_only_scanned_absent",
                       "只有 CIA 登記；所在網段近期掃過、同網段別台看得到，唯獨這台沒有")
        # none：以前有來源建檔，最新一次已沒看到
        seen = [(v, k) for k, v in (m.get("last_seen") or {}).items() if v]
        last = max(seen) if seen else None
        tail = f"；最後看到 {last[0]}（{existence._EV_LABEL.get(last[1], last[1])}）" if last else "；沒有留下最後看到的時間"
        return put(L_SUSPECT, "none_seen_before", "以前有來源建檔，最新一次已沒看到（沒有 CIA 登記）" + tail)

    _auto()                                                                     # 系統自動判定（不看人工確認）
    seen_any = any(c["seen"] for c in g["checked"])                              # 唯一的「看得到」判斷：查證清單任何一個來源在時效內看到
    g["seen_any"] = seen_any
    asrc, aat = _alive_source(g)
    phrase = None
    if seen_any:
        phrase = _src_phrase(asrc, aat)
        ad = _src_addr(g, asrc, reach)
        if ad:
            phrase = f"另一個位址 {ad} " + phrase
        if g["layer"] == L_SUSPECT:                                              # 看得到的設備不可判成疑似沒在用 → 改列待確認
            put(L_PENDING, "seen_elsewhere", f"{phrase}；系統看得到這台，不能判成疑似沒在用，先留在待處理")
    g["auto_layer"], g["auto_reason"], g["auto_text"] = g["layer"], g["reason"], g["reason_text"]
    # 「確認沒在用」能不能標：有登記、有效序號不是空、系統自動判定目前不是在用（資產登記本身不算證據）
    if not g["registered"] or not g["serials_n"]:
        g["can_mark_not_in_use"], g["cannot_reason"] = False, NO_SERIAL_TEXT
    elif g["auto_layer"] == L_IN_USE or seen_any:
        g["can_mark_not_in_use"] = False
        g["cannot_reason"] = (phrase if seen_any else g["auto_text"]) + "；不能標沒在用，若來源有誤請先更正來源"
    else:
        g["can_mark_not_in_use"], g["cannot_reason"] = True, None

    mk = g.get("mark_raw")
    conf = dict(g["mark_conflict"]) if g.get("mark_conflict") else None
    if mk and mk["state"] == "not_in_use" and not conf and (g["auto_layer"] == L_IN_USE or seen_any):
        conf = {"kind": "alive", "source": asrc or g["auto_reason"], "at": aat}   # 系統現在看得到這台：這筆「沒在用」不生效
    eff = None if conf else mk
    g["mark_eff"] = eff
    g["mark"] = None
    if mk or conf:
        g["mark"] = {"state": mk["state"] if mk else None, "state_label": MARK_STATES.get(mk["state"]) if mk else None,
                     "note": mk["note"] if mk else None, "by": mk["marked_by"] if mk else None,
                     "at": mk["marked_at"] if mk else None, "key": mk["machine_key"] if mk else None,
                     "matched_by": mk["matched_by"] if mk else None, "effective": eff is not None,
                     "conflict": conf["kind"] if conf else None, "conflict_source": conf["source"] if conf else None,
                     "conflict_at": conf["at"] if conf else None,
                     "conflict_text": _src_phrase(conf["source"], conf["at"]) if conf and conf["kind"] == "alive" and conf["at"] else None,
                     "others": [{"key": o["machine_key"], "state": o["state"], "note": o["note"], "by": o["marked_by"], "at": o["marked_at"]}
                                for o in g.get("mark_others") or []]}
    if eff and eff["state"] == "in_use":
        put(L_IN_USE, "mark_in_use", f"人工確認在用（{eff['marked_by'] or '—'}，{eff['marked_at']}）")
    elif eff and eff["state"] == "not_in_use":
        put(L_SUSPECT, "mark_not_in_use", f"人工確認沒在用（{eff['marked_by'] or '—'}，{eff['marked_at']}）")


# ============================================================ 清單與帳
def list_for(model: dict, scope: str) -> list[dict]:
    """某個範圍的清單。頁首每個數字都是這支回傳的筆數（加總＝下鑽走同一份）。"""
    if scope not in SCOPES:
        raise ValueError(f"不合法的範圍：{scope}；合法值：{'、'.join(SCOPES)}")
    act = model["active"]
    if scope == "all":
        return list(act)
    if scope == "work":
        return [g for g in act if g["layer"] in (L_IN_USE, L_PENDING)]
    if scope in LAYERS:
        return [g for g in act if g["layer"] == scope]
    if scope == "retired":
        return list(model["retired"])
    if scope == "merged":
        return list(model["merged"])
    if scope == "orphan_marks":
        return list(model["orphans"])
    if scope == "retired_alive":
        return [g for g in model["retired"] if g.get("retired_alive")]
    if scope == "mark_conflicts":
        return [g for g in act if g.get("mark") and g["mark"]["conflict"]]
    if scope == "new":
        return [g for g in model["groups"] if not g["legacy"]]
    if scope == "new_unregistered":
        return [g for g in model["groups"] if not g["legacy"] and g["new_reason"] == "collected_unregistered"]
    if scope == "collected":
        return [g for g in act if g["collected"]]
    if scope == "scan_stale":
        return [g for g in act if g["reason"] == "cia_only_segment_scan_stale"]
    work = [g for g in act if g["layer"] in (L_IN_USE, L_PENDING)]
    if scope == "work_collected":
        return [g for g in work if g["collected"]]
    if scope == "uncollected":
        return [g for g in work if not g["collected"]]
    return [g for g in work if not g["tested"]]          # untested


def header(model: dict) -> dict:
    """頁首數字：每一個都有同名的 list_for 範圍可以點開（加總＝下鑽）。診斷值（舊列數、對不到的舊列、帳是否成立）放 debug，不給人看。"""
    n = lambda s: len(list_for(model, s))               # noqa: E731 - 每個數字都從 list_for 來
    h = {
        "n_active": n("all"), "in_use": n("in_use"), "pending": n("pending"), "suspect": n("suspect"), "work": n("work"),
        "retired": n("retired"), "merged": n("merged"), "new": n("new"), "new_unregistered": n("new_unregistered"),
        "uncollected": n("uncollected"), "untested": n("untested"), "work_collected": n("work_collected"),
        "collected": n("collected"),                    # 全部現役裡收過的（舊畫面「已收集 a」的口徑）
        "scan_stale": n("scan_stale"), "orphan_marks": n("orphan_marks"), "mark_conflicts": n("mark_conflicts"),
        "retired_alive": n("retired_alive"),            # 退役備查裡「時效內還收得到」的組數（只標示，不計入任何現役台數）
    }
    dbg = {"old_rows": model["old_rows"], "unmapped_legacy": len(model["unmapped"]), "stale_days": model.get("stale_days")}
    dbg["bridge_ok"] = (dbg["old_rows"] == h["n_active"] + h["retired"] + h["merged"] - h["new"]
                        and h["n_active"] == h["in_use"] + h["pending"] + h["suspect"] and dbg["unmapped_legacy"] == 0)
    h["debug"] = dbg
    return h


# ============================================================ 端點用：把三層掛到清單列上
def _group_item(g: dict, kind: str) -> dict:
    """沒有舊列可借的組（新納入）→ 最小的一列，欄位盡量跟舊清單同名。"""
    t = (g["tbl"] or [{}])[0]
    ip = (g["ips"] or [g["ip_raw"]])[0]
    d = {"ip": ip, "aliases": list(g["ips"]) or [ip], "asset_serial": (g["serials"] or [None])[0],
         "hostname": (g["hostnames"] or [t.get("switch_name") or t.get("name") or t.get("vios_name") or ""])[0],
         "collected": g["collected"], "collected_at": g["collected_at"]}
    for k in ("wwpn_count", "zone_count", "port_count", "switch_name", "last_attempt_at", "last_kind"):
        if t.get(k) is not None:
            d[k] = t[k]
    if kind == "flash":
        import flash_collector
        d.setdefault("missing", [])
        d["status"] = flash_collector.status_of(d)
    return d


def _decorate(g: dict, item: dict) -> dict:
    item["scope_key"] = g["key"]
    item["layer"] = g["layer"]
    item["layer_label"] = LAYER_LABEL.get(g["layer"], "已退役（備查）")
    item["retired"] = g["retired"]
    item["basis"] = {
        "reason": g["reason"], "reason_text": g["reason_text"], "evidence": g["evidence"], "segments": g["segments"],
        "level": g.get("level"), "level_label": g.get("level_label"), "mark": g["mark"],
        "new_reason": g["new_reason"], "merged_rows": max(0, len(g["legacy"]) - 1),
        "registered": g["registered"], "collected_at": g["collected_at"], "alive_at": g["alive"],
        "checked": g["checked"], "registered_as": _registered_as(g),
        "can_mark_not_in_use": g.get("can_mark_not_in_use", False), "cannot_reason": g.get("cannot_reason"),
        "seen_any": g.get("seen_any", False),
        "retired_alive": g.get("retired_alive"),
        "retired_alive_text": (f"登記是退役，但 {_t19(g['retired_alive']['at'])[5:10]} 還收得到" if g.get("retired_alive") else None),
    }
    return item


def apply(conn, kind: str, items: list[dict], scope: str = "all", model: dict | None = None) -> dict:
    """端點用：items 是已掛過 device_reach.attach 的舊清單。回 {items, total, collected, header, scope, layers, unlisted}。
    items 依 scope 取（預設 all＝全部現役）；每列加 layer／layer_label／basis。一組舊列合成一列（以收過的那列為主）。
    HMC 補出來的「未登記」列（只有嘗試紀錄）另外照舊接在後面，不算台數。scope＝merged 時 items 是「被合併的舊列」。"""
    model = model or build(conn, kind, legacy_items=items)
    extras = [it for it in items if it.get("unlisted")]
    h = header(model)
    out: list[dict] = []
    if scope in ("merged", "orphan_marks"):
        out = list_for(model, scope)
    else:
        for g in list_for(model, scope):
            if g["legacy"]:
                base = sorted(g["legacy"], key=lambda x: not x.get("collected"))[0]
            else:
                base = _group_item(g, kind)
                device_reach.attach(conn, kind, [base], with_attempt=kind in ("san", "hmc"))
            out.append(_decorate(g, base))
    if scope == "all":
        out = out + extras
    return {"items": out, "total": h["n_active"], "collected": h["collected"], "header": h, "scope": scope,
            "layers": True, "unlisted": len(extras)}


def allowed_addresses(conn, kind: str) -> set[str]:
    """開關開時測連線的白名單：新母體的現役位址（三層都可測、退役不可測）＋曾經嘗試收集過的位址（不含只屬於退役的）。"""
    model = build(conn, kind)
    out: set[str] = set()
    for g in model["active"]:
        out.update(g["ips"])
    retired_only = {a for g in model["retired"] for a in g["ips"]} - out
    for ip, r in device_reach._rows(conn, kind).items():
        if r.get("attempt_at") and _norm(ip) not in retired_only:
            out.add(_norm(ip))
    return out


# ============================================================ 人工確認
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _hist(conn, key, kind, action, state, note, before_state, before_note, by, at):
    conn.execute(
        "INSERT INTO device_scope_mark_history (machine_key, kind, action, state, note, before_state, before_note, acted_by, acted_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)", (key, kind, action, state, note, before_state, before_note, by, at))


class MarkConflictError(RuntimeError):
    """鎖外看到的人工確認列，進鎖後被別人改過了（端點回 409，請使用者重新整理）。"""


CONFLICT_TEXT = "資料剛被別人改過，請重新整理"

#: 診斷用：最近一次寫入端點「持有寫鎖」的秒數（BEGIN IMMEDIATE 之後到 commit；不含鎖外的 build）
LAST_LOCK_SECONDS = 0.0


def _row_sig(r) -> tuple | None:
    """一列人工確認的內容指紋（比對「鎖外看到的」與「進鎖後重讀的」是不是同一份）。"""
    if not r:
        return None
    return (r["state"], r["note"], r["marked_by"], r["marked_at"], r["serials"], r["addrs"])


def _begin(conn) -> None:
    """拿寫鎖（BEGIN IMMEDIATE）。整套 build 在鎖外跑；鎖裡只讀寫人工確認表。"""
    if conn.in_transaction:
        conn.commit()                    # 端點拿到的連線一定是乾淨的；萬一有未提交的讀取交易，先結束它才能升級成寫鎖
    conn.execute("BEGIN IMMEDIATE")


def _reread(conn, kind: str, keys) -> dict:
    out = {}
    for k in keys:
        r = conn.execute("SELECT * FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (k, kind)).fetchone()
        out[k] = dict(r) if r else None
    return out


def _check_unchanged(conn, kind: str, snap: dict) -> None:
    """snap＝鎖外 build 時看到的各鍵人工確認列。進鎖後重讀，只要有一列跟鎖外看到的不一樣就整批放棄。"""
    now_rows = _reread(conn, kind, snap)
    for k, was in snap.items():
        if _row_sig(was) != _row_sig(now_rows[k]):
            raise MarkConflictError(f"{CONFLICT_TEXT}（{k}）")


def set_marks(conn, kind: str, keys: list[str], state: str, note: str | None, by: str | None) -> dict:
    """設定人工確認（一次多台）。只接受目前母體裡現役的機器鍵；不能標的放進 rejected（每筆 {key, reason}，reason 是白話）。
    「確認沒在用」另外拒絕：沒登記或沒有有效序號、系統自動判定目前是在用。用現在的鍵寫入並存下當下的有效序號與位址；
    對到同一台的舊鍵確認一併收掉（歷史 rematch，寫明舊鍵與新鍵）；覆寫同鍵底下對不到機器的舊確認時，歷史改前狀態記那一列真正的內容並註明。
    先在鎖外 build，進 BEGIN IMMEDIATE 後只重讀目標列、不同就整批放棄（MarkConflictError）；寫入後讀回確認，不一致整批回滾。"""
    global LAST_LOCK_SECONDS
    import time

    if kind not in KINDS:
        raise ValueError(f"不認得的設備種類：{kind}")
    if state not in MARK_STATES:
        raise ValueError(f"不合法的狀態：{state}；合法值：{'、'.join(MARK_STATES)}")
    ensure_mark_tables(conn)
    keys = list(dict.fromkeys(str(k) for k in keys if str(k).strip()))
    model = build(conn, kind)                                              # 鎖外
    valid = {g["key"]: g for g in model["active"]}
    raw = model["marks_raw"]
    plans: list[dict] = []
    rejected: list[dict] = []
    for k in keys:
        g = valid.get(k)
        if g is None:
            rejected.append({"key": k, "reason": "找不到這台（可能已改名、退役或被別人改過），請重新整理"})
        elif state == "not_in_use" and not g["can_mark_not_in_use"]:
            rejected.append({"key": k, "reason": g["cannot_reason"]})
        else:
            plans.append(g)
    snap = {}
    for g in plans:
        for kk in {g["key"], *(m["machine_key"] for m in g["marks_all"])}:
            snap[kk] = raw.get(kk)
    _begin(conn)
    t_lock = time.perf_counter()
    try:
        at = _now()                                                        # 時間戳在拿到寫鎖之後才取
        _check_unchanged(conn, kind, snap)
        for g in plans:
            k = g["key"]
            sj = json.dumps(sorted(g["serials_n"]), ensure_ascii=False)
            aj = json.dumps(list(g["ips"]), ensure_ascii=False)
            hit_keys = {m["machine_key"] for m in g["marks_all"]}
            cur_row = conn.execute("SELECT * FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (k, kind)).fetchone()   # 鎖內重讀：這把鍵現在真正的內容
            same_key_orphan = dict(cur_row) if (cur_row and k not in hit_keys) else None         # 同鍵底下對不到機器的舊確認：會被這次覆寫
            for old in g["marks_all"]:
                if old["machine_key"] == k:
                    continue
                cur = conn.execute("DELETE FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (old["machine_key"], kind))
                if cur.rowcount == 1:
                    _hist(conn, old["machine_key"], kind, "rematch", None,
                          f"收掉舊鍵 <<{old['machine_key']}>>，改記到現在的鍵 <<{k}>>", old["state"], old["note"], by, at)
            conn.execute(
                "INSERT INTO device_scope_mark (machine_key, kind, state, note, marked_by, marked_at, serials, addrs) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(machine_key, kind) DO UPDATE SET state=excluded.state, note=excluded.note, "
                "marked_by=excluded.marked_by, marked_at=excluded.marked_at, serials=excluded.serials, addrs=excluded.addrs",
                (k, kind, state, note, by, at, sj, aj))
            before = cur_row                                                 # 改前＝這把鍵既有那一列的真實內容（生效、衝突、同組其他確認、孤兒都一樣）；沒有才記空
            _hist(conn, k, kind, "set", state, note, before["state"] if before else None, before["note"] if before else None, by, at)
            if same_key_orphan:
                _hist(conn, k, kind, "overwrite", None, "覆蓋了對不到機器的舊確認", same_key_orphan["state"], same_key_orphan["note"], by, at)
        for g in plans:                                                      # 讀回確認：這台只剩現在的鍵這一筆、狀態是要的
            k = g["key"]
            r = conn.execute("SELECT state FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (k, kind)).fetchone()
            left = [m["machine_key"] for m in g["marks_all"] if m["machine_key"] != k
                    and conn.execute("SELECT 1 FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (m["machine_key"], kind)).fetchone()]
            if not r or r["state"] != state or left:
                raise RuntimeError(f"人工確認寫入後讀回不一致：{k}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        LAST_LOCK_SECONDS = time.perf_counter() - t_lock
    ok_keys = [g["key"] for g in plans]
    return {"affected": len(ok_keys), "keys": ok_keys, "rejected": rejected, "rejected_keys": [r["key"] for r in rejected], "state": state}


def clear_marks(conn, kind: str, keys: list[str], by: str | None, orphan: bool = False) -> dict:
    """取消人工確認（回到系統自動判定）。兩種語意：
      設備列取消（傳這一組的鍵＝清單列的 scope_key，或對到這一組的確認實際存的鍵）＝清掉對到這一組的全部確認；這一組沒有對上的確認 → skipped
      （絕不落到刪「同鍵的孤兒」）；
      孤兒取消（orphan=True，或傳的鍵不是任何一組、而是對不到機器的確認）＝只清那一筆（用標記實際存的鍵）。
    affected＝真的清掉幾筆；keys＝清掉的確認實際存的鍵；skipped＝沒有確認可清的輸入鍵。鎖外 build、進鎖後重讀目標列，不同就整批放棄
    （MarkConflictError）；每清一筆歷史留一筆 clear（含改前狀態）；清完讀回確認。"""
    global LAST_LOCK_SECONDS
    import time

    if kind not in KINDS:
        raise ValueError(f"不認得的設備種類：{kind}")
    ensure_mark_tables(conn)
    keys = list(dict.fromkeys(str(k) for k in keys if str(k).strip()))
    model = build(conn, kind)                                              # 鎖外
    raw = model["marks_raw"]
    by_group = {g["key"]: g for g in model["active"]}
    by_stored = {m["machine_key"]: g for g in model["active"] for m in g["marks_all"]}
    orph = {o["scope_key"] for o in model["orphans"]}
    todo: dict[str, dict] = {}
    skipped: list[str] = []
    for k in keys:
        g = None if orphan else (by_group.get(k) or by_stored.get(k))
        if g is not None:
            hit = {m["machine_key"]: raw[m["machine_key"]] for m in g["marks_all"]}
        elif orphan and k in orph:                                           # 只有明講 orphan=True 才刪對不到機器的確認
            hit = {k: raw[k]}
        else:
            hit = {}
        if not hit:
            skipped.append(k)
        todo.update(hit)
    _begin(conn)
    t_lock = time.perf_counter()
    done: list[str] = []
    try:
        at = _now()
        _check_unchanged(conn, kind, dict(todo))
        for k, m in todo.items():
            cur = conn.execute("DELETE FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (k, kind))
            if cur.rowcount == 1:                                            # 防呆：改到 0 筆不寫歷史、不算進 affected
                _hist(conn, k, kind, "clear", None, None, m["state"], m["note"], by, at)
                done.append(k)
        for k in done:
            if conn.execute("SELECT 1 FROM device_scope_mark WHERE machine_key = ? AND kind = ?", (k, kind)).fetchone():
                raise RuntimeError(f"取消人工確認後讀回仍存在：{k}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        LAST_LOCK_SECONDS = time.perf_counter() - t_lock
    return {"affected": len(done), "keys": done, "skipped": skipped,
            "skipped_reason": SKIPPED_TEXT if skipped else None}


def mark_history(conn, kind: str | None = None, key: str | None = None, limit: int = 200) -> list[dict]:
    """人工確認歷史（新到舊）。給 key 時把「同一台」的鍵一起查：這一組的全部鍵（含對到的確認實際存的舊鍵），
    再順著 rematch 紀錄（寫明舊鍵與新鍵）串起來，改名前後的紀錄不會斷。"""
    import re

    ensure_mark_tables(conn)
    where, args = [], []
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if key:
        keys = {key}
        if kind in KINDS:
            model = build(conn, kind)
            for g in model["groups"]:
                mine = {g["key"], *g.get("mark_keys", ()), *(m["machine_key"] for m in g.get("marks_all", ()))}
                if key in mine:
                    keys |= mine
        for _ in range(5):                                                   # 順著 rematch 串（改過幾次鍵都接得起來）
            grown = set(keys)
            for r in conn.execute("SELECT machine_key, note FROM device_scope_mark_history WHERE action = 'rematch'"
                                  + (" AND kind = ?" if kind else ""), (kind,) if kind else ()):
                found = set(re.findall(r"<<(.+?)>>", r["note"] or "")) | {r["machine_key"]}
                if found & keys:
                    grown |= found
            if grown == keys:
                break
            keys = grown
        where.append(f"machine_key IN ({','.join('?' * len(keys))})")
        args.extend(sorted(keys))
    sql = ("SELECT * FROM device_scope_mark_history" + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY acted_at DESC, id DESC LIMIT ?")
    return [dict(r) for r in conn.execute(sql, (*args, max(1, min(int(limit), 1000))))]
