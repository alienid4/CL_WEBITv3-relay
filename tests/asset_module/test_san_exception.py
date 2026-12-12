"""G9-R13 SAN 單點例外（2.109.0，U41 批 3）：登記規則、只搬家不改判定、過期回主清單、待結案、稽核、API 權限。假資料庫（10.99.x）。"""
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import hmc_collector  # noqa: E402
import san_exception as sx  # noqa: E402
import san_impact as si  # noqa: E402
import san_path  # noqa: E402
import test_san_path as tp  # noqa: E402

ROLE_AWARE_TESTS = True
PW = "s3cure-pass!"


@pytest.fixture(autouse=True)
def _固定今天(monkeypatch):
    monkeypatch.setattr(san_path, "_now", lambda: datetime(2026, 12, 11, 12, 0, 0))


def _seed(c):
    tp._seed_host(c)
    tp._seed_hmc_vios(c)
    tp._seed_flash(c)
    tp._seed_aix(c)
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status, api_id, availability) VALUES (?,?,?,?,?,?,3)",
              (tp.SER, "aix01", "10.99.5.1", "AIX 7.2", "使用中", "AP01"))
    c.commit()


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    hmc_collector.ensure_tables(c)
    _seed(c)
    yield c
    c.close()


def _one(conn):
    s = si.spof(si.inventory(conn))
    r = next(x for x in s["rows"] if x["hostname"] == "aix01")
    return s, r


def BODY(r, **kw):
    return {"machine_key": r["machine_key"], "device_key": r["device"], "kind": "temporary", "ticket": "CHG-1",
            "basis": "簽核 A-1", "until": "2027-01-05", "reason": "等新交換器到貨", **kw}


def test_列例外_單點搬到已列例外_高風險不算_核心照實(conn):
    before, r = _one(conn)
    assert before["kpi"]["high_risk"] >= 1 and before["kpi"]["high_risk_all"] == before["kpi"]["high_risk"]
    sx.add(conn, BODY(r), si.inventory(conn), "adam", "10.99.0.9")
    after = si.spof(si.inventory(conn))
    assert len(after["rows"]) + len(after["excepted"]) == len(before["rows"])
    assert after["excepted"][0]["exc_state"] == "有效" and after["excepted"][0]["exc"]["ticket"] == "CHG-1"
    assert after["kpi"]["high_risk"] == before["kpi"]["high_risk"] - 1 and after["kpi"]["high_risk_all"] == before["kpi"]["high_risk"]
    assert after["kpi"]["core_zero_spof"] == before["kpi"]["core_zero_spof"]           # 例外不算達成
    assert sx.audit_log(conn)[0]["action"] == "新增"


@pytest.mark.parametrize("kw,msg", [
    ({"ticket": ""}, "工單"), ({"basis": ""}, "核准依據"), ({"reason": "短"}, "至少 4"), ({"until": "2026-12-10"}, "早於今天"),
    ({"until": "2027-01-31"}, "最長 30"), ({"kind": "design", "ticket": "", "until": "2027-12-12"}, "最長 30"),
    ({"kind": "forever"}, "種類"), ({"until": "明年"}, "格式"), ({"device_key": "switch:10.99.9.9"}, "沒有這個 SAN 單點"),
])
def test_拒收並講原因(conn, kw, msg):
    _s, r = _one(conn)
    with pytest.raises(sx.ExcError, match=msg):
        sx.add(conn, BODY(r, **kw), si.inventory(conn), "adam", None)
    assert sx.list_open(conn) == []


def test_刻意設計不用工單_同一單點不能重複列(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, kind="design", ticket=""), si.inventory(conn), "adam", None)
    with pytest.raises(sx.ExcError, match="已經列過"):
        sx.add(conn, BODY(r), si.inventory(conn), "adam", None)


def test_過期回主清單標過期_即將到期(conn, monkeypatch):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, until="2026-12-20"), si.inventory(conn), "adam", None)
    s = si.spof(si.inventory(conn))
    assert s["excepted"][0]["exc_state"] == "即將到期" and s["exc_todo"] == 1
    monkeypatch.setattr(san_path, "_now", lambda: datetime(2026, 12, 21, 9, 0, 0))
    s = si.spof(si.inventory(conn))
    back = [x for x in s["rows"] if x.get("exc_state") == "例外已過期"]
    assert len(back) == 1 and s["excepted"] == [] and s["exc_todo"] == 1
    assert s["kpi"]["high_risk"] == s["kpi"]["high_risk_all"]


