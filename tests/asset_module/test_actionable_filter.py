"""U140 W-B：疑似下線／叢集 VIP／全退役的共用過濾（actionable_filter）與它套用的四個地方。

釘住：
- 開關 onboard_exclude_not_actionable 預設關：整個過濾不查 existence、清單與數字跟改前完全一樣（改變使用者看到的數字要他拍板）
- 開著：疑似下線／叢集 VIP／全退役被分出來，原因寫得出；可處理的、沒登記的位址（查不到＝不猜）一律留下
- 序號對得到以序號為準；只對到位址時，同一位址有一台可處理就不排除
- 套用：6.1 待納管（collect_dispatch.apply_actionable_filter）、level3_prep.hosts、auto_onboard.find_candidates、
  batch_onboard_service.classify_targets；以及收集表讀取 machine_scope.hardware_by_ip（同 IP 對到 2 台不併、列待確認）
範例 IP 只用 10.99.x。
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import actionable_filter as AF  # noqa: E402
import db  # noqa: E402
import existence  # noqa: E402


def _ago(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    hw = db.insert_hardware
    hw(c, asset_serial="HW-A", hostname="alpha", ip="10.99.1.1", environment="測試",
       collect_ok=1, collect_checked_at=_ago(2))                       # 已納管：可處理
    hw(c, asset_serial="HW-E", hostname="echo", ip="10.99.1.5", environment="測試")   # 只有 CIA、沒證據：疑似下線
    hw(c, asset_serial="HW-G", hostname="golf", ip="10.99.1.7", asset_status="報廢")   # 退役
    hw(c, asset_serial="HW-S", hostname="scan-ok", ip="10.99.1.8", environment="測試")  # 掃描活著：計入、可處理
    # 叢集 VIP：HW-A 的 VIP 欄寫 10.99.5.100，這個位址只在掃描裡活著、資產庫沒有它
    c.execute("UPDATE hardware SET big_ip_vip = '10.99.5.100' WHERE asset_serial = 'HW-A'")
    # 同一位址一台現役（alpha2 掃描活著）、一筆退役登記：位址層級不可排除
    hw(c, asset_serial="HW-B", hostname="bravo", ip="10.99.1.20", environment="測試")
    hw(c, asset_serial="HW-B-OLD", hostname="bravo-old", ip="10.99.1.20", asset_status="停用")
    for ip, hn in (("10.99.1.8", "scan-ok"), ("10.99.1.20", "bravo"), ("10.99.5.100", None)):
        c.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) VALUES (?, ?, ?, 1)",
                  (_ago(1), ip, hn))
    c.commit()
    yield c
    c.close()


def _on(c):
    c.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, '1')", (AF.SETTING,))
    c.commit()


ROWS = [
    {"ip": "10.99.1.1", "asset_serial": "HW-A"},      # 已納管
    {"ip": "10.99.1.5", "asset_serial": "HW-E"},      # 疑似下線
    {"ip": "10.99.1.7", "asset_serial": "HW-G"},      # 全退役
    {"ip": "10.99.5.100", "asset_serial": None},      # 叢集 VIP
    {"ip": "10.99.9.9", "asset_serial": None},        # 資產庫沒有：查不到＝不猜＝留下
    {"ip": "10.99.1.20", "asset_serial": None},       # 同位址：現役 bravo 可處理＋退役登記 → 留下
    {"ip": "10.99.1.20", "asset_serial": "HW-B-OLD"}, # 序號對得到退役那筆，但同位址有現役 bravo → 不排除（審查 H1）
]


def test_existence_先確認種的資料真的長這樣(conn):
    by = {(m["hostname"] or m["ip"]): m for m in existence.compute(conn)["machines"]}
    assert by["alpha"]["counted"] and by["alpha"]["onboarded"]
    assert by["echo"]["suspect_offline"]
    assert by["golf"]["retired"]
    assert by["10.99.5.100"]["cluster_vip"]


def test_預設關_不查existence_清單原樣(conn, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("開關關著時不可以去算 existence")
    monkeypatch.setattr(existence, "compute", boom)
    keep, drop = AF.split(conn, ROWS)
    assert keep == ROWS and drop == []
    assert AF.enabled(conn) is False


def test_開關開_三種原因都分得出來_查不到的不猜(conn):
    _on(conn)
    keep, drop = AF.split(conn, ROWS)
    why = {(r["ip"], r["asset_serial"]): r["not_actionable"] for r in drop}
    assert why[("10.99.1.5", "HW-E")] == AF.SUSPECT_OFFLINE
    assert why[("10.99.1.7", "HW-G")] == AF.RETIRED
    assert why[("10.99.5.100", None)] == AF.CLUSTER_VIP
    assert ("10.99.1.20", "HW-B-OLD") not in why                  # 序號對得到退役那筆，位址上還有現役：不排除（H1）
    kept = {(r["ip"], r["asset_serial"]) for r in keep}
    assert ("10.99.1.1", "HW-A") in kept
    assert ("10.99.9.9", None) in kept                              # 沒登記的位址：不知道≠不用處理
    assert ("10.99.1.20", None) in kept                             # 同位址有一台可處理：不排除
    assert ("10.99.1.20", "HW-B-OLD") in kept                       # 序號對得到不可處理的那台、同位址有現役：也不排除
    assert len(keep) + len(drop) == len(ROWS)                       # 不多不少
    assert all(r["not_actionable_label"] == AF.REASON_LABEL[r["not_actionable"]] for r in drop)


def test_force不看開關_給數字核對用(conn):
    keep, drop = AF.split(conn, ROWS, force=True)
    assert len(drop) == 3 and len(keep) == 4
    keep2, drop2 = AF.split(conn, ROWS, force=False)
    assert drop2 == [] and keep2 == ROWS


def test_多位址整筆登記_任一位址可處理就不排除(conn):
    idx = AF.build(conn)
    assert idx.reason_for_ips(["10.99.1.5", "10.99.1.1"]) is None            # 一個疑似下線、一個已納管
    assert idx.reason_for_ips(["10.99.1.5", "10.99.1.7"]) in (AF.RETIRED, AF.SUSPECT_OFFLINE)
    assert idx.reason_for_ips([]) is None


def test_H1_序號是空殼疑似下線_同位址有現役_不可誤殺(conn):
    """審查 H1：收集分派常掛 DYN- 空殼序號（疑似下線），同位址另有使用中的現役登記（一格填兩個 IP）——
    開關開時這台現役不可從待納管消失。"""
    db.insert_hardware(conn, asset_serial="HW-ACT", hostname="act", ip="10.99.1.30,10.99.1.31", environment="測試")
    db.insert_hardware(conn, asset_serial="DYN-10.99.1.31", hostname="dyn31", ip="10.99.1.31")
    conn.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) VALUES (?, '10.99.1.30', 'act', 1)", (_ago(1),))
    conn.commit()
    by = {m["hostname"]: m for m in existence.compute(conn)["machines"]}
    assert by["dyn31"]["suspect_offline"] and by["act"]["counted"]                # 先確認：空殼是疑似下線、同位址現役是計入
    _on(conn)
    rows = [{"ip": "10.99.1.31", "asset_serial": "DYN-10.99.1.31"}, {"ip": "10.99.1.31", "asset_serial": "HW-ACT"}]
    keep, drop = AF.split(conn, rows)
    assert drop == [] and len(keep) == 2                                          # 序號對得到空殼也不排除（位址上有現役）
    idx = AF.build(conn)
    assert idx.reason_for(ip="10.99.1.31", serial="DYN-10.99.1.31") is None
    assert idx.reason_for(serial="DYN-10.99.1.31") is None                        # 沒給位址：看那台自己的位址
    assert idx.reason_for_ips(["10.99.1.31"], serial="DYN-10.99.1.31") is None
    # 對照：位址上沒有現役，序號對得到的疑似下線照排除（沒有被改成「全不排除」）
    assert idx.reason_for(ip="10.99.1.5", serial="HW-E") == AF.SUSPECT_OFFLINE
    assert idx.reason_for_ips(["10.99.1.5"], serial="HW-E") == AF.SUSPECT_OFFLINE


def test_舊庫缺表_不排除任何東西():
    import sqlite3
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    assert AF.enabled(c) is False                         # 沒有 app_settings 表＝關
    idx = AF.build(c)                                     # 沒有 hardware 表＝空索引
    assert idx.reason_for(ip="10.99.1.1", serial="X") is None


# ── 套用的地方 ──
def test_收集分派_apply_actionable_filter_關著原樣開著分出(conn):
    import collect_dispatch as cd
    k, d = cd.apply_actionable_filter(conn, ROWS)
    assert k == ROWS and d == []
    _on(conn)
    k, d = cd.apply_actionable_filter(conn, ROWS)
    assert len(d) == 3 and len(k) == 4


def test_level3_need只在開關開時扣掉不可處理(conn):
    import level3_prep as L
    for s in ("HW-A", "HW-E", "HW-S"):
        conn.execute("UPDATE hardware SET group_name = 'H3-第三類系統設備' WHERE asset_serial = ?", (s,))
    conn.commit()
    before = L.hosts(conn)
    need_before = {r["hostname"]: r["need"] for r in before["rows"]}
    assert "not_actionable" not in before["summary"] and not any("not_actionable" in r for r in before["rows"])
    _on(conn)
    after = L.hosts(conn)
    need_after = {r["hostname"]: r["need"] for r in after["rows"]}
    assert len(after["rows"]) == len(before["rows"])               # 列數不變，只是「要申請」不算它
    echo = next(r for r in after["rows"] if r["hostname"] == "echo")
    assert echo["need"] is False and echo["not_actionable"] == AF.SUSPECT_OFFLINE
    assert need_before["echo"] is True                             # 改前會要它申請
    assert need_after["alpha"] == need_before["alpha"] and need_after["scan-ok"] == need_before["scan-ok"]
    assert after["summary"]["not_actionable_machines"] == 1
    assert after["summary"]["need_ips"] == before["summary"]["need_ips"] - 1


def test_M1_level3_被排除的列不混進ok_ips_另給一格(conn):
    import level3_prep as L
    for s_ in ("HW-A", "HW-E", "HW-S"):
        conn.execute("UPDATE hardware SET group_name = 'H3-第三類系統設備' WHERE asset_serial = ?", (s_,))
    conn.commit()
    before = L.hosts(conn)["summary"]
    assert "not_actionable_ips" not in before                                 # 關著：回傳欄位與改前相同
    _on(conn)
    after = L.hosts(conn)["summary"]
    assert after["not_actionable_ips"] == 1
    assert after["ok_ips"] == before["ok_ips"]                                # 被排除的 echo 連線狀態未知，不算「連得到」
    assert after["need_ips"] + after["ok_ips"] + after["not_actionable_ips"] == after["ips"]


def test_M3_待納管只過濾三條路_並回傳被排除的列(conn):
    rows = [{"ip": "10.99.1.5", "asset_serial": "HW-E", "tab": "ssh"}, {"ip": "10.99.1.7", "asset_serial": "HW-G", "tab": "storage"},
            {"ip": "10.99.1.1", "asset_serial": "HW-A", "tab": "ssh"}]
    import collect_dispatch as cd
    three = [r for r in rows if r["tab"] in ("ssh", "winrm", "agent")]
    keep, drop = cd.apply_actionable_filter(conn, three)
    assert keep == three and drop == []                                       # 關著：原樣
    _on(conn)
    keep, drop = cd.apply_actionable_filter(conn, three)
    assert [r["ip"] for r in drop] == ["10.99.1.5"] and [r["ip"] for r in keep] == ["10.99.1.1"]
    # 整個 v2_onboard.pending 的端到端（只過濾三條路、其他頁籤不動、回傳 not_actionable_rows）由 verify_numbers 的
    # 「過濾不碰 … 頁簽」與「被排除的列＝獨立算法」兩組在複本上逐列核對；這裡釘單元層。


def test_自動納管候選_開著才標skip_reason(conn):
    import auto_onboard
    cands = [{"ip": "10.99.1.5", "ips": ["10.99.1.5"], "asset_serial": "HW-E", "platform": "linux"},
             {"ip": "10.99.1.8", "ips": ["10.99.1.8"], "asset_serial": "HW-S", "platform": "linux"},
             {"ip": "10.99.1.9", "ips": ["10.99.1.9"], "asset_serial": None, "platform": "esxi"}]
    auto_onboard._mark_not_actionable(conn, cands)
    assert not any(c.get("skip_reason") for c in cands)                    # 關著：完全不動
    _on(conn)
    auto_onboard._mark_not_actionable(conn, cands)
    assert "疑似下線" in cands[0]["skip_reason"] and cands[0]["not_actionable"] == AF.SUSPECT_OFFLINE
    assert not cands[1].get("skip_reason")                                  # 可處理的不動
    assert not cands[2].get("skip_reason")                                  # esxi 不覆蓋（VMware 優先講）
    cands[1]["skip_reason"] = "疑似設備"
    auto_onboard._mark_not_actionable(conn, cands)
    assert cands[1]["skip_reason"] == "疑似設備"                              # 已有原因不覆蓋


def test_收集表讀取_同IP兩台不併_列待確認_prefer指定序號(conn):
    import machine_scope
    # 10.99.1.20：bravo（現役）與 bravo-old（退役）machine_key 不同 → 待確認、不併
    rep, unsure = machine_scope.hardware_by_ip(conn, "hostname")
    assert "10.99.1.20" in unsure and len(unsure["10.99.1.20"]) == 2
    assert rep["10.99.1.20"]["hostname"] == "bravo"                  # 沒指定時：現役優先於退役，不看資料列順序
    rep2, _ = machine_scope.hardware_by_ip(conn, "hostname", prefer={"10.99.1.20": "HW-B-OLD"})
    assert rep2["10.99.1.20"]["hostname"] == "bravo"                 # 收集資料掛在退役那筆：現役仍勝（審查 M4，退役只備查）
    assert "10.99.1.1" not in unsure and rep["10.99.1.1"]["hostname"] == "alpha"   # 單一台：跟改前一樣


def test_M4_代表登記_現役優先於收集掛的序號_不看列順序(conn):
    import machine_scope
    # 退役序號「較小」＋先插入；收集資料掛在退役那筆：仍是現役勝（去重規則 4：退役只備查）
    db.insert_hardware(conn, asset_serial="A-RET", hostname="same", ip="10.99.7.1", asset_status="停用", environment="舊")
    db.insert_hardware(conn, asset_serial="Z-ACT", hostname="same", ip="10.99.7.1", environment="新")
    # 反過來：現役序號較小、後插入
    db.insert_hardware(conn, asset_serial="Z-RET2", hostname="same2", ip="10.99.7.2", asset_status="報廢", environment="舊")
    db.insert_hardware(conn, asset_serial="A-ACT2", hostname="same2", ip="10.99.7.2", environment="新")
    conn.commit()
    rep, _ = machine_scope.hardware_by_ip(conn, "environment", prefer={"10.99.7.1": "A-RET", "10.99.7.2": "Z-RET2"})
    assert rep["10.99.7.1"]["environment"] == "新" and rep["10.99.7.2"]["environment"] == "新"
    rep, _ = machine_scope.hardware_by_ip(conn, "environment")
    assert rep["10.99.7.1"]["environment"] == "新" and rep["10.99.7.2"]["environment"] == "新"


def test_M4_代表登記_同一machine_key多筆現役_收集序號優先再CIA正本再序號最小(conn):
    import machine_scope
    # 三筆現役、同主機名同位址（同一個 machine_key）：DYN 帳外、HW 正本 A、HW 正本 B
    for s_ in ("DYN-10.99.7.3", "HW-M2", "HW-M1"):
        db.insert_hardware(conn, asset_serial=s_, hostname="multi", ip="10.99.7.3", environment=s_)
    conn.commit()
    rep, unsure = machine_scope.hardware_by_ip(conn, "environment")
    assert rep["10.99.7.3"]["environment"] == "HW-M1" and "10.99.7.3" not in unsure         # 無收集序號：正本 → 序號最小
    rep, _ = machine_scope.hardware_by_ip(conn, "environment", prefer={"10.99.7.3": "DYN-10.99.7.3"})
    assert rep["10.99.7.3"]["environment"] == "DYN-10.99.7.3"                                 # 收集資料掛哪筆就用哪筆
    rep, _ = machine_scope.hardware_by_ip(conn, "environment", prefer={"10.99.7.3": "HW-M2"})
    assert rep["10.99.7.3"]["environment"] == "HW-M2"


def test_批次納管分堆_開著才把全退役歸不自動納管(conn):
    import batch_onboard_service as B
    conn.execute("UPDATE hardware SET os = 'Red Hat Enterprise Linux 8', environment = '測試' WHERE asset_serial = 'HW-G'")
    conn.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok, open_ports) VALUES (?, '10.99.1.7', 'golf', 1, '22')",
                 (_ago(0.5),))
    conn.commit()
    off = B.classify_targets(conn, ["10.99.1.7"])
    assert not any(x.get("kind") == "not_actionable" for x in off["excluded"])        # 關著：改前的分堆，一個字不動
    _on(conn)
    on = B.classify_targets(conn, ["10.99.1.7"])
    got = [x for x in on["excluded"] if x["ip"] == "10.99.1.7"]
    assert len(got) == 1 and got[0]["kind"] == "not_actionable" and "退役" in got[0]["reason"]
    assert not any(x["ip"] == "10.99.1.7" for x in on["run"] + on["blocked_production"] + on["unknown"])


# ── U152：6.3 分帳不變式（verify_numbers）與 API 欄位釘住 ─────────────────────────────────────

def _h3(conn):
    for s_ in ("HW-A", "HW-E", "HW-S"):
        conn.execute("UPDATE hardware SET group_name = 'H3-第三類系統設備' WHERE asset_serial = ?", (s_,))
    conn.commit()


def _l3_results(conn):
    """跑 verify_numbers 的台數詞典那一組，回傳其中 6.3 分帳那幾筆結果（不碰別組、不連線）。"""
    import verify_numbers as vn
    vn.RESULTS.clear()
    vn.FAILS = 0
    vn.check_count_dictionary(conn)
    return [r for r in vn.RESULTS if "6.3 防火牆申請" in r["name"]]


@pytest.mark.parametrize("on", [False, True])
def test_U152_verify_6_3_要申請加已通加不需處理等於ip數_開關關開都成立(conn, on):
    _h3(conn)
    if on:
        _on(conn)
    res = _l3_results(conn)
    assert len(res) == 2 and all(r["ok"] for r in res), res          # 分帳等式＋「欄位只在開著時才有」兩條都在、都過


def test_U152_6_3_分帳數字有意義_開著時不需處理格真的非零(conn):
    import level3_prep as L
    _h3(conn)
    _on(conn)
    s = L.hosts(conn)["summary"]
    assert s["not_actionable_ips"] >= 1 and s["need_ips"] + s["ok_ips"] + s["not_actionable_ips"] == s["ips"]


def test_U152_level3_not_actionable_ips_筆數與過濾函式一致(conn):
    """summary.not_actionable_ips ＝ 逐列用 actionable_filter（force）獨立判出的「不可處理且連線不通、非 VMware」IP 數。"""
    import level3_prep as L
    _h3(conn)
    _on(conn)
    out = L.hosts(conn)
    want = 0
    for r in out["rows"]:
        if not r["has_ip"] or r["state"].startswith("不納管（VMware") or r["reach"] == L.PASS:
            continue
        _, drop = AF.split(conn, [{"ip": r["ip"], "asset_serial": r["serial"]}], force=True)
        want += 1 if drop else 0
    assert out["summary"]["not_actionable_ips"] == want and want >= 1


def test_U152_6_1_待納管_not_actionable_rows與counts一致且筆數等於過濾函式(conn, monkeypatch):
    import collect_dispatch as cd
    import v2_onboard
    fake = {"actionable_tabs": ["ssh", "winrm", "agent"], "tab_label": {}, "merged": None, "run": None, "results": [
        {"ip": "10.99.1.1", "asset_serial": "HW-A", "tab": "ssh", "status": "failed", "message": "x"},
        {"ip": "10.99.1.5", "asset_serial": "HW-E", "tab": "ssh", "status": "failed", "message": "x"},
        {"ip": "10.99.1.7", "asset_serial": "HW-G", "tab": "ssh", "status": "failed", "message": "x"},
        {"ip": "10.99.5.100", "asset_serial": None, "tab": "ssh", "status": "failed", "message": "x"},
        {"ip": "10.99.9.9", "asset_serial": None, "tab": "ssh", "status": "failed", "message": "x"},
    ]}
    monkeypatch.setattr(cd, "latest_run", lambda c: fake)
    off = v2_onboard.pending(conn)
    assert "not_actionable_rows" not in off and "not_actionable" not in off["counts"]      # 關著：欄位不存在
    assert len(off["results"]) == 5
    _on(conn)
    on = v2_onboard.pending(conn)
    rows = on["not_actionable_rows"]
    three = [r for r in fake["results"] if r["tab"] in ("ssh", "winrm", "agent")]
    _, drop = AF.split(conn, three, force=True)
    assert sorted(r["ip"] for r in rows) == sorted(r["ip"] for r in drop) and len(rows) >= 3
    assert on["counts"]["not_actionable"]["total"] == len(rows)
    assert sum(on["counts"]["not_actionable"]["by_reason"].values()) == len(rows)
    assert len(on["results"]) + len(rows) == len(off["results"])                            # 不多不少
    for r in rows:
        assert r["not_actionable"] in AF.REASONS and r["not_actionable_label"] == AF.REASON_LABEL[r["not_actionable"]]
