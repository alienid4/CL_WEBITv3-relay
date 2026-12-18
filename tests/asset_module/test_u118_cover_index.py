"""W-U118：6.1 納管作業／8.3 EOS／2.1 主機查詢進頁慢——「位址落在哪個網段、那段最近一次掃完是何時」改查表。

原本 existence._compute（每台在不在）與 v2_onboard.alive_map（待納管存活欄）對每個位址把全部網段逐一 `a in net`
（正式機約 443 段 × 幾千個位址），改用 net_cover.CoverIndex。這裡釘住：
  1. CoverIndex.best 跟逐段比對**完全相同**（隨機大量、IPv4／IPv6 混合、重疊網段、同起點不同長度、主機位元沒清的網段）。
  2. 整支 existence._compute 與 alive_map 的輸出，用新查表與「原本逐段比對」各算一次，逐欄全等（台數、狀態、時間、依據都不變）。
  3. 呼叫端真的走查表（有人改回逐段比對就紅），而且查表速度跟網段數無關（寬鬆上限，推估值、待主管決定）。
全部用 10.99.x／文件用 IPv6 位址；不連任何主機。
"""
import ipaddress
import random
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import existence  # noqa: E402
import net_cover  # noqa: E402
import v2_onboard  # noqa: E402


class NaiveCover:
    """原本的寫法（修前）：逐段 `a in net`，取所有涵蓋它的網段時間的最大值。拿來當對照組。"""

    def __init__(self, cover):
        self.cover = list(cover)

    def best(self, a):
        best = None
        for net, t in self.cover:
            if a in net and (best is None or t > best):
                best = t
        return best

    def best_str(self, ip):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        return self.best(a)


def _rand_cover(rng, n):
    out = []
    for _ in range(n):
        if rng.random() < 0.8:
            pl = rng.choice([8, 16, 20, 22, 23, 24, 24, 24, 25, 26, 28, 30, 32])
            base = (10 << 24) | (99 << 16) | rng.randrange(0, 1 << 16)
            net = ipaddress.ip_network(f"{ipaddress.IPv4Address(base)}/{pl}", strict=False)
        else:
            pl = rng.choice([32, 48, 64, 96, 120, 128])
            base = (0x20010DB8 << 96) | rng.randrange(0, 1 << 24)
            net = ipaddress.ip_network(f"{ipaddress.IPv6Address(base)}/{pl}", strict=False)
        out.append((net, f"2026-12-{rng.randrange(1, 28):02d} {rng.randrange(0, 24):02d}:00:00"))
    return out


def _rand_addr(rng):
    if rng.random() < 0.85:
        return ipaddress.IPv4Address((10 << 24) | (99 << 16) | rng.randrange(0, 1 << 16))
    if rng.random() < 0.5:
        return ipaddress.IPv4Address(rng.randrange(0, 1 << 32))
    return ipaddress.IPv6Address((0x20010DB8 << 96) | rng.randrange(0, 1 << 24))


@pytest.mark.parametrize("seed", range(8))
def test_查表結果跟逐段比對完全相同_隨機(seed):
    rng = random.Random(seed)
    cover = _rand_cover(rng, rng.choice([0, 1, 5, 60, 450]))
    idx, ref = net_cover.CoverIndex(cover), NaiveCover(cover)
    for _ in range(3000):
        a = _rand_addr(rng)
        assert idx.best(a) == ref.best(a), (str(a), seed)


def test_查表邊界():
    cover = [(ipaddress.ip_network("10.99.1.0/24"), "2026-12-01 01:00:00"),
             (ipaddress.ip_network("10.99.1.0/25"), "2026-12-03 01:00:00"),        # 同起點、較短段時間較舊
             (ipaddress.ip_network("10.99.1.0/24"), "2026-12-02 01:00:00"),        # 同一段兩筆：取較新
             (ipaddress.ip_network("10.99.0.0/16"), "2026-11-30 01:00:00"),
             (ipaddress.ip_network("10.99.1.77/24", strict=False), "2026-12-04 01:00:00"),   # 主機位元沒清（strict=False 讀進來）
             (ipaddress.ip_network("2001:db8::/64"), "2026-12-05 01:00:00")]
    idx, ref = net_cover.CoverIndex(cover), NaiveCover(cover)
    for s in ("10.99.1.5", "10.99.1.200", "10.99.2.1", "10.98.0.1", "10.99.1.0", "10.99.1.255",
              "2001:db8::1", "::ffff:10.99.1.5", "2001:db9::1"):
        a = ipaddress.ip_address(s)
        assert idx.best(a) == ref.best(a), s
    assert idx.best_str("壞位址") is None and idx.best_str("") is None
    assert idx.best_str("10.99.1.5") == "2026-12-04 01:00:00"
    assert idx.best_str("::ffff:10.99.1.5") is None           # IPv6 對應位址不算在 IPv4 網段（原本 `a in net` 也不算）
    assert net_cover.CoverIndex([]).best(ipaddress.ip_address("10.99.1.5")) is None


