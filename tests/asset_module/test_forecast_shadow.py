"""趨勢預警（影子模式，2026-12-04 戰情室預防中心第 2 線）：磁碟預估幾天滿（disk_notice_shadow.forecast*）＋CPU／記憶體持續吃緊（perf_pressure_shadow）。

釘住：至少 7 天才估、天數與 1.5 每日檢查同一個 analyze()、黃／紅／立即三級邊界、沒在上升不估、同一台兩個 IP 只算一顆（machine_key）、
假磁碟與 SWAP 不算、關閉不建表、同日重跑整天重建、tick 一天一次；CPU／記憶體只看盤中、完整批次、新鮮值、SWAP 不算、
長期吃緊（7 天中 5 天）與連續上升（P95 連 4 天上升且 ≥門檻）；門檻設定 50～100；API 管理員才能看與改、改設定有稽核、不寄信。
範例 IP 只用 10.99.x。
"""
import gzip
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import disk_notice_shadow as dns  # noqa: E402
import perf_pressure_shadow as pps  # noqa: E402
import relay_import  # noqa: E402
import wug_lastpoll as lp  # noqa: E402

TPE = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 21, 8, 0, tzinfo=TPE)
D0 = date(2026, 11, 21)


def _blob(peak):
    return gzip.compress(json.dumps({"ts": ["00:00:00", "12:00:00"], "avg": [peak - 2, peak - 1], "max": [peak - 1, peak]}).encode())


def put(c, ip, disk, peaks):
    """peaks：{幾天前: 當天最高值}；0＝資料日。"""
    for n, p in peaks.items():
        c.execute("INSERT OR REPLACE INTO relay_disk_util (host, day, disk, interval_s, samples, data, batch_id) VALUES (?,?,?,?,?,?,?)",
                  (ip, (D0 - timedelta(days=n)).isoformat(), disk, 3600, 2, _blob(p), "b"))
    c.commit()


def linear(last, per_day, n):
    """最近 n 天、每天 +per_day、資料日＝last。"""
    return {i: round(last - per_day * i, 1) for i in range(n)}


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    relay_import.ensure(c)
    lp.ensure(c)
    yield c
    c.close()


def fc_on(c):
    dns.save_forecast_enabled(c, True)
    c.commit()


def fc_rows(c):
    return {(r["ip"], r["disk"]): dict(r) for r in c.execute("SELECT * FROM disk_forecast")}


# ── 磁碟：純函式 ──
def test_forecast_至少7天_最小平方法_沒上升不估():
    d = lambda i: D0 - timedelta(days=i)  # noqa: E731
    assert dns.forecast([(d(i), 50 + (6 - i)) for i in range(6)])["status"] == "few"          # 6 天不估
    f = dns.forecast([(d(i), 50.0 + (6 - i) * 2) for i in range(7)])                           # 每天 +2，最新 62 → 19 天
    assert f["status"] == "ok" and f["slope"] == 2.0 and f["days"] == 19.0                     # (100-62)/2 = 19
    assert dns.forecast([(d(i), 70.0) for i in range(10)])["status"] == "flat"                 # 持平
    assert dns.forecast([(d(i), 70.0 + i) for i in range(10)])["status"] == "flat"             # 在下降
    assert dns.forecast([(d(i), 100.0 - i) for i in range(8)])["days"] == 0.0   # 已經 100%


def test_forecast_與1點5每日檢查同一把尺():
    """天數一律是 daily_check_trend.analyze() 算的；1.5 的預設樣本數（3）不受影響，影子預警要求 7。"""
    import daily_check_trend as dct
    d = lambda i: D0 - timedelta(days=i)  # noqa: E731
    pts = [(d(i), 50.0 + (9 - i) * 2) for i in range(10)]
    t = dct.analyze(pts[0][1], None, [{"day": x.isoformat(), "pct": v} for x, v in pts[1:]], D0, compare_cap=False)
    assert dns.forecast(pts)["days"] == float(t["days_to_full"]) and dns.forecast(pts)["slope"] == t["growth"]
    few = pts[:4]
    assert dct.analyze(few[0][1], None, [{"day": x.isoformat(), "pct": v} for x, v in few[1:]], D0, compare_cap=False)["days_to_full"] is not None
    assert dns.forecast(few)["status"] == "few"                                                  # 同樣 4 天：1.5 照估、影子不估
    assert dns.days_to_full(pts[:3]) == float(dct.analyze(pts[0][1], None, [{"day": x.isoformat(), "pct": v} for x, v in pts[1:3]], D0,
                                                            compare_cap=False)["days_to_full"])     # full3d 也走同一個


