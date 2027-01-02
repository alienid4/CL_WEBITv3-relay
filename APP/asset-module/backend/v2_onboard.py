"""6.1 納管作業（2.x 第三批）的唯讀彙整：新設備上線（逐台 5 步）、納管進度（覆蓋率對目標）。

只讀不寫，不碰納管／收集邏輯（onboard_engine、win_onboard、collect_dispatch 一律不動）：
· 新設備上線＝device_lifecycle.compute（舊 4-10 同一份）的前 4 步＋上線前檢查表（golive_check）是否已通過。
  藍圖第 5 步是「上線檢查」，所以第 5 步看 golive，不看 lifecycle 的「收集正常」。
· 納管進度＝2.1 主機查詢同一份 v2_hosts.machines（「已納管」與 2.1 頁籤同一個數字），依作業系統大類分；
  分母＝運作中（偵測狀態，existence 計入台數）的伺服器作業系統主機。目標百分比在系統設定 onboard_target_pct（預設 80）。
· 連線涵蓋率＝observed_deps.coverage（連線推論頁同一支），依作業系統大類分。
"""
from __future__ import annotations

import datetime as _dt
import sqlite3
from typing import Any

#: 可以納管的作業系統大類（網路設備、儲存、虛擬化平台、管理介面各有自己的收集方式，不算進納管覆蓋率）
SERVER_FAMILIES = ("Linux", "Windows", "AIX", "IBM i")
STEPS = [("registered", "CIA 登記"), ("racked", "上架"), ("scanned", "網路偵測"), ("onboarded", "納管"), ("golive", "上線檢查")]
DEFAULT_TARGET = 80.0
NEW_DAYS = 90


def target_pct(conn: sqlite3.Connection) -> float:
    import db
    try:
        v = float(db.get_setting(conn, "onboard_target_pct", str(DEFAULT_TARGET)) or DEFAULT_TARGET)
    except (TypeError, ValueError):     # 設定值不是數字：用預設，畫面會寫出目前用的值
        v = DEFAULT_TARGET
    return v if 0 < v <= 100 else DEFAULT_TARGET


def gap_to_target(online: int, onboarded: int, tgt: float) -> int:
    """還差幾台才達到目標覆蓋率（≥ 目標）。小數目標最後才向上取整（Codex 1013：50.1% × 2 台＝1.002 → 要 2 台）。
    用 Decimal 算，避免 0.1 這類浮點誤差把剛好整除的情況多算一台。"""
    from decimal import Decimal, ROUND_CEILING
    need = (Decimal(online) * Decimal(str(tgt)) / Decimal(100)).to_integral_value(rounding=ROUND_CEILING)
    return max(0, int(need) - onboarded)


def _golive(conn) -> dict[str, str]:
    try:
        return {r["asset_serial"]: r["status"] for r in conn.execute("SELECT asset_serial, status FROM golive_check")}
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return {}


