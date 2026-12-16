"""每週六晚上自動跑一次整片網段的「開始收集」（v1.468.6）。

使用者 2026-10-19 拍板（原話）：「每週一次在晚上自動跑（六晚上）」。
白天預設「只掃已登記的 IP」（快、只看登記的機器）；整片網段的新機器發現交給這個每週一次。

- 範圍＝使用者上一次手動跑「整片網段」用的那份清單（存在 app_settings，6 系統設定看得到、改得了）。
  什麼叫整片：沒勾「只掃已登記」、而且展開後至少 254 個位址（一個 /24）——單台、幾台的補收不算，
  不然收一台就把每週範圍蓋成一台。
- 跑法＝全部重收（full=True）：每週這一次就是要把空位址也重探一遍，才看得到新上線的機器。
- 批次間隔（SOC 節奏）照設定，一樣適用（使用者：「SOC 不申請」→ 節奏不拿掉、不調低）。
- 走既有排程器（scan_service._scheduler_loop 每分鐘一輪），不另開 cron。
- 只有這一個例行排程：使用者先前說過不要例行排程，這是他明講的唯一例外（decisions.json DISPATCH-WEEKLY1）。

## 範圍來源（U96，2026-12-16）
使用者：「之後主機從 4726 台增加到 4800 台，多出來的 74 台不在範圍內怎麼辦？」「細節部分我就不跟你們談了，你們自己去改善」。
- `manual`（**預設，升級後行為跟以前完全一樣**）：範圍＝存著的那段文字；空白就亮紅、不跑（決策 WEEKLY-RANGE1）。
- `auto`（管理員自己選才生效）：每次開跑當下才算＝現役已登記 IP 裡「曾經回應過」＋「從沒探測過」的
  （探過但一直不通的不每週重打；存活掃描看到它活了就回到範圍），可依環境過濾。
  WEEKLY-RANGE1 改成：來源是「自動」才由系統算範圍；來源是「手動」且空白仍然亮紅不跑。
- 自動範圍有暴增煞車（比上一次多出「門檻百分比或門檻台數，先到的算」就拒跑、等人確認），
  並用較保守的節奏（一批幾台、批間幾秒、同時幾台三個設定）照網段順序送。
- 每週排程「該跑卻沒跑」（範圍空、暴增、超過上限、範圍格式壞掉）一律留紀錄（status.last_refusal；
  有算出範圍的另寫一筆失敗的收集紀錄），不安靜略過。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

_log = logging.getLogger("webit3.dispatch_weekly")

WEEKDAY_LABEL = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")

SOURCE_MANUAL = "manual"
SOURCE_AUTO = "auto"
SOURCES = (SOURCE_MANUAL, SOURCE_AUTO)

DEFAULTS = {
    "dispatch_weekly_enabled": "1",
    "dispatch_weekly_weekday": "5",        # Python weekday：5＝週六
    "dispatch_weekly_time": "22:00",
    "dispatch_weekly_targets": "",
    "dispatch_weekly_last_at": "",
    # ---- U96 ----
    "dispatch_weekly_source": SOURCE_MANUAL,     # 預設手動＝維持現狀，不可因升級變成自動
    "dispatch_weekly_auto_envs": "",             # 自動範圍收哪些環境（逗號／換行分隔）；空白＝全部
    "dispatch_weekly_auto_baseline": "",         # 暴增煞車的基準（上一次自動範圍開跑的位址數）
    "dispatch_weekly_last_refusal": "",          # 上一次拒跑（JSON：at／reason／count／source）
}
#: 數字設定（預設, 最小, 最大）。預設值是主管建議值，待使用者拍板（W-U96a 交回有列）。
NUM_SETTINGS = {
    "dispatch_weekly_surge_pct": (20, 0, 1000),          # 暴增煞車：比上次多出超過幾 %
    "dispatch_weekly_surge_abs": (500, 0, 100000),       # 暴增煞車：比上次多出超過幾台（兩者先到的算）
    "dispatch_weekly_auto_batch_size": (256, 16, 1024),  # 自動範圍：一批幾台
    "dispatch_weekly_auto_gap_seconds": (120, 0, 3600),  # 自動範圍：批間幾秒
    "dispatch_weekly_auto_workers": (16, 16, 128),       # 自動範圍：同時探幾台
}
_NUM_FIELD = {"surge_pct": "dispatch_weekly_surge_pct", "surge_abs": "dispatch_weekly_surge_abs",
              "auto_batch_size": "dispatch_weekly_auto_batch_size",
              "auto_gap_seconds": "dispatch_weekly_auto_gap_seconds",
              "auto_workers": "dispatch_weekly_auto_workers"}
#: 手動跑到這麼多位址以上才算「整片網段」，才記成每週範圍
FULL_SCAN_MIN = 254
#: 到點後多久內還算「該跑」（服務剛好重啟、前一輪還在跑…）；超過就等下週，
#: 不要週六半夜開了開關、一分鐘後就冒出一輪沒人預期的整片重探
CATCH_UP_HOURS = 3
TRIGGER = "weekly"


def _get(conn, key: str) -> str:
    from db import get_setting

    return (get_setting(conn, key, DEFAULTS[key]) or "").strip()


def _hhmm(s: str) -> tuple[int, int]:
    hh, mm = s.split(":")
    h, m = int(hh), int(mm)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("時間格式要是 HH:MM")
    return h, m


def _num(conn, key: str) -> int:
    from db import get_setting

    default, lo, hi = NUM_SETTINGS[key]
    try:
        return min(hi, max(lo, int(get_setting(conn, key, str(default)))))
    except (TypeError, ValueError):
        return default


def _envs(raw: str) -> list[str]:
    return [e.strip() for e in (raw or "").replace("，", ",").replace("\n", ",").split(",") if e.strip()]


def settings(conn) -> dict:
    try:
        wd = min(6, max(0, int(_get(conn, "dispatch_weekly_weekday"))))
    except ValueError:
        wd = 5
    t = _get(conn, "dispatch_weekly_time") or "22:00"
    try:
        _hhmm(t)
    except ValueError:
        t = "22:00"
    src = _get(conn, "dispatch_weekly_source")
    return {"enabled": _get(conn, "dispatch_weekly_enabled") == "1", "weekday": wd, "time": t,
            "targets": _get(conn, "dispatch_weekly_targets"),
            "last_at": _get(conn, "dispatch_weekly_last_at") or None,
            # 值不認得（手改資料庫）一律當手動：不可以因為一個打錯的字讓系統自己算範圍
            "source": src if src in SOURCES else SOURCE_MANUAL,
            "auto_envs": _envs(_get(conn, "dispatch_weekly_auto_envs")),
            **{f: _num(conn, k) for f, k in _NUM_FIELD.items()}}


def _is_auto(s: dict) -> bool:
    return s["source"] == SOURCE_AUTO


def _has_range(s: dict) -> bool:
    """這個設定「有沒有範圍可跑」：自動＝系統開跑當下算；手動＝看存著的文字。"""
    return _is_auto(s) or bool(s["targets"])


# ---------------------------------------------------------------- 手動範圍（IPv6 略過）
def _is_ipv6(tok: str) -> bool:
    import ipaddress

    try:
        return ipaddress.ip_network(tok, strict=False).version == 6
    except ValueError:
        return False


def manual_ips(targets: str) -> tuple[list[str], int, int]:
    """每週排程讀已存的手動範圍：回 (IPv4 展開清單, 略過的 IPv6 項數, 格式不對而略過的項數)。
    U96-R1：互動的「開始收集」遇到 IPv6 整個拒絕；但每週排程不可以因為一項 IPv6 讓整週拒跑。
    U96-R1 複審 L-d：含冒號的項目先分辨——合法 IPv6 才算「略過 IPv6」；不是合法 IPv6（10.99.1.5:22 這種寫錯的）
    算「格式不對」另外計數，兩種都不探測。"""
    import collect_dispatch as cd

    toks = cd._split_tokens(targets)
    v4 = [t for t in toks if ":" not in t]
    colon = [t for t in toks if ":" in t]
    n6 = sum(1 for t in colon if _is_ipv6(t))
    return (cd.parse_targets("\n".join(v4)) if v4 else []), n6, len(colon) - n6


def _skip_note(n6: int, nbad: int) -> str | None:
    parts = ([f"{n6} 項 IPv6"] if n6 else []) + ([f"{nbad} 項格式不對（含冒號但不是 IPv6）"] if nbad else [])
    return f"每週範圍裡有 {'、'.join(parts)}，每週排程會略過" if parts else None


# ---------------------------------------------------------------- 自動範圍
def _scope_exclusions(conn) -> dict:
    """每日存活掃描的範圍規則（scan_scope）裡的「強制排除」與「資安建議排除」網段。判斷共用 scan_scope 的
    規則與 _decide，不另寫一份：
      - 強制排除＝規則的 force_out（_decide 第一條）
      - 建議排除＝網段配置表標「建議排除掃描」、而且 _decide 沒判成「手動強制納入」的
        （不管規則有沒有開「尊重建議排除」都排除——每週自動範圍寧可少連）
    U96-R1 複審（H2）：網段配置表 cidr 空白（「兩段寫在一格」「IP 範圍」寫法）的段，退回用網段起訖
    （net_start／net_end）判；起訖也沒有的，計數並列原文（unparsed），不默默當成沒有排除。
    回 {"force": {前綴: {網路位址}}, "advice": {...}, "force_ranges": [(起, 訖)], "advice_ranges": [...],
        "unparsed": [原文…]}
    """
    import ipaddress

    import scan_scope

    policy = scan_scope.get_policy(conn)
    out = {"force": {}, "advice": {}, "force_ranges": [], "advice_ranges": [], "unparsed": [], "ipv6": 0}

    def _put(d, cidr) -> str:
        """回 "ok"／"v6"（IPv6 段：每週收集只算 IPv4，比不到任何位址，另外計數、不算解析不出）／"bad"。"""
        try:
            n = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            return "bad"
        if n.version != 4:
            return "v6"
        d.setdefault(n.prefixlen, set()).add(int(n.network_address))
        return "ok"

    def _note(kind: str, label: str, raw) -> None:
        if kind == "v6":
            out["ipv6"] += 1
        elif kind == "bad":
            out["unparsed"].append(f"{label}：{raw}")

    for c in policy["force_out"]:
        _note(_put(out["force"], c), "強制排除", c)
    se = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, net_start, net_end FROM network_segment")}
    for seg in scan_scope._seg_rows(conn):
        if not seg.get("scan_excluded"):
            continue
        cidr = scan_scope.norm_cidr(seg.get("cidr"))
        if cidr:
            if cidr in policy["force_out"]:
                continue
            _ok, why = scan_scope._decide(seg, policy)
            if why == "手動強制納入":
                continue                  # 人手動強制納入的段：照人的決定
            # R3 L-1／R4：cidr 有值但解析失敗——列進未解析，不可無聲略過；IPv6 段另外計數
            _note(_put(out["advice"], cidr), "建議排除", seg.get("raw_cidr") or cidr)
            continue
        lo, hi = se.get(seg["id"], (None, None))
        if lo is not None and hi is not None and int(lo) <= int(hi):
            out["advice_ranges"].append((int(lo), int(hi)))
        else:
            out["unparsed"].append(f"建議排除：{seg.get('raw_cidr') or '(空白)'}")
    return out


def _in_nets(ip_int: int, nets: dict[int, set[int]], ranges=()) -> bool:
    for plen, bases in nets.items():
        mask = (0xFFFFFFFF << (32 - plen)) & 0xFFFFFFFF if plen else 0
        if (ip_int & mask) in bases:
            return True
    return any(lo <= ip_int <= hi for lo, hi in ranges)


def auto_range(conn, envs: list[str] | None = None) -> dict:
    """每週「自動」範圍：現役已登記 IP 裡「曾經回應過」＋「從沒探測過」的，照 IP 排序（＝照網段順序）。

    依序篩（每一步篩掉幾個都回報，加總對得起來）：
      登記總數（registered）＝送出（count）＋環境濾掉（env_filtered_out）＋強制排除（excluded_force）
                               ＋建議排除（excluded_advice）＋一直不通略過（dead_skipped）
    - 環境：envs 給了就只收掛在那些環境的（一個 IP 掛多筆登記，任一筆的環境符合就算）
    - 掃描範圍規則：每日存活掃描的「強制排除」「資安建議排除」網段裡的不收（U96-R1 M1，見 _scope_exclusions）
    - 曾經回應過＝收集結果活著過，或排程存活掃描看過它（跟 collect_dispatch._ever_alive 同一份判斷）；
      從沒探測過＝收集結果表裡沒有這個位址；探過但一直不通的不放（存活掃描看到它活了就回來）
    VMware／OCP／設備等排除照樣交給 run_dispatch 逐台判（每一道原本的排除都會經過）。
    U96-R1 P1：存活與探測紀錄各一次彙總查詢（不逐位址查）；查不到就往上丟（不當成「從沒探過」）。
    """
    import ipaddress

    import collect_dispatch as cd

    if envs is None:
        envs = settings(conn)["auto_envs"]
    want_env = set(envs)
    by_env = cd.registered_ip_envs(conn)
    reg = sorted(by_env, key=cd._ip_sort_key)
    in_env = [ip for ip in reg if not want_env or (by_env[ip] & want_env)]
    sx = _scope_exclusions(conn)
    n_force = n_advice = 0
    cand = []
    for ip in in_env:
        v = int(ipaddress.IPv4Address(ip))
        if _in_nets(v, sx["force"], sx["force_ranges"]):
            n_force += 1
        elif _in_nets(v, sx["advice"], sx["advice_ranges"]):
            n_advice += 1
        else:
            cand.append(ip)
    probed = {r[0] for r in conn.execute("SELECT DISTINCT ip FROM collect_dispatch_result")}
    alive = {r[0] for r in conn.execute("SELECT DISTINCT ip FROM collect_dispatch_result WHERE alive = 1")}
    alive |= {r[0] for r in conn.execute("SELECT DISTINCT ip FROM scan_history WHERE scan_ok = 1")}
    ips = [ip for ip in cand if ip not in probed or ip in alive]
    return {"ips": ips, "count": len(ips), "registered": len(reg),
            "env_filtered_out": len(reg) - len(in_env),
            "excluded_force": n_force, "excluded_advice": n_advice,
            # H2：解析不了的排除網段（畫面要警告：這些段裡的主機可能仍在範圍內）
            "excluded_unparsed": {"count": len(sx["unparsed"]), "items": sx["unparsed"][:20]},
            # R4：排除規則裡的 IPv6 段（每週收集只算 IPv4，比不到任何位址；不算解析不出，不觸發畫面的拒跑）
            "ipv6_segments_skipped": sx["ipv6"],
            "never_probed": sum(1 for ip in cand if ip not in probed),
            "responded": sum(1 for ip in cand if ip in probed and ip in alive),
            "dead_skipped": sum(1 for ip in cand if ip in probed and ip not in alive),
            "envs": sorted(want_env)}


def env_choices(conn) -> list[str]:
    """現役登記裡有哪些環境值（給設定畫面挑；空白不列）。"""
    import collect_dispatch as cd

    return sorted({e for es in cd.registered_ip_envs(conn).values() for e in es if e})


def _baseline(conn) -> int | None:
    v = _get(conn, "dispatch_weekly_auto_baseline")
    try:
        return int(v) if v != "" else None
    except ValueError:
        return None


def _after_confirm_note(next_at: str | None) -> str:
    return (f"確認後下一次排定時間（{next_at or '未排定'}）才會跑；要提早請到 2-1 手動開始")


def surge_reason(conn, count: int, s: dict | None = None, next_at: str | None = None) -> str | None:
    """暴增煞車：這次算出的位址數比基準（上一次自動範圍開跑的數字）多出「超過 surge_pct %」或
    「超過 surge_abs 台」（先到的算）就回原因；剛好等於門檻不算、變少不算。沒有基準也擋。
    門檻設 0＝任何增加都擋（不是關掉煞車）。基準每次成功開跑後更新，所以每週可以慢慢墊高——
    兜底的是 2 萬上限（U96-R1 L2／L3）。這版不做「確認後自動補跑」：確認後等下一次排定時間（P4）。"""
    s = s or settings(conn)
    base = _baseline(conn)
    if base is None:
        return (f"自動範圍算出 {count} 個位址，但還沒有比對基準——請到設定確認這個數字；"
                + _after_confirm_note(next_at))
    grow = count - base
    if grow <= 0:
        return None
    pct_limit = base * s["surge_pct"] / 100.0
    if grow > pct_limit or grow > s["surge_abs"]:
        return (f"自動範圍比上一次多出 {grow} 個（上一次 {base}、這次 {count}），超過煞車門檻"
                f"（多 {s['surge_pct']}% 或多 {s['surge_abs']} 台，先到的算）——請到設定確認；"
                + _after_confirm_note(next_at))
    return None


def _set_baseline(conn, n: int) -> None:
    from db import set_setting

    set_setting(conn, "dispatch_weekly_auto_baseline", str(int(n)))


def _refusal(conn) -> dict | None:
    raw = _get(conn, "dispatch_weekly_last_refusal")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return {"at": None, "reason": raw, "count": None, "source": None}


def _record_refusal(conn, now: datetime, reason: str, count: int | None, source: str,
                    run_row: bool = True) -> None:
    """每週排程該跑卻沒跑：記在 status.last_refusal；run_row＝再寫一筆失敗的收集紀錄（2-1 紀錄看得到）。
    ⚠️ 這筆失敗紀錄會成為 2-1 的「最近一輪」，target_count 是**沒真正跑**的數字（U96-R1 L8，畫面要分得出來）。"""
    from db import set_setting

    at = now.strftime("%Y-%m-%d %H:%M:%S")
    set_setting(conn, "dispatch_weekly_last_refusal", json.dumps(
        {"at": at, "reason": reason, "count": count, "source": source}, ensure_ascii=False))
    if run_row:
        conn.execute(
            "INSERT INTO collect_dispatch_run (trigger, triggered_by, targets_raw, target_count, status, error, "
            "started_at, finished_at, batch_total, batch_done, done_count) "
            "VALUES (?, '(每週排程)', ?, ?, 'failed', ?, ?, ?, 0, 0, 0)",
            (TRIGGER, f"每週整片收集未執行（來源：{'自動' if source == SOURCE_AUTO else '手動'}）",
             count or 0, reason, at, at))
    conn.commit()


def _pace(conn, s: dict) -> dict:
    """自動範圍的節奏，開跑時再夾一次：不可比手動現行設定更激進（U96-R1 L4；手動設定之後被調低的情況）。"""
    import collect_dispatch as cd

    return {"batch_size": min(s["auto_batch_size"], cd.batch_size_setting(conn)),
            "gap_seconds": max(s["auto_gap_seconds"], cd.batch_gap_seconds(conn)),
            "workers": min(s["auto_workers"], cd.probe_settings(conn)[0])}


def _plan(conn, s: dict, next_at: str | None = None) -> tuple[str | None, dict]:
    """到點要開跑時算這一輪：回 (拒跑原因或 None, 開跑參數)。不碰網路。"""
    import collect_dispatch as cd

    if _is_auto(s):
        ar = auto_range(conn, s["auto_envs"])
        n = ar["count"]
        info = {"count": n, "auto": ar}
        if n == 0:
            return ("自動範圍算出 0 個位址（現役已登記主機裡沒有曾回應或從沒探過的"
                    + (f"；環境過濾：{'、'.join(ar['envs'])}" if ar["envs"] else "") + "）"), info
        if n > cd.HARD_MAX_TARGETS:
            return f"自動範圍算出 {n} 個位址，超過一次 {cd.HARD_MAX_TARGETS} 台的上限", info
        why = surge_reason(conn, n, s, next_at)
        if why:
            return why, info
        env = "、".join(ar["envs"]) if ar["envs"] else "全部"
        info.update(
            targets="\n".join(ar["ips"]),
            label=(f"每週自動範圍（{n} 個：曾回應 {ar['responded']}、從沒探過 {ar['never_probed']}；"
                   f"略過一直不通 {ar['dead_skipped']}、掃描範圍排除 {ar['excluded_force'] + ar['excluded_advice']}；"
                   f"環境：{env}）"),
            kw=_pace(conn, s))
        return None, info
    try:
        ips, n6, nbad = manual_ips(s["targets"])
    except ValueError as exc:
        return f"每週範圍格式不對或超過上限：{exc}", {"count": None}
    if not ips:
        return (f"每週範圍沒有可跑的 IPv4（略過 IPv6 {n6} 項、格式不對 {nbad} 項）", {"count": 0})
    if n6 or nbad:
        # 有略過 IPv6：只送 IPv4（展開好的清單），並在 run 上寫明略過幾項
        return None, {"count": len(ips), "targets": "\n".join(ips), "ipv6_skipped": n6, "bad_skipped": nbad,
                      "label": f"每週整片收集（略過 IPv6 {n6} 項、格式不對 {nbad} 項）：{s['targets'][:300]}",
                      "kw": {}}
    return None, {"count": len(ips), "targets": s["targets"], "label": None, "kw": {}}


_AUDIT_FIELDS = (("enabled", "啟用"), ("weekday", "星期"), ("time", "時間"), ("source", "範圍來源"), ("auto_envs", "自動範圍環境"), ("surge_pct", "暴增百分比"),
                 ("surge_abs", "暴增台數"), ("auto_batch_size", "一批台數"),
                 ("auto_gap_seconds", "批間秒數"), ("auto_workers", "同時台數"))
_NUM_LABEL = {"surge_pct": "暴增百分比", "surge_abs": "暴增台數", "auto_batch_size": "一批台數",
              "auto_gap_seconds": "批間秒數", "auto_workers": "同時台數"}


def _audit(conn, by: str | None, field: str, old, new) -> None:
    """改每週設定留操作紀錄（沿用 collect_log.record，跟收集紀錄同一張表；誰、哪一項、舊值→新值）。"""
    import collect_log

    collect_log.record(conn, "dispatch_weekly_setting", None, True,
                       f"每週整片收集設定：{field} {old!s} → {new!s}", actor=by,
                       extra={"field": field, "old": old, "new": new})


def save(conn, *, enabled=None, weekday=None, time=None, targets=None, source=None, auto_envs=None,
         surge_pct=None, surge_abs=None, auto_batch_size=None, auto_gap_seconds=None, auto_workers=None,
         accept_surge=None, accept_surge_count=None, by: str | None = None) -> dict:
    """存設定；格式不對丟 ValueError（呼叫端轉 400）。只動有給的欄位。

    U96：source 切成「自動」時，把當下算出的位址數記成暴增煞車的基準（管理員在設定頁看著這個數字存的）；
    accept_surge＝暴增被擋下後，人確認這個數字沒問題 → 用現在算出的數字當新基準，並清掉拒跑紀錄。
    U96-R1：確認暴增必須一起送「我看到的數字」（accept_surge_count），跟現在重算的不一致回 400（P5）；
    確認後等下一次排定時間才跑（P4）；來源、環境、門檻、節奏、確認暴增、基準重設都留操作紀錄（P6）；
    節奏不可比手動現行設定更激進（L4）；環境要在可選清單裡（L6）。
    """
    from db import set_setting

    import collect_dispatch

    if weekday is not None and not 0 <= int(weekday) <= 6:
        raise ValueError("星期要是 0（週一）～6（週日）")
    if time is not None:
        _hhmm(time)
    if targets is not None and targets.strip():
        collect_dispatch.parse_targets(targets)         # 格式不對／超過上限就擋
    if source is not None and source not in SOURCES:
        raise ValueError("範圍來源要是 manual（手動）或 auto（自動）")
    nums = {f: v for f, v in (("surge_pct", surge_pct), ("surge_abs", surge_abs),
                              ("auto_batch_size", auto_batch_size), ("auto_gap_seconds", auto_gap_seconds),
                              ("auto_workers", auto_workers)) if v is not None}
    for f, v in nums.items():
        _d, lo, hi = NUM_SETTINGS[_NUM_FIELD[f]]
        if not lo <= int(v) <= hi:
            raise ValueError(f"{_NUM_LABEL[f]}要在 {lo}～{hi} 之間")
    # L4：自動範圍的節奏不可比手動現行設定更激進。U96-R1 複審 H3：只驗這次「有送而且值有變」的節奏欄位——
    # 手動節奏後來調保守時，只改來源／環境等別的欄位（畫面整包送）不可以整包被擋；沒驗的開跑時 _pace 再夾。
    _cur = settings(conn)
    nums_chk = {f: v for f, v in nums.items() if int(v) != _cur[f]}
    if "auto_batch_size" in nums_chk and int(nums["auto_batch_size"]) > collect_dispatch.batch_size_setting(conn):
        raise ValueError(f"一批台數不可大於手動收集現行設定（{collect_dispatch.batch_size_setting(conn)}）")
    if "auto_workers" in nums_chk and int(nums["auto_workers"]) > collect_dispatch.probe_settings(conn)[0]:
        raise ValueError(f"同時台數不可大於手動收集現行設定（{collect_dispatch.probe_settings(conn)[0]}）")
    if "auto_gap_seconds" in nums_chk and int(nums["auto_gap_seconds"]) < collect_dispatch.batch_gap_seconds(conn):
        raise ValueError(f"批間秒數不可小於手動收集現行設定（{collect_dispatch.batch_gap_seconds(conn)}）")
    env_list = None
    if auto_envs is not None:
        env_list = _envs(auto_envs)
        bad = [e for e in env_list if e not in set(env_choices(conn))]
        if bad:
            raise ValueError(f"環境不在可選清單裡：{'、'.join(bad)}")
    if accept_surge:
        if accept_surge_count is None:
            raise ValueError("確認暴增要一起送你看到的自動範圍數字")
        now_n = auto_range(conn)["count"]
        if int(accept_surge_count) != now_n:
            raise ValueError(f"自動範圍現在算出 {now_n} 個，跟你確認的 {int(accept_surge_count)} 個不一致，請重新確認")
    before = settings(conn)
    base_before = _baseline(conn)
    if enabled is not None:
        set_setting(conn, "dispatch_weekly_enabled", "1" if enabled else "0")
    if weekday is not None:
        set_setting(conn, "dispatch_weekly_weekday", str(int(weekday)))
    if time is not None:
        set_setting(conn, "dispatch_weekly_time", time)
    if targets is not None:
        set_setting(conn, "dispatch_weekly_targets", targets.strip())
    if env_list is not None:
        set_setting(conn, "dispatch_weekly_auto_envs", ",".join(env_list))
    for f, v in nums.items():
        set_setting(conn, _NUM_FIELD[f], str(int(v)))
    if source is not None:
        set_setting(conn, "dispatch_weekly_source", source)
    after = settings(conn)
    for f, label in _AUDIT_FIELDS:
        if before[f] != after[f]:
            _audit(conn, by, label, before[f], after[f])
    if before["targets"] != after["targets"]:
        # L-c：手動範圍只記「項數 舊→新」與有變動，**不寫位址清單**
        import collect_dispatch as _cd

        _audit(conn, by, "手動範圍（項數，內容已變動）", len(_cd._split_tokens(before["targets"])),
               len(_cd._split_tokens(after["targets"])))
    note = None
    if source == SOURCE_AUTO and before["source"] != SOURCE_AUTO:
        n = auto_range(conn)["count"]
        _set_baseline(conn, n)
        _audit(conn, by, "暴增煞車基準（切成自動時重設）", base_before, n)
    if accept_surge:
        _set_baseline(conn, int(accept_surge_count))
        set_setting(conn, "dispatch_weekly_last_refusal", "")
        _audit(conn, by, "確認暴增（新基準）", base_before, int(accept_surge_count))
        note = f"已確認 {int(accept_surge_count)} 個為新基準；" + _after_confirm_note(next_run(conn))
    out = status(conn)
    if note:
        out["accept_note"] = note
    return out


def remember_full_targets(conn, targets_raw: str, count: int) -> bool:
    """手動跑整片網段時，把範圍記成每週範圍。回 True＝有記。

    只在「還沒有範圍」或「新範圍涵蓋舊範圍」時才記——全公司範圍設好之後，手動補跑其中一個
    /24 不可以把每週範圍悄悄縮成那一段（要縮就到 6 系統設定直接改）。
    U96：來源是「自動」時一律不動（自動模式不被手動整片收集改寫，也不會被切回手動）。
    """
    from db import set_setting

    import collect_dispatch

    if _is_auto(settings(conn)):
        return False
    if count < FULL_SCAN_MIN or not (targets_raw or "").strip():
        return False
    old = _get(conn, "dispatch_weekly_targets")
    if old:
        try:
            if not set(manual_ips(old)[0]) <= set(collect_dispatch.parse_targets(targets_raw)):
                return False
        except ValueError:
            pass        # 舊範圍壞了：用新的取代
    set_setting(conn, "dispatch_weekly_targets", targets_raw.strip())
    return True


def next_run(conn, now: datetime | None = None) -> str | None:
    """下一次會跑的時間（關著或沒有範圍回 None；自動範圍＝開跑當下才算，視為有範圍）。"""
    s = settings(conn)
    if not s["enabled"] or not _has_range(s):
        return None
    now = now or datetime.now()
    h, m = _hhmm(s["time"])
    cand = now.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(
        days=(s["weekday"] - now.weekday()) % 7)
    last = s["last_at"]
    if cand < now or (last and last[:10] == cand.strftime("%Y-%m-%d")):
        cand += timedelta(days=7)
    return cand.strftime("%Y-%m-%d %H:%M")


def _in_slot(s: dict, now: datetime) -> bool:
    """現在是不是「該跑的那個時段」（星期對、在到點後 CATCH_UP_HOURS 內、今天還沒跑過）。不看範圍。"""
    if now.weekday() != s["weekday"]:
        return False
    h, m = _hhmm(s["time"])
    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if not target <= now < target + timedelta(hours=CATCH_UP_HOURS):
        return False
    return not (s["last_at"] and s["last_at"][:10] == now.strftime("%Y-%m-%d"))


def is_due(conn, now: datetime) -> bool:
    s = settings(conn)
    if not s["enabled"] or not _has_range(s):
        return False
    return _in_slot(s, now)


def last_run(conn) -> dict | None:
    try:
        r = conn.execute(
            "SELECT id, status, started_at, finished_at, target_count, error FROM collect_dispatch_run "
            "WHERE trigger = ? ORDER BY id DESC LIMIT 1", (TRIGGER,)).fetchone()
    except Exception:  # noqa: BLE001 - 舊庫：當作沒跑過
        return None
    if r is None:
        return None
    out = dict(r)
    agg = conn.execute(
        "SELECT SUM(alive) AS alive, SUM(status = 'collected') AS collected, COUNT(*) AS done "
        "FROM collect_dispatch_result WHERE run_id = ?", (r["id"],)).fetchone()
    out.update(alive=agg["alive"] or 0, collected=agg["collected"] or 0, done=agg["done"] or 0)
    return out


def status(conn, preview_auto: bool = False) -> dict:
    """每週設定＋狀態。U96-R1 P1：來源是「手動」時不算自動範圍（auto＝None），
    除非明確要預覽（preview_auto）——自動範圍要查存活掃描整張表，每次讀設定都算太慢。"""
    s = settings(conn)
    auto = None
    n6 = nbad = 0
    if _is_auto(s) or preview_auto:
        try:
            ar = auto_range(conn, s["auto_envs"])
            auto = {k: v for k, v in ar.items() if k != "ips"}
        except Exception as exc:  # noqa: BLE001 - 讀設定頁不可以因此 500；錯誤原文放進回應（看得到）
            auto = {"count": 0, "error": f"{type(exc).__name__}: {exc}"}
    if _is_auto(s):
        n = auto["count"]
    else:
        try:
            ips, n6, nbad = manual_ips(s["targets"]) if s["targets"] else ([], 0, 0)
            n = len(ips)
        except ValueError:
            n = 0
    # 決策 WEEKLY-RANGE1（使用者 2026-10-20）：開著卻沒有範圍 → 畫面亮紅提醒就好，**不讓系統自己猜範圍**
    # （6 系統設定 → 掃描排程、2-1 開始收集各一處，讀的都是這個值）。
    # U96 改成：來源是「自動」才由系統算範圍；來源是「手動」且空白仍然亮紅不跑。自動算出 0 個也亮紅。
    return {**s, "weekday_label": WEEKDAY_LABEL[s["weekday"]], "target_count": n,
            "range_missing": bool(s["enabled"] and n == 0),
            "next_run": next_run(conn), "last_run": last_run(conn),
            # U96：範圍來源、自動範圍目前算出幾個（含組成）、暴增煞車基準、上次拒跑原因、可挑的環境
            "auto": auto, "auto_count": auto["count"] if auto is not None else None,
            "auto_baseline": _baseline(conn), "last_refusal": _refusal(conn),
            "env_choices": env_choices(conn) if auto is not None else None,
            # U96-R1：手動範圍裡的 IPv6 每週排程會略過（不讓整週拒跑），畫面提示略過幾項
            "ipv6_skipped": n6, "bad_skipped": nbad,
            "ipv6_note": _skip_note(n6, nbad)}


def _run_in_progress(conn) -> bool:
    """有沒有一輪收集正在跑（背景或同步都算；6 小時前就開始的視為殘留，不擋）。"""
    import collect_dispatch

    if collect_dispatch.background_running():
        return True
    try:
        # 2026-10-20：以前是「6 小時內開始的 running 都擋」——服務重啟留下的孤兒列會擋掉每週那一輪。
        # 現在看心跳（collect_dispatch.run_liveness），心跳逾時的不擋。
        rows = conn.execute(
            "SELECT * FROM collect_dispatch_run WHERE status = 'running' "
            "AND started_at >= datetime('now','localtime','-6 hours')").fetchall()
        return any(collect_dispatch.run_liveness(conn, dict(r))["liveness"] == "live" for r in rows)
    except Exception:  # noqa: BLE001 - 舊庫：當作沒有
        return False


def _note_manual_empty(conn, s: dict, now: datetime) -> None:
    """手動來源、開著、範圍空白、正好是該跑的時段：不跑（WEEKLY-RANGE1），但記一筆拒跑原因（一天一次）。
    只記在 status.last_refusal（不寫收集紀錄）——預設安裝就是這個狀態，不可以因為升級多冒出失敗的收集紀錄。"""
    if not (s["enabled"] and not _is_auto(s) and not s["targets"] and _in_slot(s, now)):
        return
    prev = _refusal(conn) or {}
    if (prev.get("at") or "")[:10] == now.strftime("%Y-%m-%d"):
        return
    _record_refusal(conn, now, "每週範圍是空白（來源：手動），未執行——請手動跑一次整片網段或到設定填範圍",
                    0, SOURCE_MANUAL, run_row=False)


def _safe_plan(conn, s: dict, next_at: str | None) -> tuple[str | None, dict]:
    """U96-R1 M2：算範圍時任何例外（資料庫被鎖…）都變成拒跑原因（含例外類別與訊息），不可往上丟——
    外層排程器（scan_service._dispatch_weekly_tick）會把例外吞掉，而「今天跑過了」已經記了，這週就靜悄悄不跑。"""
    try:
        return _plan(conn, s, next_at)
    except Exception as exc:  # noqa: BLE001 - 轉成拒跑紀錄（看得到），不是吞掉
        return f"算範圍時出錯（{type(exc).__name__}: {exc}）", {"count": None}


def tick(conn, now: datetime | None = None, starter=None) -> bool:
    """排程器每分鐘呼叫。到點就在背景開跑一次；已有一輪在跑就等下一分鐘。回 True＝這次有開跑。"""
    from db import set_setting

    import collect_dispatch

    import quiet_window as qw

    now = now or qw.local_now()          # 全站台北時鐘
    if not is_due(conn, now):
        _note_manual_empty(conn, settings(conn), now)
        return False
    if _run_in_progress(conn):
        return False
    if qw.defer_if_quiet(conn, "dispatch_weekly_tick"):   # AUD-02：盤中不自動收集（確實到期才記延後）
        # 補跑依據是 pending 表（不靠稽核表）：補跑窗（3 小時）若整個落在盤中，窗外由補跑 tick 執行 run_catchup
        qw.pending_mark(conn, "dispatch_weekly_tick", "每週整片收集到期時在盤中靜默，延後")
        return False
    s = settings(conn)
    # 先記「今天跑過了」再開跑：開跑失敗（例如範圍格式壞掉）也不要每分鐘重試洗版
    set_setting(conn, "dispatch_weekly_last_at", now.strftime("%Y-%m-%d %H:%M:%S"))
    state = {"started": False}
    try:
        return _tick_after_mark(conn, s, now, starter, state)
    except Exception as exc:  # noqa: BLE001 - U96-R1 複審 L-a：記完「今天跑過了」之後任何例外都要留紀錄，不可無聲
        if state["started"]:
            _log.error("每週整片收集已開跑，但收尾時出錯（%s: %s）", type(exc).__name__, exc)
            return True
        reason = f"每週整片收集開跑過程出錯（{type(exc).__name__}: {exc}），這週未執行"
        try:
            _record_refusal(conn, now, reason, None, s["source"])
        except Exception as exc2:  # noqa: BLE001 - 連拒跑紀錄都寫不進去：至少留後端日誌（error 等級）
            _log.error("%s；連拒跑紀錄都寫不進去（%s: %s）", reason, type(exc2).__name__, exc2)
        return False


def _tick_after_mark(conn, s: dict, now: datetime, starter, state: dict) -> bool:
    """tick 記完「今天跑過了」之後的那一段（算範圍、開跑、記結果）。任何例外由 tick 接住留紀錄。"""
    import collect_dispatch

    import quiet_window as qw

    why, plan = _safe_plan(conn, s, next_run(conn, now))
    if why is None:
        try:
            (starter or collect_dispatch.start_background)(
                None, plan["targets"], triggered_by="(每週排程)", full=True, trigger=TRIGGER,
                **({"targets_label": plan["label"]} if plan.get("label") else {}), **plan["kw"])
        except ValueError as exc:            # 範圍格式／上限
            why = f"開跑失敗：{exc}"
        except RuntimeError as exc:          # 已有一輪在跑，或開跑當下被第二層盤中靜默擋下
            if qw.in_quiet_window(conn):
                # L-b：這是延後不是失敗——交給補跑（pending），只記狀態、不寫失敗的收集紀錄
                qw.pending_mark(conn, "dispatch_weekly_tick", "每週整片收集開跑當下在盤中靜默，延後")
                _record_refusal(conn, now, "延後：開跑當下進入盤中靜默時段，會在靜默時段結束後補跑",
                                plan.get("count"), s["source"], run_row=False)
                return False
            _record_refusal(conn, now, f"這週開跑失敗：{exc}", plan.get("count"), s["source"])
            return False
    if why is not None:
        # U96（6-3b）：拒跑不可以安靜略過——記原因、寫一筆失敗的收集紀錄
        _record_refusal(conn, now, why, plan.get("count"), s["source"])
        qw.pending_finish(conn, "dispatch_weekly_tick", True, detail=f"未執行：{why}")
        return False
    state["started"] = True
    if _is_auto(s):
        _set_baseline(conn, plan["count"])          # 暴增煞車下一次跟這一次比
    qw.pending_finish(conn, "dispatch_weekly_tick", True, detail="已依排程開跑")
    return True


def run_catchup(conn) -> bool:
    """窗外補跑（由 scan_service 的補跑 tick 呼叫）：本週這一天還沒跑過、設定有範圍且仍啟用才開跑，並記『今天跑過了』。"""
    from db import set_setting

    import collect_dispatch

    import quiet_window as qw

    s = settings(conn)
    now = qw.local_now()
    if not s["enabled"] or not _has_range(s):
        return True                       # 已關閉或沒有範圍：沒有東西要補，視為完成
    if _run_in_progress(conn):
        qw.current().paused = True if qw.current() is not None else None
        return None                       # 另一輪還在跑：回 pending，不算失敗
    if s["last_at"] and s["last_at"][:10] == now.strftime("%Y-%m-%d") and not qw.pending_is(conn, "dispatch_weekly_tick"):
        return True
    set_setting(conn, "dispatch_weekly_last_at", now.strftime("%Y-%m-%d %H:%M:%S"))
    why, plan = _safe_plan(conn, s, next_run(conn, now))
    if why is not None:
        _record_refusal(conn, now, why, plan.get("count"), s["source"])
        return True                       # 拒跑已留紀錄：沒有東西要補（不要一直重試）
    # 同步跑完（補跑在背景執行緒裡）：真的收完才算完成；中途又進窗 → run_dispatch 內的 checkpoint 會把 Run 標 paused，回 pending
    if _is_auto(s):
        _set_baseline(conn, plan["count"])
    out = collect_dispatch.run_dispatch(conn, plan["targets"], triggered_by="(每週排程補跑)", full=True,
                                        trigger=TRIGGER,
                                        **({"targets_label": plan["label"]} if plan.get("label") else {}),
                                        **plan["kw"])
    # R3 L-3／R4／R5：補跑真的跑完（沒被盤中守門擋下 refused、沒被盤中暫停或手動停止：stopped_after 是 None）
    # 才清「延後…會補跑」那句；別的拒跑原因照留
    stopped = isinstance(out, dict) and (bool(out.get("refused")) or out.get("stopped_after") is not None)
    done = not stopped and not (qw.current() is not None and qw.current().paused)
    if done and ((_refusal(conn) or {}).get("reason") or "").startswith("延後"):
        set_setting(conn, "dispatch_weekly_last_refusal", "")
    return out
