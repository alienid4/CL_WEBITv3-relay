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

## 設定畫面與補強（W-U96b，2026-12-16；設計＋Antigravity 檢核 R1～R12）
- 「建議排除段內已納管的照收」開關（advice_managed，**預設關＝跟以前逐筆相同**）：只把資安建議排除段裡
  「收集同一支試登入資格判定過關」的位址放回（_ssh_onboarded／win_onboard.is_opted_in，另擋 VMware 歷史與
  多台歸屬不明）；強制排除永遠不放行；開關開著時查表出錯一律往上拋（拒跑留紀錄），不當成空集合（R1）。
- 會重設煞車基準的存檔（手動→自動、改環境、改開關）要帶畫面試算看到的數字，對不上回錯；
  有未確認的暴增時不可以靠改設定重設基準（R2）。
- 排除段解析不出：強制排除段解析不出＝永遠拒跑、不能確認放行；建議排除段要「確認這份清單」才跑，
  指紋＝每筆去前後空白、**不去重**排序後的 SHA-256，清單一變就要重確認（R3）。
- 延後讀靜默時段的待補跑標記；拒跑結案與基準更新改在真的跑完之後；確認暴增只清暴增、確認清單只清清單；
  最近一次真正跑完超過 overdue_days 天（預設 8）列進要你處理（R4）。拒跑主動通知不在本單。
- 基準時間與基準位址快照放 app_settings（不改資料表），確認視窗的多出來／少掉清單由快照算（R6）。
- 確認動作必須單獨送；預檢一次回全部阻擋項，不短路（R7）。
- 每週時間不可以設在平日盤中（比照 SAN／HMC，存檔時擋）；已存的值不自動改，狀態標出來（R10）。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta

_log = logging.getLogger("webit3.dispatch_weekly")

WEEKDAY_LABEL = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")

SOURCE_MANUAL = "manual"
SOURCE_AUTO = "auto"
SOURCES = (SOURCE_MANUAL, SOURCE_AUTO)
ENTRY = "dispatch_weekly_tick"

DEFAULTS = {
    "dispatch_weekly_enabled": "1",
    "dispatch_weekly_weekday": "5",        # Python weekday：5＝週六
    "dispatch_weekly_time": "22:00",
    "dispatch_weekly_targets": "",
    "dispatch_weekly_last_at": "",
    # ---- U96 ----
    "dispatch_weekly_source": SOURCE_MANUAL,     # 預設手動＝維持現狀，不可因升級變成自動
    "dispatch_weekly_auto_envs": "",             # 自動範圍收哪些環境（逗號／換行分隔）；空白＝全部
    "dispatch_weekly_auto_baseline": "",         # 暴增煞車的基準（上一次自動範圍真正跑完的位址數）
    "dispatch_weekly_last_refusal": "",          # 上一次拒跑（JSON：at／reason／count／source／kind／blockers）
    # ---- W-U96b ----
    "dispatch_weekly_auto_advice_managed": "0",  # 建議排除段內已納管的照收；不是 "1" 一律當關（R10）
    "dispatch_weekly_unparsed_ack": "",          # 已確認的解析不出建議排除段清單（JSON：fingerprint／count／by／at／items）
    "dispatch_weekly_last_refusal_resolved": "", # 已結案的上一次拒跑（真的跑完後從 last_refusal 搬來，診斷看）
    "dispatch_weekly_auto_baseline_at": "",      # 基準是什麼時候記的（R6）
    "dispatch_weekly_auto_baseline_ips": "",     # 基準那一次的位址快照（換行分隔；空白＝沒有快照，R6）
    "dispatch_weekly_inflight": "",              # 已開跑、還沒確認跑完的那一輪（JSON；跑完才更新基準、結案拒跑，R4）
    # W-U96b-F1：自動切成手動時還有未確認的暴增 → 記在這裡（JSON），確認暴增才清；有值（含髒值）＝不准切回自動
    "dispatch_weekly_surge_hold": "",
}
#: 數字設定（預設, 最小, 最大）。預設值是主管建議值，待使用者拍板（W-U96a 交回有列）。
NUM_SETTINGS = {
    "dispatch_weekly_surge_pct": (20, 0, 1000),          # 暴增煞車：比上次多出超過幾 %
    "dispatch_weekly_surge_abs": (500, 0, 100000),       # 暴增煞車：比上次多出超過幾台（兩者先到的算）
    "dispatch_weekly_auto_batch_size": (256, 16, 1024),  # 自動範圍：一批幾台
    "dispatch_weekly_auto_gap_seconds": (120, 0, 3600),  # 自動範圍：批間幾秒
    "dispatch_weekly_auto_workers": (16, 16, 128),       # 自動範圍：同時探幾台
    "dispatch_weekly_overdue_days": (8, 1, 60),          # W-U96b R4：最近一次真正跑完超過幾天算過期（推估值，待拍板）
}
_NUM_FIELD = {"surge_pct": "dispatch_weekly_surge_pct", "surge_abs": "dispatch_weekly_surge_abs",
              "auto_batch_size": "dispatch_weekly_auto_batch_size",
              "auto_gap_seconds": "dispatch_weekly_auto_gap_seconds",
              "auto_workers": "dispatch_weekly_auto_workers",
              "overdue_days": "dispatch_weekly_overdue_days"}
#: 手動跑到這麼多位址以上才算「整片網段」，才記成每週範圍
FULL_SCAN_MIN = 254
#: 到點後多久內還算「該跑」（服務剛好重啟、前一輪還在跑…）；超過就等下週，
#: 不要週六半夜開了開關、一分鐘後就冒出一輪沒人預期的整片重探
CATCH_UP_HOURS = 3
TRIGGER = "weekly"


def _get(conn, key: str) -> str:
    from db import get_setting

    return (get_setting(conn, key, DEFAULTS[key]) or "").strip()


def _get_json(conn, key: str) -> dict | None:
    raw = _get(conn, key)
    if not raw:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return {"reason": raw}
    return v if isinstance(v, dict) else {"reason": raw}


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