def new_devices(conn: sqlite3.Connection, now: _dt.datetime | None = None) -> dict[str, Any]:
    """逐台 5 步（CIA 登記 → 上架 → 網路偵測 → 納管 → 上線檢查）。退役／報廢／豁免不列。
    is_new＝登記或第一次被掃到在 NEW_DAYS 天內。"""
    import device_lifecycle

    now = now or _dt.datetime.now()
    lc = device_lifecycle.compute(conn, now)
    gl = _golive(conn)
    exits = {k for k, _ in device_lifecycle.EXITS}
    cut = (now - _dt.timedelta(days=NEW_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for r in lc["rows"]:
        if r["stage"] in exits:
            continue
        # Codex 1049：上線檢查看「同一台」（machine_key）——同機任何一筆登記的檢查通過就算這台通過，
        # 不只看代表序號（跟「已通過」清單同一個口徑）；沒有通過的才看代表序號的狀態
        sts = [gl.get(s) for s in (r.get("serials") or [r["serial"]])]
        g = "passed" if "passed" in sts else gl.get(r["serial"]) or next((x for x in sts if x), None)
        steps = {k: bool(r["done"].get(k)) for k, _ in STEPS[:4]}
        steps["golive"] = g == "passed"
        first = min([x for x in (r.get("registered_at"), r.get("first_scan_at")) if x] or [""]) or None
        nxt = next((k for k, _ in STEPS if not steps[k]), None)
        rows.append({"key": r["key"], "serial": r["serial"], "hostname": r["hostname"], "ip": r["ip"], "is_vm": r["is_vm"],
                     "room": r["room"], "systems": r["systems"], "unit": r["unit"], "steps": steps,
                     "golive_status": g or "", "steps_done": sum(steps.values()), "next": nxt,
                     "next_label": dict(STEPS).get(nxt, "五步都完成"), "first_seen": first,
                     "is_new": bool(first and first >= cut), "stuck_days": r.get("stuck_days")})
    counts = {k: sum(1 for x in rows if x["next"] == k) for k, _ in STEPS}
    counts["done"] = sum(1 for x in rows if x["next"] is None)
    return {"steps": [{"key": k, "label": v} for k, v in STEPS], "new_days": NEW_DAYS, "rows": rows,
            "total": len(rows), "new_total": sum(1 for x in rows if x["is_new"]), "counts": counts}


def _by_family(ms: list[dict]) -> dict[str, dict]:
    """依作業系統大類分組（progress 與 rows_by_family 共用同一份分法，格子數字與清單不會各算各的）。"""
    fam: dict[str, dict] = {}
    for r in ms:
        f = (r["badge"] or {}).get("os_class") or "未知"
        b = fam.setdefault(f, {"family": f, "server": f in SERVER_FAMILIES, "all": [], "online": [], "onboarded": [], "online_not_onboarded": []})
        b["all"].append(r["key"])
        on = r["status"]["key"] == "online"
        if on:
            b["online"].append(r["key"])
        if r["onboarded"]:
            b["onboarded"].append(r["key"])
        if on and not r["onboarded"]:
            b["online_not_onboarded"].append(r["key"])
    return fam


def progress(conn: sqlite3.Connection) -> dict[str, Any]:
    """納管覆蓋率（依作業系統大類）＋連線涵蓋率。每格帶下鑽清單（keys），數字＝清單長度。"""
    import observed_deps
    import v2_hosts

    ms = v2_hosts.machines(conn)
    fam = _by_family(ms)

    def pct(a, b):
        return round(a * 100.0 / b, 1) if b else 0.0
    rows = []
    for f in sorted(fam, key=lambda x: (not fam[x]["server"], x)):
        b = fam[f]
        # 已納管但偵測狀態不是運作中的（少見，例如剛納管、存在可信度還沒到）：分子只算運作中的，分子 ≤ 分母
        on_onb = len(b["online"]) - len(b["online_not_onboarded"])
        rows.append({**b, "n_all": len(b["all"]), "n_online": len(b["online"]), "n_onboarded": len(b["onboarded"]),
                     "n_online_onboarded": on_onb, "pct": pct(on_onb, len(b["online"]))})
    srv = [r for r in rows if r["server"]]
    num, den = sum(r["n_online_onboarded"] for r in srv), sum(r["n_online"] for r in srv)
    tgt = target_pct(conn)
    cov = observed_deps.coverage(conn)
    return {"target_pct": tgt, "server_families": list(SERVER_FAMILIES), "rows": rows,
            "server": {"online": den, "onboarded": num, "pct": pct(num, den),
                       "gap_to_target": gap_to_target(den, num, tgt)},
            "onboarded_total": sum(r["n_onboarded"] for r in rows),
            "observed": {"days": cov["days"], "total": cov["total"], "observed_count": cov["observed_count"], "pct": cov["pct"],
                         "by_family": [{"family": x["family"], "total": x["total"], "observed_count": x["observed_count"], "pct": x["pct"],
                                        "missing": x["missing"]} for x in cov["by_family"]],
                         "cumulative_days": cov["cumulative_days"], "month_end_crossed": cov["month_end_crossed"]}}


DRILL_KINDS = {"all": "全部登記", "online": "運作中", "onboarded": "已納管", "online_not_onboarded": "運作中、未納管"}


def drill(conn: sqlite3.Connection, family: str, kind: str) -> dict[str, Any]:
    """納管進度某一格的清單（同一份 progress 計算，列數＝格子數字）。"""
    import v2_hosts

    if kind not in DRILL_KINDS:
        raise ValueError(f"不認得的清單：{kind}")
    row = next((r for r in progress(conn)["rows"] if r["family"] == family), None)
    if row is None:
        raise LookupError(f"沒有這個作業系統大類：{family}")
    keys = set(row[kind])
    ms = [r for r in v2_hosts.machines(conn) if r["key"] in keys]
    return {"family": family, "kind": kind, "label": f"{family} {DRILL_KINDS[kind]}",
            "rows": [_drill_row(r) for r in ms]}


def _drill_row(r: dict) -> dict[str, Any]:
    return {"key": r["key"], "name": r["name"], "ip": r["ip"], "serial": r["serial"], "type": r["type"],
            "status_label": r["status_label"], "onboarded": "是" if r["onboarded"] else "否",
            "last_seen": r["last_seen"], "system": r["system"]}


def rows_by_family(conn: sqlite3.Connection, families: tuple[str, ...] | list[str], kind: str) -> dict[str, list[dict]]:
    """多個作業系統大類的 drill 清單一次算好：整機隊只算一次（drill 逐個大類呼叫時，每次都要把 progress
    與 machines 重算／還原一遍）。每個大類的 rows 跟 drill(conn, 大類, kind)["rows"] 逐欄相同；
    機隊裡一台都沒有的大類給空清單（drill 在那種情況丟 LookupError，呼叫端自己轉成空清單）。
    8.2 組態檢核的「已納管有沒有結果」用（2.120.0，公司測試機載入超過 10 秒）。"""
    import v2_hosts

    if kind not in DRILL_KINDS:
        raise ValueError(f"不認得的清單：{kind}")
    ms = v2_hosts.machines(conn)
    fam = _by_family(ms)
    out: dict[str, list[dict]] = {}
    for f in families:
        keys = set(fam[f][kind]) if f in fam else set()
        out[f] = [_drill_row(r) for r in ms if r["key"] in keys] if keys else []
    return out


# ===== 6.1 待納管的「存活」欄（2.007.13）=====
# 使用者：「本來預設你就要先測過有沒有通；偵測存活應該是我想重新再偵測才會按」。
# 不另外對機器發連線（不多踩 SOC），只整理系統已經有的三種證據，取時間最新的一筆：
#   · 偵測存活（人按的）：alive_check_item；
#   · 網路掃描：scan_history 有這個 IP＝那次掃描看到它活著；這個 IP 所在網段之後又有成功的掃描、卻沒看到它＝不通；
#   · 收集（開始收集）：有開放埠＝那時候是通的。
def _ts(v: Any) -> str:
    return str(v or "")[:19].replace("T", " ")


def _place(conn: sqlite3.Connection, rows: list[dict]) -> dict[str, tuple[str | None, str | None]]:
    """每個位址的 (環境原值, 機房原值)：已登記的資產用它登記的，沒登記的看它落在網段配置表哪一段（取最小的那一段）。
    兩個值各自找（資產只登記了環境、沒登記機房，機房還是可以看網段）。找不到就是 None。"""
    import ipaddress

    ips = sorted({r["ip"] for r in rows if r.get("ip")})
    if not ips:
        return {}
    segs: list[tuple[int, int, str | None, str | None]] = []
    try:
        for s in conn.execute("SELECT net_start, net_end, environment, location FROM network_segment "
                              "WHERE net_start IS NOT NULL AND net_end IS NOT NULL"):
            segs.append((int(s[0]), int(s[1]), (s[2] or "").strip() or None, (s[3] or "").strip() or None))
    except sqlite3.OperationalError:     # 還沒匯網段配置表：沒有網段這項依據，不是錯
        pass
    segs.sort(key=lambda x: x[1] - x[0])     # 小段優先（/24 比 /16 準）
    asset: dict[str, tuple[str | None, str | None]] = {}
    for i in range(0, len(ips), 400):
        part = ips[i:i + 400]
        ph = ",".join("?" * len(part))
        for ip, env, loc in conn.execute(
                f"SELECT ip, environment, physical_location FROM hardware WHERE ip IN ({ph}) ORDER BY rowid", part):
            e0, l0 = asset.get(ip, (None, None))
            asset[ip] = (e0 or (env or "").strip() or None, l0 or (loc or "").strip() or None)
    out: dict[str, tuple[str | None, str | None]] = {}
    for ip in ips:
        env, loc = asset.get(ip, (None, None))
        if not (env and loc):
            try:
                n = int(ipaddress.IPv4Address(ip))
            except ValueError:
                n = None
            if n is not None:
                # 環境與機房各自取「第一個有填的最小段」：小段沒填環境就往上一層找，不因為小段缺一個值就兩個都放棄
                for a, b, e, l in segs:
                    if a <= n <= b:
                        env = env or e
                        loc = loc or l
                        if env and loc:
                            break
        out[ip] = (env, loc)
    return out


def environment_map(conn: sqlite3.Connection, rows: list[dict], place: dict | None = None) -> dict[str, str]:
    """待納管每個位址的環境別（2.007.48，使用者：「環境可選 正式 測試」）。分組走 manage_state.group_environment
    （environment_groups.json，UAT／DEV／OA 併進測試）——跟全站同一把尺；找不到＝「未分類」。"""
    import manage_state

    return {ip: (manage_state.group_environment(env) if env else "未分類") for ip, (env, _loc) in (place if place is not None else _place(conn, rows)).items()}


def room_map(conn: sqlite3.Connection, rows: list[dict], place: dict | None = None) -> dict[str, str]:
    """待納管每個位址的機房（板橋／敦南…，2.007.48，使用者：「想辦法找出機房位置」）：跟機櫃、系統地圖同一個機房寫法
    （blast_radius.map_room，去掉 01_ 編號、分公司併成一個）；找不到＝「未知」。"""
    import blast_radius

    return {ip: (blast_radius.map_room(loc) if loc else "未知") for ip, (_env, loc) in (place if place is not None else _place(conn, rows)).items()}


def alive_map(conn: sqlite3.Connection, rows: list[dict]) -> dict[str, dict]:
    import ipaddress

    ips = sorted({r["ip"] for r in rows if r.get("ip")})
    if not ips:
        return {}
    out: dict[str, dict] = {}

    def put(ip: str, state: str, at: str, by: str) -> None:
        if at and (ip not in out or at > out[ip]["at"]):
            out[ip] = {"state": state, "at": at, "by": by}

    for r in rows:   # 收集時有開放埠＝那時候通
        if r.get("ip") and r.get("open_ports"):
            put(r["ip"], "通", _ts(r.get("collected_at")), "收集")
    seen: dict[str, str] = {}
    for i in range(0, len(ips), 500):
        part = ips[i:i + 500]
        ph = ",".join("?" * len(part))
        try:
            # Codex 1051：只有掃到（scan_ok=1）才是「通」的證據；scan_ok=0 的失敗紀錄不可投影成通（舊資料沒填 scan_ok 的當成功，相容）
            for ip, t in conn.execute(f"SELECT ip, MAX(scan_time) FROM scan_history WHERE ip IN ({ph}) "
                                      f"AND COALESCE(scan_ok, 1) = 1 GROUP BY ip", part):
                seen[ip] = _ts(t)
                put(ip, "通", _ts(t), "網路掃描")
        except sqlite3.OperationalError:    # 沒有掃描紀錄表（新裝機）：沒有這項證據，不是錯；偵測存活照樣看
            pass
        try:
            for x in conn.execute(
                    f"SELECT ip, result, r.finished_at, r.started_at FROM alive_check_item i JOIN alive_check_run r ON r.id = i.run_id "
                    f"WHERE ip IN ({ph}) AND COALESCE(i.verdict, '') NOT LIKE '沿用%'", part):
                # Codex 1053：5 分鐘內「沿用」的列不是新的探測——它的報告時間是重送當下，拿來比會蓋過中間較新的掃描證據；
                # 原本那次探測自己有一份報告（原探測時間），以那份為準
                st = {"alive": "通", "no_response": "不通"}.get(x[1], "無法判斷")
                put(x[0], st, _ts(x[2] or x[3]), "偵測存活")
        except sqlite3.OperationalError:    # 還沒人按過偵測存活：表不存在，沒有這項證據
            pass
    # 網段之後有成功掃描卻沒看到＝不通
    cov = []
    try:
        for c, t in conn.execute("SELECT cidr, MAX(scan_time) FROM scan_coverage WHERE ok = 1 GROUP BY cidr"):
            try:
                cov.append((ipaddress.ip_network(c, strict=False), _ts(t)))
            except ValueError:   # 這一段網段格式壞：只略過這一段，不影響其他網段
                continue
    except sqlite3.OperationalError:   # 沒有涵蓋紀錄表：不推論「不通」
        pass
    import net_cover

    cov_idx = net_cover.CoverIndex(cov)     # W-U118：逐段比對改查表，結果相同（約 443 段 × 2～3 千個位址）
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        last = cov_idx.best(a) or ""
        if last and last > seen.get(ip, ""):
            put(ip, "不通", last, "網路掃描")
    return out


#: 6.1 待納管畫面用到的欄位（2.006.8，找碴 C8：/api/collect/dispatch/latest 一次 4.4 MB，畫面只用其中幾欄）
PENDING_FIELDS = ("ip", "hostname", "asset_name", "asset_serial", "tab", "status", "collected_at", "open_ports", "message", "win",
                  # 2.058.6（批 23，V17）：批次試密碼／預檢能不能勾，照舊頁 canProbe 判（同一份結果的欄位，只讀）
                  "route", "guide", "mainframe_onboardable",
                  # U113：儲存／網路設備列的類別與廠牌（沿用 summarize／_attach_vendor 算好的，不重判）
                  "not_onboardable_kind", "vendor")
#: U95（2.117.0）：待納管多一類「OCP 收集」——OpenShift 節點不納管、不 SSH 寫入、不建帳號，只經叢集 API 唯讀盤點。
#: 判定＝onboard_eligibility.OcpIndex.ip_ocp（帶人工指定；跟 2.1 主機清單「OCP 節點」標籤、批次自動納管排除同一支）。
import collect_dispatch as _cd  # noqa: E402  （U95-R1 小-2：跟收集分派共用同一個 OCP 頁簽常數，不各寫一份）

PENDING_OCP_TAB = _cd.TAB_OCP
PENDING_OCP_LABEL = "OCP 收集"
#: U113（使用者 12-16：「以前不只有 SSH、WinRM，還有 AIX、Storage，AS400 跟 AIX 放在一起，另外還有網路設備。
#: 這樣我才好分類哪些可以一起納管」）：收集分派本來就分好的這三個頁簽（大型主機、儲存設備、網路設備）也列出來，
#: 跟 OCP 一樣是「另一份清單」——各自一顆數字、不算進待納管總數（counts.pending）。
#: ESXi（天條：VMware 不出現在納管頁）、其他另有方式、只能匯入、空位址不列。
#: W-U136：疑似設備・待確認（作業系統只有虛擬平台泛稱類型）也是另一份清單——不算進待納管總數、不給勾、沒有納管鈕。
PENDING_EXTRA_TABS = (_cd.TAB_MAINFRAME, _cd.TAB_STORAGE, _cd.TAB_NETWORK, _cd.TAB_SUSPECT)
#: 畫面上的名稱（收集分派的 TAB_LABEL 大型主機那顆太長，這裡用短名；其餘沿用）
PENDING_EXTRA_LABEL = {_cd.TAB_MAINFRAME: "大型主機", _cd.TAB_STORAGE: _cd.TAB_LABEL[_cd.TAB_STORAGE],
                       _cd.TAB_NETWORK: _cd.TAB_LABEL[_cd.TAB_NETWORK], _cd.TAB_SUSPECT: _cd.TAB_LABEL[_cd.TAB_SUSPECT]}


def ocp_marks(conn: sqlite3.Connection, rows: list[dict], ocpx=None, known: dict[str, str] | None = None) -> dict[str, dict]:
    """這批待納管位址裡哪些是 OpenShift 節點：{ip: {"why": 依據, "cluster": 所屬叢集或 None}}。
    判定＝OcpIndex.ip_ocp（帶人工指定，VMware 天條在裡面最先判）；`known`＝收集分派已經判成 OCP 的位址→依據
    （同一套判定＋連上去讀到 RHCOS／10250 探測，那些不必再判）。
    叢集名＝架構頁（3-7 OCP 叢集明細）同一套分群（arch.ocp_item_clusters，含人工指定叢集）；判不出來（未分群）回 None，
    畫面就連到叢集總表。"""
    import arch
    import onboard_eligibility as oe
    from system_stats import is_retired_row

    if ocpx is None:
        ocpx = oe.OcpIndex.from_conn(conn, with_overrides=True)
    known = known or {}
    hits: dict[str, dict] = {}
    for r in rows:
        ip = r.get("ip")
        if not ip or ip in hits:
            continue
        if ip in known:
            v = (True, known[ip])
        else:
            v = ocpx.ip_ocp(ip)
        if not (v and v[0]):
            continue
        regs = ocpx.rows_at(ip)
        live = [x for x in regs if not is_retired_row(x)] or regs
        serials = [s for s in dict.fromkeys(oe._field(x, "asset_serial") for x in live) if s]
        sn = r.get("asset_serial") if r.get("asset_serial") in serials else (serials[0] if serials else r.get("asset_serial"))
        hn = r.get("hostname") or next((oe._field(x, "hostname") for x in live if oe._field(x, "hostname")), None)
        hits[ip] = {"why": v[1], "item": {"asset_serial": sn, "hostname": hn, "dup_serials": serials}}
    items = [h["item"] for h in hits.values() if h["item"]["asset_serial"]]
    clusters = arch.ocp_item_clusters(conn, items) if items else {}
    out: dict[str, dict] = {}
    for ip, h in hits.items():
        c = clusters.get(h["item"]["asset_serial"])
        out[ip] = {"why": h["why"], "cluster": None if not c or c == "未分群" else c}
    return out


def vmware_pending_ips(conn: sqlite3.Connection, results: list[dict]) -> set[str]:
    """U113-F1（天條：VMware 不出現在納管頁）：收集分派結果裡哪些位址是 VMware 平台本身（ESXi／vCenter），6.1 一律不列。
    人工把 ESXi 搬到儲存／網路／大型主機後，收集分派的頁簽會跟著搬，但它還是 VMware——所以這裡不看頁簽，看三件事：
      1. 收集分派判的類別 not_onboardable_kind == "esxi"；
      2. 指路 guide.kind == "esxi"；
      3. 這個位址的**全部**登記（含退役）任何一筆依全站共用的 onboard_eligibility.is_vmware_platform
         （os_class 大類＝虛擬化平台）判成 VMware——跟收集端 collect_dispatch._vmware_history 同口徑：
         登記列也用它那支 _asset_rows_by_ip（同一套拆多 IP 格、含退役），整批一次查；
      4. （Antigravity 檢核）主機名或位址在 vCenter ESXi 名單（onboard_eligibility.esxi_host_names）裡——
         比對鍵照 row_vmware_signal 那段（_name_keys：大寫＋去網域短名；位址原樣）。名字來源＝收集結果的主機名＋
         該位址每一筆登記的主機名。
    判斷出例外（大類規則讀不到等）＝fail-closed：當成 VMware、不列。
    名單本身取不到：照收集端慣例（collect_dispatch 整輪開頭直接呼叫 esxi_host_names、不包 try）——例外往上丟、
    整頁報錯，不清空清單、也不當成沒有名單放行（沒有 source_record 表＝沒有名單證據，是 esxi_host_names 自己處理的）。
    **不用** row_vmware_signal 的 VMWARE_TEXT 文字比對：它會把型號「VMware Virtual Platform／VMware7,1」的客體 VM 也算進去。
    verify_numbers 的逐頁簽對帳用同一支排除（同一個口徑）。"""
    import collect_dispatch as cdm
    import onboard_eligibility as oe

    out: set[str] = set()
    want: dict[str, str] = {}                      # 正規化位址 → 收集結果原本的 ip
    names: dict[str, set[str]] = {}
    for r in results:
        ip = r.get("ip")
        if not ip:
            continue
        g = r.get("guide") or {}
        if r.get("not_onboardable_kind") == "esxi" or (isinstance(g, dict) and g.get("kind") == "esxi"):
            out.add(ip)
            continue
        k = str(ip).strip()
        want[k] = ip
        names.setdefault(k, set()).update(oe._name_keys(r.get("hostname")) | oe._name_keys(k))
    if not want:
        return out
    esxi_names = set(oe.esxi_host_names(conn))     # 例外不接：整頁報錯（見上）
    regs = cdm._asset_rows_by_ip(conn, list(want))
    for k, ip in want.items():
        keys = set(names.get(k) or ())
        hit = False
        for x in regs.get(k) or []:
            keys |= oe._name_keys(x.get("hostname"))
            for a in cdm.split_ip_cell(x.get("ip")):    # 同一格的其他位址也比（跟 row_vmware_signal 看整格位址同口徑）
                keys |= oe._name_keys(a)
            if hit:
                continue
            try:
                hit = bool(oe.is_vmware_platform(x, conn))
            except Exception:  # noqa: BLE001 - 判不出是不是 VMware＝當成是（天條 fail-closed：寧可不列，不可列出 VMware）
                hit = True
        if hit or (esxi_names and keys & esxi_names):
            out.add(ip)
    return out


#: U112：OS 來源只有這四種（給人看的固定字樣）。優先序＝實測 ＞ DYN（RVTools）＞ CIA，跟 collected_os.measured_map 同一套
OS_SRC_MEASURED, OS_SRC_DYN, OS_SRC_CIA, OS_SRC_NONE = "實測", "DYN", "CIA", "無"
OS_GROUP_NONE = "未登記"
OS_GROUP_LINUX_UNKNOWN = "Linux（版本不明）"
_PLATFORM_CODE = {"linux": "LNX", "windows": "WIN", "aix": "AIX"}


def _os_picks(conn: sqlite3.Connection, rows: list[dict]) -> tuple[dict, dict]:
    """os_marks 與 os_codes 共用的那一份「這一列的 OS 從哪來」（W-U131 從 os_marks 原樣抽出，規則一個字沒改）。
    回 (measured, {ip: (登記列, 實測, CIA 字樣, 徽章, 平台代碼) 或 None})——None＝畫面 OS 欄「未登記」。
    同一個位址出現多列時以最後一列為準（跟原本 os_marks 逐列覆寫的結果相同）。"""
    import collected_os
    import manage_state
    import v2_views
    from system_stats import is_retired_row

    measured = collected_os.measured_map(conn)
    by_serial: dict[str, dict] = {}
    by_ip: dict[str, dict] = {}
    try:
        hw = [dict(r) for r in conn.execute("SELECT * FROM hardware")]
    except sqlite3.OperationalError as exc:     # 只容忍舊庫沒有這張表；鎖住、I/O 錯等往上丟，畫面顯示讀取失敗（不吞成「未登記」）
        if "no such table" not in str(exc):
            raise
        hw = []
    for r in hw:
        if r.get("asset_serial"):
            by_serial[r["asset_serial"]] = r
        live = not is_retired_row(r)
        for ip in manage_state.ips_of(r.get("ip")):
            cur = by_ip.get(ip)
            if cur is None or (live and is_retired_row(cur)):
                by_ip[ip] = r
    picks: dict[str, tuple | None] = {}
    for row in rows:
        ip = row.get("ip")
        reg = by_serial.get(row.get("asset_serial") or "") or by_ip.get(str(ip or "").strip())
        if reg is None:
            picks[ip] = None
            continue
        m = measured.get(reg["asset_serial"])
        cia = str(collected_os.registry_row(reg).get("os") or "").strip()
        badge = v2_views.type_badge(reg)
        if m:
            code = _PLATFORM_CODE.get(m["platform"], badge["code"])
        elif cia:
            code = badge["code"]
        else:
            picks[ip] = None
            continue
        picks[ip] = (reg, m, cia, badge, code)
    return measured, picks


def os_codes(conn: sqlite3.Connection, rows: list[dict]) -> dict[str, str | None]:
    """W-U131：畫面 OS 欄那一份的平台代碼（LNX／WIN／AIX…；OS 欄「未登記」＝None）。只讀、不連線、整批算。
    rows 每列要有 ip，有 asset_serial 就先用它認登記（跟 os_marks 同一個挑法）。"""
    if not rows:
        return {}
    _measured, picks = _os_picks(conn, rows)
    return {ip: (p[4] if p else None) for ip, p in picks.items()}


def os_marks(conn: sqlite3.Connection, rows: list[dict], picks: tuple | None = None) -> dict[str, dict]:
    """U112（使用者 12-16：「把欄位讓出來給 OS…在還沒拿到之前，先預估它的 OS…篩選欄還要能篩選是什麼樣的 OS」）：
    待納管每一列的 OS（os_text）、來源（os_source：實測／DYN／CIA／無）、篩選群組（os_group）。只讀資料庫、不連任何主機。

    全部沿用全站既有的那一份，不另寫規則：
      - 實測與 DYN：collected_os.measured_map（2.1 主機查詢同一支；source=="rvtools" 那筆＝DYN，其餘＝實測）。
        RVTools 只在 CIA 空白或平台家族不同時才蓋過 CIA（_rv_overrides），這條規則原樣沿用。
      - CIA：collected_os.registry_row 的 os（os_cia 有值就用它，Q80）。
      - 顯示字樣與版本：v2_views.type_badge＋os_logo（主機頁標題徽章同一支，例「RHEL 8.10」）。
      - 群組：v2_hosts.os_version_of（2.1 作業系統版本統計同一支）；它的 Linux 不分版本，這裡再照 os_logo 的版本取主版號
        （RHEL 8.10 → RHEL 8），分不出版本的歸「Linux（版本不明）」；完全沒有 OS 的歸「未登記」。
    整批算：登記整表一次查、實測一次算（同請求共用 measured_map 的快取），不逐列查庫。
    picks（W-FIX-U136c 速度）：同一個請求已算好的 _os_picks(conn, rows) 結果；給了就不再整表重算（結果一樣）。"""
    import re

    import collected_os
    import v2_hosts
    import v2_views

    if not rows:
        return {}
    measured, picks = picks if picks is not None else _os_picks(conn, rows)
    out: dict[str, dict] = {}
    for row in rows:
        ip = row.get("ip")
        pick = picks.get(ip)
        if pick is None:
            out[ip] = {"os_text": None, "os_source": OS_SRC_NONE, "os_group": OS_GROUP_NONE}
            continue
        reg, m, cia, badge, code = pick
        if m:
            # U112-F1（獨立審查，D3）：「實測」只認 strong（collected_os 第 161～162 行：畫面「實測」只認 strong）。
            # 收過、但 OS 跟 CIA 原值分不出來（source=collect、strong=False）＝其實還是 CIA 登記的字樣（常是 VMware 客體類型
            # 「…(64-bit)」），標 CIA；RVTools 一律 DYN（它的 strong 本來就是 False，這裡先判 source，永遠不會變成實測）；
            # strong 欄缺／None＝不是實測（fail-closed）。
            if m.get("source") == "rvtools":
                src = OS_SRC_DYN
            elif m.get("strong") is True:
                src = OS_SRC_MEASURED
            else:
                src = OS_SRC_CIA
            raw = collected_os.display_text(m["platform"], m.get("os"))
        else:
            src, raw = OS_SRC_CIA, cia
        lab = v2_views.os_logo(code, raw, reg.get("device_model") or "")[2]
        text = raw if not lab or lab in ("無資料", "Linux", "Windows") or lab == v2_views.TYPE_LABEL.get(code) else lab
        grp, _s, _t = v2_hosts.os_version_of(measured, [reg], badge)
        if grp.startswith("未知"):          # 有 OS 字樣但大類認不出來：歸「其他」（不是「沒有資料」）
            grp = v2_hosts._OSVER_OTHER
        if grp == "Linux" or code in ("LNX", "OCP"):
            mm = re.match(r"^(.*?\S)\s+(\d+)(?:\.\d+)*\s*$", lab or "")
            grp = f"{mm.group(1)} {mm.group(2)}" if mm and mm.group(1) not in ("Linux",) else OS_GROUP_LINUX_UNKNOWN
        out[ip] = {"os_text": text, "os_source": src, "os_group": grp}
    return out


def pending(conn: sqlite3.Connection) -> dict[str, Any]:
    """6.1 待納管：跟舊版「納入管理」同一份 collect_dispatch.latest_run（每個位址最新一次結果），
    只留可處理路線（SSH／WinRM／Agent）且還沒收到資料的列、只回畫面用到的欄位。唯讀。
    U95（2.117.0）：其中判定是 OpenShift 節點的位址改歸「OCP 收集」（tab＝ocp），不算進 SSH／WinRM／Push Agent，
    下一步是「看叢集」、不給納管。
    U95-R1：待納管總數（counts.pending）只算可處理三條路（SSH／WinRM／Push Agent）；OCP 收集是另一份清單（counts.ocp），
    不加進待納管。verify_numbers 用收集分派原始結果另算一次對帳（兩份加起來＝原始列數、各自＝各自按鈕數字）。
    U113：收集分派的大型主機／儲存設備／網路設備三個頁簽（還沒收到資料的）也列，各自一份清單、不算進 counts.pending；
    頁簽、mainframe_onboardable、guide、vendor 全部沿用 summarize／_attach_vendor 的結果，這裡不重判。"""
    import collect_dispatch
    import host_biz

    d = collect_dispatch.latest_run(conn) or {"results": [], "actionable_tabs": [], "tab_label": {}, "merged": None, "run": None}
    act = set(d.get("actionable_tabs") or [])
    # 收集分派已經歸 OCP 頁簽的（登記／人工指定／連上去讀到 RHCOS／10250 探測）也列進來，歸「OCP 收集」——
    # 以前它們從待納管消失、在這頁看不到；現在跟可處理三條路一起列，畫面上 OCP 有幾台一眼看得到。
    in_ocp = {r.get("ip"): (r.get("message") or "") for r in d.get("results") or []
              if r.get("tab") == collect_dispatch.TAB_OCP and r.get("status") != "collected" and r.get("ip")}
    extra = set(PENDING_EXTRA_TABS)
    rows = [{k: r[k] for k in PENDING_FIELDS if k in r} for r in d.get("results") or []
            if (r.get("tab") in act or r.get("tab") == collect_dispatch.TAB_OCP or r.get("tab") in extra)
            and r.get("status") != "collected"]
    vmw = vmware_pending_ips(conn, rows)          # U113-F1：VMware（ESXi／vCenter）不論被搬到哪個頁簽都不列；台數跟著排除後的列走
    # 不適用納管清單要列得出 VMware（不進待納管、不能勾）
    _vm_rows = [r for r in d.get("results") or [] if r.get("status") != "collected" and r.get("ip")
                and (r.get("ip") in vmw or r.get("not_onboardable_kind") == "esxi")]
    rows = [r for r in rows if r.get("ip") not in vmw]
    alive = alive_map(conn, rows)
    place = _place(conn, rows)        # 環境與機房同一次查
    envs = environment_map(conn, rows, place)
    rooms = room_map(conn, rows, place)
    biz = host_biz.scoped_index(conn)             # N19：業務系統與等級（沒登記寫「未登記」）；U109：同一請求跟設備證據共用一份（只讀，of() 給副本）
    # OCP 改歸只看可處理三條路＋OCP 本身（U95 原樣）；U113 新列的三類照收集分派的頁簽，不被改歸
    ocp = ocp_marks(conn, [r for r in rows if r.get("tab") not in extra], known=in_ocp)
    _osp = _os_picks(conn, rows)                  # W-FIX-U136c：OS 欄與下面的自動納管跳過判斷共用一份（改前整表算三次）
    osm = os_marks(conn, rows, picks=_osp)        # U112：OS 欄與 OS 篩選（整批、只讀）
    for r in rows:
        r.update(osm.get(r.get("ip")) or {"os_text": None, "os_source": OS_SRC_NONE, "os_group": OS_GROUP_NONE})
        r["alive"] = alive.get(r.get("ip"))
        r["environment"] = envs.get(r.get("ip"), "未分類")
        r["room"] = rooms.get(r.get("ip"), "未知")
        b = host_biz.of(biz, r.get("ip"))
        r["biz"], r["biz_level"], r["biz_systems"] = b["text"], b["level"], b["systems"]
        m = ocp.get(r.get("ip"))
        if m:
            if r.get("tab") != PENDING_OCP_TAB:
                r["route_tab"] = r.get("tab")    # 收集分派原本歸的路線（SSH／WinRM／Agent；查得到，不顯示）
            r["tab"] = PENDING_OCP_TAB
            r["ocp"] = m
    # U140 W-B（X12／U127；審查 M3）：疑似下線／叢集 VIP／全退役不列——**只套在可處理三條路**（SSH／WinRM／Push Agent，
    # 看最後歸的頁簽，所以改歸 OCP 的不動）；OCP、大型主機、儲存、網路、疑似設備維持原樣。共用 actionable_filter，
    # 開關預設關＝原樣。被排除的列本身放在回傳的 not_actionable_rows（含原因、位址），不是丟掉。
    _three = [r for r in rows if r.get("tab") in act]
    _keep3, _not_act = _cd.apply_actionable_filter(conn, _three)
    if _not_act:
        _kid = {id(r) for r in _keep3}
        rows = [r for r in rows if r.get("tab") not in act or id(r) in _kid]
    # W-FIX-U136 M1：排程／批次自動納管會跳過的（作業系統版本不明／未登記）——同一支 appliance_suspect.auto_os_skip 即時算
    # （只讀、不連線、不寫稽核），寫在那一列讓人看得出「為什麼沒被自動納管」；人工單台納管不受影響。只看 SSH 這條路。
    import appliance_suspect
    _ssh = [r for r in rows if r.get("tab") == _cd.TAB_SSH and r.get("ip")]
    _skip = appliance_suspect.auto_os_skip(conn, [{"ip": r["ip"], "asset_serial": r.get("asset_serial")} for r in _ssh],
                                           os_picks=_osp) if _ssh else {}
    for r in _ssh:
        if r["ip"] in _skip:
            r["auto_skip"] = _skip[r["ip"]]
    # 2027-01-01：只納管 Red Hat／CentOS／Rocky／Debian。SSH／Push Agent 清單裡明確是別種系統的移出待納管與勾選清單；
    # 判不出來的留著、標 os_unknown 讓畫面數得出來（登入後由 os-release 白名單再判）
    import onboard_scope

    special: list[dict] = []
    _keep: list[dict] = []
    for r in rows:
        if r.get("tab") in act and r.get("tab") != _cd.TAB_WINRM:
            scope = onboard_scope.os_scope(r.get("os_text"))
            if scope == onboard_scope.SPECIAL:
                special.append(_special_row(r, onboard_scope.GROUP_LINUX, onboard_scope.special_why(r.get("os_text"))))
                continue
            if scope == onboard_scope.UNKNOWN:
                r["os_unknown"] = True
        _keep.append(r)
    rows = _keep
    _seen = {x["ip"] for x in special}
    for r in rows:
        if r.get("tab") == PENDING_OCP_TAB and r.get("ip") not in _seen:
            _seen.add(r.get("ip"))
            special.append(_special_row(r, onboard_scope.GROUP_OCP,
                                        f"{onboard_scope.SPECIAL_PREFIX}：OpenShift 節點由叢集管理，不建本機帳號"))
    for r in _vm_rows:
        if r["ip"] not in _seen:
            _seen.add(r["ip"])
            special.append(_special_row(r, onboard_scope.GROUP_VMWARE,
                                        f"{onboard_scope.SPECIAL_PREFIX}：VMware 由 vCenter／RVTools 取得資料，不可納管"))
    windows_blocked = onboard_scope.windows_blocked(conn)
    run = d.get("run") or {}
    actionable = list(d.get("actionable_tabs") or [])
    tab_label = dict(d.get("tab_label") or {})
    tab_label[PENDING_OCP_TAB] = PENDING_OCP_LABEL
    tab_label.update(PENDING_EXTRA_LABEL)
    pending_tabs = actionable + [PENDING_OCP_TAB] + list(PENDING_EXTRA_TABS)
    by_tab = {t: sum(1 for r in rows if r.get("tab") == t) for t in pending_tabs}
    counts = {"pending": sum(by_tab[t] for t in actionable), "ocp": by_tab[PENDING_OCP_TAB], "by_tab": by_tab,
              "special": len(special), "os_unknown": sum(1 for r in rows if r.get("os_unknown"))}
    _xtra: dict = {}
    if _not_act:       # 只有開關開著且真的排除了列才多這兩欄；關著時回傳與改前逐欄相同
        counts["not_actionable"] = {"total": len(_not_act),
                                    "by_reason": {k: sum(1 for r in _not_act if r["not_actionable"] == k)
                                                  for k in ("retired", "cluster_vip", "suspect_offline")}}
        _xtra["not_actionable_rows"] = [
            {k: r.get(k) for k in ("ip", "hostname", "asset_name", "asset_serial", "tab", "status", "message",
                                   "not_actionable", "not_actionable_label")} for r in _not_act]
    return {"results": rows, "actionable_tabs": actionable, "counts": counts,
            "special": special, "windows_blocked": windows_blocked,
            # 畫面那排「收集方式」按鈕：可處理三條路＋OCP 收集＋大型主機／儲存／網路設備（0 台也列，位置固定）
            "pending_tabs": pending_tabs, "tab_label": tab_label,
            "merged": d.get("merged"), "run": {"finished_at": run.get("finished_at")} if run else None, **_xtra}


def _special_row(r: dict, group: str, why: str) -> dict:
    return {"ip": r.get("ip"), "group": group, "why": why, "hostname": r.get("hostname") or r.get("asset_name"),
            "asset_serial": r.get("asset_serial"), "os_text": r.get("os_text"), "room": r.get("room"),
            "environment": r.get("environment")}


def host_info(conn: sqlite3.Connection, ips: list[str]) -> dict[str, dict]:
    """N18／N19（2026-12-11）：6.1 已納管每列的業務系統、等級、納管時間與納管人。
    納管時間／人＝這個 IP 最近一次「納管成功」的稽核紀錄（onboard_audit.ok=1，不含取消納管 trigger='revoke'）；
    觸發是排程自動納管的寫「自動納管」。稽核沒有的，再看 Windows 納管狀態（win_onboard_state 的 onboarded_at／by：
    「上線前已收過，視為已納管」那批不寫稽核；U72 2026-12-12）。
    都查不到（例如很早以前手動貼腳本納管、或資料庫換過）寫 None，畫面顯示「無紀錄」，不猜。"""
    import host_biz

    ips = sorted({str(x).strip() for x in ips if str(x).strip()})
    biz = host_biz.index(conn)
    last: dict[str, tuple[str, str]] = {}
    try:
        for i in range(0, len(ips), 400):
            part = ips[i:i + 400]
            ph = ",".join("?" * len(part))
            for r in conn.execute(
                    "SELECT a.target_ip, a.created_at, a.triggered_by, a.trigger FROM onboard_audit a "
                    f"JOIN (SELECT target_ip, MAX(id) AS mid FROM onboard_audit WHERE ok = 1 AND COALESCE(trigger, '') <> 'revoke' "
                    f"AND target_ip IN ({ph}) "
                    "GROUP BY target_ip) m ON m.mid = a.id", part):
                who = (r[2] or "").strip() or ("自動納管" if (r[3] or "") == "auto" else None)
                last[r[0]] = (r[1], who)
    except sqlite3.OperationalError as exc:     # 舊庫沒有納管稽核表：納管時間／人一律無紀錄；其他錯誤要讓畫面顯示讀取失敗
        if "no such table" not in str(exc):
            raise
    # U72：稽核沒有的 Windows 主機，看 Windows 納管狀態（舊主機收進來那批只記在這裡）
    try:
        import win_onboard

        for ip, row in win_onboard.rows_for_ips(conn, [x for x in ips if x not in last]).items():
            if row and row.get("opted_in") == 1 and row.get("onboarded_at"):
                last[ip] = (row["onboarded_at"], (row.get("onboarded_by") or "").strip() or None)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
    # U66（2026-12-11）：收集帳號目前的 UID（帳號盤點收到的）；規定是固定 50100，不是的話重新納管會改
    import onboard_engine
    uid: dict[str, int] = {}
    try:
        names = sorted({onboard_engine.DEFAULT_ACCOUNT.lower(), *(x.lower() for x in onboard_engine.legacy_accounts())})
        nph = ",".join("?" * len(names))
        for i in range(0, len(ips), 400):
            part = ips[i:i + 400]
            ph = ",".join("?" * len(part))
            for r in conn.execute(
                    f"SELECT ip, uid FROM host_account WHERE gone_at IS NULL AND LOWER(username) IN ({nph}) "
                    f"AND ip IN ({ph}) AND uid IS NOT NULL ORDER BY (LOWER(username) = ?) DESC",
                    [*names, *part, onboard_engine.DEFAULT_ACCOUNT]):
                uid.setdefault(r[0], int(r[1]))     # 新名優先（ORDER BY 把 DEFAULT_ACCOUNT 排前面）
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
    # 2.128.3：納管視窗核對名單用的主機名與作業系統大類（全站同一支 os_class_by_ip；沒登記、只剩退役登記＝None）
    import collect_dispatch
    import manage_state

    os_cls: dict[str, str] = {}
    names: dict[str, str] = {}
    try:
        os_cls = collect_dispatch.os_class_by_ip(conn, ips)
        for i in range(0, len(ips), 400):
            part = ips[i:i + 400]
            ph = ",".join("?" * len(part))
            for r in conn.execute(
                    f"SELECT ip, hostname, asset_status FROM hardware WHERE ip IN ({ph}) AND TRIM(COALESCE(hostname, '')) <> '' "
                    "ORDER BY (COALESCE(collect_ok, 0) <> 1), (asset_serial LIKE 'DYN-%'), rowid", part):
                if (r["asset_status"] or "").strip() not in manage_state.RETIRED_STATUS:
                    names.setdefault(r["ip"], r["hostname"])
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
    out = {}
    for ip in ips:
        b = host_biz.of(biz, ip)
        at, who = last.get(ip, (None, None))
        out[ip] = {"biz": b["text"], "biz_level": b["level"], "biz_systems": b["systems"], "onboarded_at": at, "onboarded_by": who,
                   "collector_uid": uid.get(ip), "uid_std": onboard_engine.SERVICE_UID,
                   "hostname": names.get(ip), "os_class": os_cls.get(ip)}
    return out
