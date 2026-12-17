"""D9（2026-11-17）：Windows 低權限收集帳號讀不到排程／組態檢核 →「權限不足（設計如此）」略過，不打紅叉。

為什麼：公司 Windows 收集帳號刻意是低權限（Remote Management Users，非本機管理員；使用者 11-16 定案）。
排程清單、組態檢核（286 條）本來就要本機管理員才讀得到——讀不到是設計，不是故障；
以前畫面每台都打 ✕，值班會以為收集壞了、每天去查。

邊界（這支測試守的重點）：只有「腳本／收集器明確回報權限不足」才算設計如此；
逾時、連不上、認證失敗、其他錯誤、身分不明（沒有 session 記錄）一律照舊是失敗——那些是要人去修的。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config_audit  # noqa: E402
import post_onboard as po  # noqa: E402
import schedule_inventory as si  # noqa: E402


# ---------------- schedule_inventory：denied 旗標只在「全部都是權限類」時才成立 ----------------

def _win_db(monkeypatch):
    import manage_state
    import onboard_eligibility

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE hardware (asset_serial TEXT, ip TEXT, os TEXT, collect_ok INTEGER,"
                 " is_vm TEXT, device_model TEXT, hostname TEXT, asset_name TEXT, asset_purpose TEXT)")
    conn.execute("INSERT INTO hardware (asset_serial, ip, os, collect_ok) "
                 "VALUES ('W1','10.99.0.2','Windows Server 2019',1)")
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda *a, **k: "windows")
    monkeypatch.setattr(manage_state, "expand_to_machines", lambda c, s: s)
    monkeypatch.setattr(onboard_eligibility, "judge_for_asset", lambda *a, **k: None)
    return conn


@pytest.mark.parametrize("raw, denied", [
    ("SRC=schtasks\nERR\ttasks\tDENIED\tAccess is denied\n", True),
    ("SRC=schtasks\nERR\ttasks\tEMPTY\tGet-ScheduledTask returned no rows\n"
     "ERR\ttasks_com\tDENIED\t3 folders/tasks unreadable via Schedule.Service\n", True),
    ("SRC=schtasks\n", False),                                               # 沒有 ERR：不知道為什麼空，不可當設計如此
    ("SRC=schtasks\nERR\ttasks\tEMPTY\tGet-ScheduledTask returned no rows\n", False),  # 裁判 12-14 #2：只有 EMPTY 不算
    ("SRC=schtasks\nERR\ttasks\tFAIL\tRPC server unavailable\n", False),     # 其他錯誤
    ("SRC=schtasks\nERR\ttasks\tDENIED\tAccess is denied\n"
     "ERR\ttasks_com\tFAIL\tCOM 0x80004005\n", False),                       # 混了一筆真錯誤就不算
])
def test_排程空清單_只有全是權限類才標_denied(monkeypatch, raw, denied):
    conn = _win_db(monkeypatch)
    r = si.collect_windows(conn, only_serial="W1", runner=lambda ip, s: raw)
    assert r["ok"] == 0 and r["failed"] == 1
    assert r["fail_detail"][0]["denied"] is denied


# ---------------- config_audit：腳本判定非管理員 → 專用例外（仍是 ValueError） ----------------

def test_組態檢核_非管理員丟專用例外_且仍是ValueError():
    import tempfile

    import test_win_fcb as tw

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        c = tw._db(tmp)
        try:
            with pytest.raises(config_audit.ConfigAuditNotAdmin, match="需本機管理員"):
                config_audit.collect_from_host(c, "W-1", runner=lambda ip, s: tw._out(admin=False))
            assert issubclass(config_audit.ConfigAuditNotAdmin, ValueError)    # 舊的 except ValueError 不受影響
            # 其他沒有結果（例：沒輸出）不是低權限，照舊是一般 ValueError
            with pytest.raises(ValueError) as ei:
                config_audit.collect_from_host(c, "W-1", runner=lambda ip, s: "")
            assert not isinstance(ei.value, config_audit.ConfigAuditNotAdmin)
        finally:
            c.close()


# ---------------- post_onboard：畫面上的 ✕ ／略過 ----------------

@pytest.fixture
def no_skip(monkeypatch):
    monkeypatch.setattr(po, "_platform_skip", lambda *a, **k: None)


@pytest.fixture
def wconn(tmp_path):
    """W-B122-BE-R8 追加一：_collect_one_inner 開頭（R7 起）會讀登記、過 VMware 共用判斷——給它真的測試資料庫與一筆
    一般 Windows 主機登記（原本傳 None 會在判斷那一行就出例外、被接成失敗，測的不是本來要測的分支）。"""
    import db

    p = tmp_path / "d9.db"
    db.init_db(p)
    c = db.get_connection(p)
    db.insert_hardware(c, asset_serial="W1", ip="10.99.0.2", hostname="win-d9", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Microsoft Windows Server 2019")
    c.commit()
    yield c
    c.close()


def _sched_result(denied: bool, error="排程：權限不足（需 X）"):
    return {"total": 1, "ok": 0, "failed": 1, "fail_detail": [{"error": error, "denied": denied}]}


@pytest.mark.parametrize("denied, admin, expect_skip", [
    (True, 0, True),      # 非管理員＋全是權限類 → 設計如此
    (True, None, False),  # 身分不明：不猜，照舊失敗
    (True, 1, False),     # 管理員還讀不到 → 真的有問題
    (False, 0, False),    # 有真錯誤 → 失敗
])
def test_排程_只有確定非管理員且全是權限類才略過(monkeypatch, no_skip, wconn, denied, admin, expect_skip):
    monkeypatch.setattr(si, "collect_windows", lambda *a, **k: _sched_result(denied))
    monkeypatch.setattr(po, "win_admin_fresh", lambda c, s: admin)
    ok, msg = po._collect_one_inner(wconn, "schedule", "W1")
    if expect_skip:
        assert ok is po.SKIPPED and msg.startswith(po.DESIGN_LIMITED)
    else:
        assert ok is False and po.DESIGN_LIMITED not in msg


def test_組態檢核_非管理員_略過不打叉(monkeypatch, no_skip, wconn):
    def boom(*a, **k):
        raise config_audit.ConfigAuditNotAdmin("需本機管理員才能做 Windows 組態檢核——收集帳號不是本機管理員")
    monkeypatch.setattr(config_audit, "collect_from_host", boom)
    ok, msg = po._collect_one_inner(wconn, "config_audit", "W1")
    assert ok is po.SKIPPED and msg.startswith(f"{po.DESIGN_LIMITED}：需本機管理員")


@pytest.mark.parametrize("exc", [
    ValueError("Windows 組態檢核逾時：跑超過 20 分鐘沒有結束，已中止"),
    ValueError("Windows 組態檢核收集失敗：WinRM 認證成功但沒有權限（Access denied）——請把帳號加進 Remote Management Users"),
    ValueError("Windows 組態檢核收集失敗：HTTPConnectionPool timed out"),
    ValueError("Windows 組態檢核收集失敗：the specified credentials were rejected by the server"),
])
def test_組態檢核_逾時_連不上_認證失敗_沒進RMU_照舊失敗(monkeypatch, no_skip, wconn, exc):
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(config_audit, "collect_from_host", boom)
    ok, msg = po._collect_one_inner(wconn, "config_audit", "W1")
    assert ok is False and po.DESIGN_LIMITED not in msg


def test_略過不算整輪失敗_紀錄寫略過(monkeypatch):
    """run_now：設計如此的那一樣進「略過」，整輪 not missed（不亮紅）。"""
    import collect_log

    seen = {}
    monkeypatch.setattr(po, "JOBS", ("schedule",))
    monkeypatch.setattr(po, "_collect_one", lambda c, j, s: (po.SKIPPED, f"{po.DESIGN_LIMITED}：x"))
    monkeypatch.setattr(collect_log, "record", lambda conn, kind, serial, ok, text, **k: seen.update(ok=ok, text=text))
    res = po.run_now(None, "W1")
    assert res[0]["skipped"] is True and res[0]["ok"] is po.SKIPPED
    assert seen["ok"] is True and "略過 排程（權限不足（設計如此）" in seen["text"]


def test_排程_多筆失敗只要有一筆不是權限類就照舊失敗(monkeypatch, no_skip, wconn):
    """Antigravity 12-14 檢核第 6 點：fail_detail 多筆時不可只看第一筆。"""
    r = {"total": 2, "ok": 0, "failed": 2,
         "fail_detail": [{"error": "排程：權限不足", "denied": True},
                         {"error": "連線逾時", "denied": False}]}
    monkeypatch.setattr(si, "collect_windows", lambda *a, **k: r)
    monkeypatch.setattr(po, "win_admin_fresh", lambda c, s: 0)
    ok, msg = po._collect_one_inner(wconn, "schedule", "W1")
    assert ok is False and po.DESIGN_LIMITED not in msg


# ---------------- 裁判 12-14 #3：管理員身分記錄太舊＝不知道 ----------------

@pytest.mark.parametrize("age_h, expect", [(1, 0), (30, None)])
def test_管理員身分記錄太舊就當不知道(age_h, expect):
    from datetime import datetime, timedelta

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE hardware (asset_serial TEXT, ip TEXT)")
    conn.execute("INSERT INTO hardware VALUES ('W1','10.99.0.2')")
    conn.execute("CREATE TABLE win_collect_session (ip TEXT PRIMARY KEY, asset_serial TEXT, account TEXT,"
                 " is_admin INTEGER, checked_at TEXT)")
    at = (datetime.now() - timedelta(hours=age_h)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("INSERT INTO win_collect_session VALUES ('10.99.0.2','W1','svc',0,?)", (at,))
    assert po.win_admin_fresh(conn, "W1") == expect
    assert po.win_admin(conn, "W1") == 0          # 原本那支不變（其他畫面用）


# ---------------- 裁判 12-14 #7：走真的 config_audit 路徑，不手寫例外 ----------------

def _real_path(monkeypatch, tmp, runner):
    import test_win_fcb as tw

    c = tw._db(tmp)
    orig = config_audit.collect_from_host
    monkeypatch.setattr(config_audit, "collect_from_host",
                        lambda conn, serial, **k: orig(conn, serial, runner=runner, **k))
    return c


def test_真路徑_非管理員_略過(monkeypatch, no_skip, tmp_path):
    import test_win_fcb as tw

    c = _real_path(monkeypatch, str(tmp_path), lambda ip, s: tw._out(admin=False))
    try:
        ok, msg = po._collect_one_inner(c, "config_audit", "W-1")
        assert ok is po.SKIPPED and msg.startswith(po.DESIGN_LIMITED)
    finally:
        c.close()


@pytest.mark.parametrize("make_exc", [
    lambda: __import__("winrm_collector").WinRMScriptTimeout("跑太久"),
    lambda: ConnectionError("HTTPConnectionPool: Max retries exceeded (timed out)"),
    lambda: RuntimeError("the specified credentials were rejected by the server"),
    lambda: RuntimeError("Access is denied. (WS-Man 0x80070005) Remote Management Users"),
])
def test_真路徑_逾時_連不上_認證失敗_沒進RMU_照舊失敗(monkeypatch, no_skip, tmp_path, make_exc):
    def runner(ip, s):
        raise make_exc()
    c = _real_path(monkeypatch, str(tmp_path), runner)
    try:
        ok, msg = po._collect_one_inner(c, "config_audit", "W-1")
        assert ok is False and po.DESIGN_LIMITED not in msg
    finally:
        c.close()