# ---------------------------------------------------------------- 整支輸出對照「修前原文」（W-U118-R1）
# 對照組不可以走被測程式的同一條路（審查：同一支 _compute 換查表類別再跑一次，呼叫端寫錯時兩次錯得一樣）。
# 下面兩段是修前（ccc8ebd7 之前）的寫法原文，只抽出跟網段有關的部分；被測程式怎麼改都不會改到它們。
def ref_scan_time_for(cover, latest_scan, ip):
    """existence._compute 修前的 _scan_time_for 原文（cover、latest_scan 改成參數）。"""
    best = None
    if ip:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            a = None
        if a is not None:
            for net, t in cover:
                if a in net and (best is None or t > best):
                    best = t
    return best or latest_scan


def ref_alive_map(conn, rows):
    """v2_onboard.alive_map 修前原文（整支照抄，_ts 用模組自己的）。"""
    import sqlite3
    _ts = v2_onboard._ts
    ips = sorted({r["ip"] for r in rows if r.get("ip")})
    if not ips:
        return {}
    out = {}

    def put(ip, state, at, by):
        if at and (ip not in out or at > out[ip]["at"]):
            out[ip] = {"state": state, "at": at, "by": by}

    for r in rows:
        if r.get("ip") and r.get("open_ports"):
            put(r["ip"], "通", _ts(r.get("collected_at")), "收集")
    seen = {}
    for i in range(0, len(ips), 500):
        part = ips[i:i + 500]
        ph = ",".join("?" * len(part))
        try:
            for ip, t in conn.execute(f"SELECT ip, MAX(scan_time) FROM scan_history WHERE ip IN ({ph}) "
                                      f"AND COALESCE(scan_ok, 1) = 1 GROUP BY ip", part):
                seen[ip] = _ts(t)
                put(ip, "通", _ts(t), "網路掃描")
        except sqlite3.OperationalError:
            pass
        try:
            for x in conn.execute(
                    f"SELECT ip, result, r.finished_at, r.started_at FROM alive_check_item i JOIN alive_check_run r ON r.id = i.run_id "
                    f"WHERE ip IN ({ph}) AND COALESCE(i.verdict, '') NOT LIKE '沿用%'", part):
                st = {"alive": "通", "no_response": "不通"}.get(x[1], "無法判斷")
                put(x[0], st, _ts(x[2] or x[3]), "偵測存活")
        except sqlite3.OperationalError:
            pass
    cov = []
    try:
        for c, t in conn.execute("SELECT cidr, MAX(scan_time) FROM scan_coverage WHERE ok = 1 GROUP BY cidr"):
            try:
                cov.append((ipaddress.ip_network(c, strict=False), _ts(t)))
            except ValueError:
                continue
    except sqlite3.OperationalError:
        pass
    for ip in ips:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        last = max((t for n, t in cov if a in n), default="")
        if last and last > seen.get(ip, ""):
            put(ip, "不通", last, "網路掃描")
    return out


SEGS = ["10.99.10.0/24", "10.99.11.0/24", "10.99.11.0/25", "10.99.12.0/23", "10.99.0.0/16", "10.99.20.0/24", "10.99.30.0/26",
        "2001:db8::/64"]
