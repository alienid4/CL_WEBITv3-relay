"""掃不到的網段清單（2026-09-20）。

使用者在公司 198.14 驗收時提出的限制：**這台只連得到非正式區，而且非正式區也有些防火牆沒申請到**。
所以「掃不到」不可以一律當成「機器不在」——它有三種完全不同的解釋，處置也不同：

  A. 掃描機根本沒跑到這段（沒有任何涵蓋紀錄）        → 去看排程有沒有跑完、規則有沒有納入
  B. 跑了但那一段掃描失敗（涵蓋紀錄 ok=0）            → 看錯誤：路由不通、權限、逾時
  C. 那一段跑完了，但一台都沒回應                      → 防火牆擋掉／路由不通／真的沒機器／只開別的埠

這張表就是把這三種分開，並且附上「那段 CIA 上登記了幾台」——
**有登記資產卻一台都掃不到的網段，就是申請防火牆的第一順位**。

唯讀，不改任何資料；重跑結果一樣。
"""
from __future__ import annotations

import ipaddress

import db
import system_stats

# 分類（順序＝畫面呈現與排序用）
NEVER = "從沒掃過"
FAILED = "掃描失敗"
NO_REPLY = "這段跑完了，但沒有任何回應"
STALE = "最近一次沒掃到這段"
OK = "正常"

ADVICE = {
    NEVER: "這段一次涵蓋紀錄都沒有：先確認排程有跑完、規則有把它納入；掃描機到不了也算這類",
    FAILED: "最近一次掃這段失敗：看失敗原因（路由不通／權限／逾時），不是機器不在",
    NO_REPLY: "掃描程序跑完這段、沒有任何位址回應。對掃描器來說這四種長得一樣："
              "①防火牆整段擋掉 ②路由根本不通 ③那段真的沒有機器 ④機器只開別的埠且 ICMP 被擋。"
              "那段 CIA 上有登記資產的話，③幾乎可以排除 → 多半要申請防火牆開通",
    STALE: "以前掃通過、最近一次沒掃到：先看排程是不是沒跑完（時間窗不夠）",
    OK: "正常：最近一次掃到這段，也有主機回應",
}


# 這台掃描機看得到哪些環境（2026-09-20 使用者：「正式區本來就不會通，從 198.14 這台掃不到正式區是正常的」）。
# 沒設＝不知道，全部一起列（不替人假設）；設了才把「預期不通」跟「該通卻不通」分開。
VISIBLE_SETTING = "scanner_visible_environments"
EXPECTED = "預期不通（這台看不到這個環境）"


def visible_environments(conn) -> list[str]:
    raw = db.get_setting(conn, VISIBLE_SETTING, "") or ""
    return [x for x in (s.strip() for s in raw.split(",")) if x]


def set_visible_environments(conn, envs: list[str]) -> list[str]:
    clean = [str(e).strip() for e in (envs or []) if str(e).strip()]
    db.set_setting(conn, VISIBLE_SETTING, ",".join(clean))
    return clean


# ===== 人工標註（2026-09-20 使用者：「我人工設定即可」「平常這些都是不用顯示出來的」）=====
#
# 掃描只講得出「掃到幾台」，講不出「這段本來就該有幾台」「這段根本還沒在用」。
# 那是人才知道的事，所以開一張人工標註表：標了之後那段預設收起來，畫面只留還要處理的。
# ⚠️ 標註**不覆蓋事實**：掃到幾台、最後掃通時間照舊顯示，人只是補上判斷與備註（附誰標的、何時）。
UNUSED = "unused"          # 已開通但目前沒在使用（網路組先開好、裡面還沒有機器）
POLICY = "policy"          # 政策不掃（例：DMZ，內網不得主動連線）
PENDING = "pending"        # 等開通（已知該通、還在申請）
WATCH = "watch"            # 盯著（先不處理，但別收起來）
NOTE_LABEL = {UNUSED: "目前沒在使用", POLICY: "政策不掃", PENDING: "等開通", WATCH: "盯著"}
# 標了這幾種＝不用每天看到（WATCH 例外，那是刻意要留在畫面上的）
HIDDEN_BY_DEFAULT = (UNUSED, POLICY)

