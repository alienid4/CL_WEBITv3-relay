"""U209：掃不到網段／Level 3 的「IP 落在哪一段」改用索引（scan_gaps._NetIndex）。

只求快、答案不可變：拿原本「逐段比」的寫法當標準答案逐筆比對。範例 IP 只用 10.99.x 與文件用 IPv6。
"""
import ipaddress
import random
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import level3_prep  # noqa: E402
import scan_gaps as sg  # noqa: E402
import scan_scope  # noqa: E402


def linear_seg_of(ip, nets):
    """改之前的寫法（標準答案）。"""
    try:
        a = ipaddress.ip_address(str(ip).strip())
    except (ValueError, TypeError):
        return None
    hits = [(n.prefixlen, cidr) for cidr, n in nets if a.version == n.version and a in n]
    if not hits:
        return None
    return sorted(hits, key=lambda x: (-x[0], x[1]))[0][1]


def _random_nets(rng):
    out = []
    for _ in range(rng.randint(0, 40)):
        plen = rng.choice([0, 8, 16, 22, 23, 24, 25, 28, 31, 32])
        raw = f"10.99.{rng.randint(0, 7)}.{rng.randint(0, 255)}/{plen}"     # 主機位元沒清零：同一段可能有不同寫法
        out.append((raw, ipaddress.ip_network(raw, strict=False)))
    for raw in ("2001:db8::/32", "2001:db8:1::/48", "::/0"):
        if rng.random() < 0.3:
            out.append((raw, ipaddress.ip_network(raw, strict=False)))
    rng.shuffle(out)
    return out


def test_索引查到的段跟逐段比完全相同():
    rng = random.Random(209)
    bad = ["", None, "abc", "10.99.1", "10.99.1.1/24", "0x0a", 5]
    for _ in range(400):
        nets = _random_nets(rng)
        ix = sg._NetIndex(nets)
        ips = [f"10.99.{rng.randint(0, 8)}.{rng.randint(0, 255)}" for _ in range(30)]
        ips += [" 10.99.1.5 ", "10.98.0.1", "2001:db8:1::9", "2001:db9::1", "::1", rng.choice(bad)]
        for ip in ips:
            want = linear_seg_of(ip, nets)
            assert sg._seg_of(ip, ix) == want, (ip, nets)
            assert sg._seg_of(ip, nets) == want, (ip, nets)     # 傳清單的舊呼叫法照樣能用


def _seed(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    scan_scope._ensure(c)
    at = "2026-12-20 01:00:00"
    for cidr in ("10.99.1.0/24", "10.99.1.128/25", "10.99.2.0/24", "10.99.3.0/24", "10.99.0.0/16"):
        c.execute("INSERT INTO network_segment (cidr, raw_cidr, location, environment, category, imported_at) "
                  "VALUES (?,?,?,?,?,?)", (cidr, cidr, "甲地", "測試", "SERVER", at))
        scan_scope.apply_scope(c, [r[0] for r in c.execute("SELECT id FROM network_segment WHERE cidr = ?", (cidr,))])
    for cidr, ok in (("10.99.1.0/24", 1), ("10.99.2.0/24", 0), ("10.99.1.128/25", 1)):
        c.execute("INSERT INTO scan_coverage (scan_time, cidr, ok, created_at) VALUES (?,?,?,?)", (at, cidr, ok, at))
    for i, ip in enumerate(["10.99.1.10", "10.99.1.200", "10.99.2.9,10.99.3.9", "10.99.200.1", "10.98.0.1", "0.0.0.0"]):
        serial = f"H-{i}"
        db.insert_hardware(c, asset_serial=serial, hostname=f"h{i}", ip=ip)
        c.execute("UPDATE hardware SET group_name = 'H3-第三類系統設備', asset_status = '使用中' WHERE asset_serial = ?",
                  (serial,))
    c.commit()
    return c


def test_三份清單改前改後完全相同(tmp_path, monkeypatch):
    c = _seed(tmp_path)
    now = datetime(2026, 12, 21, 8, 0)

    def run():
        return (sg.report(c, only_in_scope=False), sg.report(c), level3_prep.hosts(c, now=now),
                level3_prep.acceptance(c, now=now))

    after = run()
    seen = []

    def old(ip, nets):
        seen.append(ip)
        items = [(cidr, ipaddress.ip_network(cidr, strict=False))
                 for plen in nets.by.values() for d in plen.values() for cidr in d.values()]
        return linear_seg_of(ip, items)

    monkeypatch.setattr(sg, "_seg_of", old)
    before = run()
    assert seen, "舊寫法沒有被走到，這個比對沒有意義"
    assert repr(after) == repr(before)
    assert {r["segment"] for r in after[2]["rows"]} >= {"10.99.1.128/25", "10.99.1.0/24", "10.99.0.0/16"}
