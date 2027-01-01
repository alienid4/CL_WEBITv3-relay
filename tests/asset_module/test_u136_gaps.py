"""W-FIX-U136（6）：獨立審查用突變抓到 0 支紅的缺口，各補一支會紅的行為測試。全部假資料、假位址 10.99.x、不連線。

  1. 不讀 os_cia 欄                     → test_gap_reads_os_cia
  2. latest_run 人工分類列不重判         → test_gap_latest_run_rejudges_overridden_row
  3. 批次 include_ips 預先拒絕清單被丟掉 → test_gap_batch_start_include_ips_prerefused_reported
  4. 疑似設備判斷搶在 VMware 前          → test_gap_vmware_wins_over_suspect
  5. _reopen_suspect 永不重判            → test_gap_reopen_suspect_after_os_fixed
  6. platform_refusal 不帶序號           → test_gap_platform_refusal_by_hostname_uses_serial
  7. verify 批次／自動洩漏檢查被致盲      → test_gap_verify_leak_checks_turn_red
  8. 拿掉位址正規化                      → test_gap_address_normalised
  9. 同址只看第一筆                      → test_gap_same_ip_any_live_row
 10. 位元字樣只認括號版                  → test_gap_bitness_without_brackets
 另：routers/onboard.py batch-probe、precheck 兩支端點的行為測試（疑似設備不登入、原因寫疑似設備不寫 VMware）。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import appliance_suspect as aps  # noqa: E402
import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

REAL_SSH_GATE = True
RHEL = "Red Hat Enterprise Linux 8 (64-bit)"
OTHER = "Other 4.x or later Linux (64-bit)"
P = "10.99.234."
_PW = "p"          # 假的，不會送到任何地方（登入函式全部換掉）


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "g.db"
    db.init_db(p)
    c = db.get_connection(p)
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    aps._reset_for_test()
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    from fleet_cache import clear
    clear()
    yield
    aps._reset_for_test()


def _seed(conn, serial, ip, os_=OTHER, **extra):
    host = extra.pop("hostname", f"h-{serial.lower()}")
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, hostname=host, environment="測試",
                       asset_status=extra.pop("asset_status", "使用中"), collect_ok=extra.pop("collect_ok", 0), **extra)
    conn.commit()


def _scan(conn, *ips):
    for ip in ips:
        conn.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                     "VALUES (datetime('now','localtime'), ?, 1, '22')", (ip,))
    conn.commit()


def _dispatch(conn, *ips):
    cd.run_dispatch(conn, ",".join(ips), prober=lambda ip: [22], ttl_prober=lambda ip: None, gap_seconds=0,
                    ssh_prober=lambda ip, *a, **k: (False, "fake"), winrm_runner=lambda *a, **k: None)
    return {r["ip"]: r for r in cd.latest_run(conn)["results"]}


# 1
def test_gap_reads_os_cia(conn):
    ip = P + "1"
    _seed(conn, "G1", ip, os_=None, os_cia=OTHER)
    assert aps.suspect_reason(conn, [ip]) and "作業系統（CIA）" in aps.suspect_reason(conn, [ip])


# 2
def test_gap_latest_run_rejudges_overridden_row(conn):
    """人工搬到 SSH 收集（os_override）也解不開疑似設備：讀取時依現在的登記重判。"""
    ip = P + "2"
    _seed(conn, "G2", ip, os_=RHEL)
    _scan(conn, ip)
    _dispatch(conn, ip)
    import os_override
    os_override.set_override(conn, "h-g2", ip, "G2", cd.os_type_for_tab(cd.TAB_SSH), None, "測試", "tester")
    conn.execute("UPDATE hardware SET os = ? WHERE asset_serial = 'G2'", (OTHER,))
    conn.commit()
    row = {r["ip"]: r for r in cd.latest_run(conn)["results"]}[ip]
    assert row["tab"] == cd.TAB_SUSPECT and row.get("not_onboardable_kind") == "suspect", row


# 3
def test_gap_batch_start_include_ips_prerefused_reported(conn, monkeypatch):
    import batch_onboard_service as bos
    ip, ok_ip = P + "3", P + "30"
    _seed(conn, "G3", ip)
    _seed(conn, "G30", ok_ip, os_=RHEL)
    _scan(conn, ip, ok_ip)
    started = []
    monkeypatch.setattr(bos.threading, "Thread",
                        lambda *a, **k: type("T", (), {"start": lambda self: started.append(k)})())
    import db as _db
    monkeypatch.setattr(_db, "get_db_path", lambda: ":memory:")
    out = bos.start(conn, [ip, ok_ip], "root", ["FAKE-PW"], False, "tester", include_ips=[ip])
    assert started and out["will_run"] == [ok_ip], out
    refused = {r["ip"]: r["reason"] for r in out.get("refused") or []}
    assert ip in refused and "疑似設備" in refused[ip], out


# 4
def test_gap_vmware_wins_over_suspect(conn):
    """同一台同時是 VMware（用途寫 ESXi 主機）又寫泛稱 OS：各入口一律講 VMware。"""
    ip = P + "4"
    _seed(conn, "G4", ip, asset_purpose="ESXi 主機")
    why = oe.platform_refusal(conn, ip, ip, "linux")
    assert why and oe.is_vmware_text(why) and "疑似設備" not in why, why
    lt = oe.login_target_refusal(conn, ip)[1]
    assert lt and "疑似設備" not in lt, lt


# 5
def test_gap_reopen_suspect_after_os_fixed(conn):
    ip = P + "5"
    _seed(conn, "G5", ip)
    _scan(conn, ip)
    rows = _dispatch(conn, ip)
    assert rows[ip]["tab"] == cd.TAB_SUSPECT
    conn.execute("UPDATE hardware SET os = ? WHERE asset_serial = 'G5'", (RHEL,))
    conn.commit()
    row = {r["ip"]: r for r in cd.latest_run(conn)["results"]}[ip]
    assert row["tab"] == cd.TAB_SSH and row.get("not_onboardable_kind") != "suspect", row


# 6
def test_gap_platform_refusal_by_hostname_uses_serial(conn, monkeypatch):
    """打主機名稱（不是 IP）納管：用名稱對到的登記序號判疑似設備。
    後面那道 win_onboard.refusal（帶登記）也會擋——這裡把它關掉，只驗 platform_refusal 自己這一層（雙層都要在）。"""
    import win_onboard
    monkeypatch.setattr(win_onboard, "refusal", lambda *a, **k: None)
    _seed(conn, "G6", P + "6", hostname="g6-app")
    why = oe.platform_refusal(conn, None, "g6-app", "linux")
    assert why and "疑似設備" in why, why


# 7
def test_gap_verify_leak_checks_turn_red(conn, monkeypatch):
    """批次可跑清單／排程候選裡混進疑似設備時，verify 那兩條要紅（不是被自己的資料來源致盲）。"""
    import auto_onboard as ao
    import batch_onboard_service as bos
    import verify_numbers as vn
    ip = P + "7"
    _seed(conn, "G7", ip)
    _scan(conn, ip)
    _dispatch(conn, ip)
    monkeypatch.setattr(bos, "classify_targets", lambda c, ips: {"run": [{"ip": ip}]})
    monkeypatch.setattr(ao, "find_candidates", lambda c, **k: [{"ip": ip, "platform": "linux"}])
    out = {r["name"]: r["ok"] for r in vn.check_appliance_suspect(conn)}
    assert out["批次自動納管可跑清單沒有疑似設備"] is False, out
    assert out["排程自動納管可跑候選沒有疑似設備"] is False, out


# 8
def test_gap_address_normalised(conn):
    ip = P + "8"
    _seed(conn, "G8", ip)
    assert aps.suspect_reason(conn, ["::ffff:" + ip]), "IPv4-mapped 寫法要折回同一個位址"


# 9
def test_gap_same_ip_any_live_row(conn):
    """同一個位址兩筆現役登記：第一筆寫 RHEL、第二筆寫泛稱——任一筆命中就算。"""
    ip = P + "9"
    _seed(conn, "G9A", ip, os_=RHEL)
    _seed(conn, "G9B", ip, os_=OTHER)
    assert aps.suspect_reason(conn, [ip])


# 10
@pytest.mark.parametrize("text", ["Linux 64-bit", "Linux x86_64", "Linux 32-bit", "Linux x64"])
def test_gap_bitness_without_brackets(text):
    assert aps.text_hit(text) == "linux", text


# 端點：batch-probe（routers/onboard.py 約 626）、precheck（約 692）
class _Body:
    def __init__(self, **k):
        self.__dict__.update(k)


def test_endpoint_batch_probe_suspect_not_logged_in(conn, monkeypatch):
    import onboard_engine
    from routers import onboard as r_onboard
    ip, ok_ip = P + "20", P + "21"
    _seed(conn, "G20", ip)
    _seed(conn, "G21", ok_ip, os_=RHEL)
    seen = []
    monkeypatch.setattr(onboard_engine, "batch_probe_credentials",
                        lambda targets, **k: [seen.append(t["ip"]) or {"ip": t["ip"], "matched_password_index": None}
                                              for t in targets])
    out = r_onboard.onboard_batch_probe(_Body(ips=[ip, ok_ip], username="root", passwords=["FAKE-PW"]), None, conn)
    assert seen == [ok_ip], seen
    row = next(r for r in out["results"] if r["ip"] == ip)
    assert "疑似設備" in row["refusal"] and row["vmware"] is False and row["vmware_unknown"] is False, row


def test_endpoint_precheck_suspect_not_logged_in(conn, monkeypatch):
    import precheck_service
    from routers import onboard as r_onboard
    ip, ok_ip = P + "22", P + "23"
    _seed(conn, "G22", ip)
    _seed(conn, "G23", ok_ip, os_=RHEL)
    seen = []

    def _run(ips, *a, **k):
        seen.extend(ips)
        return {"results": [], "auto_stopped": False, "auth_rejected": 0}
    monkeypatch.setattr(precheck_service, "run", _run)
    import onboard_engine
    monkeypatch.setattr(onboard_engine, "resolve_collector_ip", lambda c: "10.99.0.9")
    out = r_onboard.onboard_precheck(_Body(ips=[ip, ok_ip], username="root", password=_PW, platform="linux"),
                                     None, conn)
    assert seen == [ok_ip], seen
    row = next(r for r in out["results"] if r["ip"] == ip)
    assert "疑似設備" in row["reason"] and row["vmware"] is False and row["vmware_unknown"] is False, row


# 另：device_ok 名單守門改用語法樹——`device_ok=1`、`device_ok=flag`（變數）、`**{"device_ok": True}` 也抓得到
def test_device_ok_ast_guard():
    import ast
    hits = {}
    for p in BACKEND.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        n = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                n += sum(1 for kw in node.keywords if kw.arg == "device_ok"
                         and not (isinstance(kw.value, ast.Constant) and kw.value.value is False))
            elif isinstance(node, ast.Constant) and node.value == "device_ok":
                n += 1
        if n:
            hits[p.relative_to(BACKEND).as_posix()] = n
    assert hits == {"hmc_schedule.py": 1, "san_schedule.py": 1, "routers/assets.py": 1, "routers/flash.py": 2,
                    "routers/system.py": 1, "routers/vios.py": 1,
                    # login_target_refusal 把自己的參數原樣往下傳給 login_targets（不是新開的口）
                    "onboard_eligibility.py": 1}, hits