_NOTE_DDL = """
CREATE TABLE IF NOT EXISTS scan_segment_note (
    cidr           TEXT PRIMARY KEY,
    status         TEXT,              -- unused / policy / pending / watch，空＝清除標註
    expected_hosts INTEGER,           -- 人填的「這段預計有幾台」，掃到數少於它就看得出缺口
    note           TEXT,
    updated_by     TEXT,
    updated_at     TEXT
)
"""


def _ensure_notes(conn) -> None:
    conn.execute(_NOTE_DDL)


def norm_cidr(cidr) -> str | None:
    """網段鍵的唯一寫法（Codex 1035）：去空白、主機位元歸零（10.99.1.5/24 → 10.99.1.0/24）。不是 CIDR 回 None。"""
    t = str(cidr or "").strip()
    if not t:
        return None
    try:
        return str(ipaddress.ip_network(t, strict=False))
    except (ValueError, TypeError):
        return None


def notes(conn) -> dict[str, dict]:
    """標註以正規化後的網段為鍵（歷史上存成「 10.99.1.0/24 」的舊列照樣對得上；同段多列取最新一筆）。"""
    try:
        _ensure_notes(conn)
        out: dict[str, dict] = {}
        for r in conn.execute("SELECT * FROM scan_segment_note ORDER BY COALESCE(updated_at, '')"):
            out[norm_cidr(r["cidr"]) or r["cidr"]] = dict(r)
        return out
    except Exception:  # noqa: BLE001 - 唯讀庫：當作沒有標註，不擋整頁
        return {}


def set_note(conn, cidr: str, status: str = "", expected_hosts=None, note: str = "",
             by: str | None = None) -> dict:
    """設定或清除一段的人工標註。status 空字串＝清除（連同預計台數與備註一起清掉）。"""
    if status and status not in NOTE_LABEL:
        raise ValueError(f"不認得的標註：{status}（可選：{'、'.join(NOTE_LABEL)}）")
    if not (cidr or "").strip():
        raise ValueError("要指定網段")
    # Codex 1035：寫入跟報表讀取用同一個網段鍵；不是 CIDR 的字串直接拒收（以前回 200 但報表永遠讀不到）
    raw = cidr
    cidr = norm_cidr(cidr)
    if not cidr:
        raise ValueError(f"不是有效的網段：{str(raw).strip()[:60]}")
    _ensure_notes(conn)
    if not status:
        # 清除時連同歷史上非正規寫法的同段舊列一起清（否則清完報表還讀得到舊標註）
        olds = [r[0] for r in conn.execute("SELECT cidr FROM scan_segment_note") if norm_cidr(r[0]) == cidr]
        for old in olds:
            conn.execute("DELETE FROM scan_segment_note WHERE cidr = ?", (old,))
        conn.execute("DELETE FROM scan_segment_note WHERE cidr = ?", (cidr,))
        conn.commit()
        return {"cidr": cidr, "status": "", "cleared": True}
    exp = None
    if expected_hosts not in (None, ""):
        exp = max(0, int(expected_hosts))
    import datetime

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO scan_segment_note (cidr, status, expected_hosts, note, updated_by, updated_at) "
        "VALUES (?,?,?,?,?,?) ON CONFLICT(cidr) DO UPDATE SET status = excluded.status, "
        "expected_hosts = excluded.expected_hosts, note = excluded.note, "
        "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
        (cidr, status, exp, (note or "").strip(), by, now))
    conn.commit()
    return {"cidr": cidr, "status": status, "expected_hosts": exp, "note": (note or "").strip(),
            "updated_by": by, "updated_at": now}


def _net(cidr):
    try:
        return ipaddress.ip_network(cidr, strict=False)
    except (ValueError, TypeError):
        return None