#: 會「誤入」的位址：IPv6 寫法的 ::10.99.77.5 整數值跟 10.99.77.5 一樣，拿掉版本檢查就會被當成落在 10.99.77.0/24（只在第一輪掃過）。
#: ::10.99.77.5 三輪都有掃描紀錄（正確：沒有任何網段涵蓋→用最新一批＝第三輪；誤入：用第一輪）；::10.99.77.6 完全沒有掃描紀錄
#: （正確：存活欄沒有資料；誤入：被推成「不通」）。另放 IPv6 網段內外各一台。
TRAP_IPS = ["::10.99.77.5", "::10.99.77.6", "::ffff:10.99.20.3", "2001:db8::7", "2001:db8:1::9"]
TRAP_SCANNED = {"::10.99.77.5", "::ffff:10.99.20.3", "2001:db8::7", "2001:db8:1::9"}
TRAP_COVER = ("10.99.77.0/24", "2026-12-01 01:00:00")


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "u118.db"
    db.init_db(p)
    c = db.get_connection(p)
    import scan_scope
    scan_scope._ensure(c)       # 掃描涵蓋表（同 test_codex209_regressions._scan_conn）
    rng = random.Random(118)
    for i in range(160):
        seg = rng.choice([10, 11, 12, 13, 20, 30, 40])
        ip = f"10.99.{seg}.{rng.randrange(1, 250)}"
        if i % 17 == 0:
            ip = f"{ip},10.99.{rng.choice([10, 11, 20])}.{rng.randrange(1, 250)}"   # 一格多位址
        if i % 41 == 0:
            ip = "壞位址"
        db.insert_hardware(c, asset_serial=f"S-{i:03d}", hostname=f"h{i:03d}", ip=ip, asset_status="使用中",
                           os="Red Hat Enterprise Linux 9" if i % 2 else "Windows Server 2019")
    for j, ip in enumerate(TRAP_IPS):
        db.insert_hardware(c, asset_serial=f"V-{j}", hostname=f"v6-{j}", ip=ip, asset_status="使用中", os="Red Hat Enterprise Linux 9")
    times = ["2026-12-01 01:00:00", "2026-12-08 01:00:00", "2026-12-15 01:00:00"]
    for t in times:
        for cidr in SEGS:
            if rng.random() < 0.7:
                c.execute("INSERT INTO scan_coverage (scan_time, cidr, ok, created_at) VALUES (?,?,1,?)", (t, cidr, t))
        c.execute("INSERT INTO scan_coverage (scan_time, cidr, ok, created_at) VALUES (?,?,1,?)", (t, "壞網段", t))
        for r in c.execute("SELECT ip FROM hardware WHERE asset_serial LIKE 'S-%'").fetchall():   # 誤入位址的掃描紀錄下面固定放
            for one in str(r[0]).split(","):
                if rng.random() < 0.4:
                    c.execute("INSERT INTO scan_history (scan_time, ip, segment, scan_ok) VALUES (?,?,?,?)",
                              (t, one, "", 1 if rng.random() < 0.9 else 0))
        for ip in TRAP_SCANNED:
            c.execute("INSERT INTO scan_history (scan_time, ip, segment, scan_ok) VALUES (?,?,?,1)", (t, ip, ""))
    c.execute("INSERT INTO scan_coverage (scan_time, cidr, ok, created_at) VALUES (?,?,1,?)", (TRAP_COVER[1], TRAP_COVER[0], TRAP_COVER[1]))
    c.commit()
    yield c
    c.close()


def _expected_scan_by_ip(conn):
    """用修前 _scan_time_for 原文算：每個位址「採用的網路掃描時間」（只認該段最近一次掃完那批，存活才算）。"""
    latest_scan, cover = existence._scan_cover(conn)     # 讀資料庫那一步沒改過（只讀兩張表）
    acc: dict[str, str] = {}
    for ip, t in conn.execute("SELECT ip, scan_time FROM scan_history WHERE scan_ok = 1"):
        if ip and t == ref_scan_time_for(cover, latest_scan, ip):
            acc[ip] = max(acc.get(ip, ""), existence._ts(t))
    return acc


def test_existence_compute_網路掃描證據跟修前原文一致(conn):
    now = existence.datetime(2026, 12, 17, 9, 0, 0)
    got = existence._compute(conn, now=now)
    exp_ip = _expected_scan_by_ip(conn)
    checked = 0
    for m in got["machines"]:
        ips = [x.strip() for x in str(m["ip"] or "").split(",") if x.strip()]
        if not ips:
            continue
        exp = max((exp_ip[i] for i in ips if i in exp_ip), default=None)
        assert m["last_seen"].get("scan") == exp, (m["key"], m["ip"], m["last_seen"].get("scan"), exp)
        checked += 1
    assert checked > 100
    # 誤入位址：沒有任何網段涵蓋 ::10.99.77.5 → 用最新一批（第三輪）；拿掉版本檢查會誤用 10.99.77.0/24 的第一輪
    trap = [m for m in got["machines"] if m["ip"] == "::10.99.77.5"]
    assert trap and trap[0]["last_seen"].get("scan") == "2026-12-15 01:00:00"