def test_延期記次數_改內容不算展延_結案可再列(conn):
    _s, r = _one(conn)
    eid = sx.add(conn, BODY(r), si.inventory(conn), "adam", None)["id"]
    sx.edit(conn, eid, BODY(r, reason="改原因的文字"), "adam", None)
    assert sx.list_open(conn)[0]["extend_count"] == 0
    sx.edit(conn, eid, BODY(r, until="2027-01-09"), "adam", None)
    assert sx.list_open(conn)[0]["extend_count"] == 1
    sx.close(conn, eid, "已換線", "adam", None)
    assert sx.list_open(conn) == []
    assert [a["action"] for a in sx.audit_log(conn)] == ["結案", "延期", "修改", "新增"]
    sx.add(conn, BODY(r), si.inventory(conn), "adam", None)


def test_只剩一條活路徑_最長30天(conn):
    _s, r = _one(conn)
    assert r["device"] == "只剩一條活路徑"
    with pytest.raises(sx.ExcError, match="最長 30"):
        sx.add(conn, BODY(r, until="2027-01-31"), si.inventory(conn), "adam", None)
    sx.add(conn, BODY(r, until="2027-01-05"), si.inventory(conn), "adam", None)


def test_新碟走同一個單點_不被舊例外蓋掉(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, until="2027-01-05"), si.inventory(conn), "adam", None)
    conn.execute("UPDATE san_exception SET disks_json = '[]'")          # 模擬：列例外時還沒有這顆碟
    conn.commit()
    s = si.spof(si.inventory(conn))
    back = [x for x in s["rows"] if (x.get("exc_state") or "").startswith("例外範圍外的新碟")]
    assert len(back) == 1 and s["excepted"] == [] and s["exc_todo"] >= 1
    assert s["kpi"]["high_risk"] == s["kpi"]["high_risk_all"]


def test_主機路徑判不出_例外暫無法確認_不叫人結案(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, until="2027-01-05"), si.inventory(conn), "adam", None)
    conn.execute("DELETE FROM aix_path_collect")
    conn.execute("DELETE FROM aix_hdisk")           # 路徑沒收到：單點從清單消失，但不是修好了
    conn.commit()
    s = si.spof(si.inventory(conn))
    assert len(s["exc_pending"]) == 1 and s["exc_pending"][0]["cat"] == "暫無法確認" and s["exc_todo"] == 0


def test_改名後再列一筆_擋重複(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, until="2027-01-05"), si.inventory(conn), "adam", None)
    conn.execute("UPDATE hardware SET hostname = 'aix01-new'")
    conn.commit()
    _s2, r2 = (lambda s: (s, next(x for x in s["rows"] + s["excepted"] if x["hostname"] == "aix01-new")))(si.spof(si.inventory(conn)))
    with pytest.raises(sx.ExcError, match="已經列過"):
        sx.add(conn, BODY(r2, until="2027-01-05"), si.inventory(conn), "adam", None)


def test_資料表已有重複_第二筆列重複不消失(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, until="2027-01-05"), si.inventory(conn), "adam", None)
    conn.execute("INSERT INTO san_exception (machine_key, serial, device_key, kind, basis, until, reason, created_at) "
                 "SELECT 'old-key', serial, device_key, kind, basis, until, reason, created_at FROM san_exception")
    conn.commit()
    s = si.spof(si.inventory(conn))
    assert len(s["excepted"]) == 1 and len(s["exc_orphan"]) == 1 and s["exc_orphan"][0]["cat"] == "重複"


def test_同主機名換機_序號不同_列認不回(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r, until="2027-01-05"), si.inventory(conn), "adam", None)
    conn.execute("UPDATE san_exception SET serial = 'DEMO-OLD-SERIAL'")
    conn.commit()
    s = si.spof(si.inventory(conn))
    assert len(s["exc_orphan"]) == 1 and "換機" in s["exc_orphan"][0]["why"]


