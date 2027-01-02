"""U204（2026-12-30 使用者「繼續算並標示連不到」）：試連失敗被移出可收集清單、但以前收成功過的主機，
帳號稽核繼續用上一次成功的結果算，另帶獨立狀態「連不到」。人工排除／退役／釋放／取消納管／從沒成功過的維持不算。
"""
import asyncio
import io
import sqlite3

import pytest
from openpyxl import load_workbook

from test_u151_account_latest_per_host import Fleet, make  # noqa: F401 - 沿用假機隊
from test_u151_account_latest_per_host import _no_vmware_lookup  # noqa: F401

import account_inventory
import db
import fleet_cache
import machine_identity
import monthly_report
import verify_numbers

_PROBE_ERR = "ssh: connect to host port 22: Connection timed out"
_PROBE_AT = "2026-12-29 03:00:00"


def _probe_fail(f, serial, error=_PROBE_ERR, at=_PROBE_AT):
    """跟 manage_state.refresh_collect_status 試連失敗寫的是同一組三欄。"""
    f.conn.execute("UPDATE hardware SET collect_ok = 0, collect_checked_at = ?, collect_error = ? "
                   "WHERE asset_serial = ?", (at, error, serial))
    f.conn.commit()


def _nums(f):
    s = f.summary()
    return s["fail_high"], s["covered_machines"], s["target_machines"], s["unreachable_machines"]


def _hostname_mode(f, monkeypatch):
    """正式的口徑（同名＝同一台）；monkeypatch 只為了測完還原模組狀態。"""
    monkeypatch.setitem(machine_identity._STATE, "mode", machine_identity._STATE["mode"])
    db.set_setting(f.conn, "machine_key_mode", "hostname")
    machine_identity.refresh(f.conn)


def test_四種主機_各自的預期(make):
    """①試連失敗且成功過＝算＋連不到 ②從沒成功過＝不算 ③人工排除＝不算 ④退役＝不算"""
    f = make(5)
    ip1, ip2, ip3, ip4, ip5 = f.ips
    f.down.add(ip2)                     # ② 從沒收成功
    f.collect()
    assert f.fails() == [ip1, ip3, ip4, ip5]
    _probe_fail(f, "A-1")               # ①
    _probe_fail(f, "A-2")               # ②
    _probe_fail(f, "A-3")               # ③ 排除（直接寫設定：留著舊資料，驗的是排除優先）
    db.set_setting(f.conn, "account_exclude_serials", "A-3")
    _probe_fail(f, "A-4")               # ④
    f.conn.execute("UPDATE hardware SET asset_status = '停用' WHERE asset_serial = 'A-4'")
    f.conn.commit()

    assert f.fails() == [ip1, ip5]
    assert _nums(f) == (2, 2, 2, 1)
    s = f.summary()
    assert (s["host_count"], s["failed_count"]) == (1, 0)        # 「上次收集」的兩個數字不含連不到
    listed = account_inventory.unreachable_list(f.conn)
    assert [x["asset_serial"] for x in listed] == ["A-1"]
    row = listed[0]
    assert (row["state"], row["ips"], row["findings_high"], row["last_fail_at"]) == ("連不到", ip1, 1, _PROBE_AT)
    assert row["last_ok_at"] and row["reason"] == _PROBE_ERR
    states = {x["ip"]: x["collect_state"] for x in account_inventory.latest_findings(f.conn)}
    assert states[ip1] == "連不到" and states[ip5] == "正常"
    assert [t["ip"] for t in account_inventory._targets(f.conn)] == [ip5]      # 要收誰不變


@pytest.mark.parametrize("why", ["取消納管", "收集未執行", "VMware", "沒有原因", "釋放"])
def test_不是試連失敗_或已釋放_維持不算(make, why):
    import onboard_eligibility

    f = make(2)
    ip1, ip2 = f.ips
    f.collect()
    error = {"取消納管": "已由 admin 取消納管（不是連線失敗）", "收集未執行": "收集未執行：判不出是否 VMware",
             "VMware": onboard_eligibility.VMWARE_LEGACY_REASON, "沒有原因": "", "釋放": _PROBE_ERR}[why]
    _probe_fail(f, "A-1", error=error)
    if why == "釋放":
        f.conn.execute("DELETE FROM hardware WHERE asset_serial = 'A-1'")
        f.conn.commit()
    assert f.fails() == [ip2]
    assert _nums(f) == (1, 1, 1, 0)
    assert account_inventory.unreachable_list(f.conn) == []