def test_forecast_level_邊界():
    assert dns.forecast_level(3.0) == "now" and dns.forecast_level(3.1) == "red"
    assert dns.forecast_level(14.0) == "red" and dns.forecast_level(14.1) == "yellow"
    assert dns.forecast_level(30.0) == "yellow" and dns.forecast_level(30.1) is None and dns.forecast_level(None) is None


# ── 磁碟：執行 ──
def test_run_三級_遠的不記_點不夠不記(conn):
    fc_on(conn)
    put(conn, "10.99.0.1", "C:", linear(94.0, 2.5, 14))     # (100-94)/2.5 = 2.4 → 無條件進位 3 天（analyze 同一規則）→ 立即
    put(conn, "10.99.0.2", "D:", linear(80.0, 2.0, 10))     # 10 天 → 紅
    put(conn, "10.99.0.3", "E:", linear(60.0, 2.0, 7))      # 20 天 → 黃
    put(conn, "10.99.0.4", "F:", linear(40.0, 1.0, 14))     # 60 天 → 不記
    put(conn, "10.99.0.5", "G:", linear(90.0, 3.0, 6))      # 只有 6 天 → 不記
    r = dns.run_forecast(conn, NOW)
    assert r["status"] == "ok" and r["day"] == D0.isoformat() and r["leveled"] == 3 and r["far"] == 1 and r["few"] == 1
    got = fc_rows(conn)
    assert got[("10.99.0.1", "C:")]["level"] == "now" and got[("10.99.0.1", "C:")]["days_to_full"] == 3.0
    assert got[("10.99.0.2", "D:")]["level"] == "red" and got[("10.99.0.3", "E:")]["level"] == "yellow"
    assert len(json.loads(got[("10.99.0.1", "C:")]["points_json"])) == 14


def test_run_假磁碟與SWAP不算(conn):
    fc_on(conn)
    put(conn, "10.99.0.1", "devfs", linear(94.0, 2.5, 10))
    put(conn, "10.99.0.1", "Swap Space", linear(94.0, 2.5, 10))
    dns.run_forecast(conn, NOW)
    assert fc_rows(conn) == {}                                      # 預設排除清單含 devfs；SWAP 一律不算


def test_同一台兩個IP_只算一顆_留比較快滿的(conn):
    fc_on(conn)
    db.insert_hardware(conn, asset_serial="S1", hostname="app01", ip="10.99.0.1")
    conn.commit()
    import disk_alert
    orig = disk_alert.ident_of
    disk_alert.ident_of = lambda c, ip: "mk:app01" if ip in ("10.99.0.1", "10.99.0.9") else orig(c, ip)
    try:
        put(conn, "10.99.0.1", "C:", linear(80.0, 1.0, 10))    # 20 天
        put(conn, "10.99.0.9", "C:", linear(80.0, 2.0, 10))    # 10 天
        dns.run_forecast(conn, NOW)
    finally:
        disk_alert.ident_of = orig
    rows = [dict(r) for r in conn.execute("SELECT * FROM disk_forecast")]
    assert len(rows) == 1 and rows[0]["days_to_full"] == 10.0
    v = dns.forecast_view(conn)
    assert v["summary"]["red"] == {"disks": 1, "machines": 1}


def test_關閉不建表_同日重跑整天重建(conn):
    put(conn, "10.99.0.1", "C:", linear(94.0, 2.5, 10))
    assert dns.run_forecast(conn, NOW) == {"status": "disabled"}
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='disk_forecast'").fetchone() is None
    fc_on(conn)
    dns.run_forecast(conn, NOW)
    assert len(fc_rows(conn)) == 1
    put(conn, "10.99.0.1", "C:", {0: 50.0})                 # 同一天稍後清掉空間 → 沒在上升，該列消失
    dns.run_forecast(conn, NOW)
    assert fc_rows(conn) == {}


