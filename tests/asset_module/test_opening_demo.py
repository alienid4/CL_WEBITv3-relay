"""開盤尖峰示範（S06／WBS F4）：真資料（Aria 每日 VMware 快照，F3）還沒開之前，1.1 開盤尖峰 Top10 先用假主機看長相。

釘住：
  · 示範走的是真的 parse_host → apply_batch → _day_summary（同一份計算）：Top10 由高到低、超過 80% 台數＝列數、點數不足、無資料排最後。
  · 假資料只在記憶體：開了示範、看了 1.1，正式資料庫的 opening_* 表仍是 0 筆；真狀態（pending）、卡片、Teams 用的 summary 不變。
  · 真資料為準：今天有真批次、或有上一筆真資料，就不附示範。
  · 開關：預設關；只有管理員能改、留紀錄；關掉「看全部 demo=1」回 404。
不連任何網路；假主機一律 demo-esxi-*。
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import opening_demo as od  # noqa: E402
import opening_peak as op  # noqa: E402
import quiet_window as qw  # noqa: E402
import v2_today  # noqa: E402

DAY = "2026-11-02"                       # 週一
TPE = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 2, 15, 30)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    c = db.get_connection()
    qw.set_clock(lambda: NOW)
    yield c
    qw.set_clock(None)
    c.close()


def _opening_rows(c) -> int:
    n = 0
    for t in ("opening_peak", "opening_point", "opening_peak_batch", "opening_vm", "opening_vm_host"):
        if op._has(c, t):
            n += c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    return n


def test_示範計算_Top10由高到低_同一份計算():
    s = od.summary(NOW)
    assert s["status"] == "ok" and s["demo"] is True and s["day"] == DAY
    rows = s["top"]["rows"]
    assert len(rows) == op.TOP_N and s["top"]["total"] == od.HOSTS
    assert all(r["host"].startswith("demo-esxi-") for r in rows)
    maxes = [r["max"] for r in rows]
    assert maxes == sorted(maxes, reverse=True)
    assert [r["__no"] for r in rows] == list(range(1, op.TOP_N + 1))
    full = od.rows(DAY)
    assert len(full) == od.HOSTS
    assert s["hot"] == sum(1 for r in full if r["has_data"] and r["max"] > op.HOT_PCT) and s["hot"] > 0
    assert not full[-1]["has_data"]                                    # Aria 沒回值的那台排最後
    assert any(r["points"] < 6 and r["has_data"] for r in full)         # 點數不足的那台
    assert s["covered"] == od.HOSTS - 1 and s["expected"] == od.HOSTS
    assert s["baseline_days"] == od.BASE_DAYS
    assert s["peak_basis"].startswith("最高＝vCOps 最高值")
    # 前 10 名的業務系統帶得出來（假的、標【示範】）；假主機在資產庫不存在 → 不給連結
    assert all("【示範】" in r["c_system_name"] for r in rows)
    assert all(r["link"] is None and all(v["link"] is None for v in r["vms"]) for r in full)
    vm = s["vm"]
    assert vm["hosts_with_vms"] == od.HOSTS and vm["rows"] and all(x["pct"] >= op.VM_THRESHOLD for x in vm["rows"])
    assert all(x["link"] is None for x in vm["rows"])


def test_同一天結果固定():
    a, b = od.summary(NOW), od.summary(NOW)
    assert [(r["host"], r["max"]) for r in a["top"]["rows"]] == [(r["host"], r["max"]) for r in b["top"]["rows"]]


def test_預設關_今日概況不附示範(conn):
    s = v2_today.today(conn, NOW, record=False)["opening"]
    assert s["status"] == "pending" and "demo" not in s


def test_開了示範_只附在今日概況_不寫正式表_真狀態不變(conn):
    od.save(conn, True, "admin")
    conn.commit()
    s = v2_today.today(conn, NOW, record=False)["opening"]
    assert s["status"] == "pending"                           # 卡片、要你處理、來源鮮度看的仍是真狀態
    assert "top" not in s and "covered" not in s              # verify_numbers：沒收到時不放數字
    assert s["demo"]["demo"] is True and len(s["demo"]["top"]["rows"]) == op.TOP_N
    assert _opening_rows(conn) == 0                           # 正式資料庫一筆假資料都沒有
    assert op.summary(conn, NOW)["status"] == "pending"       # Teams 開盤通知讀的 summary 不受影響
    od.save(conn, False, "admin")
    conn.commit()
    assert "demo" not in v2_today.today(conn, NOW, record=False)["opening"]


def _real_batch(conn, day):
    h = {"name": "esxi99-01.example.test", "resource_id": "r1",
         "metrics": {"cpu|usage_average": od._series(day, 50, __import__("random").Random(1))}}
    op.apply_batch(conn, f"b_{day}", f"{day} 15:00:00", day, "esxi99-*", f"{day} 15:00:00", [op.parse_host(h, day)], f"{day} 15:00:00")
    conn.commit()


def test_今天有真資料就不附示範(conn):
    od.save(conn, True, "admin")
    _real_batch(conn, DAY)
    s = v2_today.today(conn, NOW, record=False)["opening"]
    assert s["status"] == "ok" and "demo" not in s


def test_有上一筆真資料就以真資料為準(conn):
    od.save(conn, True, "admin")
    _real_batch(conn, "2026-10-30")
    s = v2_today.today(conn, NOW, record=False)["opening"]
    assert s["status"] == "pending" and s.get("prev") and "demo" not in s


def test_設定壞掉當作沒開(conn):
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?)", (od.KEY, "{壞掉"))
    conn.commit()
    assert od.enabled(conn) is False


# ── API ──
@pytest.fixture
def api(tmp_path, monkeypatch):
    import api as app_mod
    import auth
    from fastapi.testclient import TestClient
    p = tmp_path / "t.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    db.init_db()
    c = db.get_connection()
    qw.set_clock(lambda: NOW)

    def _ov():
        cn = db.get_connection(p)
        try:
            yield cn
        finally:
            cn.close()
    app_mod.app.dependency_overrides[app_mod.get_db] = _ov
    for name, role in (("admin", "admin"), ("alice", "user"), ("vera", "viewer")):
        db.create_user(c, name, auth.hash_password("test-password-123"))
        c.execute("UPDATE users SET role = ? WHERE username = ?", (role, name))
    c.commit()

    def client(name):
        cl = TestClient(app_mod.app, raise_server_exceptions=False)
        assert cl.post("/api/auth/login", json={"username": name, "password": "test-password-123"}).status_code == 200
        tok = cl.cookies.get("session_token")
        if tok:
            cl.headers["X-CSRF-Token"] = auth.csrf_token_for(tok)
        return cl
    yield c, client
    app_mod.app.dependency_overrides.clear()
    qw.set_clock(None)
    c.close()


def test_API_開關只有管理員能改_留紀錄_看全部示範(api):
    c, client = api
    admin, alice, vera = client("admin"), client("alice"), client("vera")
    assert vera.get("/api/v2/opening/demo").json()["on"] is False
    assert alice.get("/api/v2/opening/demo").json()["can_edit"] is False
    assert admin.get("/api/v2/opening/demo").json()["can_edit"] is True
    assert admin.get("/api/v2/opening", params={"day": DAY, "demo": 1}).status_code == 404
    assert alice.put("/api/v2/opening/demo", json={"on": True}).status_code == 403
    assert vera.put("/api/v2/opening/demo", json={"on": True}).status_code == 403
    r = admin.put("/api/v2/opening/demo", json={"on": True})
    assert r.status_code == 200 and r.json()["on"] is True and r.json()["by"] == "admin"
    n = c.execute("SELECT COUNT(*) FROM activity_log WHERE action = 'opening_demo'").fetchone()[0]
    assert n == 1
    j = vera.get("/api/v2/opening", params={"day": DAY, "demo": 1}).json()
    assert j["demo"] is True and j["total"] == od.HOSTS and j["rows"][0]["host"].startswith("demo-esxi-")
    t = vera.get("/api/v2/today").json()["opening"]
    assert t["status"] == "pending" and t["demo"]["top"]["total"] == od.HOSTS
    assert vera.get("/api/v2/opening", params={"day": DAY}).json()["total"] == 0     # 真的那支照舊：沒有真資料就是 0
    assert admin.put("/api/v2/opening/demo", json={"on": False}).status_code == 200
    assert "demo" not in vera.get("/api/v2/today").json()["opening"]


# ── 2.114.0 檢核修正 ──
def test_summary_不給時間也算得出來():
    assert od.summary(None)["demo"] is True


def test_狀態是錯誤或停用時不附示範(conn, monkeypatch):
    od.save(conn, True, "admin")
    monkeypatch.setattr(op, "summary", lambda c, now=None: {"status": "error", "label": "無法計算"})
    s = v2_today.today(conn, NOW, record=False)["opening"]
    assert "demo" not in s


def test_正式庫曾有真資料就不再顯示示範(conn):
    od.save(conn, True, "admin")
    assert od.can_show(conn) is True
    _real_batch(conn, "2026-09-01")
    assert od.has_real(conn) is True and od.can_show(conn) is False


def test_API_真資料出現後看全部示範回404_同狀態不重記_日期不合法回400(api):
    c, client = api
    admin = client("admin")
    assert admin.put("/api/v2/opening/demo", json={"on": True}).status_code == 200
    assert admin.put("/api/v2/opening/demo", json={"on": True}).status_code == 200
    assert c.execute("SELECT COUNT(*) FROM activity_log WHERE action = 'opening_demo'").fetchone()[0] == 1
    assert admin.get("/api/v2/opening", params={"day": "2026-02-31", "demo": 1}).status_code == 400
    assert admin.get("/api/v2/opening", params={"day": DAY, "demo": 1}).status_code == 200
    _real_batch(c, "2026-09-01")
    assert admin.get("/api/v2/opening", params={"day": DAY, "demo": 1}).status_code == 404