def test_同一台另一筆登記連得到_不叫連不到(make, monkeypatch):
    f = make(2)
    _hostname_mode(f, monkeypatch)
    ip1, ip2 = f.ips
    f.collect()
    f.conn.execute("UPDATE hardware SET hostname = 'app2' WHERE asset_serial = 'A-1'")   # 同名＝同一台
    f.conn.commit()
    _probe_fail(f, "A-1")
    assert f.summary()["unreachable_machines"] == 0 and f.fails() == [ip2]


def test_一台兩個位址都連不到_算一台_發現都留著(make, monkeypatch):
    f = make(2)
    _hostname_mode(f, monkeypatch)
    ip1, ip2 = f.ips
    f.collect()
    f.conn.execute("UPDATE hardware SET hostname = 'twin'")
    f.conn.commit()
    _probe_fail(f, "A-1")
    _probe_fail(f, "A-2", at="2026-12-29 04:00:00")
    assert _nums(f) == (2, 1, 1, 1)
    listed = account_inventory.unreachable_list(f.conn)
    assert len(listed) == 1 and listed[0]["ips"] == f"{ip1}、{ip2}" and listed[0]["findings_high"] == 2
    assert listed[0]["last_fail_at"] == "2026-12-29 04:00:00"


def test_主機清單與匯出與端點_標得出連不到(make):
    from routers import accounts

    f = make(2)
    ip1, ip2 = f.ips
    f.collect()
    _probe_fail(f, "A-1")
    hosts = {h["ip"]: h for h in account_inventory.inventoried_hosts(f.conn)}
    assert (hosts[ip1]["collect_state"], hosts[ip2]["collect_state"]) == ("連不到", "正常")
    assert hosts[ip1]["findings_high"] == 1
    assert account_inventory.HOST_EXPORT_HEADERS[-1] == "狀態"
    assert {r[0]: r[-1] for r in account_inventory.hosts_export_rows(f.conn)}[ip1] == "連不到"

    out = accounts.account_findings_endpoint(severity=None, rule_id=None, os_bucket=None, session=None, conn=f.conn)
    assert len(out["unreachable"]) == out["summary"]["unreachable_machines"] == 1
    assert {x["collect_state"] for x in out["items"] if x["ip"] == ip1} == {"連不到"}

    resp = accounts.export_findings(session=None, conn=f.conn)

    async def body():
        return b"".join([chunk async for chunk in resp.body_iterator])

    rows = list(load_workbook(io.BytesIO(asyncio.run(body()))).active.values)
    assert rows[0][-1] == "收集狀態"
    assert {r[-1] for r in rows[1:] if r[5] == ip1} == {"連不到"}


def test_verify_numbers_連不到不變式_0紅_而且抓得到漏算(make, monkeypatch):
    f = make(3)
    f.collect()
    _probe_fail(f, "A-1")

    def run():
        verify_numbers.FAILS = 0
        verify_numbers.CHECKS = 0
        verify_numbers.RESULTS.clear()
        verify_numbers.check_account_latest_per_host(f.conn)
        return verify_numbers.FAILS, [r["name"] for r in verify_numbers.RESULTS if r["ok"] is False]

    fails, bad = run()
    assert fails == 0, bad
    assert any("連不到" in r["name"] for r in verify_numbers.RESULTS)
    monkeypatch.setattr(account_inventory, "unreachable_list", lambda *a, **k: [])
    fails, bad = run()
    assert fails > 0 and any("連不到" in n for n in bad), bad


# ───────────── 第二輪（W-U204-R1 獨立審查） ─────────────

def _vn(f):
    fleet_cache.clear()
    verify_numbers.FAILS = 0
    verify_numbers.CHECKS = 0
    verify_numbers.RESULTS.clear()
    verify_numbers.check_account_latest_per_host(f.conn)
    return verify_numbers.FAILS, [r["name"] for r in verify_numbers.RESULTS if r["ok"] is False]