def test_太舊資料不算_tick一天一次(conn):
    fc_on(conn)
    put(conn, "10.99.0.1", "C:", linear(94.0, 2.5, 10))
    assert dns.run_forecast(conn, NOW + timedelta(days=5))["status"] == "stale"
    assert dns.forecast_tick(conn, NOW.replace(hour=6))["status"] == "early"
    assert dns.forecast_tick(conn, NOW)["status"] == "ok"
    assert dns.forecast_tick(conn, NOW + timedelta(hours=3))["status"] == "done_today"


def test_view_項次_依據_台數(conn):
    fc_on(conn)
    put(conn, "10.99.0.2", "D:", linear(80.0, 2.0, 10))
    put(conn, "10.99.0.1", "C:", linear(94.0, 2.5, 14))
    dns.run_forecast(conn, NOW)
    v = dns.forecast_view(conn)
    assert [r["__no"] for r in v["rows"]] == [1, 2] and v["rows"][0]["level"] == "now"
    assert "每日最高" in v["rows"][0]["basis"] and "94%" in v["rows"][0]["basis"]
    assert v["summary"]["total"] == {"disks": 2, "machines": 2}
    assert v["summary"]["now"]["disks"] + v["summary"]["red"]["disks"] + v["summary"]["yellow"]["disks"] == len(v["rows"])


def test_view_缺表不報錯(conn):
    v = dns.forecast_view(conn)
    assert v["rows"] == [] and v["enabled"] is False and v["summary"]["total"]["disks"] == 0