class _NetIndex:
    """把 [(cidr, network)] 依（IP 版本, 前綴長度）→ {網段起點: 最小 cidr 字串} 建好，查一個 IP 只要試幾種前綴長度，
    不必逐段比（公司約 450 段、6 千台時逐段比要 260 萬次，一次請求約 2 秒）。答案跟逐段比相同。"""

    def __init__(self, nets):
        self.by: dict[int, dict[int, dict[int, str]]] = {4: {}, 6: {}}
        for cidr, n in nets:
            d = self.by[n.version].setdefault(n.prefixlen, {})
            start = int(n.network_address)
            if start not in d or cidr < d[start]:
                d[start] = cidr
        self.order = {v: sorted(t, reverse=True) for v, t in self.by.items()}

    def find(self, a):
        x, bits = int(a), a.max_prefixlen
        for plen in self.order[a.version]:                # 最窄（前綴最長）先
            cidr = self.by[a.version][plen].get(x >> (bits - plen) << (bits - plen))
            if cidr is not None:
                return cidr
        return None


def _seg_of(ip, nets):
    """這個 IP 落在哪一段（沒有就 None）。nets 是 [(cidr, network)]。

    Codex 1037：重疊網段取「最窄」那段（前綴最長），跟登記先後無關；同寬再以網段字串排序，結果固定。
    同一份清單要查很多次時，呼叫端先建 _NetIndex(nets) 傳進來（不重建索引）。"""
    try:
        a = ipaddress.ip_address(str(ip).strip())
    except (ValueError, TypeError):
        return None
    return (nets if isinstance(nets, _NetIndex) else _NetIndex(nets)).find(a)


def segs_of_registration(raw_ip, nets) -> set:
    """一筆登記的 IP 欄（可能一格填多個）落在哪幾段（Codex 1037：以前整格當一個 IP 解析失敗，兩段都算 0）。"""
    import manage_state as _ms

    return {seg for ip in _ms.ips_of(raw_ip) for seg in [_seg_of(ip, nets)] if seg}


