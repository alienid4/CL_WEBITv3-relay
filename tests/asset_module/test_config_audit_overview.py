"""HARDEN-OVERVIEW（2.086.0）：8.2 總覽加最常不合規規則、各平台最舊／最新結果、已納管沒結果的主機。數字＝下鑽。"""
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))
import config_audit as ca  # noqa: E402
import db  # noqa: E402


@pytest.fixture()
def conn():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        ca._ensure(c)
        yield c
        c.close()


def _run(c, host, ip, plat, at, items):
    cur = c.execute("INSERT INTO config_audit_run (file_name, imported_by, imported_at, status, platform, hostname, ip) "
                    "VALUES (?,?,?,?,?,?,?)", (f"{host}.csv", "t", at, "ready", plat, host, ip))
    rid = cur.lastrowid
    for i, (iid, res) in enumerate(items, 1):
        c.execute("INSERT INTO config_audit_item (run_id, seq, item_id, result, name) VALUES (?,?,?,?,?)", (rid, i, iid, res, f"規則{iid}"))
    c.commit()
    return rid


def test_最常不合規規則_台數等於下鑽(conn):
    _run(conn, "TEST-A", "192.0.2.1", "Linux", "2026-12-01 10:00:00", [("L-01", ca.NON_COMPLIANT), ("L-02", ca.COMPLIANT)])
    _run(conn, "TEST-B", "192.0.2.2", "Linux", "2026-12-05 10:00:00", [("L-01", ca.NON_COMPLIANT), ("L-02", ca.NON_COMPLIANT)])
    tr = ca.top_rules(conn)
    assert tr[0] == {"platform": "Linux", "item_id": "L-01", "name": "規則L-01", "hosts": 2}
    assert len(ca.items_across(conn, "Linux", ca.NON_COMPLIANT, "L-01")) == 2
    s = ca.summary(conn)
    lin = [p for p in s["by_platform"] if p["platform"] == "Linux"][0]
    assert lin["oldest"] == "2026-12-01 10:00:00" and lin["newest"] == "2026-12-05 10:00:00"


def test_沒有結果的已納管主機_加總一致(conn, monkeypatch):
    import v2_onboard
    _run(conn, "TEST-A", "192.0.2.1", "Linux", "2026-12-01 10:00:00", [("L-01", ca.COMPLIANT)])
    rows = {"Linux": [{"key": "k1", "name": "test-a.example", "ip": "192.0.2.1", "serial": None},
                      {"key": "k2", "name": "TEST-C", "ip": "192.0.2.3", "serial": "S3"}]}
    monkeypatch.setattr(v2_onboard, "rows_by_family", lambda c, fams, kind: {f: rows.get(f, []) for f in fams})
    g = {f["family"]: f for f in ca.coverage_gap(conn)["families"]}
    assert (g["Linux"]["onboarded"], g["Linux"]["with_result"], g["Linux"]["missing"]) == (2, 1, 1)
    assert g["Linux"]["missing_rows"][0]["name"] == "TEST-C" and g["Windows"]["onboarded"] == 0


def test_檢核修正_同一台同一條多筆只算一台_主機名是IP不算_不跨平台(conn, monkeypatch):
    import v2_onboard
    _run(conn, "TEST-A", "192.0.2.1", "Linux", "2026-12-01 10:00:00", [("L-01", ca.NON_COMPLIANT), ("L-01", "non-compliant")])
    assert ca.top_rules(conn)[0]["hosts"] == 1
    _run(conn, "10.99.0.5", "", "Windows", "2026-12-01 10:00:00", [("W-01", ca.COMPLIANT)])
    rows = {"Linux": [{"key": "k9", "name": "10.99.0.77", "ip": "192.0.2.9", "serial": None}],
            "Windows": [{"key": "k8", "name": "TEST-A", "ip": "192.0.2.8", "serial": None}]}
    monkeypatch.setattr(v2_onboard, "rows_by_family", lambda c, fams, kind: {f: rows.get(f, []) for f in fams})
    g = {f["family"]: f for f in ca.coverage_gap(conn)["families"]}
    assert g["Linux"]["missing"] == 1        # 名字是 IP 形式，不能因為 Windows 那筆 hostname 是 10.x 就算對上
    assert g["Windows"]["missing"] == 1      # Linux 的 TEST-A 不能拿來對 Windows 的 TEST-A