def test_展延兩次以上進要你處理(conn):
    _s, r = _one(conn)
    eid = sx.add(conn, BODY(r, until="2026-12-30"), si.inventory(conn), "adam", None)["id"]
    sx.edit(conn, eid, BODY(r, until="2027-01-02"), "adam", None)
    assert si.spof(si.inventory(conn))["exc_todo"] == 0
    sx.edit(conn, eid, BODY(r, until="2027-01-05"), "adam", None)
    s = si.spof(si.inventory(conn))
    assert s["exc_todo"] == 1 and s["excepted"][0]["exc"]["ext_warn"]


def test_單點修好_例外變待結案不計(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r), si.inventory(conn), "adam", None)
    conn.execute("DELETE FROM aix_hdisk")          # 沒有 SAN 碟了＝單點消失
    conn.commit()
    s = si.spof(si.inventory(conn))
    assert s["excepted"] == [] and len(s["exc_pending"]) == 1 and s["exc_todo"] == 1


def test_主機退役_例外認不回(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r), si.inventory(conn), "adam", None)
    conn.execute("UPDATE hardware SET asset_status = '報廢'")
    conn.commit()
    s = si.spof(si.inventory(conn))
    assert len(s["exc_orphan"]) == 1 and s["exc_todo"] == 1


def test_主機改名_用序號認回(conn):
    _s, r = _one(conn)
    sx.add(conn, BODY(r), si.inventory(conn), "adam", None)
    conn.execute("UPDATE hardware SET hostname = 'aix01-new'")
    conn.commit()
    s = si.spof(si.inventory(conn))
    assert len(s["excepted"]) == 1 and s["exc_orphan"] == []


def test_沒有表時讀取不建表(tmp_path):
    import sqlite3
    p = tmp_path / "ro.db"
    db.init_db(p)
    ro = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row
    assert sx.list_open(ro) == [] and sx.audit_log(ro) == []
    ro.close()


# ---------------------------------------------------------------- API
@pytest.fixture
def env(tmp_path):
    from fastapi.testclient import TestClient
    p = tmp_path / "t.db"
    db.init_db(p)

    def _get_db():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()
    api.app.dependency_overrides[api.get_db] = _get_db
    c = db.get_connection(p)
    hmc_collector.ensure_tables(c)
    _seed(c)
    db.create_user(c, "adam", auth.hash_password(PW), role="admin")
    db.create_user(c, "uma", auth.hash_password(PW), role="user")
    c.close()

    def login(u):
        cl = TestClient(api.app)
        assert cl.post("/api/auth/login", json={"username": u, "password": PW}).status_code == 200
        return cl
    yield login
    api.app.dependency_overrides.clear()


def _h(cl):
    tok = cl.cookies.get("csrf_token")
    return {"X-CSRF-Token": tok} if tok else {}


def test_API_一般帳號不能列例外_管理員可列改結案(env):
    u, m = env("uma"), env("adam")
    r = next(x for x in u.get("/api/v2/san-impact/spof").json()["rows"] if x["hostname"] == "aix01")
    body = BODY(r)
    assert u.post("/api/v2/san-exceptions", json=body, headers=_h(u)).status_code == 403
    x = m.post("/api/v2/san-exceptions", json=body, headers=_h(m))
    assert x.status_code == 200, x.text
    eid = x.json()["id"]
    assert m.post("/api/v2/san-exceptions", json=body, headers=_h(m)).status_code == 400
    s = u.get("/api/v2/san-impact/spof").json()
    assert len(s["excepted"]) == 1 and s["kpi"]["high_risk_all"] >= s["kpi"]["high_risk"] + 1
    assert m.put(f"/api/v2/san-exceptions/{eid}", json={**body, "until": "2027-01-09"}, headers=_h(m)).status_code == 200
    assert u.post(f"/api/v2/san-exceptions/{eid}/close", json={"reason": "x"}, headers=_h(u)).status_code == 403
    assert m.post(f"/api/v2/san-exceptions/{eid}/close", json={"reason": "已修好"}, headers=_h(m)).status_code == 200
    assert u.get("/api/v2/san-exceptions/audit").status_code == 403
    assert [a["action"] for a in m.get("/api/v2/san-exceptions/audit").json()["items"]] == ["結案", "延期", "新增"]