def report(conn, only_in_scope: bool = True) -> dict:
    """每個網段：掃到過沒有、什麼時候、那段登記了幾台、該做什麼。

    only_in_scope=True 只看「規則說要掃的」——沒要掃的段掃不到是本來就知道的事，
    混進來會把真正要申請防火牆的段淹掉。
    """
    import scan_scope

    scope = scan_scope.list_scope(conn)["items"]
    latest = conn.execute("SELECT MAX(scan_time) FROM scan_history").fetchone()[0]
    # Codex 1039：「最近一批」也要看涵蓋紀錄——整批沒有任何主機回應時 scan_history 沒有這批，
    # 只看 scan_history 會把上一批當最新，段就被誤判成「最近一次沒掃到」、最近台數取到舊批
    try:
        _cov_latest = conn.execute("SELECT MAX(scan_time) FROM scan_coverage").fetchone()[0]
    except Exception:  # noqa: BLE001 - 舊庫沒這張表
        _cov_latest = None
    if _cov_latest and (not latest or _cov_latest > latest):
        latest = _cov_latest
    visible = visible_environments(conn)
    marks = notes(conn)

    # 涵蓋紀錄：一次 GROUP BY 算完（443 段逐段查會很慢）
    cov_ok, cov_fail = {}, {}
    try:
        for cidr, n, last in conn.execute(
                "SELECT cidr, COUNT(*), MAX(scan_time) FROM scan_coverage WHERE ok = 1 GROUP BY cidr"):
            cov_ok[cidr] = {"times": n, "last": last}
        for cidr, n, last in conn.execute(
                "SELECT cidr, COUNT(*), MAX(scan_time) FROM scan_coverage WHERE ok = 0 GROUP BY cidr"):
            cov_fail[cidr] = {"times": n, "last": last}
    except Exception:  # noqa: BLE001 - 舊庫沒這張表＝沒有涵蓋紀錄，全部算「從沒掃過」
        pass
    latest_ok = set()
    if latest:
        try:
            latest_ok = {r[0] for r in conn.execute(
                "SELECT DISTINCT cidr FROM scan_coverage WHERE scan_time = ? AND ok = 1", (latest,))}
        except Exception:  # noqa: BLE001
            latest_ok = set()

    # 這段掃到過幾台（scan_history.segment 是掃描當下記的網段）
    hosts_ever, hosts_last = {}, {}
    for seg, n in conn.execute(
            "SELECT segment, COUNT(DISTINCT ip) FROM scan_history WHERE scan_ok = 1 AND segment IS NOT NULL "
            "GROUP BY segment"):
        hosts_ever[seg] = n
    if latest:
        for seg, n in conn.execute(
                "SELECT segment, COUNT(DISTINCT ip) FROM scan_history WHERE scan_ok = 1 AND scan_time = ? "
                "AND segment IS NOT NULL GROUP BY segment", (latest,)):
            hosts_last[seg] = n

    # 那段 CIA／帳外登記了幾台（逐台，用正典 machine_key）
    nets = _NetIndex([(s["cidr"], _net(s["cidr"])) for s in scope if s["cidr"] and _net(s["cidr"])])
    # 2026-09-21：**登記數要排除退役**。不排的話，一個網段「登記 10 台、只掃到 7 台」
    # 看起來像缺口，實際上那 3 台早就退役——會把人送去查一個不存在的問題。
    # 退役的改成另一個數字列出來（那些 IP 還被占著，是另一種情報）。
    # 排除規則走正典 manage_state.RETIRED_STATUS，跟漏斗／分佈／EOS 同一把尺。
    import manage_state as _ms
    reg_machines: dict[str, set] = {}
    retired_machines: dict[str, set] = {}
    # 2.078.0：Level 3（CIA 群組 H3-第三類系統設備）另計一份——防火牆先申請 Level 3（2026-12-04 長官同意）。
    # 判定直接用 level3_prep.machines()（逐台歸戶、退役不算、VMware 不納管的不算；Antigravity 檢核 7：跟 6.3 同一份口徑）；
    # 是 reg_machines 的子集（同一把 machine_key）。
    import level3_prep as _l3
    l3_keys = {m["machine_key"] for m in _l3.machines(conn) if not m["vmware"]}
    level3_machines: dict[str, set] = {}
    for r in conn.execute(
        "SELECT asset_serial, hostname, ip, COALESCE(asset_status, '') "
        "FROM hardware WHERE ip IS NOT NULL AND ip != ''"
    ):
        retired = (r[3] or "").strip() in _ms.RETIRED_STATUS
        bucket = retired_machines if retired else reg_machines
        mk = system_stats.machine_key(r[1], r[2], r[0])
        for seg in segs_of_registration(r[2], nets):     # 多 IP：每個 IP 所在的段各算一次，同段同台只算一台
            bucket.setdefault(seg, set()).add(mk)
            if not retired and mk in l3_keys:
                level3_machines.setdefault(seg, set()).add(mk)

    rows = []
    for s in scope:
        in_scope = bool(s["in_scope"] or s.get("rule_in_scope"))
        if only_in_scope and not in_scope:
            continue
        cidr = s["cidr"]
        ok, fail = cov_ok.get(cidr), cov_fail.get(cidr)
        found_ever = hosts_ever.get(cidr, 0)
        if not ok and not fail:
            kind = NEVER
        elif fail and (not ok or (fail["last"] or "") > (ok["last"] or "")):
            kind = FAILED
        elif cidr not in latest_ok:
            kind = STALE
        elif found_ever == 0:
            kind = NO_REPLY
        else:
            kind = OK
        # 這台掃描機本來就看不到的環境（例：非正式區的掃描機對正式區）——
        # 它掃不到是預期中的事，不是要申請防火牆的缺口，也不可以排進第一順位
        expected = bool(visible) and (s["environment"] or "").strip() not in visible
        mk = marks.get(cidr) or {}
        rows.append({
            "expected_unreachable": expected,
            # 人工標註（不覆蓋事實，只是補上人的判斷）
            "note_status": mk.get("status") or "",
            "note_label": NOTE_LABEL.get(mk.get("status") or "", ""),
            "expected_hosts": mk.get("expected_hosts"),
            "note": mk.get("note") or "",
            "note_by": mk.get("updated_by"),
            "note_at": mk.get("updated_at"),
            # 標了「沒在使用／政策不掃」的預設收起來（跟預期不通一樣，不是要辦的事）
            "hidden_by_note": (mk.get("status") or "") in HIDDEN_BY_DEFAULT,
            "cidr": cidr, "raw_cidr": s["raw_cidr"], "location": s["location"], "purpose": s["purpose"],
            "environment": s["environment"], "category": s["category"], "vlan": s["vlan"],
            "addresses": s["addresses"], "in_scope": in_scope,
            "kind": kind, "advice": ADVICE[kind],
            "registered_machines": len(reg_machines.get(cidr, ())),
            "level3_machines": len(level3_machines.get(cidr, ())),
            "retired_machines": len(retired_machines.get(cidr, ())),
            "scanned_ok_times": (ok or {}).get("times", 0),
            "last_ok_scan": (ok or {}).get("last"),
            "failed_times": (fail or {}).get("times", 0),
            "last_failed_scan": (fail or {}).get("last"),
            "hosts_found_ever": found_ever,
            "hosts_found_last": hosts_last.get(cidr, 0),
        })

    # 排序：最該先處理的在最上面——掃不到又有登記資產的、位址多的
    order = {NO_REPLY: 0, NEVER: 1, FAILED: 2, STALE: 3, OK: 4}
    # 預期不通的一律往後排：它們不是缺口，排在前面會把真正要申請的蓋掉
    rows.sort(key=lambda r: (r["hidden_by_note"], r["expected_unreachable"], order[r["kind"]],
                             -r["registered_machines"], -r["addresses"]))

    def _todo(r):      # 還要處理的＝掃不到、不是預期不通、也沒被人工標成不用管
        return r["kind"] != OK and not r["expected_unreachable"] and not r["hidden_by_note"]

    # 每列帶上「算進哪張卡」的旗標（Q82）：畫面點卡片下鑽就照這兩個旗標篩，
    # 跟下面 summary 的加總是同一個判斷，卡片數字＝下鑽列數（或該欄加總），不會各算各的。
    for r in rows:
        r["is_gap"] = _todo(r)
        r["firewall_first"] = r["is_gap"] and r["registered_machines"] > 0
    gaps = [r for r in rows if r["is_gap"]]
    expected_rows = [r for r in rows if r["kind"] != OK and r["expected_unreachable"]]
    # 預計台數對不上（人說該有 N 台、這次一台都沒掃到）——這種最值得看
    short = [r for r in rows if r.get("expected_hosts") and r["hosts_found_last"] < r["expected_hosts"]]
    return {
        "latest_scan": latest,
        "rows": rows,
        "visible_environments": visible,
        "environments": sorted({(s["environment"] or "").strip() for s in scope if (s["environment"] or "").strip()}),
        "summary": {
            # 預期不通的另外算，不混進缺口
            "expected_unreachable_segments": len(expected_rows),
            # 審查 P2-2（Codex 1037）：一台多 IP 跨兩段時各段明細各列一次，但卡片是「台數」——跨段用 machine_key 聯集去重再數
            "expected_unreachable_machines": len(set().union(*(reg_machines.get(r["cidr"], set()) for r in expected_rows))),
            "in_scope_segments": len(rows),
            "gap_segments": len(gaps),
            "gap_addresses": sum(r["addresses"] for r in gaps),
            "gap_registered_machines": len(set().union(*(reg_machines.get(r["cidr"], set()) for r in gaps))),
            "by_kind": {k: sum(1 for r in rows if r["kind"] == k and not r["expected_unreachable"])
                        for k in (NO_REPLY, NEVER, FAILED, STALE, OK)},
            # 申請防火牆的第一順位：掃不到、但那段 CIA 上有登記資產
            "firewall_first": sum(1 for r in rows if r["firewall_first"]),
            # Level 3：掃不到、而且段內有 Level 3 主機的段數（畫面「只看 Level 3」下鑽同一個旗標）
            "level3_gap_segments": sum(1 for r in rows if r["is_gap"] and r["level3_machines"] > 0),
            "level3_gap_machines": len(set().union(*(level3_machines.get(r["cidr"], set()) for r in gaps))),
            # 人工標註的統計（畫面用來說「已經標掉幾段、平常不顯示」）
            "noted_segments": sum(1 for r in rows if r["note_status"]),
            "hidden_by_note_segments": sum(1 for r in rows if r["hidden_by_note"]),
            "by_note": {k: sum(1 for r in rows if r["note_status"] == k) for k in NOTE_LABEL},
            "short_of_expected": len(short),
        },
    }