# ── CPU／記憶體 ──
def batch(c, bid, at, vals, complete=1, groups=None):
    """vals：[(ip, metric, item, pct, age_s)]"""
    c.execute("INSERT INTO wug_lp_batch (batch_id, collected_at, imported_at, collector_version, complete, problems_json, groups_json) VALUES (?,?,?,?,?,?,?)",
              (bid, at, at, "v4", complete, "[]", json.dumps(groups or [{"path": "G"}])))
    c.executemany("INSERT INTO wug_lp_value (batch_id, group_path, device_id, ip, name, metric, item, pct, poll_at, age_s) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  [(bid, "G", ip, ip, f"dev-{ip}", m, it, p, at, a) for ip, m, it, p, a in vals])


# 2026-11-16（一）～11-20（五）、11-23（一）、11-24（二）：7 個盤中日
DAYS = [date(2026, 11, 16) + timedelta(days=i) for i in (0, 1, 2, 3, 4, 7, 8)]
PNOW = datetime(2026, 11, 24, 16, 0, tzinfo=TPE)


def series(c, ip, metric, per_day, item="CPU"):
    """per_day：每天一組盤中值（每個值一批，從 09:00 起每 30 分鐘）。"""
    for d, vals in zip(DAYS, per_day):
        for k, v in enumerate(vals):
            at = datetime.combine(d, datetime.min.time()).replace(hour=9) + timedelta(minutes=30 * k)
            bid = f"wuglp_{ip}_{metric}_{at:%Y%m%d%H%M}"
            batch(c, bid, at.strftime("%Y-%m-%d %H:%M:%S"), [(ip, metric, item, v, 60)])
    c.commit()


def pp_on(c):
    pps.save_enabled(c, True)
    c.commit()


def pp_rows(c):
    return {(r["ip"], r["metric"]): dict(r) for r in c.execute("SELECT * FROM perf_pressure_shadow")}


def test_p95_與_judge():
    assert pps.p95([]) is None and pps.p95([10]) == 10 and pps.p95(list(range(1, 21))) == 19
    D = lambda peak, p: {"day": "x", "peak": peak, "p95": p, "n": 3}  # noqa: E731
    assert pps.judge([D(85, 70)] * 5 + [D(50, 40)] * 2, 80)["reasons"] == ["long"]
    assert pps.judge([D(85, 70)] * 4 + [D(50, 40)] * 3, 80) is None                      # 7 天只有 4 天
    assert pps.judge([D(60, 70), D(60, 75), D(60, 79), D(82, 81)], 80)["reasons"] == ["rising"]
    assert pps.judge([D(60, 70), D(60, 75), D(60, 75), D(82, 81)], 80) is None           # 中間持平＝不是連續上升
    assert pps.judge([D(60, 60), D(60, 65), D(60, 70), D(75, 75)], 80) is None           # 上升但沒到門檻


def test_run_長期吃緊_連續上升_盤外不算(conn):
    pp_on(conn)
    series(conn, "10.99.1.1", "cpu", [[50, 85, 60]] * 5 + [[50, 60, 70]] * 2)                 # 7 天中 5 天高峰 ≥80
    series(conn, "10.99.1.2", "mem", [[40, 50]] * 3 + [[70, 72], [75, 78], [80, 81], [82, 85]], item="Physical Memory")   # P95 連 4 天升、最新 85
    series(conn, "10.99.1.3", "cpu", [[30, 40]] * 7)
    for d in DAYS:                                                                          # 盤外（16:00）的高值不算
        batch(conn, f"wuglp_x_{d}", f"{d} 16:00:00", [("10.99.1.3", "cpu", "CPU", 99, 60)])
    conn.commit()
    r = pps.run(conn, PNOW)
    assert r["status"] == "ok" and r["day"] == "2026-11-24" and r["hit"] == 2
    got = pp_rows(conn)
    assert got[("10.99.1.1", "cpu")]["reasons"] == "long" and got[("10.99.1.1", "cpu")]["days_over"] == 5
    assert got[("10.99.1.2", "mem")]["reasons"] == "rising" and got[("10.99.1.2", "mem")]["p95"] == 85
    assert ("10.99.1.3", "cpu") not in got


def test_run_SWAP_舊值_不完整批次_單位錯不算(conn):
    pp_on(conn)
    series(conn, "10.99.1.1", "mem", [[50]] * 7, item="Physical Memory")
    for i, d in enumerate(DAYS):
        at = f"{d} 10:00:00"
        batch(conn, f"wuglp_s_{d}", at, [("10.99.1.1", "mem", "Swap Space", 99, 60)])          # SWAP
        batch(conn, f"wuglp_o_{d}", f"{d} 10:30:00", [("10.99.1.1", "mem", "Physical Memory", 99, 7200)])   # 舊值
        batch(conn, f"wuglp_i_{d}", f"{d} 11:00:00", [("10.99.1.1", "mem", "Physical Memory", 99, 60)], complete=0)   # 不完整
        batch(conn, f"wuglp_u_{d}", f"{d} 11:30:00", [("10.99.1.1", "mem", "Physical Memory", 99, 60)],
              groups=[{"path": "G", "mem": {"unit_err": "判不出單位"}}])                       # 單位錯
    conn.commit()
    pps.run(conn, PNOW)
    assert pp_rows(conn) == {}


def test_門檻設定_與關閉不建表(conn):
    series(conn, "10.99.1.1", "cpu", [[75]] * 7)
    assert pps.run(conn, PNOW) == {"status": "disabled"}
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='perf_pressure_shadow'").fetchone() is None
    pp_on(conn)
    pps.run(conn, PNOW)
    assert pp_rows(conn) == {}
    pps.save_threshold(conn, 70)
    conn.commit()
    pps.run(conn, PNOW)
    assert pp_rows(conn)[("10.99.1.1", "cpu")]["threshold"] == 70
    for bad in (49, 101, "x", True, float("nan")):
        with pytest.raises((ValueError, TypeError)):
            pps.save_threshold(conn, bad)
    conn.execute("UPDATE app_settings SET value = 'abc' WHERE key = ?", (pps.KEY_THRESHOLD,))
    assert pps.threshold(conn) == 80.0


def test_tick_收盤後_一天一次(conn):
    pp_on(conn)
    series(conn, "10.99.1.1", "cpu", [[85]] * 7)
    assert pps.tick(conn, PNOW.replace(hour=15, minute=0))["status"] == "early"
    assert pps.tick(conn, PNOW)["status"] == "ok"
    assert pps.tick(conn, PNOW + timedelta(hours=2))["status"] == "done_today"


def test_view_項次_台數_依據(conn):
    pp_on(conn)
    series(conn, "10.99.1.1", "cpu", [[85]] * 7)
    series(conn, "10.99.1.1", "mem", [[85]] * 7, item="Physical Memory")
    pps.run(conn, PNOW)
    v = pps.view(conn)
    assert [r["__no"] for r in v["rows"]] == [1, 2]
    assert v["summary"]["total"] == {"rows": 2, "machines": 1}
    assert "盤中高峰" in v["rows"][0]["basis"]


def test_模組不含寄信匯入():
    import ast
    bad = {"smtplib", "teams_notify", "alert_notify", "opening_notify", "vuln_notify", "email", "requests", "urllib.request", "notice_digest"}
    src = (ROOT / "APP" / "asset-module" / "backend" / "perf_pressure_shadow.py").read_text(encoding="utf-8")
    imported = set()
    for n in ast.walk(ast.parse(src)):
        if isinstance(n, ast.Import):
            imported |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            imported.add(n.module)
    assert not (imported & bad)


# ── API ──
def _register(api):
    """整合前 api.py 還沒登記 routers.forecast：測試裡用 api.py 同一個迴圈補登記（已登記就不重複）。"""
    if any(getattr(r, "path", "") == "/api/daily-check/forecast" for r in api.app.routes):
        return
    from routers import forecast
    for method, args, kwargs, func in forecast.router.collected:
        lvl = api.access_policy.level_for(method, args[0])
        kwargs = {**kwargs, "dependencies": [*(kwargs.get("dependencies") or []), api.Depends(api.require_level(lvl))]}
        getattr(api.app, method)(*args, **kwargs)(func)


def _client(conn, role):
    import api
    _register(api)
    from fastapi.testclient import TestClient
    path = conn.execute("PRAGMA database_list").fetchone()[2]

    def _get_db():
        c = db.get_connection(Path(path))
        try:
            yield c
        finally:
            c.close()
    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "t", "role": role}
    return TestClient(api.app), api


