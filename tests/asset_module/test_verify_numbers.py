"""數字核對 harness 的守門＋去重一致性回歸（2026-09-17）。

背景：verify_numbers.py 在 221 抓到「classify_assets 台數 4366」跟「分佈統計 total_assets 4367」差 1，
根因是兩把去重 key 對 0.0.0.0 佔位 IP 判斷不同（system_report._dup_key 沒防呆、system_stats.machine_key 有）。
這支測試釘住：兩把 key 對同一批資料的分組數必須一致，且 0.0.0.0 佔位不併台。
"""
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import system_report as sr  # noqa: E402
import system_stats as ss  # noqa: E402


def _asset(sn, host, ip):
    return {"asset_serial": sn, "hostname": host, "ip": ip, "os": None,
            "device_model": None, "retired": False, "platform": "linux"}


def test_placeholder_ip_not_merged():
    """兩筆同主機名、IP 都是 0.0.0.0 佔位＝兩台不同機器，不可併成一台。"""
    a = [_asset("S1", "sw", "0.0.0.0"), _asset("S2", "sw", "0.0.0.0")]
    assert len(sr._collapse_duplicates([dict(x) for x in a])) == 2


def test_real_ip_same_host_merged():
    """同主機名＋同一個真實 IP＝同一台，要併成一台。"""
    b = [_asset("S3", "h1", "10.99.1.1"), _asset("S4", "h1", "10.99.1.1")]
    assert len(sr._collapse_duplicates([dict(x) for x in b])) == 1


def test_two_dedup_keys_agree():
    """system_report._dup_key 與 system_stats.machine_key 對同一批的分組數必須一致——
    不一致就是頁A/B/月報 跟 分佈統計/漏斗 的台數會對不上（實際踩過差 1 台）。"""
    rows = [
        _asset("S1", "sw", "0.0.0.0"), _asset("S2", "sw", "0.0.0.0"),
        _asset("S3", "h1", "10.99.1.1"), _asset("S4", "h1", "10.99.1.1"),
        _asset("S5", "h2", ""), _asset("S6", "", "10.99.1.9"),
    ]
    k1 = {sr._dup_key(r) or ("sn", r["asset_serial"]) for r in rows}
    k2 = {ss.machine_key(r["hostname"], r["ip"], r["asset_serial"]) for r in rows}
    assert len(k1) == len(k2), f"_dup_key 分 {len(k1)} 組、machine_key 分 {len(k2)} 組，不一致"


def test_monthly_total_is_hosts_not_rows(tmp_path):
    """月報「總台數」必須是去重後的台，不是 COUNT(*) 筆——2026-09-17 verify_numbers 抓到
    原本掛筆數（含重複登記）當台數餵進 AI 月報，主管報告會多算。同主機名+IP 灌兩筆，
    總台數要=1、登記筆數要=2。"""
    dbp = tmp_path / "m.db"
    db.init_db(dbp)
    conn = db.get_connection(dbp)
    db.insert_hardware(conn, asset_serial="M1", hostname="srv", ip="10.99.1.10",
                       os="Linux", environment="正式")
    db.insert_hardware(conn, asset_serial="M2", hostname="srv", ip="10.99.1.10",
                       os="Linux", environment="正式")  # 同主機重複登記
    # EXIST1：總台數＝存在可信度計入，給它一筆 30 天內的掃描證據
    conn.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) "
                 "VALUES (datetime('now','localtime'), '10.99.1.10', 'srv', 1)")
    conn.commit()

    import monthly_report
    secs = monthly_report.collect(conn)["sections"]
    sec = next(s["data"] for s in secs if s.get("name") == "資產總覽")
    assert sec["總台數"] == 1, "重複登記的兩筆同一台，總台數要去重成 1"
    assert sec["登記筆數"] == 2, "登記筆數是原始 COUNT(*)，要保留 2"
    import existence
    assert sec["總台數"] == existence.compute(conn)["summary"]["counted"], "總台數要跟首頁在管同一份"
    assert sum(sec["依環境"].values()) == sec["總台數"]
    assert sum(sec["虛實"].values()) == sec["總台數"]


def test_harness_runs_clean_on_empty_db(tmp_path, monkeypatch):
    """空庫上跑整支 harness 應全過（exit 0）——確保 harness 自己能跑、import 正確。"""
    dbp = tmp_path / "t.db"
    db.init_db(dbp)
    monkeypatch.setenv("ASSET_DB_PATH", str(dbp))   # 不漏到其他測試
    import importlib
    vn = importlib.import_module("verify_numbers")
    importlib.reload(vn)
    assert vn.main() == 0


def test_U152_main_必須受_no_probe_保護_整支數字核對不准連主機(tmp_path, monkeypatch):
    """U152 H1：併版曾把 @_no_probe 從 main 錯位到別的函式上，數字核對就會真的 SSH 去問 uname。
    做法：把 manage_state.no_probe 換成會記錄「被進入」的版本，跑 main()；沒進入＝main 沒被保護。"""
    import contextlib
    import importlib

    import manage_state
    dbp = tmp_path / "t.db"
    db.init_db(dbp)
    monkeypatch.setenv("ASSET_DB_PATH", str(dbp))
    vn = importlib.import_module("verify_numbers")
    importlib.reload(vn)
    assert hasattr(vn.main, "__wrapped__"), "main 沒有被 _no_probe 包住"
    entered = []

    @contextlib.contextmanager
    def _spy():
        entered.append(1)
        yield

    monkeypatch.setattr(manage_state, "no_probe", _spy)
    assert vn.main() == 0
    assert entered, "verify_numbers.main 跑的時候沒有進入 manage_state.no_probe（會連主機問 uname）"


def test_U152_7_2位址層級只收到一半都寫權限不足_整輪狀態不加限定詞():
    fe = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "frontend"
    acc = (fe / "pages/v2/inventory/account.vue").read_text(encoding="utf-8")
    ops = (fe / "components/v2/AccountOps.vue").read_text(encoding="utf-8")
    assert "權限不足只收到一半 <b>{{ halfN }}</b> 個位址" in acc and "個位址權限不足、只收到一半" in acc
    assert "個位址權限不足、只收到一半" in ops
    assert "盤點失敗" not in ops                                  # 收集作業寫「收集」
    import collect_outcome
    assert collect_outcome.RUN_LABEL["partial"] == "只收到一半"      # 整輪狀態沿用六種固定用語，不另創新詞


def test_U152_7_2同一行不混用台與個位址():
    fe = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "frontend"
    mat = (fe / "components/v2/AccountMatrix.vue").read_text(encoding="utf-8")
    ops = (fe / "components/v2/AccountOps.vue").read_text(encoding="utf-8")
    # X26：標題那行改成涵蓋範圍（單位是「台」＝機器）；不可再拿「最後一輪」的位址數當稽核數字的範圍
    assert "涵蓋 {{ summary.covered_machines }}／{{ summary.target_machines }} 台" in mat and "summary.run.host_count }} 台" not in mat
    assert "${r.needs_root_hosts} 個位址權限不足、只收到一半" in ops and "台權限不足" not in ops
    for txt in (mat, ops):
        for line in txt.splitlines():
            if "個位址" in line and not line.strip().startswith(("//", "<!--")):
                assert "台" not in line.replace("台灣", ""), line[:120]