def _second_row(f, serial, ip, hostname, **kw):
    db.insert_hardware(f.conn, asset_serial=serial, hostname=hostname, ip=ip, collect_ok=0, **kw)
    f.conn.commit()


def test_同位址兩筆不同主機名都連不到_核對不誤紅_真的漏算仍紅(make, monkeypatch):
    f = make(1)
    _hostname_mode(f, monkeypatch)
    f.collect()
    _second_row(f, "A-1B", f.ips[0], "other-host")
    _probe_fail(f, "A-1")
    _probe_fail(f, "A-1B")
    assert f.summary()["unreachable_machines"] == len(account_inventory.unreachable_list(f.conn)) == 1
    fails, bad = _vn(f)
    assert fails == 0, bad
    monkeypatch.setattr(account_inventory, "unreachable_list", lambda *a, **k: [])
    fails, bad = _vn(f)
    assert fails > 0 and any("連不到" in n for n in bad), bad


def test_同台兩個連不到位址分屬不同桶_核對不誤紅_某桶漏掉仍紅(make, monkeypatch):
    f = make(2)
    _hostname_mode(f, monkeypatch)
    f.collect()
    f.conn.execute("UPDATE hardware SET hostname = 'twin'")
    f.conn.execute("UPDATE host_account SET os_family = 'windows' WHERE ip = ?", (f.ips[1],))
    f.conn.commit()
    _probe_fail(f, "A-1")
    _probe_fail(f, "A-2")
    assert f.summary()["unreachable_machines"] == 1
    fails, bad = _vn(f)
    assert fails == 0, bad
    real = account_inventory.unreachable_list
    monkeypatch.setattr(account_inventory, "unreachable_list",
                        lambda conn, b=None: [] if b else real(conn))
    fails, bad = _vn(f)
    assert fails > 0 and any("OS 桶" in n for n in bad), bad


@pytest.mark.parametrize("second_ok", [True, False], ids=["另一位址收成功過", "另一位址從沒成功過"])
def test_同一台兩個位址_一個連不到一個可收集(make, monkeypatch, second_ok):
    f = make(2)
    _hostname_mode(f, monkeypatch)
    ip1, ip2 = f.ips
    if not second_ok:
        f.down.add(ip2)
    f.collect()
    f.conn.execute("UPDATE hardware SET hostname = 'twin'")
    f.conn.commit()
    _probe_fail(f, "A-1")
    s = f.summary()
    if second_ok:          # 這台已由另一個位址涵蓋，連不到位址的舊結果不另外算
        assert f.fails() == [ip2] and s["unreachable_machines"] == 0
    else:                  # 不可以從 1 變 0
        assert f.fails() == [ip1] and s["unreachable_machines"] == 1
    assert (s["fail_high"], s["covered_machines"], s["target_machines"]) == (1, 1, 1)
    fails, bad = _vn(f)
    assert fails == 0, bad


def test_同位址另有可收集登記_那個位址不叫連不到(make, monkeypatch):
    f = make(1)
    _hostname_mode(f, monkeypatch)
    f.collect()
    _second_row(f, "A-1B", f.ips[0], "other-host")
    _probe_fail(f, "A-1B")
    s = f.summary()
    assert (s["unreachable_machines"], s["fail_high"]) == (0, 1)
    assert account_inventory.inventoried_hosts(f.conn)[0]["collect_state"] == "正常"