def test_權限分級():
    import access_policy as ap
    assert ap.level_for("GET", "/api/daily-check/forecast") == "admin"
    assert ap.level_for("PUT", "/api/daily-check/forecast/settings") == "admin"
    assert ap.level_for("POST", "/api/daily-check/forecast/run") == "admin"


def test_API_非管理員403_管理員開關門檻有稽核(conn):
    cl, api = _client(conn, "user")
    try:
        assert cl.get("/api/daily-check/forecast").status_code == 403
        cl, api = _client(conn, "admin")
        v = cl.get("/api/daily-check/forecast").json()
        assert v["disk"]["enabled"] is False and v["perf"]["enabled"] is False and v["perf"]["threshold"] == 80.0
        assert cl.post("/api/daily-check/forecast/run").json() == {"disk": {"status": "disabled"}, "perf": {"status": "disabled"}}
        r = cl.put("/api/daily-check/forecast/settings", json={"disk_enabled": True, "perf_enabled": True, "perf_threshold": 85}).json()
        assert r == {"disk_enabled": True, "perf_enabled": True, "perf_threshold": 85.0}
        assert cl.put("/api/daily-check/forecast/settings", json={"perf_threshold": 120}).status_code == 400
        n = conn.execute("SELECT COUNT(*) FROM daily_check_setting_log WHERE key IN (?,?,?)",
                         (dns.KEY_FC_ENABLED, pps.KEY_ENABLED, pps.KEY_THRESHOLD)).fetchone()[0]
        assert n == 3
        assert pps.threshold(conn) == 85.0
    finally:
        api.app.dependency_overrides.clear()


def test_verify_numbers_卡片等於下鑽(conn):
    import verify_numbers as vn
    before = vn.FAILS
    vn.check_forecast_shadow(conn)                         # 空庫（沒開過）＝0，不算錯
    fc_on(conn)
    pp_on(conn)
    put(conn, "10.99.0.1", "C:", linear(94.0, 2.5, 14))
    put(conn, "10.99.0.2", "D:", linear(80.0, 2.0, 10))
    put(conn, "10.99.0.3", "E:", linear(60.0, 2.0, 7))
    dns.run_forecast(conn, NOW)
    series(conn, "10.99.1.1", "cpu", [[85]] * 7)
    series(conn, "10.99.1.2", "mem", [[40, 50]] * 3 + [[70, 72], [75, 78], [80, 81], [82, 85]], item="Physical Memory")
    pps.run(conn, PNOW)
    vn.check_forecast_shadow(conn)
    assert vn.FAILS == before