#: V2 掃描缺口頁籤 → 這一列算不算（None＝不篩）。exp 跟 summary.expected_unreachable_segments 同一個判斷（掃不到且預期不通）
VIEWS = {"all": None, "gap": lambda r: r["is_gap"], "fw": lambda r: r["firewall_first"],
         "exp": lambda r: r["kind"] != OK and r["expected_unreachable"]}


def filter_rows(rows: list[dict], q: str = "", environment: str = "", location: str = "",
                kind: str = "", only_registered: bool = False, include_expected: bool = True,
                view: str = "", level3: bool = False) -> list[dict]:
    """畫面上的搜尋／篩選條件，後端也有一份——匯出要跟畫面看到的一樣（所見即所得）。

    q 用空白分隔，每個詞都要命中（網段／機房／環境／用途／VLAN／類別），跟其他頁的搜尋同慣例。
    view＝V2 6.1「掃描缺口」的頁籤（2.043.5）：gap＝掃不到的段（is_gap）、fw＝優先申請（firewall_first）、
    exp＝預期不通（掃不到且 expected_unreachable）、all／空＝全部規則內網段。判斷用 report() 給每列的同一組旗標，
    所以 CSV 列數＝畫面那個頁籤的列數＝頁籤上的數字。
    level3＝只留段內有 Level 3 主機的段（2.078.0，防火牆先申請 Level 3）。
    """
    if view and view not in VIEWS:
        raise ValueError(f"不認得的 view：{view}")
    flag = VIEWS.get(view or "all")
    out = []
    terms = [w for w in (q or "").lower().split() if w]
    envs = {e.strip() for e in (environment or "").split(",") if e.strip()}
    locs = {x.strip() for x in (location or "").split(",") if x.strip()}
    for r in rows:
        if flag and not flag(r):
            continue
        if not include_expected and (r.get("expected_unreachable") or r.get("hidden_by_note")):
            continue
        if kind and r["kind"] != kind:
            continue
        if envs and (r.get("environment") or "").strip() not in envs:
            continue
        if locs and (r.get("location") or "").strip() not in locs:
            continue
        if only_registered and not r.get("registered_machines"):
            continue
        if level3 and not r.get("level3_machines"):
            continue
        if terms:
            hay = " ".join(str(r.get(k) or "") for k in
                           ("cidr", "raw_cidr", "location", "environment", "category", "vlan", "purpose", "kind")).lower()
            if not all(w in hay for w in terms):
                continue
        out.append(r)
    return out