def test_排除清單列得出連不到_排除後消失_納回不帶舊資料_重新收到才回來(make):
    from routers import accounts

    f = make(2)
    f.collect()
    _probe_fail(f, "A-1")
    before = _nums(f)
    n_acc = f.summary()["accounts"]

    out = accounts.list_account_hosts(session=None, conn=f.conn)
    assert [h["asset_serial"] for h in out["hosts"]] == ["A-2"]            # 健檢下拉只列可收集的
    rows = {h["asset_serial"]: h for h in out["manage"]}
    assert (rows["A-1"]["state"], rows["A-1"]["excluded"], rows["A-2"]["excluded"]) == ("連不到", False, False)

    account_inventory.set_host_excluded(f.conn, "A-1", True)
    assert _nums(f) == (1, 1, 1, 0) and account_inventory.unreachable_list(f.conn) == []
    assert f.summary()["accounts"] < n_acc
    row = {h["asset_serial"]: h for h in account_inventory.list_excludable_hosts(f.conn)}["A-1"]
    assert (row["excluded"], row["state"]) == (True, "收不到")

    account_inventory.set_host_excluded(f.conn, "A-1", False)
    assert f.summary()["accounts"] < n_acc and account_inventory.unreachable_list(f.conn) == []
    assert _nums(f)[::3] == (1, 0)                                          # 高風險只剩 A-2、沒有連不到
    assert not f.conn.execute("SELECT 1 FROM app_settings WHERE key LIKE 'account_exclude_stash%'").fetchall()

    f.conn.execute("UPDATE hardware SET collect_ok = 1, collect_error = NULL WHERE asset_serial = 'A-1'")
    f.conn.commit()
    f.collect("A-1")
    fleet_cache.clear()
    assert f.summary()["accounts"] == n_acc and _nums(f)[0] == before[0]


_ACCOUNT_TABLES = ("host_account", "account_finding", "account_collect_host", "activity_log")


def _snapshot(f):
    return ([f.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _ACCOUNT_TABLES],
            sorted(account_inventory.get_excluded_serials(f.conn)))


def _logs(f):
    return [dict(r) for r in f.conn.execute(
        "SELECT username, action, path FROM activity_log WHERE action LIKE 'account_%' ORDER BY id")]


def test_排除與納回_寫活動紀錄(make):
    f = make(2)
    f.collect()
    ip = f.ips[0]
    _second_row(f, "A-1B", ip, "other-host")
    n = [f.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE ip = ?", (ip,)).fetchone()[0]
         for t in _ACCOUNT_TABLES[:3]]
    assert all(n)
    account_inventory.set_host_excluded(f.conn, "A-1", True, actor="alice")
    account_inventory.set_host_excluded(f.conn, "A-1", False, actor="bob")
    out, back = _logs(f)
    assert (out["username"], out["action"]) == ("alice", "account_exclude")
    for part in ("A-1", ip, f"host_account {n[0]}", f"account_finding {n[1]}", f"account_collect_host {n[2]}",
                 "同位址仍在稽核：無"):
        assert part in out["path"], out["path"]
    assert (back["username"], back["action"]) == ("bob", "account_include")
    for part in ("A-1", ip, "host_account 0", "account_finding 0", "account_collect_host 0"):
        assert part in back["path"], back["path"]


def test_排除時同位址另有登記_紀錄寫出是誰_清掉零筆(make):
    f = make(1)
    f.collect()
    _second_row(f, "A-1B", f.ips[0], "app1")
    f.conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'A-1B'")
    f.conn.commit()
    account_inventory.set_host_excluded(f.conn, "A-1", True, actor="alice")
    path = _logs(f)[0]["path"]
    assert "host_account 0" in path and "同位址仍在稽核：A-1B" in path, path


@pytest.mark.parametrize("sql", [
    "CREATE TRIGGER boom BEFORE DELETE ON account_collect_host BEGIN SELECT RAISE(ABORT, 'boom'); END",
    "CREATE TRIGGER boom BEFORE INSERT ON activity_log BEGIN SELECT RAISE(ABORT, 'boom'); END",
    "CREATE TRIGGER boom BEFORE DELETE ON account_collect_host BEGIN SELECT RAISE(IGNORE); END",
], ids=["清除中途出錯", "寫紀錄出錯", "清完讀回還有資料"])
def test_排除中途出錯_排除清單與資料與紀錄都不變(make, sql):
    f = make(1)
    f.collect()
    before = _snapshot(f)
    f.conn.execute(sql)
    f.conn.commit()
    with pytest.raises((sqlite3.DatabaseError, RuntimeError)):
        account_inventory.set_host_excluded(f.conn, "A-1", True, actor="alice")
    assert not f.conn.in_transaction
    assert _snapshot(f) == before