def _stamp(now: datetime | None = None) -> str:
    import quiet_window as qw

    return (now or qw.local_now()).strftime("%Y-%m-%d %H:%M:%S")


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
            # R10：髒值（不是 "1"）一律當關
            "advice_managed": _get(conn, "dispatch_weekly_auto_advice_managed") == "1",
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
    W-U96b：每一段記「命中時給人看的原文」（下鑽要寫是哪一段排掉的）；解析不出的另給逐筆明細（unparsed_rows，
    指紋用；強制／建議分開）；IPv6 段給原文清單。
    回 {"force": {前綴: {網路位址: 原文}}, "advice": {...}, "force_ranges": [(起, 訖, 原文)], "advice_ranges": [...],
        "unparsed": [顯示文字…], "unparsed_rows": [{kind, text, raw, location, purpose, seg_id}],
        "ipv6": n, "ipv6_items": [...]}
    """
    import ipaddress

    import scan_scope

    policy = scan_scope.get_policy(conn)
    out = {"force": {}, "advice": {}, "force_ranges": [], "advice_ranges": [], "unparsed": [], "unparsed_rows": [],
           "ipv6": 0, "ipv6_items": []}

    def _put(d, cidr, label) -> str:
        """回 "ok"／"v6"（IPv6 段：每週收集只算 IPv4，比不到任何位址，另外計數、不算解析不出）／"bad"。"""
        try:
            n = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            return "bad"
        if n.version != 4:
            return "v6"
        d.setdefault(n.prefixlen, {}).setdefault(int(n.network_address), label)
        return "ok"

    def _bad(kind: str, label: str, raw, seg: dict | None) -> None:
        text = f"{label}：{raw}"
        out["unparsed"].append(text)
        out["unparsed_rows"].append({"kind": kind, "text": text, "raw": str(raw or ""),
                                     "location": str((seg or {}).get("location") or ""),
                                     "purpose": str((seg or {}).get("purpose_desc") or ""),
                                     "seg_id": (seg or {}).get("id")})

    def _note(res: str, kind: str, label: str, raw, seg: dict | None = None) -> None:
        if res == "v6":
            out["ipv6"] += 1
            out["ipv6_items"].append(f"{label}：{raw}")
        elif res == "bad":
            _bad(kind, label, raw, seg)

    for c in policy["force_out"]:
        _note(_put(out["force"], c, f"強制排除：{c}"), "force", "強制排除", c)
    se = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, net_start, net_end FROM network_segment")}
    for seg in scan_scope._seg_rows(conn):
        if not seg.get("scan_excluded"):
            continue
        raw = seg.get("raw_cidr")
        cidr = scan_scope.norm_cidr(seg.get("cidr"))
        if cidr:
            if cidr in policy["force_out"]:
                continue
            _ok, why = scan_scope._decide(seg, policy)
            if why == "手動強制納入":
                continue                  # 人手動強制納入的段：照人的決定
            # R3 L-1／R4：cidr 有值但解析失敗——列進未解析，不可無聲略過；IPv6 段另外計數
            _note(_put(out["advice"], cidr, f"建議排除：{raw or cidr}"), "advice", "建議排除", raw or cidr, seg)
            continue
        lo, hi = se.get(seg["id"], (None, None))
        if lo is not None and hi is not None and int(lo) <= int(hi):
            out["advice_ranges"].append((int(lo), int(hi), f"建議排除：{raw or '(起訖)'}"))
        else:
            _bad("advice", "建議排除", raw or "(空白)", seg)
    return out


def _in_nets(ip_int: int, nets: dict, ranges=()) -> str | None:
    """命中哪一段：回那一段的原文（給下鑽看）；沒命中回 None。"""
    for plen, bases in nets.items():
        mask = (0xFFFFFFFF << (32 - plen)) & 0xFFFFFFFF if plen else 0
        hit = bases.get(ip_int & mask)
        if hit is not None:
            return hit
    for lo, hi, label in ranges:
        if lo <= ip_int <= hi:
            return label
    return None


def unparsed_fingerprint(rows: list[dict]) -> str:
    """解析不出的**建議排除**段清單的指紋（R3）：每筆（種類、原文、機房、用途）先去前後空白，排序後**不去重**
    （新增一筆跟舊的一模一樣的壞列，指紋也要變），算 SHA-256。沒有任何一筆回空字串。"""
    items = sorted([("advice", (r.get("raw") or "").strip(), (r.get("location") or "").strip(),
                     (r.get("purpose") or "").strip()) for r in rows if r.get("kind") == "advice"])
    if not items:
        return ""
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode("utf-8")).hexdigest()


def managed_eligible(conn, ip: str) -> bool:
    """R1：建議排除段裡的這個位址可不可以「照收」——跟收集同一支試登入資格判定：
    Linux／Unix 用 collect_dispatch._ssh_onboarded（已含取消納管、位址回收、VMware 歷史、次要位址…），
    Windows 用 win_onboard.is_opted_in；兩者之前先擋 VMware 歷史與多台歸屬不明。
    **任何查表例外都往上拋**（呼叫端：開關開著＝拒跑留紀錄；開關關著＝只影響顯示的數字）。"""
    import collect_dispatch as cd
    import win_onboard

    if cd._vmware_history(conn, ip):
        return False
    if cd.multi_active_owner(conn, ip):
        return False
    if cd._ssh_onboarded(conn, ip, cd._known_asset(conn, ip)):
        return True
    return bool(win_onboard.is_opted_in(conn, ip))


def auto_range(conn, envs: list[str] | None = None, advice_managed: bool | None = None,
               with_lists: bool = False, count_managed: bool = False) -> dict:
    """每週「自動」範圍：現役已登記 IP 裡「曾經回應過」＋「從沒探測過」的，照 IP 排序（＝照網段順序）。

    依序篩（每一步篩掉幾個都回報，加總對得起來）：
      登記總數（registered）＝送出（count）＋環境濾掉（env_filtered_out）＋強制排除（excluded_force）
                               ＋建議排除（excluded_advice）＋一直不通略過（dead_skipped）
    - 環境：envs 給了就只收掛在那些環境的（一個 IP 掛多筆登記，任一筆的環境符合就算）
    - 掃描範圍規則：每日存活掃描的「強制排除」「資安建議排除」網段裡的不收（U96-R1 M1，見 _scope_exclusions）
    - W-U96b：advice_managed（None＝照已存設定）開著時，建議排除段裡過了 managed_eligible 的位址放回候選
      （仍受「一直不通略過」與開跑時逐台排除）；excluded_advice 只算沒放回的。強制排除永遠不放行。
    - 曾經回應過＝收集結果活著過，或排程存活掃描看過它（跟 collect_dispatch._ever_alive 同一份判斷）；
      從沒探測過＝收集結果表裡沒有這個位址；探過但一直不通的不放（存活掃描看到它活了就回來）
    VMware／OCP／設備等排除照樣交給 run_dispatch 逐台判（每一道原本的排除都會經過）。
    U96-R1 P1：存活與探測紀錄各一次彙總查詢（不逐位址查）；查不到就往上丟（不當成「從沒探過」）。
    with_lists＝一併回各類別的位址清單（下鑽用；status 不回清單）。
    """
    import ipaddress

    import collect_dispatch as cd

    if envs is None or advice_managed is None:
        s = settings(conn)
        envs = s["auto_envs"] if envs is None else envs
        advice_managed = s["advice_managed"] if advice_managed is None else advice_managed
    want_env = set(envs)
    by_env = cd.registered_ip_envs(conn)
    reg = sorted(by_env, key=cd._ip_sort_key)
    sx = _scope_exclusions(conn)
    env_out: list[str] = []
    force: list[tuple[str, str]] = []
    advice: list[tuple[str, str]] = []
    cand: list[str] = []
    for ip in reg:
        if want_env and not (by_env[ip] & want_env):
            env_out.append(ip)
            continue
        v = int(ipaddress.IPv4Address(ip))
        lab = _in_nets(v, sx["force"], sx["force_ranges"])
        if lab is not None:
            force.append((ip, lab))
            continue
        lab = _in_nets(v, sx["advice"], sx["advice_ranges"])
        if lab is not None:
            advice.append((ip, lab))
            continue
        cand.append(ip)
    managed: list[str] | None = []
    managed_err = None
    # W-U96b-F1 F3：開關關著時「其中已納管」只是顯示用的數字，逐一資格判定很慢（221 約 1000 個位址 5 秒）——
    # 只在明確要（試算、下鑽、核對）時才算；一般讀狀態、到點預檢都不算（送出的清單不受影響）
    counted = bool(advice_managed) or bool(with_lists) or bool(count_managed)
    if advice and counted:
        import onboard_eligibility as _oe
        # W-U119-S1：逐位址的 VMware 歷史判斷（_oe_rows）改查同一份整表索引，結果相同（onboard_eligibility._HwByIpBatch）
        # W-WK2：vCenter 名單比對（vmware_targets）也整次共用一份索引——以前每個位址整表重建，登記幾千筆時要好幾分鐘
        if advice_managed:
            with cd._use_asset_index(conn), _oe.use_hw_by_ip_batch(conn), _oe.use_vmware_index(conn):   # 開著：查表錯往上拋（_safe_plan 轉成拒跑紀錄）
                managed = [ip for ip, _ in advice if managed_eligible(conn, ip)]
        else:
            try:
                with cd._use_asset_index(conn), _oe.use_hw_by_ip_batch(conn), _oe.use_vmware_index(conn):
                    managed = [ip for ip, _ in advice if managed_eligible(conn, ip)]
            except Exception as exc:  # noqa: BLE001 - 關著時只是顯示用的數字：查不到就標錯誤（不影響範圍）
                managed, managed_err = None, f"{type(exc).__name__}: {exc}"
    elif advice:
        managed = None                               # 沒算（不是 0）
    included = set(managed or []) if advice_managed else set()
    if included:
        cand = sorted(cand + [ip for ip, _ in advice if ip in included], key=cd._ip_sort_key)
    probed = {r[0] for r in conn.execute("SELECT DISTINCT ip FROM collect_dispatch_result")}
    alive = {r[0] for r in conn.execute("SELECT DISTINCT ip FROM collect_dispatch_result WHERE alive = 1")}
    alive |= {r[0] for r in conn.execute("SELECT DISTINCT ip FROM scan_history WHERE scan_ok = 1")}
    ips = [ip for ip in cand if ip not in probed or ip in alive]
    dead = [ip for ip in cand if ip in probed and ip not in alive]
    adv_out = [(ip, lab) for ip, lab in advice if ip not in included]
    rows = sx["unparsed_rows"]
    out = {"ips": ips, "count": len(ips), "registered": len(reg),
           "env_filtered_out": len(env_out),
           "excluded_force": len(force), "excluded_advice": len(adv_out),
           # H2：解析不了的排除網段（畫面要警告：這些段裡的主機可能仍在範圍內）；W-U96b：全部列出、強制與建議分開
           "excluded_unparsed": {"count": len(sx["unparsed"]), "items": list(sx["unparsed"]),
                                 "total": len(sx["unparsed"]),
                                 "force": sum(1 for r in rows if r["kind"] == "force"),
                                 "advice": sum(1 for r in rows if r["kind"] == "advice"),
                                 "rows": [{k: r[k] for k in ("kind", "text", "location", "purpose", "seg_id")}
                                          for r in rows],
                                 "fingerprint": unparsed_fingerprint(rows)},
           # R4：排除規則裡的 IPv6 段（每週收集只算 IPv4，比不到任何位址；不算解析不出，不觸發拒跑）
           "ipv6_segments_skipped": sx["ipv6"], "ipv6_segments": list(sx["ipv6_items"]),
           "never_probed": sum(1 for ip in ips if ip not in probed),
           "responded": sum(1 for ip in ips if ip in probed),
           "dead_skipped": len(dead),
           # W-U96b（R1／R8）：建議排除段裡過了資格判定的已納管位址；開關開著時放回的那幾個又分「送出」「一直不通」
           "advice_managed_on": bool(advice_managed),
           "advice_managed": None if managed is None else len(managed),
           "advice_managed_error": managed_err,
           "advice_managed_counted": counted or not advice,
           "advice_managed_included": len(included),
           "advice_managed_sent": sum(1 for ip in ips if ip in included),
           "advice_managed_dead": sum(1 for ip in dead if ip in included),
           "envs": sorted(want_env)}
    if with_lists:
        out["lists"] = {
            "sent": [(ip, "") for ip in ips],
            "responded": [(ip, "曾回應") for ip in ips if ip in probed],
            "never_probed": [(ip, "從沒探過") for ip in ips if ip not in probed],
            "env_filtered": [(ip, "環境不符") for ip in env_out],
            "force": force,
            "advice": adv_out,
            "advice_managed": [(ip, "已放回" if ip in included else "照排除（開關關著）") for ip in (managed or [])],
            # W-INT-2122：漏斗「已放回已納管 N」的下鑽＝advice_managed_included 同一個集合（筆數＝N）
            "advice_managed_back": [(ip, "已放回") for ip in (managed or []) if ip in included],
            "dead": [(ip, "探過但一直不通" + ("（已納管放回）" if ip in included else "")) for ip in dead],
        }
        out["envs_of"] = {ip: sorted(e for e in by_env.get(ip, ()) if e) for ip in reg}
    return out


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


def _baseline_ips(conn) -> list[str] | None:
    raw = _get(conn, "dispatch_weekly_auto_baseline_ips")
    return [x for x in raw.split("\n") if x] if raw else None


def _after_confirm_note(next_at: str | None) -> str:
    return (f"確認後下一次排定時間（{next_at or '未排定'}）才會跑；要提早請到 2-1 手動開始")


def surge_info(conn, count: int, s: dict | None = None) -> dict | None:
    """暴增煞車的結構化結果（畫面用數字排，不解析中文）：沒觸發回 None。
    {base, count, grow, pct, abs, hit: ["pct"/"abs"] 或 ["no_baseline"]}"""
    s = s or settings(conn)
    base = _baseline(conn)
    if base is None:
        return {"base": None, "count": count, "grow": None, "pct": s["surge_pct"], "abs": s["surge_abs"],
                "hit": ["no_baseline"]}
    grow = count - base
    if grow <= 0:
        return None
    hit = []
    if grow > base * s["surge_pct"] / 100.0:
        hit.append("pct")
    if grow > s["surge_abs"]:
        hit.append("abs")
    if not hit:
        return None
    return {"base": base, "count": count, "grow": grow, "pct": s["surge_pct"], "abs": s["surge_abs"], "hit": hit}


def surge_reason(conn, count: int, s: dict | None = None, next_at: str | None = None) -> str | None:
    """暴增煞車：這次算出的位址數比基準（上一次自動範圍真正跑完的數字）多出「超過 surge_pct %」或
    「超過 surge_abs 台」（先到的算）就回原因；剛好等於門檻不算、變少不算。沒有基準也擋。
    門檻設 0＝任何增加都擋（不是關掉煞車）。兜底的是 2 萬上限（U96-R1 L2／L3）。確認後等下一次排定時間（P4）。"""
    s = s or settings(conn)
    info = surge_info(conn, count, s)
    if info is None:
        return None
    if info["base"] is None:
        return (f"自動範圍算出 {count} 個位址，但還沒有比對基準——請到設定確認這個數字；"
                + _after_confirm_note(next_at))
    return (f"自動範圍比上一次多出 {info['grow']} 個（上一次 {info['base']}、這次 {count}），超過煞車門檻"
            f"（多 {s['surge_pct']}% 或多 {s['surge_abs']} 台，先到的算）——請到設定確認；"
            + _after_confirm_note(next_at))


def _set_baseline(conn, n: int, ips: list[str] | None = None) -> None:
    """記基準（R6：一併記時間；有位址清單就記快照，沒有就清掉舊快照——不拿別次的清單硬湊）。"""
    from db import set_setting

    set_setting(conn, "dispatch_weekly_auto_baseline", str(int(n)))
    set_setting(conn, "dispatch_weekly_auto_baseline_at", _stamp())
    set_setting(conn, "dispatch_weekly_auto_baseline_ips", "\n".join(ips) if ips is not None else "")


# ---------------------------------------------------------------- 拒跑紀錄
_KIND_OF_BLOCKER = {"zero": "refused", "over_max": "refused", "surge": "surge", "unparsed_force": "unparsed",
                    "unparsed_advice": "unparsed", "error": "refused"}


def _refusal(conn) -> dict | None:
    """上一次拒跑。舊紀錄沒有 kind：reason 以「延後」開頭判 deferred，其他判 refused（R11 舊紀錄相容）。"""
    r = _get_json(conn, "dispatch_weekly_last_refusal")
    if r is None:
        return None
    r.setdefault("at", None)
    r.setdefault("count", None)
    r.setdefault("source", None)
    r.setdefault("blockers", None)
    if not r.get("kind"):
        r["kind"] = "deferred" if str(r.get("reason") or "").startswith("延後") else "refused"
    return r


def _record_refusal(conn, now: datetime, reason: str, count: int | None, source: str,
                    run_row: bool = True, kind: str | None = None, blockers: list | None = None) -> None:
    """每週排程該跑卻沒跑：記在 status.last_refusal；run_row＝再寫一筆失敗的收集紀錄（2-1 紀錄看得到）。
    ⚠️ 這筆失敗紀錄會成為 2-1 的「最近一輪」，target_count 是**沒真正跑**的數字（U96-R1 L8，畫面要分得出來）。
    W-U96b：kind（refused／surge／unparsed／deferred／failed）與 blockers（結構化阻擋項）一起記。"""
    from db import set_setting

    at = now.strftime("%Y-%m-%d %H:%M:%S")
    if kind is None:
        kind = "deferred" if reason.startswith("延後") else "refused"
    set_setting(conn, "dispatch_weekly_last_refusal", json.dumps(
        {"at": at, "reason": reason, "count": count, "source": source, "kind": kind,
         "blockers": blockers, "confirmed": []}, ensure_ascii=False))
    if run_row:
        conn.execute(
            "INSERT INTO collect_dispatch_run (trigger, triggered_by, targets_raw, target_count, status, error, "
            "started_at, finished_at, batch_total, batch_done, done_count) "
            "VALUES (?, '(每週排程)', ?, ?, 'failed', ?, ?, ?, 0, 0, 0)",
            (TRIGGER, f"每週整片收集未執行（來源：{'自動' if source == SOURCE_AUTO else '手動'}）",
             count or 0, reason, at, at))
    conn.commit()


def _drop_blocker(conn, kind: str, by: str | None) -> None:
    """R4：確認暴增只清暴增、確認清單只清清單——從上一次拒跑的阻擋項拿掉那一種，拒跑紀錄本身留著
    （那一週確實沒跑；真的跑完才結案）。"""
    from db import set_setting

    r = _refusal(conn)
    if not r or not isinstance(r.get("blockers"), list):
        return
    left = [b for b in r["blockers"] if (b or {}).get("kind") != kind]
    if len(left) == len(r["blockers"]):
        return
    r["blockers"] = left
    r["confirmed"] = list(r.get("confirmed") or []) + [{"kind": kind, "by": by, "at": _stamp()}]
    set_setting(conn, "dispatch_weekly_last_refusal", json.dumps(r, ensure_ascii=False))


def _resolve_refusal(conn, run_at: str) -> None:
    """真的跑完：在這一輪開跑之前記的拒跑搬到 resolved（診斷層看得到），頂端不再亮。"""
    from db import set_setting

    r = _refusal(conn)
    if not r:
        return
    if r.get("at") and str(r["at"]) > str(run_at):
        return                        # 這一輪開跑之後才記的拒跑（另一件事）：不動
    r["resolved_at"] = _stamp()
    set_setting(conn, "dispatch_weekly_last_refusal_resolved", json.dumps(r, ensure_ascii=False))
    set_setting(conn, "dispatch_weekly_last_refusal", "")


# ---------------------------------------------------------------- 預檢（R7：一次回全部阻擋項）
def pre_check(conn, s: dict | None = None, ar: dict | None = None, next_at: str | None = None) -> dict:
    """依**已存設定**（R8）現在到點會不會被擋：一次回全部命中的阻擋項，不短路（R7）。
    自動：0 個、超上限、暴增、強制排除段解析不出、建議排除段解析不出且清單未確認（或確認後又變了）。
    手動：範圍空白、範圍格式不對、只有 IPv6。"""
    import collect_dispatch as cd

    s = s or settings(conn)
    blockers: list[dict] = []
    if _is_auto(s):
        if ar is None:
            ar = auto_range(conn, s["auto_envs"])
        n = ar["count"]
        if n == 0:
            blockers.append({"kind": "zero", "text": "自動範圍算出 0 個位址（現役已登記主機裡沒有曾回應或從沒探過的"
                             + (f"；環境過濾：{'、'.join(ar['envs'])}" if ar["envs"] else "") + "）"})
        if n > cd.HARD_MAX_TARGETS:
            blockers.append({"kind": "over_max",
                             "text": f"自動範圍算出 {n} 個位址，超過一次 {cd.HARD_MAX_TARGETS} 台的上限"})
        if n > 0:
            sv = surge_info(conn, n, s)
            if sv:
                blockers.append({"kind": "surge", **sv, "text": surge_reason(conn, n, s, next_at)})
        un = ar["excluded_unparsed"]
        if un.get("force"):
            blockers.append({"kind": "unparsed_force", "count": un["force"],
                             "text": f"強制排除段有 {un['force']} 段解析不出——強制排除不能確認放行，修好之前每週都會拒跑"})
        if un.get("advice"):
            ack = _get_json(conn, "dispatch_weekly_unparsed_ack") or {}
            if ack.get("fingerprint") != un["fingerprint"]:
                blockers.append({"kind": "unparsed_advice", "count": un["advice"], "fingerprint": un["fingerprint"],
                                 "changed": bool(ack.get("fingerprint")),
                                 "text": (f"建議排除段有 {un['advice']} 段解析不出"
                                          + ("（確認過的清單已變動）" if ack.get("fingerprint") else "")
                                          + "——要確認這份清單才會跑")})
    else:
        if not s["targets"]:
            blockers.append({"kind": "range_missing", "text": "每週範圍是空白（來源：手動），到點不會跑"})
        else:
            try:
                ips, n6, nbad = manual_ips(s["targets"])
                if not ips:
                    blockers.append({"kind": "no_ipv4",
                                     "text": f"每週範圍沒有可跑的 IPv4（略過 IPv6 {n6} 項、格式不對 {nbad} 項）"})
            except ValueError as exc:
                blockers.append({"kind": "bad_range", "text": f"每週範圍格式不對或超過上限：{exc}"})
    return {"ok": not blockers, "blockers": blockers}


def _pace(conn, s: dict) -> dict:
    """自動範圍的節奏，開跑時再夾一次：不可比手動現行設定更激進（U96-R1 L4；手動設定之後被調低的情況）。"""
    import collect_dispatch as cd

    return {"batch_size": min(s["auto_batch_size"], cd.batch_size_setting(conn)),
            "gap_seconds": max(s["auto_gap_seconds"], cd.batch_gap_seconds(conn)),
            "workers": min(s["auto_workers"], cd.probe_settings(conn)[0])}


def _pace_clamped(conn, s: dict) -> list[dict]:
    """哪幾項被手動收集現行設定夾住（畫面寫「已依手動設定調整」）。"""
    import collect_dispatch as cd

    eff = _pace(conn, s)
    out = []
    for f, k, manual in (("auto_batch_size", "batch_size", cd.batch_size_setting(conn)),
                         ("auto_gap_seconds", "gap_seconds", cd.batch_gap_seconds(conn)),
                         ("auto_workers", "workers", cd.probe_settings(conn)[0])):
        if eff[k] != s[f]:
            out.append({"field": f, "saved": s[f], "effective": eff[k], "manual": manual})
    return out


def _plan(conn, s: dict, next_at: str | None = None) -> tuple[str | None, dict]:
    """到點要開跑時算這一輪：回 (拒跑原因或 None, 開跑參數)。不碰網路。"""
    if _is_auto(s):
        ar = auto_range(conn, s["auto_envs"])
        n = ar["count"]
        info = {"count": n, "auto": ar}
        pc = pre_check(conn, s, ar, next_at)
        if pc["blockers"]:
            info["blockers"] = pc["blockers"]
            info["kind"] = _KIND_OF_BLOCKER.get(pc["blockers"][0]["kind"], "refused")
            return "；".join(b["text"] for b in pc["blockers"]), info
        env = "、".join(ar["envs"]) if ar["envs"] else "全部"
        info.update(
            targets="\n".join(ar["ips"]), ips=ar["ips"],
            label=(f"每週自動範圍（{n} 個：曾回應 {ar['responded']}、從沒探過 {ar['never_probed']}；"
                   f"略過一直不通 {ar['dead_skipped']}、掃描範圍排除 {ar['excluded_force'] + ar['excluded_advice']}；"
                   f"環境：{env}"
                   + (f"；建議排除段內已納管放回 {ar['advice_managed_included']}" if ar["advice_managed_on"] else "")
                   + "）"),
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


# ---------------------------------------------------------------- 盤中時段（R10）
def slot_in_market(conn, weekday: int, hhmm: str) -> bool:
    """每週時間是不是落在平日盤中（靜默窗起訖；比照 SAN／HMC 存檔時擋）。設定壞掉判不出來＝當作是（fail-closed）。"""
    from datetime import time as _t

    import quiet_window as qw

    cfg = qw.get_config(conn)
    if cfg["broken"]:
        return True
    if weekday >= 5:
        return False
    h, m = _hhmm(hhmm)
    return cfg["start"] <= _t(h, m) < cfg["end"]


_AUDIT_FIELDS = (("enabled", "啟用"), ("weekday", "星期"), ("time", "時間"), ("source", "範圍來源"), ("auto_envs", "自動範圍環境"), ("surge_pct", "暴增百分比"),
                 ("surge_abs", "暴增台數"), ("auto_batch_size", "一批台數"),
                 ("auto_gap_seconds", "批間秒數"), ("auto_workers", "同時台數"),
                 ("advice_managed", "建議排除段內已納管照收"), ("overdue_days", "過期天數"))
_NUM_LABEL = {"surge_pct": "暴增百分比", "surge_abs": "暴增台數", "auto_batch_size": "一批台數",
              "auto_gap_seconds": "批間秒數", "auto_workers": "同時台數", "overdue_days": "過期天數"}


def _audit(conn, by: str | None, field: str, old, new) -> None:
    """改每週設定留操作紀錄（沿用 collect_log.record，跟收集紀錄同一張表；誰、哪一項、舊值→新值）。"""
    import collect_log

    collect_log.record(conn, "dispatch_weekly_setting", None, True,
                       f"每週整片收集設定：{field} {old!s} → {new!s}", actor=by,
                       extra={"field": field, "old": old, "new": new})


HOLD_KEY = "dispatch_weekly_surge_hold"


def _surge_now(conn, s: dict) -> dict | None:
    """已存的自動設定現在重算會不會被暴增煞車擋（只算預檢那一份，不算「其中已納管」）：回 surge_info 或 None。"""
    n = auto_range(conn, s["auto_envs"], s["advice_managed"])["count"]
    return surge_info(conn, n, s) if n > 0 else None


def _refusal_has_surge(conn) -> bool:
    r = _refusal(conn)
    return bool(r and any((b or {}).get("kind") == "surge" for b in (r.get("blockers") or [])))


def _surge_pending(conn, s: dict) -> bool:
    """R2：現在有沒有「未確認的暴增」——切手動時保留下來的暴增（F1）、上一次拒跑還留著暴增阻擋項，
    或已存設定是自動且現在重算會被煞車擋（只在預檢算得出、還沒被拒跑過的也算）。"""
    if _get(conn, HOLD_KEY):
        return True
    if _refusal_has_surge(conn):
        return True
    if _is_auto(s):
        return _surge_now(conn, s) is not None
    return False


def _hold_blocker(conn, s: dict, hold: dict) -> dict:
    """切手動時保留的暴增，在狀態裡變成一個「暴增」阻擋項（6.1 才有確認按鈕）；數字用已存的自動設定現在重算。"""
    base = _baseline(conn)
    try:
        n = auto_range(conn, s["auto_envs"], s["advice_managed"])["count"]
    except Exception as exc:  # noqa: BLE001 - 算不出來：照實寫進文字（看得到），數字標未知
        return {"kind": "surge", "hold": True, "base": base, "count": None, "grow": None, "pct": s["surge_pct"],
                "abs": s["surge_abs"], "hit": [],
                "text": f"切成手動前有未確認的暴增（{hold.get('at') or '時間未記錄'}），自動範圍現在算不出來"
                        f"（{type(exc).__name__}: {exc}）"}
    sv = surge_info(conn, n, s) if n > 0 else None
    return {"kind": "surge", "hold": True, "base": base, "count": n, "grow": (n - base) if base is not None else None,
            "pct": s["surge_pct"], "abs": s["surge_abs"], "hit": (sv or {}).get("hit", []),
            "text": (f"切成手動前有未確認的暴增（{hold.get('at') or '時間未記錄'}）：自動範圍現在 {n} 個、"
                     f"上一次 {base if base is not None else '沒有基準'}——確認這個數字後才能切回自動")}


def save(conn, *, enabled=None, weekday=None, time=None, targets=None, source=None, auto_envs=None,
         surge_pct=None, surge_abs=None, auto_batch_size=None, auto_gap_seconds=None, auto_workers=None,
         advice_managed=None, overdue_days=None, expected_count=None,
         accept_surge=None, accept_surge_count=None, accept_unparsed_fingerprint=None,
         by: str | None = None) -> dict:
    """存設定；格式不對丟 ValueError（呼叫端轉 400）。只動有給的欄位。

    U96：切成「自動」時把當下算出的位址數記成暴增煞車的基準。
    W-U96b R2：會重設基準的存檔（手動→自動、自動下改環境、自動下改「建議排除段內已納管照收」）要帶
    expected_count（畫面試算看到的位址數），後端用新設定重算對不上回錯；有未確認的暴增時一律不准。
    W-U96b R7：確認暴增（accept_surge＋accept_surge_count）、確認清單（accept_unparsed_fingerprint）要單獨送。
    W-U96b R10：改到星期／時間而且新的值落在平日盤中 → 擋；已存的值不動。
    節奏不可比手動現行設定更激進（L4）；環境要在可選清單裡（L6）；改了什麼都留操作紀錄（P6）。
    """
    from db import set_setting

    import collect_dispatch

    given = {k: v for k, v in (("enabled", enabled), ("weekday", weekday), ("time", time), ("targets", targets),
                               ("source", source), ("auto_envs", auto_envs), ("surge_pct", surge_pct),
                               ("surge_abs", surge_abs), ("auto_batch_size", auto_batch_size),
                               ("auto_gap_seconds", auto_gap_seconds), ("auto_workers", auto_workers),
                               ("advice_managed", advice_managed), ("overdue_days", overdue_days),
                               ("expected_count", expected_count)) if v is not None}
    if accept_surge or accept_unparsed_fingerprint is not None or accept_surge_count is not None:
        if accept_surge and accept_unparsed_fingerprint is not None:
            raise ValueError("確認暴增與確認排除段清單要分開送")
        if given:
            raise ValueError(f"確認要單獨送，不可以跟改設定一起送（這次一起送了：{'、'.join(sorted(given))}）")
        if accept_surge:
            return _accept_surge(conn, accept_surge_count, by)
        if accept_unparsed_fingerprint is not None:
            return _accept_unparsed(conn, accept_unparsed_fingerprint, by)
        raise ValueError("只送了確認的數字，沒有說要確認什麼")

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
                              ("auto_workers", auto_workers), ("overdue_days", overdue_days)) if v is not None}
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
    # R10：改到星期／時間、新的值又落在平日盤中 → 擋（已存的值不自動改，status 標 time_in_market）
    new_wd = int(weekday) if weekday is not None else _cur["weekday"]
    new_t = time if time is not None else _cur["time"]
    if (new_wd, new_t) != (_cur["weekday"], _cur["time"]) and slot_in_market(conn, new_wd, new_t):
        raise ValueError(f"{WEEKDAY_LABEL[new_wd]} {new_t} 落在平日盤中靜默時段，每週收集一定會被延後；請改成收盤後或週末")
    # R2：會重設基準的存檔
    new_src = source if source is not None else _cur["source"]
    new_envs = env_list if env_list is not None else _cur["auto_envs"]
    new_adv = bool(advice_managed) if advice_managed is not None else _cur["advice_managed"]
    resets = new_src == SOURCE_AUTO and (_cur["source"] != SOURCE_AUTO or sorted(new_envs) != sorted(_cur["auto_envs"])
                                         or new_adv != _cur["advice_managed"])
    # F2：有未確認的暴增時不准改暴增門檻（調高門檻＝把暴增洗掉）；確認後才可改
    if any(f in nums_chk for f in ("surge_pct", "surge_abs")) and _surge_pending(conn, _cur):
        raise ValueError("有未確認的暴增：請先到 6.1 納管作業確認暴增，再改暴增門檻")
    # W-B122-BE (3)：有未確認的暴增時，不論來源（手動、自動、同一請求自動切手動）一律不准改自動範圍的環境與
    # 「建議排除段內已納管照收」——以前只在「會重設基準」時擋，手動狀態下改這兩項可把暴增保留洗掉。
    # 只看「值真的有變」（畫面整包送、這兩項沒動的照存）。
    _scope_changed = [label for label, changed in (
        ("自動範圍環境", env_list is not None and sorted(env_list) != sorted(_cur["auto_envs"])),
        ("建議排除段內已納管照收", advice_managed is not None and bool(advice_managed) != _cur["advice_managed"]))
        if changed]
    if _scope_changed and _surge_pending(conn, _cur):
        raise ValueError(f"有未確認的暴增，現在不能改{'、'.join(_scope_changed)}。順序：① 先到 6.1 納管作業確認暴增 "
                         "② 確認後再回來改範圍（想縮小範圍來消掉暴增，也要先確認）")
    # F1：自動切成手動本身允許（不可卡死），但未確認的暴增要留下來，切回自動前一定要先確認
    going_manual = _cur["source"] == SOURCE_AUTO and new_src != SOURCE_AUTO
    hold = None
    if going_manual and not _get(conn, HOLD_KEY):
        try:
            sv = _surge_now(conn, _cur)
            err = None
        except Exception as exc:  # noqa: BLE001 - 判不出來＝當作有（fail-closed），原因寫進保留紀錄
            sv, err = None, f"{type(exc).__name__}: {exc}"
        if sv or err or _refusal_has_surge(conn):
            hold = {"at": _stamp(), "by": by, "base": _baseline(conn), "count": (sv or {}).get("count"),
                    "hit": (sv or {}).get("hit"), "from_refusal": _refusal_has_surge(conn), "error": err}
    reset_ar = None
    if resets:
        if _surge_pending(conn, _cur):
            raise ValueError("有未確認的暴增：請先到 6.1 納管作業確認暴增（或先處理多出來的登記），再改範圍來源、環境或開關")
        if expected_count is None:
            raise ValueError("這次存檔會重設暴增煞車基準：要一起送你在畫面試算看到的位址數（請先試算）")
        reset_ar = auto_range(conn, new_envs, new_adv)
        if int(expected_count) != reset_ar["count"]:
            raise ValueError(f"自動範圍現在算出 {reset_ar['count']} 個位址，跟你試算看到的 {int(expected_count)} 個不一致，"
                             "請重新試算")
    before = _cur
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
    if advice_managed is not None:
        set_setting(conn, "dispatch_weekly_auto_advice_managed", "1" if advice_managed else "0")
    if source is not None:
        set_setting(conn, "dispatch_weekly_source", source)
    after = settings(conn)
    for f, label in _AUDIT_FIELDS:
        if before[f] != after[f]:
            _audit(conn, by, label, before[f], after[f])
    if before["targets"] != after["targets"]:
        # L-c：手動範圍只記「項數 舊→新」與有變動，**不寫位址清單**
        _audit(conn, by, "手動範圍（項數，內容已變動）", len(collect_dispatch._split_tokens(before["targets"])),
               len(collect_dispatch._split_tokens(after["targets"])))
    if hold is not None:
        set_setting(conn, HOLD_KEY, json.dumps(hold, ensure_ascii=False))
        _audit(conn, by, "切成手動時保留未確認的暴增", hold["base"], hold["count"])
    if resets:
        _set_baseline(conn, reset_ar["count"], reset_ar["ips"])
        why = "切成自動時重設" if before["source"] != SOURCE_AUTO else "改環境或開關時重設"
        _audit(conn, by, f"暴增煞車基準（{why}）", base_before, reset_ar["count"])
    return status(conn)


def _accept_surge(conn, count, by: str | None) -> dict:
    """暴增被擋下（或預檢會擋）後，人確認這個數字沒問題 → 用現在算出的數字＋位址快照當新基準，
    只拿掉上一次拒跑的「暴增」阻擋項（R4）；確認後等下一次排定時間才跑（P4）。
    F1：來源是手動時也可以確認（切手動時保留的暴增），用已存的自動設定重算。"""
    from db import set_setting

    if count is None:
        raise ValueError("確認暴增要一起送你看到的自動範圍數字")
    ar = auto_range(conn)
    if int(count) != ar["count"]:
        raise ValueError(f"自動範圍現在算出 {ar['count']} 個，跟你確認的 {int(count)} 個不一致，請重新確認")
    base_before = _baseline(conn)
    _set_baseline(conn, int(count), ar["ips"])
    _drop_blocker(conn, "surge", by)
    set_setting(conn, HOLD_KEY, "")                 # F1：切手動時保留的暴增一併確認掉
    _audit(conn, by, "確認暴增（新基準）", base_before, int(count))
    out = status(conn)
    out["accept_note"] = f"已確認 {int(count)} 個為新基準；" + _after_confirm_note(next_run(conn))
    return out


def _accept_unparsed(conn, fingerprint: str, by: str | None) -> dict:
    """確認「解析不出的建議排除段」這份清單（R3）：強制排除解析不出不能確認；指紋要跟現在重算的一致；
    操作紀錄留被確認的原文（R7）；只拿掉上一次拒跑的「解析不出（建議）」阻擋項（R4）。"""
    from db import set_setting

    sx = _scope_exclusions(conn)
    rows = [r for r in sx["unparsed_rows"] if r["kind"] == "advice"]
    if not rows:
        raise ValueError("現在沒有解析不出的建議排除段，不用確認")
    fp = unparsed_fingerprint(sx["unparsed_rows"])
    if str(fingerprint or "") != fp:
        raise ValueError("解析不出的排除段清單已經變了，請重新看過清單再確認")
    prev = _get_json(conn, "dispatch_weekly_unparsed_ack") or {}
    texts = [r["text"] for r in rows]
    set_setting(conn, "dispatch_weekly_unparsed_ack", json.dumps(
        {"fingerprint": fp, "count": len(rows), "by": by, "at": _stamp(), "items": texts}, ensure_ascii=False))
    _drop_blocker(conn, "unparsed_advice", by)
    _audit(conn, by, "確認解析不出的建議排除段清單",
           f"{prev.get('count', 0)} 段（{(prev.get('fingerprint') or '無')[:12]}）",
           f"{len(rows)} 段（{fp[:12]}）：{'；'.join(texts)[:1500]}")
    out = status(conn)
    forced = sum(1 for r in sx["unparsed_rows"] if r["kind"] == "force")
    out["accept_note"] = (f"已確認 {len(rows)} 段；"
                          + (f"強制排除段還有 {forced} 段解析不出，修好之前仍會拒跑；" if forced else "")
                          + _after_confirm_note(next_run(conn)))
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


def last_success(conn) -> dict | None:
    """R4：最近一次**真正跑完**的每週收集（status=ok；拒跑列、失敗、停止、中斷都不算）。"""
    try:
        r = conn.execute(
            "SELECT id, started_at, finished_at, target_count FROM collect_dispatch_run "
            "WHERE trigger = ? AND status = 'ok' ORDER BY id DESC LIMIT 1", (TRIGGER,)).fetchone()
    except Exception:  # noqa: BLE001 - 舊庫：當作沒跑完過
        return None
    return dict(r) if r else None


def _max_run_id(conn) -> int:
    r = conn.execute("SELECT MAX(id) FROM collect_dispatch_run WHERE trigger = ?", (TRIGGER,)).fetchone()
    return int(r[0] or 0)


def _set_inflight(conn, now: datetime, plan: dict, s: dict, after_id: int) -> None:
    from db import set_setting

    set_setting(conn, "dispatch_weekly_inflight", json.dumps(
        {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "after_id": after_id, "count": plan.get("count"),
         "source": s["source"], "ips": "\n".join(plan.get("ips") or []) if _is_auto(s) else ""},
        ensure_ascii=False))


def _finish_success(conn, inf: dict) -> None:
    """一輪真的跑完：自動範圍更新基準（含位址快照）、結案這一輪開跑前的拒跑、清掉 inflight（R4／R6）。"""
    from db import set_setting

    if inf.get("source") == SOURCE_AUTO and inf.get("count") is not None:
        ips = [x for x in str(inf.get("ips") or "").split("\n") if x]
        _set_baseline(conn, int(inf["count"]), ips if ips else None)
    _resolve_refusal(conn, str(inf.get("at") or _stamp()))
    set_setting(conn, "dispatch_weekly_inflight", "")


def settle(conn) -> str | None:
    """看「已開跑、還沒確認」的那一輪跑完了沒（排程器每分鐘 tick 先呼叫）。回 None（沒有在等的）／waiting／
    ok／deferred／failed。跑完（ok）才更新基準、結案拒跑；失敗／停止／中斷（不是盤中暫停待補跑）記一筆
    kind=failed 的拒跑（收集紀錄那一筆本來就有，不另寫）；盤中暫停交給補跑。"""
    from db import set_setting

    import quiet_window as qw

    inf = _get_json(conn, "dispatch_weekly_inflight")
    if not inf or "after_id" not in inf:
        return None
    # F6：認「這一輪開跑建出來的那一列」＝開跑之後第一筆由每週排程開出、不是拒跑留下的紀錄（拒跑列的
    # targets_raw 固定以「每週整片收集未執行」開頭、補跑列的 triggered_by 是「(每週排程補跑)」）。
    # 不可取「最新一筆」：開跑後、跑完前插進別的紀錄（拒跑、補跑、下一輪）會被誤認成這一輪。
    row = conn.execute("SELECT id, status, error FROM collect_dispatch_run WHERE trigger = ? AND id > ? "
                       "AND triggered_by = '(每週排程)' AND COALESCE(targets_raw, '') NOT LIKE '每週整片收集未執行%' "
                       "ORDER BY id ASC LIMIT 1", (TRIGGER, int(inf["after_id"]))).fetchone()
    if row is None or row["status"] == "running":
        return "waiting"
    if row["status"] == "ok":
        _finish_success(conn, inf)
        return "ok"
    if qw.pending_is(conn, ENTRY):
        return "deferred"
    set_setting(conn, "dispatch_weekly_inflight", "")
    _record_refusal(conn, qw.local_now(),
                    f"這週每週收集開跑後沒有跑完（{row['status']}：{row['error'] or '原因未記錄'}）",
                    inf.get("count"), inf.get("source") or SOURCE_MANUAL, run_row=False, kind="failed")
    return "failed"


def _age_days(ts: str | None) -> float | None:
    import quiet_window as qw

    if not ts:
        return None
    try:
        t = datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return (qw.local_now() - t).total_seconds() / 86400.0


_TODO_ACTION = {"surge": "surge", "unparsed_advice": "unparsed", "unparsed_force": "segments", "zero": "settings",
                "over_max": "settings", "range_missing": "settings", "bad_range": "settings", "no_ipv4": "settings",
                "error": "settings"}


def _state(s, range_missing, ref, ls, lr, overdue, deferred, pc=None) -> str:
    """6.1 一行狀態的固定用語（三層分離：正常／過期／失敗／只收到一半／沒收到／待設定）；關著＝已停用。
    W-B122-BE (5)：下次開跑已被擋（pc["ok"] 是 False）不可回「正常」——預檢本身算不出來（阻擋項 kind=error）
    回「失敗」；其餘（暴增待確認、排除段清單待確認、0 個／超上限、手動範圍不能跑）回「待設定」＝要人先處理設定或確認
    才會跑。切手動時保留的暴增不擋手動範圍（pc ok 不變），不在此列。"""
    if not s["enabled"]:
        return "已停用"
    if range_missing:
        return "待設定"
    if ref and ref.get("kind") != "deferred":
        return "失敗"
    if pc is not None and pc.get("ok") is False:
        return "失敗" if any((b or {}).get("kind") == "error" for b in pc.get("blockers") or []) else "待設定"
    if lr and lr.get("status") == "stopped" and not deferred:
        return "只收到一半"
    if ls is None:
        return "沒收到"
    if overdue:
        return "過期"
    return "正常"


def _raw_blocker(b) -> bool:
    """阻擋項的文字裡有沒有例外原文：預檢出錯、範圍格式錯、保留的暴增算不出數字。"""
    b = b or {}
    return b.get("kind") in ("error", "bad_range") or bool(b.get("hold") and b.get("count") is None)


def scrub_status(out: dict) -> dict:
    """非管理員看的 status()：例外原文換固定句；系統自己組的句子（沒動靜收尾、延後、暴增等阻擋項）照給。回新的 dict。"""
    import raw_mask

    out = dict(out)
    raw_texts: set = set()

    def blockers(items):
        res = []
        for b in items:
            if _raw_blocker(b):
                raw_texts.add(b.get("text"))
                b = {**b, "text": raw_mask.hide_value(b.get("text"))}
            res.append(b)
        return res

    if out.get("pre_check"):
        out["pre_check"] = {**out["pre_check"], "blockers": blockers(out["pre_check"].get("blockers") or [])}
    def refusal(ref):
        """拒跑紀錄（現在這一筆、已結案那一筆同一套）：回（遮過的紀錄, 原文原因, 給看的原因）。"""
        raw = ref.get("reason")
        stored = ref.get("blockers")
        # 由阻擋項組成的原因：裡面沒有帶例外的那幾種就是系統自己的話
        safe = bool(stored or ref.get("confirmed")) and not any(_raw_blocker(b) for b in stored or [])
        public = raw if safe else raw_mask.hide_value(raw)
        return {**ref, "reason": public, "blockers": blockers(stored) if stored else stored}, raw, public

    if out.get("last_refusal_resolved"):
        out["last_refusal_resolved"] = refusal(out["last_refusal_resolved"])[0]
    ref = out.get("last_refusal")
    raw_reason = public_reason = None
    if ref:
        out["last_refusal"], raw_reason, public_reason = refusal(ref)
    lr = out.get("last_run")
    if lr and lr.get("error"):
        same = raw_reason is not None and lr["error"] == raw_reason
        out["last_run"] = {**lr, "error": public_reason if same else raw_mask.hide_value(lr["error"])}
    if (out.get("auto") or {}).get("error"):
        out["auto"] = {**out["auto"], "error": raw_mask.hide_value(out["auto"]["error"])}
    todo = []
    for t in out.get("todo") or []:
        if t.get("kind") == "last_refused" and ref:
            t = {**t, "text": f"上次沒跑（{ref.get('at') or '時間未記錄'}）：{str(public_reason or '')[:200]}"}
        elif t.get("text") in raw_texts:
            t = {**t, "text": raw_mask.hide_value(t["text"])}
        todo.append(t)
    out["todo"] = todo
    return out


def status(conn, preview_auto: bool = False, envs: str | None = None, advice_managed: bool | None = None) -> dict:
    """每週設定＋狀態。U96-R1 P1：來源是「手動」時不算自動範圍（auto＝None），
    除非明確要預覽（preview_auto）——自動範圍要查存活掃描整張表，每次讀設定都算太慢。
    W-U96b：envs／advice_managed 有給＝用「還沒存的值」試算（R8：envs 是 None＝用已存，"" ＝全部環境）；
    pre_check 永遠只看已存設定，試算的暴增另給 preview_surge。"""
    import quiet_window as qw

    s = settings(conn)
    override = envs is not None or advice_managed is not None
    auto = None
    saved_ar = None
    preview_surge = None
    n6 = nbad = 0
    if _is_auto(s) or (preview_auto and not override):
        try:
            saved_ar = auto_range(conn, s["auto_envs"])
            auto = {k: v for k, v in saved_ar.items() if k not in ("ips", "lists", "envs_of")}
        except Exception as exc:  # noqa: BLE001 - 讀設定頁不可以因此 500；錯誤原文放進回應（看得到）
            auto = {"count": 0, "error": f"{type(exc).__name__}: {exc}"}
    if override:
        try:
            p_envs = _envs(envs) if envs is not None else s["auto_envs"]
            p_adv = bool(advice_managed) if advice_managed is not None else s["advice_managed"]
            par = auto_range(conn, p_envs, p_adv, count_managed=True)     # 試算：連「其中已納管」一起算
            auto = {k: v for k, v in par.items() if k not in ("ips", "lists", "envs_of")}
            preview_surge = surge_info(conn, par["count"], s) if par["count"] > 0 else None
        except Exception as exc:  # noqa: BLE001 - 試算失敗：錯誤原文給畫面
            auto = {"count": 0, "error": f"{type(exc).__name__}: {exc}"}
    if _is_auto(s):
        n = saved_ar["count"] if saved_ar is not None else 0
    else:
        try:
            ips, n6, nbad = manual_ips(s["targets"]) if s["targets"] else ([], 0, 0)
            n = len(ips)
        except ValueError:
            n = 0
    nxt = next_run(conn)
    try:
        if _is_auto(s) and saved_ar is None:
            pc = {"ok": False, "blockers": [{"kind": "error", "text": f"算自動範圍時出錯：{(auto or {}).get('error')}"}]}
        else:
            pc = pre_check(conn, s, saved_ar, nxt)
    except Exception as exc:  # noqa: BLE001 - 預檢算不出來：當成有阻擋項（看得到），不當成沒事
        pc = {"ok": False, "blockers": [{"kind": "error", "text": f"預檢出錯（{type(exc).__name__}: {exc}）"}]}
    hold = _get_json(conn, HOLD_KEY)
    if hold and not any(b.get("kind") == "surge" for b in pc["blockers"]):
        # F1：切手動時保留的暴增——手動照跑（不影響到點），但列成「要你處理」，確認了才能切回自動
        # （ok 不變：到點會不會被擋只看已存設定；保留的暴增不擋手動範圍）
        pc = {"ok": pc["ok"], "blockers": pc["blockers"] + [_hold_blocker(conn, s, hold)]}
    ref = _refusal(conn)
    deferred = qw.pending_is(conn, ENTRY)
    ls = last_success(conn)
    lr = last_run(conn)
    age = _age_days(ls.get("finished_at") or ls.get("started_at")) if ls else None
    overdue = bool(s["enabled"] and _has_range(s) and (
        (ls is not None and age is not None and age > s["overdue_days"]) or (ls is None and lr is not None)))
    try:
        in_market = slot_in_market(conn, s["weekday"], s["time"])
    except Exception:  # noqa: BLE001 - 判不出來就標出來（fail-closed）
        in_market = True
    inflight = _get_json(conn, "dispatch_weekly_inflight")
    # 決策 WEEKLY-RANGE1（使用者 2026-10-20）：開著卻沒有範圍 → 畫面亮紅提醒就好，**不讓系統自己猜範圍**
    range_missing = bool(s["enabled"] and n == 0)
    todo = []
    if s["enabled"]:
        for b in pc["blockers"]:
            todo.append({"kind": b["kind"], "text": b["text"], "action": _TODO_ACTION.get(b["kind"], "settings")})
        # 上一次沒跑（一般拒跑、開跑後失敗）：現在還有預檢阻擋項時由那些項目代表（同一件事不列兩次），延後不算要你處理
        if ref and ref.get("kind") in ("refused", "failed") and not pc["blockers"]:
            todo.append({"kind": "last_refused", "action": "log",
                         "text": f"上次沒跑（{ref.get('at') or '時間未記錄'}）：{str(ref.get('reason') or '')[:200]}"})
        if overdue:
            when = (ls or {}).get("finished_at") or (ls or {}).get("started_at")
            todo.append({"kind": "overdue", "action": "log",
                         "text": (f"每週收集超過 {s['overdue_days']} 天沒有跑完（最近一次跑完：{when}）" if ls
                                  else "每週收集還沒有真正跑完過一次")})
        if in_market:
            todo.append({"kind": "in_market", "action": "settings",
                         "text": f"每週時間 {WEEKDAY_LABEL[s['weekday']]} {s['time']} 落在平日盤中，到點一定延後"})
    elif hold:
        # 關著也要給確認按鈕：不然保留的暴增確認不掉、永遠切不回自動（F1：不可卡死）
        hb = next(b for b in pc["blockers"] if b.get("kind") == "surge")
        todo.append({"kind": "surge", "text": hb["text"], "action": "surge"})
    ack = _get_json(conn, "dispatch_weekly_unparsed_ack")
    return {**s, "weekday_label": WEEKDAY_LABEL[s["weekday"]], "target_count": n,
            "range_missing": range_missing,
            "next_run": nxt, "last_run": lr,
            # U96：範圍來源、自動範圍目前算出幾個（含組成）、暴增煞車基準、上次拒跑原因、可挑的環境
            "auto": auto, "auto_count": auto["count"] if auto is not None else None,
            "auto_baseline": _baseline(conn), "last_refusal": ref,
            "env_choices": env_choices(conn) if auto is not None else None,
            # U96-R1：手動範圍裡的 IPv6 每週排程會略過（不讓整週拒跑），畫面提示略過幾項
            "ipv6_skipped": n6, "bad_skipped": nbad,
            "ipv6_note": _skip_note(n6, nbad),
            # W-U96b
            "pre_check": pc, "preview_surge": preview_surge, "preview": override,
            "deferred": deferred, "last_success": ls, "overdue": overdue,
            "state": _state(s, range_missing, ref, ls, lr, overdue, deferred, pc), "todo": todo,
            "time_in_market": in_market,
            "inflight": ({k: v for k, v in inflight.items() if k != "ips"} if inflight else None),
            "auto_baseline_at": _get(conn, "dispatch_weekly_auto_baseline_at") or None,
            "baseline_has_snapshot": bool(_get(conn, "dispatch_weekly_auto_baseline_ips")),
            "unparsed_ack": ({k: v for k, v in ack.items() if k != "items"} if ack else None),
            "last_refusal_resolved": _get_json(conn, "dispatch_weekly_last_refusal_resolved"),
            "surge_hold": hold,
            "effective_pace": _pace(conn, s), "pace_clamped": _pace_clamped(conn, s),
            "num_defaults": {f: NUM_SETTINGS[k][0] for f, k in _NUM_FIELD.items()},
            "num_range": {f: [NUM_SETTINGS[k][1], NUM_SETTINGS[k][2]] for f, k in _NUM_FIELD.items()}}


# ---------------------------------------------------------------- 下鑽（R5：只給管理員，呼叫端擋＋留稽核）
DETAIL_KINDS = {"sent": "送出", "responded": "曾回應", "never_probed": "從沒探過", "env_filtered": "環境不符",
                "force": "強制排除段", "advice": "資安建議排除段", "advice_managed": "建議排除段內已納管",
                "advice_managed_back": "已放回已納管",
                "dead": "一直不通略過", "unparsed": "解析不出的排除段", "ipv6_segments": "IPv6 段",
                "surge_added": "比基準多出來", "surge_removed": "比基準少掉", "find": "找位址"}


def detail(conn, kind: str, envs: str | None = None, advice_managed: bool | None = None,
           ip: str | None = None) -> dict:
    """漏斗某一類的清單（下鑽用）。envs／advice_managed 同 status 的試算語意；暴增差異（surge_added／removed）
    一律用已存設定比基準快照（R6：沒有快照就照實說，不硬湊）。find＝這個位址落在哪一類。"""
    import collect_dispatch as cd

    if kind not in DETAIL_KINDS:
        raise ValueError(f"不認得的類別：{kind}")
    s = settings(conn)
    if kind in ("surge_added", "surge_removed"):
        base = _baseline_ips(conn)
        if base is None:
            return {"kind": kind, "label": DETAIL_KINDS[kind], "available": False, "total": 0, "items": [],
                    "note": "上次沒有清單可比"}
        ar = auto_range(conn, s["auto_envs"], with_lists=True)
        cur, old = set(ar["ips"]), set(base)
        pick = sorted((cur - old) if kind == "surge_added" else (old - cur), key=cd._ip_sort_key)
        items = [{"ip": x, "envs": "、".join(ar["envs_of"].get(x, [])), "why": DETAIL_KINDS[kind]} for x in pick]
        return {"kind": kind, "label": DETAIL_KINDS[kind], "available": True, "total": len(items), "items": items,
                "baseline_at": _get(conn, "dispatch_weekly_auto_baseline_at") or None}
    p_envs = _envs(envs) if envs is not None else s["auto_envs"]
    p_adv = bool(advice_managed) if advice_managed is not None else s["advice_managed"]
    ar = auto_range(conn, p_envs, p_adv, with_lists=True)
    if kind == "unparsed":
        rows = ar["excluded_unparsed"]["rows"]
        items = [{"ip": "", "envs": r["location"], "text": r["text"], "seg_id": r["seg_id"], "purpose": r["purpose"],
                  "why": "強制排除（不能確認放行）" if r["kind"] == "force" else "建議排除"} for r in rows]
        return {"kind": kind, "label": DETAIL_KINDS[kind], "available": True, "total": len(items), "items": items,
                "fingerprint": ar["excluded_unparsed"]["fingerprint"]}
    if kind == "ipv6_segments":
        items = [{"ip": "", "envs": "", "text": t, "why": "每週只收 IPv4，不影響"} for t in ar["ipv6_segments"]]
        return {"kind": kind, "label": DETAIL_KINDS[kind], "available": True, "total": len(items), "items": items}
    if kind == "find":
        q = (ip or "").strip()
        hits = [{"kind": k, "label": DETAIL_KINDS[k], "why": why}
                for k in ("sent", "responded", "never_probed", "env_filtered", "force", "advice", "advice_managed",
                          "dead")
                for x, why in ar["lists"][k] if x == q]
        return {"kind": kind, "ip": q, "registered": q in ar["envs_of"], "hits": hits}
    items = [{"ip": x, "envs": "、".join(ar["envs_of"].get(x, [])), "why": why} for x, why in ar["lists"][kind]]
    return {"kind": kind, "label": DETAIL_KINDS[kind], "available": True, "total": len(items), "items": items}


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
    """排程器每分鐘呼叫。先看上一輪跑完沒（settle）；到點就在背景開跑一次；已有一輪在跑就等下一分鐘。
    回 True＝這次有開跑。"""
    from db import set_setting

    import quiet_window as qw

    now = now or qw.local_now()          # 全站台北時鐘
    try:
        import collect_dispatch

        collect_dispatch.finalize_stalled(conn)     # 太久沒動靜的那一輪先收尾（只改紀錄、不連線），下面 settle 才看得到
    except Exception as exc:  # noqa: BLE001 - 收尾判斷出錯不可擋到開跑；留後端日誌
        _log.error("每週整片收集：判斷有沒有卡住時出錯（%s: %s）", type(exc).__name__, exc)
    try:
        settle(conn)
    except Exception as exc:  # noqa: BLE001 - 收尾判斷出錯不可擋到開跑；留後端日誌（error 等級）
        _log.error("每週整片收集：判斷上一輪跑完沒時出錯（%s: %s）", type(exc).__name__, exc)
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
        after_id = _max_run_id(conn)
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
                                plan.get("count"), s["source"], run_row=False, kind="deferred")
                return False
            _record_refusal(conn, now, f"這週開跑失敗：{exc}", plan.get("count"), s["source"])
            return False
    if why is not None:
        # U96（6-3b）：拒跑不可以安靜略過——記原因、寫一筆失敗的收集紀錄
        _record_refusal(conn, now, why, plan.get("count"), s["source"], kind=plan.get("kind"),
                        blockers=plan.get("blockers"))
        qw.pending_finish(conn, "dispatch_weekly_tick", True, detail=f"未執行：{why}")
        return False
    state["started"] = True
    # R4：開跑≠跑完。基準更新與拒跑結案等 settle 看到這一輪 status=ok 才做
    _set_inflight(conn, now, plan, s, after_id)
    qw.pending_finish(conn, "dispatch_weekly_tick", True, detail="已依排程開跑")
    return True


def run_catchup(conn) -> bool:
    """窗外補跑（由 scan_service 的補跑 tick 呼叫）：本週這一天還沒跑過、設定有範圍且仍啟用才開跑，並記『今天跑過了』。"""
    from db import set_setting

    import collect_dispatch

    import quiet_window as qw

    s = settings(conn)
    now = qw.local_now()
    # W-B122-BE (4)：「另一輪還在跑」要先看，再看「已停用／沒有範圍」——正點那一輪若其實還在跑（盤中暫停標記
    # 打下去時還有連線在收尾、最後以 ok 結束），先清掉進行中會讓 settle 認不到它：不結案拒跑、不更新基準，
    # 6.1 一直顯示上次拒跑。還在跑就回 pending，下一次補跑 tick 再看（那時 settle 已處理完那一輪）。
    if _run_in_progress(conn):
        if qw.current() is not None:      # 以前寫成一行，沒有 Run 脈絡時 None.paused 會炸
            qw.current().paused = True
        return None                       # 另一輪還在跑：回 pending，不算失敗
    if not s["enabled"] or not _has_range(s):
        # W-AGY-WK：補跑到此結束，正點那一輪（盤中暫停）不再等——清掉進行中，免得待補跑清掉後 settle 記成「失敗」
        set_setting(conn, "dispatch_weekly_inflight", "")
        return True                       # 已關閉或沒有範圍：沒有東西要補，視為完成
    if s["last_at"] and s["last_at"][:10] == now.strftime("%Y-%m-%d") and not qw.pending_is(conn, "dispatch_weekly_tick"):
        return True
    set_setting(conn, "dispatch_weekly_last_at", now.strftime("%Y-%m-%d %H:%M:%S"))
    why, plan = _safe_plan(conn, s, next_run(conn, now))
    if why is not None:
        # W-AGY-WK：先清進行中——不然下一分鐘 settle 會把剛寫好的暴增／清單阻擋紀錄蓋成泛稱的「失敗」
        set_setting(conn, "dispatch_weekly_inflight", "")
        _record_refusal(conn, now, why, plan.get("count"), s["source"], kind=plan.get("kind"),
                        blockers=plan.get("blockers"))
        return True                       # 拒跑已留紀錄：沒有東西要補（不要一直重試）
    # 同步跑完（補跑在背景執行緒裡）：真的收完才算完成；中途又進窗 → run_dispatch 內的 checkpoint 會把 Run 標 paused，回 pending
    out = collect_dispatch.run_dispatch(conn, plan["targets"], triggered_by="(每週排程補跑)", full=True,
                                        trigger=TRIGGER,
                                        **({"targets_label": plan["label"]} if plan.get("label") else {}),
                                        **plan["kw"])
    # R3 L-3／R4／R5：補跑真的跑完（沒被盤中守門擋下 refused、沒被盤中暫停或手動停止：stopped_after 是 None）
    # 才結案拒跑、更新基準（W-U96b R4：跑完才做）；沒跑完照留
    stopped = isinstance(out, dict) and (bool(out.get("refused")) or out.get("stopped_after") is not None)
    done = not stopped and not (qw.current() is not None and qw.current().paused)
    if done:
        _finish_success(conn, {"at": now.strftime("%Y-%m-%d %H:%M:%S"), "count": plan.get("count"),
                               "source": s["source"], "ips": "\n".join(plan.get("ips") or [])})
    return out
