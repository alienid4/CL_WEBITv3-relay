"""資產差異＋負責人認領（asset_claim.py，2.079.0）。

釘住：三種差異來源沿用既有判定（existence cia_pending／suspect_offline＋has_cia、measured_mismatch needs=CIA 同一台合一列）、
認領狀態寫入與歷程、驗證（是我的要單位、待釐清要原因、亂打的鍵拒收、上限）、清除、不改 CIA（hardware 不動）、
卡片加總＝列數、API 權限（viewer 不能寫）。範例 IP 只用 10.99.x。
"""
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import asset_claim as AC  # noqa: E402
import db  # noqa: E402

NOW = datetime(2026, 12, 5, 9, 0)


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def fake_sources(monkeypatch, ex_rows, mm_rows):
    import existence
    import measured_mismatch
    monkeypatch.setattr(existence, "compute", lambda conn, now=None, rules=None: {"machines": ex_rows})
    monkeypatch.setattr(measured_mismatch, "corrections", lambda conn: mm_rows)


def _m(key, host, ip, *, has_cia, counted, retired=False, evidence=("scan",), owner=None):
    return {"key": key, "asset_serial": None if not has_cia else f"S-{key}", "hostname": host, "ip": ip, "has_cia": has_cia,
            "counted": counted, "retired": retired, "suspect_offline": (not retired) and not counted,
            "evidence": list(evidence), "last_seen_any": None, "suggested_owner": owner}


def setup(conn, monkeypatch):
    db.insert_hardware(conn, asset_serial="S1", hostname="app01", ip="10.99.1.1")
    conn.execute("UPDATE hardware SET usage_unit = '應用部' WHERE asset_serial = 'S1'")
    conn.commit()
    ex = [_m("k1", "new01", "10.99.2.1", has_cia=False, counted=True, owner="使用單位：網路科"),   # CIA 沒登記
          _m("k2", "gone01", "10.99.2.2", has_cia=True, counted=False),                          # CIA 有、沒看到
          _m("k3", "ok01", "10.99.2.3", has_cia=True, counted=True),                             # 沒差異
          _m("k4", "old01", "10.99.2.4", has_cia=True, counted=False, retired=True)]             # 退役不列
    mm = [{"asset_serial": "S1", "hostname": "app01", "field": "作業系統", "cia": "Windows", "measured": "RHEL 8", "needs": "CIA"},
          {"asset_serial": "S1", "hostname": "app01", "field": "IP", "cia": "10.99.1.9", "measured": "10.99.1.1", "needs": "CIA"},
          {"asset_serial": "S9", "hostname": "x", "field": "IP", "cia": "a", "measured": "b", "needs": ""}]      # 不用 CIA 改：不列
    fake_sources(monkeypatch, ex, mm)


def test_三種差異來源(conn, monkeypatch):
    setup(conn, monkeypatch)
    v = AC.view(conn, NOW)
    kinds = {r["key"]: r["kind"] for r in v["rows"]}
    assert kinds == {"ex:k1": "unregistered", "ex:k2": "offline", "mm:S1": "mismatch"}
    mm = next(r for r in v["rows"] if r["key"] == "mm:S1")
    assert "作業系統" in mm["diff"] and "IP" in mm["diff"] and mm["suggest"] == "應用部" and mm["ip"] == "10.99.1.1"
    assert next(r for r in v["rows"] if r["key"] == "ex:k1")["suggest"] == "網路科"
    s = v["summary"]
    assert s["total"] == 3 == sum(s["by_kind"].values()) == sum(s["by_status"].values()) == s["needs_action"]
    assert [r["__no"] for r in v["rows"]] == [1, 2, 3]


def test_認領與歷程_不改CIA(conn, monkeypatch):
    setup(conn, monkeypatch)
    before = [tuple(r) for r in conn.execute("SELECT * FROM hardware")]
    AC.set_claims(conn, ["ex:k1", "mm:S1"], "mine", unit="網路科", note="", by="u1", now=NOW)
    conn.commit()
    AC.set_claims(conn, ["ex:k1"], "unclear", note="兩個單位都說不是", by="u1", now=NOW)
    conn.commit()
    rows = {r["key"]: r for r in AC.items(conn, NOW)}
    assert rows["ex:k1"]["status"] == "unclear" and rows["ex:k1"]["claimed_by"] == "u1"
    assert rows["mm:S1"]["status_label"] == "是我的" and rows["mm:S1"]["unit"] == "網路科"
    h = AC.history(conn, "ex:k1")["items"]
    assert [x["after_status"] for x in h] == ["unclear", "mine"] and h[0]["before_status"] == "mine"
    assert h[0]["before_unit"] == "網路科" and "未登錄 CIA" in h[0]["diff"]
    assert [tuple(r) for r in conn.execute("SELECT * FROM hardware")] == before
    AC.set_claims(conn, ["ex:k1"], "", by="u1", now=NOW)      # 清除（連單位、備註）
    conn.commit()
    r = {r["key"]: r for r in AC.items(conn, NOW)}["ex:k1"]
    assert r["status"] == "" and r["unit"] == "" and r["note"] == ""