def test_端點_紀錄帶登入者_查無序號404(tmp_path):
    import api
    import auth
    from fastapi.testclient import TestClient

    p = tmp_path / "t.db"
    db.init_db(p)

    def _ov():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _ov
    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        c = db.get_connection(p)
        db.create_user(c, "tester", auth.hash_password("test-password-123"))
        db.insert_hardware(c, asset_serial="A-1", hostname="h", ip="10.99.0.101", collect_ok=1)
        c.commit()
        assert client.post("/api/auth/login",
                           json={"username": "tester", "password": "test-password-123"}).status_code == 200
        assert client.put("/api/accounts/exclude", json={"asset_serial": "A-9", "exclude": True}).status_code == 404
        assert client.put("/api/accounts/exclude", json={"asset_serial": "A-1", "exclude": True}).status_code == 200
        rows = c.execute("SELECT username, path FROM activity_log WHERE action = 'account_exclude'").fetchall()
        assert [r["username"] for r in rows] == ["tester"] and "A-1" in rows[0]["path"]
        c.execute("CREATE TRIGGER boom BEFORE INSERT ON activity_log WHEN NEW.action LIKE 'account_%' "
                  "BEGIN SELECT RAISE(ABORT, 'boom'); END")
        c.commit()
        assert client.put("/api/accounts/exclude", json={"asset_serial": "A-1", "exclude": False}).status_code == 500
        assert account_inventory.get_excluded_serials(c) == {"A-1"}
        c.close()
    finally:
        api.app.dependency_overrides.clear()


def test_取消納管紀錄位址帶空白_核對跟畫面同一個判法(make):
    f = make(2)
    f.collect()
    _audit(f, f.ips[0] + " ", "revoke", 1, "2026-12-01 01:00:00")
    _audit(f, f.ips[0], "manual", 1, "2026-12-02 01:00:00")
    _probe_fail(f, "A-1")
    assert f.summary()["unreachable_machines"] == 1
    fails, bad = _vn(f)
    assert fails == 0, bad


def test_沒有納管稽核表_核對不炸(make):
    f = make(2)
    f.collect()
    _probe_fail(f, "A-1")
    f.conn.execute("DROP TABLE onboard_audit")
    f.conn.commit()
    fails, bad = _vn(f)
    assert fails == 0 and f.summary()["unreachable_machines"] == 1, bad

def test_連不到的主機不算需要root(make):
    f = make(2)
    f.collect()
    f.conn.execute("UPDATE account_collect_host SET needs_root = 1 WHERE ip = ?", (f.ips[0],))
    f.conn.commit()
    assert f.summary()["hosts_needing_root"] == 1
    _probe_fail(f, "A-1")
    assert f.summary()["hosts_needing_root"] == 0


def test_釋放重複序號前凍結_連不到主機的舊發現不復活(make, monkeypatch):
    import host_release
    import system_stats

    f = make(1)
    _hostname_mode(f, monkeypatch)
    ip = f.ips[0]
    _second_row(f, "A-1B", ip, "app1")
    f.collect()
    f.conn.execute("UPDATE account_collect_runs SET started_at = '2026-12-27 01:00:00', finished_at = '2026-12-27 01:05:00' WHERE id = 1")
    f.conn.execute("UPDATE account_finding SET created_at = '2026-12-27 01:02:00' WHERE run_id = 1")
    f.dirty.discard(ip)
    f.collect()
    f.conn.execute("UPDATE account_collect_runs SET started_at = '2026-12-28 01:00:00', finished_at = '2026-12-28 01:05:00' WHERE id = 2")
    f.conn.execute("UPDATE host_account SET last_seen = '2026-12-28 01:02:00' WHERE ip = ?", (ip,))
    f.conn.execute("DELETE FROM account_collect_host")          # 升版前的舊庫
    _probe_fail(f, "A-1")
    _probe_fail(f, "A-1B")
    assert f.fails() == []
    key = system_stats.machine_key("app1", ip, "A-1")
    fp = host_release.preview(f.conn, key, ["A-1"])["fingerprint"]
    host_release.release(f.conn, key, ["A-1"], actor="admin", confirm="釋放", fingerprint=fp)
    fleet_cache.clear()
    assert f.fails() == []