COLUMNS = [
    ("cidr", "網段"), ("location", "機房"), ("environment", "環境"), ("category", "類別"),
    ("vlan", "VLAN"), ("purpose", "用途"), ("addresses", "位址數"), ("expected_note", "這台看得到嗎"),
    ("note_label", "人工標註"), ("expected_hosts", "預計台數"), ("note", "備註"),
    ("registered_machines", "這段登記台數"), ("level3_machines", "其中 Level 3 台數"),
    ("retired_machines", "另有退役台數"), ("kind", "狀態"), ("hosts_found_last", "最近一次掃到台數"),
    ("hosts_found_ever", "歷來掃到台數"), ("last_ok_scan", "最後一次掃通"),
    ("failed_times", "掃描失敗次數"), ("last_failed_scan", "最後一次失敗"), ("advice", "下一步"),
]


def to_csv(data: dict) -> str:
    """CSV（給防火牆申請當附件）。Excel 開不亂碼靠呼叫端加 BOM。"""
    out = [",".join(t for _, t in COLUMNS)]
    for r in data["rows"]:
        r = dict(r, expected_note=(EXPECTED if r.get("expected_unreachable") else "看得到"))
        out.append(",".join('"' + str(r.get(k) if r.get(k) is not None else "").replace('"', '""') + '"'
                            for k, _ in COLUMNS))
    return "\n".join(out)


# ⚠️ 用詞（2026-09-20 使用者追問「掃通了，整段沒回應是什麼狀況?」後修正）：
# 「掃通了」會讓人以為封包真的到得了那段——其實只代表**掃描程序正常跑完、沒有錯誤**。
# TCP 逾時與 ICMP 沒回，在被擋、路由不通、沒機器三種情況下長得一模一樣，所以這一類
# 只能縮小範圍，不能直接當結論；要再分辨得靠 traceroute 之類的旁證（尚未實作）。
