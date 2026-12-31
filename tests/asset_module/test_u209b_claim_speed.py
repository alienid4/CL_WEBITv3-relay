"""U209：差異認領／系統校正少查、少解析，答案不可變。

1. 「IP 有沒有落在公司網段」改用索引，對照原本逐段比。
2. 沒有掃描證據的台不再各查一次庫（dyn_shell.scanned_serials），對照逐台都查的舊寫法。
範例 IP 只用 10.99.x。
"""
import ipaddress
import json
import random
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import asset_claim as AC  # noqa: E402
import db  # noqa: E402
import dyn_shell  # noqa: E402
import measured_mismatch  # noqa: E402
import scan_gaps  # noqa: E402

NOW = datetime(2026, 12, 21, 8, 0)


def test_有沒有落在任何網段跟逐段比相同():
    rng = random.Random(2091)
    for _ in range(300):
        segs = [ipaddress.ip_network(f"10.99.{rng.randint(0, 6)}.{rng.randint(0, 255)}/{rng.choice([16, 22, 24, 26, 32])}",
                                     strict=False) for _ in range(rng.randint(0, 25))]
        if rng.random() < 0.3:
            segs.append(ipaddress.ip_network("2001:db8::/32"))
        ix = scan_gaps._NetIndex([(str(n), n) for n in segs])
        for _ in range(40):
            a = ipaddress.IPv4Address(f"10.{rng.choice([98, 99])}.{rng.randint(0, 7)}.{rng.randint(0, 255)}")
            assert (ix.find(a) is not None) == any(a in n for n in segs), (a, segs)


def _seed(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    for i in range(12):
        db.insert_hardware(c, asset_serial=f"S-{i}", hostname=f"h{i}", ip=f"10.99.1.{i + 1}", os="Windows Server 2019",
                           asset_status="使用中")
    db.insert_hardware(c, asset_serial="S-0B", hostname="h0", ip="10.99.1.1", asset_status="使用中")   # 跟 S-0 同一台
    c.execute("INSERT INTO network_segment (cidr, raw_cidr, imported_at) VALUES ('10.99.1.0/24','10.99.1.0/24','2026-12-20')")
    for serial, at, obs in (("S-0B", "2026-12-18 01:00:00", {"hostname": "other0", "ip": "10.99.1.1"}),
                            ("S-3", "2026-12-19 01:00:00", {"hostname": "h3", "ip": "10.99.1.99", "os": "Linux"}),
                            ("S-5", "2026-12-19 01:00:00", {"hostname": "zzz"}),
                            ("S-5", "2026-12-20 01:00:00", {"hostname": "h5", "mac": "00:00:5e:00:53:01"})):
        hid = c.execute("SELECT id FROM hardware WHERE asset_serial = ?", (serial,)).fetchone()[0]
        c.execute("INSERT INTO source_record (source, source_key, payload, resolved_hardware_id, collected_at) "
                  "VALUES ('dynassets', ?, ?, ?, ?)", (f"{serial}-{at}", json.dumps(obs), hid, at))
    c.execute("UPDATE hardware SET hostname_observed = 'h7-real' WHERE asset_serial = 'S-7'")        # 只有收集回報的主機名
    c.commit()
    return c


def test_掃描證據清單只含有紀錄的登記(tmp_path):
    c = _seed(tmp_path)
    assert dyn_shell.scanned_serials(c) == {"S-0B", "S-3", "S-5"}


def test_先撈清單跟逐台查的結果完全相同(tmp_path):
    c = _seed(tmp_path)
    scanned = dyn_shell.scanned_serials(c)
    hws = [dict(r) for r in c.execute("SELECT * FROM hardware")]
    for hw in hws:
        for serials in ([hw["asset_serial"]], ["S-0", "S-0B"]):
            assert dyn_shell.observed_facts(c, serials, hw, scanned) == dyn_shell.observed_facts(c, serials, hw)


def test_系統校正與差異認領改前改後完全相同(tmp_path, monkeypatch):
    c = _seed(tmp_path)

    def run():
        return (measured_mismatch.rows(c), measured_mismatch.corrections(c), AC.view(c, NOW))

    after = run()
    monkeypatch.setattr(dyn_shell, "scanned_serials", lambda conn: None)      # 回到「逐台都查」
    before = run()
    assert repr(after) == repr(before)
    keys = {r["asset_serial"] for r in after[0]}
    assert {"S-3", "S-7"} <= keys, "掃描證據與收集主機名的列要出現，否則這個比對沒有意義"


def test_沒掃描涵蓋過的網段判定不變(tmp_path, monkeypatch):
    """CIA 有、沒看到的主機：IP 全在公司網段配置表內且沒涵蓋過＝uncovered；任一個在表外＝offline。"""
    c = _seed(tmp_path)
    import existence
    import scan_scope
    scan_scope._ensure(c)

    def m(key, ip):
        return {"key": key, "asset_serial": key, "hostname": key, "ip": ip, "has_cia": True, "counted": False,
                "retired": False, "suspect_offline": True, "evidence": [], "last_seen_any": None, "suggested_owner": None}

    monkeypatch.setattr(existence, "compute", lambda conn, now=None, rules=None: {"machines": [
        m("in1", "10.99.1.50"), m("in2", "10.99.1.51,10.99.1.52"), m("half", "10.99.1.53,10.99.9.9"), m("out", "10.99.9.8")]})
    c.execute("INSERT INTO scan_coverage (scan_time, cidr, ok, created_at) VALUES ('2026-12-20 01:00:00','10.99.200.0/24',1,'2026-12-20')")
    c.commit()
    got = {r["hostname"]: r["kind"] for r in AC.raw_items(c, NOW) if r["key"].startswith("ex:")}
    assert got == {"in1": "uncovered", "in2": "uncovered", "half": "offline", "out": "offline"}