def test_existence_compute_固定案例():
    """不靠任何對照程式：手算好的預期值（W-U118-R1：查表沒接上、備忘鍵全部相同、拿掉版本檢查都會紅）。"""
    import tempfile
    import scan_scope
    p = Path(tempfile.mkdtemp()) / "fixed.db"
    db.init_db(p)
    c = db.get_connection(p)
    scan_scope._ensure(c)
    T1, T2, T3, T4 = "2026-12-01 01:00:00", "2026-12-08 01:00:00", "2026-12-15 01:00:00", "2026-12-16 01:00:00"
    cov = [("10.99.1.0/24", T1), ("10.99.1.0/24", T2), ("10.99.1.0/25", T3), ("10.99.2.0/24", T1), ("2001:db8::/64", T3)]
    for cidr, t in cov:
        c.execute("INSERT INTO scan_coverage (scan_time, cidr, ok, created_at) VALUES (?,?,1,?)", (t, cidr, t))
    host = {"a": "10.99.1.5", "b": "10.99.1.200", "c": "10.99.1.201", "d": "10.99.2.9", "e": "10.99.3.4",
            "f": "::10.99.1.5", "g": "2001:db8::7"}
    scans = {"a": [T1, T3], "b": [T2], "c": [T1], "d": [T1], "e": [T4], "f": [T3], "g": [T3]}
    for k, ip in host.items():
        db.insert_hardware(c, asset_serial=f"F-{k}", hostname=f"fx-{k}", ip=ip, asset_status="使用中", os="Red Hat Enterprise Linux 9")
        for t in scans[k]:
            c.execute("INSERT INTO scan_history (scan_time, ip, segment, scan_ok) VALUES (?,?,?,1)", (t, ip, ""))
    c.commit()
    got = {m["hostname"]: m["last_seen"].get("scan") for m in existence._compute(c, now=existence.datetime(2026, 12, 17))["machines"]}
    c.close()
    assert got == {
        "fx-a": T3,      # 落在 /24（T2）與 /25（T3）→ 取較新的 T3；T1 那筆不算
        "fx-b": T2,      # 只在 /24 → T2
        "fx-c": None,    # 掃到的是 T1，但那段最近一次掃完是 T2 → 不算
        "fx-d": T1,      # 10.99.2.0/24 只掃過 T1
        "fx-e": T4,      # 沒有任何網段涵蓋 → 看最新一批（T4）
        "fx-f": None,    # IPv6 寫法的位址不算在 IPv4 網段 → 看最新一批 T4，T3 那筆不算（拿掉版本檢查會誤判成 T3）
        "fx-g": T3,      # IPv6 網段 → T3
    }


def test_alive_map_跟修前原文全等(conn):
    rows = [{"ip": one} for (ip,) in conn.execute("SELECT ip FROM hardware") for one in str(ip).split(",")]
    rows += [{"ip": "10.99.99.9"}, {"ip": "2001:db8::5"}, {"ip": ""}, {"ip": "10.99.10.7", "open_ports": "22", "collected_at": "2026-12-16 02:00:00"}]
    new = v2_onboard.alive_map(conn, rows)
    assert new == ref_alive_map(conn, rows)
    assert {v["state"] for v in new.values()} >= {"通", "不通"}
    assert "::10.99.77.6" not in new        # 沒掃過、也沒有任何網段涵蓋：不可被推成「不通」（拿掉版本檢查會誤入 10.99.77.0/24）


# ---------------------------------------------------------------- 守門：呼叫端走查表、查表跟網段數無關
def test_呼叫端走查表_改回逐段比對會紅(conn, monkeypatch):
    built = []

    class Spy(net_cover.CoverIndex):
        def __init__(self, cover):
            built.append(len(list(cover)) if not isinstance(cover, list) else len(cover))
            super().__init__(cover)

    monkeypatch.setattr(net_cover, "CoverIndex", Spy)
    existence._compute(conn, now=existence.datetime(2026, 12, 17, 9, 0, 0))
    assert built, "existence._compute 沒有走 net_cover.CoverIndex（改回逐段 `a in net` 會在正式機規模慢上 2 秒）"
    built.clear()
    v2_onboard.alive_map(conn, [{"ip": "10.99.10.7"}])
    assert built, "v2_onboard.alive_map 沒有走 net_cover.CoverIndex"


def test_查表至少比逐段比對快十倍():
    # W-U118-R1：不用絕對秒數（慢機器會假紅），跟同一台機器上的逐段比對比倍數。
    # PC 實測 300 段 × 3,000 個位址：逐段約 0.12 秒、查表約 0.004 秒（約 28 倍）；門檻 10 倍是推估、待主管決定。
    rng = random.Random(7)
    cover = _rand_cover(rng, 300)
    addrs = [_rand_addr(rng) for _ in range(3000)]
    idx, ref = net_cover.CoverIndex(cover), NaiveCover(cover)

    def clock(f):
        best = float("inf")
        for _ in range(3):           # 各量三次取最快，排除偶發的排程干擾
            t = time.perf_counter()
            for a in addrs:
                f(a)
            best = min(best, time.perf_counter() - t)
        return best

    fast, slow = clock(idx.best), clock(ref.best)
    assert slow / max(fast, 1e-6) >= 10, f"查表 {fast:.4f} 秒、逐段 {slow:.4f} 秒，只快 {slow / max(fast, 1e-6):.1f} 倍"