def test_現況釘住_釋放後保留列從沒試連_舊發現不再算(make, monkeypatch):
    """入口盤點 k：釋放／併號不移交試連失敗狀態（危險區 D4，這一版不改）。改了這支要跟著改。"""
    import host_release
    import system_stats

    f = make(1)
    _hostname_mode(f, monkeypatch)
    ip = f.ips[0]
    _second_row(f, "A-1B", ip, "app1")
    f.collect()
    _probe_fail(f, "A-1")
    assert f.fails() == [ip] and f.summary()["unreachable_machines"] == 1
    key = system_stats.machine_key("app1", ip, "A-1")
    fp = host_release.preview(f.conn, key, ["A-1"])["fingerprint"]
    res = host_release.release(f.conn, key, ["A-1"], actor="admin", confirm="釋放", fingerprint=fp)
    fleet_cache.clear()
    assert f.fails() == [] and f.summary()["unreachable_machines"] == 0
    host_release.restore(f.conn, res["audit_ids"][0], actor="admin")
    fleet_cache.clear()
    assert f.fails() == [ip] and f.summary()["unreachable_machines"] == 1


def _audit(f, ip, trigger, ok, at):
    f.conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, "
                   "message, created_at) VALUES (?, 'linux', 'x', ?, 'admin', ?, 'done', '', ?)", (ip, trigger, ok, at))
    f.conn.commit()


def test_取消納管後驗證失敗蓋掉原因_仍不算_重新納管後才算(make):
    f = make(2)
    ip1, ip2 = f.ips
    f.collect()
    _audit(f, ip1, "manual", 1, "2026-12-01 01:00:00")
    _audit(f, ip1, "revoke", 1, "2026-12-02 01:00:00")
    _audit(f, ip1, "manual", 0, "2026-12-03 01:00:00")          # 之後手動驗證失敗
    _probe_fail(f, "A-1", error="收集失敗：收到欄位=0 個")
    assert _nums(f) == (1, 1, 1, 0) and f.fails() == [ip2]
    fails, bad = _vn(f)
    assert fails == 0, bad
    _audit(f, ip1, "manual", 1, "2026-12-04 01:00:00")          # 重新納管成功後又收不到
    assert _nums(f) == (2, 2, 2, 1)


def test_連得上但收集失敗_照樣算連不到_依據照原文(make):
    f = make(2)
    f.collect()
    _probe_fail(f, "A-1", error="收集失敗：送出平台=linux、收到欄位=0 個")
    assert account_inventory.unreachable_list(f.conn)[0]["reason"] == "收集失敗：送出平台=linux、收到欄位=0 個"


def test_月報台數口徑_設備證據開著才寫那一級(make):
    f = make(1)
    assert "設備收集" in monthly_report._assets(f.conn)["data"]["台數口徑"]
    db.set_setting(f.conn, "existence_device_evidence", "0")
    fleet_cache.clear()
    assert "設備收集" not in monthly_report._assets(f.conn)["data"]["台數口徑"]


def test_現況釘住_試連失敗的空殼併進從沒試連的列_舊發現不再算(make, monkeypatch):
    """入口盤點 k（併號）：併號不移交試連失敗狀態（危險區 D4，這一版不改）。改了這支要跟著改。"""
    import dyn_shell

    f = make(1)
    _hostname_mode(f, monkeypatch)
    ip = f.ips[0]
    f.conn.execute("UPDATE hardware SET asset_serial = 'DYN-112233', os = 'RHEL 9', asset_status = NULL WHERE asset_serial = 'A-1'")
    db.insert_hardware(f.conn, asset_serial="C-1", hostname="app1", ip=ip, os="RHEL 9", collect_ok=0)
    f.conn.commit()
    f.collect()
    _probe_fail(f, "DYN-112233")
    assert f.fails() == [ip] and f.summary()["unreachable_machines"] == 1
    dyn_shell.apply(f.conn, [{"shell_serial": "DYN-112233", "target_serial": "C-1"}], actor="admin", rebuild=False)
    fleet_cache.clear()
    assert f.fails() == [] and f.summary()["unreachable_machines"] == 0
    aid = f.conn.execute("SELECT MAX(id) FROM shell_merge_audit").fetchone()[0]
    dyn_shell.restore(f.conn, aid, actor="admin")
    fleet_cache.clear()
    assert f.fails() == [ip] and f.summary()["unreachable_machines"] == 1