def test_驗證(conn, monkeypatch):
    setup(conn, monkeypatch)
    with pytest.raises(ValueError, match="負責單位"):
        AC.set_claims(conn, ["ex:k1"], "mine", unit="", by="u")
    with pytest.raises(ValueError, match="原因"):
        AC.set_claims(conn, ["ex:k1"], "unclear", note="", by="u")
    with pytest.raises(ValueError, match="原因"):
        AC.set_claims(conn, ["ex:k1"], "not_mine", note="", by="u")
    with pytest.raises(ValueError, match="不在差異清單"):
        AC.set_claims(conn, ["ex:nope"], "not_mine", note="x", by="u")
    with pytest.raises(ValueError, match="不認得"):
        AC.set_claims(conn, ["ex:k1"], "maybe", by="u")
    with pytest.raises(ValueError, match="沒有選"):
        AC.set_claims(conn, [], "not_mine", note="x", by="u")
    with pytest.raises(ValueError, match="最多"):
        AC.set_claims(conn, [f"k{i}" for i in range(AC.MAX_KEYS + 1)], "not_mine", note="x", by="u")
    with pytest.raises(ValueError, match="是誰"):
        AC.set_claims(conn, ["ex:k1"], "not_mine", note="x", by="")
    with pytest.raises(ValueError, match="200"):
        AC.set_claims(conn, ["ex:k1"], "not_mine", note="長" * 201, by="u")


def test_沒認領過不建表(conn, monkeypatch):
    setup(conn, monkeypatch)
    AC.view(conn, NOW)
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='asset_claim'").fetchone() is None
    assert AC.history(conn, "ex:k1")["items"] == []


def test_別人標的只有本人或管理員能改_沒變略過(conn, monkeypatch):
    setup(conn, monkeypatch)
    AC.set_claims(conn, ["ex:k1"], "mine", unit="網路科", by="u1", now=NOW)
    conn.commit()
    with pytest.raises(ValueError, match="別人標記"):
        AC.set_claims(conn, ["ex:k1"], "", by="u2", now=NOW)
    AC.set_claims(conn, ["ex:k1"], "not_mine", note="其實是系統科", by="admin", is_admin=True, now=NOW)
    conn.commit()
    r = AC.set_claims(conn, ["ex:k1"], "not_mine", note="其實是系統科", by="admin", is_admin=True, now=NOW)
    assert r["updated"] == 0 and r["skipped"] == 1
    assert len(AC.history(conn, "ex:k1")["items"]) == 2


def test_差異內容變了回到未認領(conn, monkeypatch):
    setup(conn, monkeypatch)
    AC.set_claims(conn, ["mm:S1"], "mine", unit="應用部", by="u1", now=NOW)
    conn.commit()
    import measured_mismatch
    monkeypatch.setattr(measured_mismatch, "corrections", lambda conn: [
        {"asset_serial": "S1", "hostname": "app01", "field": "作業系統", "cia": "Windows", "measured": "RHEL 9", "needs": "CIA"}])
    r = {x["key"]: x for x in AC.items(conn, NOW)}["mm:S1"]
    assert r["status"] == "" and r["reopened"] and r["has_history"]
    assert AC.view(conn, NOW)["summary"]["reopened"] == 1
    AC.set_claims(conn, ["mm:S1"], "mine", unit="應用部", by="u9", now=NOW)   # 差異已變：別人可以重新認領


def test_U26_掃描沒涵蓋與叢集VIP另列_不算差異(conn, monkeypatch):
    import ipaddress
    import scan_scope
    db.insert_hardware(conn, asset_serial="S5", hostname="db01", ip="10.99.5.1")
    conn.execute("UPDATE hardware SET big_ip_vip = '10.99.5.100' WHERE asset_serial = 'S5'")
    for cidr in ("10.99.7.0/24", "10.99.8.0/24"):                                   # 公司網段表有這兩段（10.99.9.x 不在表上）
        conn.execute("INSERT INTO network_segment (cidr, raw_cidr) VALUES (?, ?)", (cidr, cidr))
    conn.commit()
    ex = [{**_m("v1", "AGV-X", "10.99.5.100", has_cia=False, counted=False), "suspect_offline": False,
           "cluster_vip": True, "vip_of": "S5"},                                     # existence 判定是 S5 的 VIP（U26 全站口徑）
          _m("n1", "new02", "10.99.6.1", has_cia=False, counted=True),            # 真的未登錄
          _m("o1", "sw01", "10.99.7.1", has_cia=True, counted=False),            # 從沒掃過的網段
          _m("o2", "srv02", "10.99.8.1", has_cia=True, counted=False),           # 有掃過、沒看到
          _m("o3", "typo", "10.99.9.1", has_cia=True, counted=False),            # 不在網段表（可能 IP 打錯）：留在差異
          _m("o4", "bad", "DHCP", has_cia=True, counted=False)]                  # IP 不合法：留在差異
    fake_sources(monkeypatch, ex, [])
    monkeypatch.setattr(scan_scope, "recent_coverage", lambda conn, days=None, now=None: {
        "nets": [ipaddress.ip_network("10.99.8.0/24")], "probed": set(), "alive": {}, "has_evidence": True})
    v = AC.view(conn, NOW)
    kinds = {r["key"]: r["kind"] for r in v["rows"]}
    assert kinds == {"ex:v1": "vip", "ex:n1": "unregistered", "ex:o1": "uncovered", "ex:o2": "offline",
                     "ex:o3": "offline", "ex:o4": "offline"}
    s = v["summary"]
    assert (s["total"], s["not_diff"], s["needs_action"]) == (4, 2, 4)
    with pytest.raises(ValueError):                                              # 不算差異的列不能認領
        AC.set_claims(conn, ["ex:o1"], "mine", unit="網路科", by="admin", now=NOW)
    assert "S5" in next(r for r in v["rows"] if r["key"] == "ex:v1")["diff"]
