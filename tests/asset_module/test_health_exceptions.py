"""完整健檢「已知例外」（U12，2026-12-06）：只開放失敗的服務、必填原因與歸屬、30／90 天到期、
重灌（machine-id 變）失效、撤銷不刪、只給管理員、燈號不變。"""
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import health_exceptions as hx  # noqa: E402
import health_probe  # noqa: E402

ROLE_AWARE_TESTS = True
PW = "s3cure-pass!"
MID = "0123456789abcdef0123456789abcdef"
T0 = datetime(2026, 12, 6, 10, 0, 0)


def _conn():
    c = sqlite3.connect(":memory:")
    hx.ensure_table(c)
    return c


def _add(c, **kw):
    d = dict(ip="10.99.0.5", kind="failed_unit", target="container-mongodb.service", reason="屬巡檢系統，已停用",
             owner="巡檢專案", days=30, machine_id=MID, by="adam", now=T0)
    d.update(kw)
    return hx.add(c, **d)


def _item(failed=("container-mongodb.service",), mid=MID, **kw):
    d = {"ip": "10.99.0.5", "platform": "linux", "reachable": True, "failed_units": list(failed),
         "machine_id": mid, "overall": "red"}
    d.update(kw)
    return d


@pytest.mark.parametrize("kw,msg", [
    ({"kind": "ntp"}, "紅線"), ({"kind": "disk"}, "紅線"), ({"target": "rm -rf /"}, "格式"),
    ({"target": "x.service; reboot"}, "格式"), ({"reason": "  "}, "原因"), ({"owner": ""}, "歸屬"),
    ({"days": 365}, "30 或 90"), ({"days": 0}, "30 或 90"), ({"reason": "x" * 201}, "200"),
])
def test_不合規的登記_講原因拒絕(kw, msg):
    with pytest.raises(hx.ExceptionError, match=msg):
        _add(_conn(), **kw)


def test_還在失敗_算已知例外_燈號不變():
    c = _conn()
    _add(c)
    it = _item()
    hx.annotate(c, it, now=T0 + timedelta(days=1))
    assert [x["target"] for x in it["exceptions"]["known"]] == ["container-mongodb.service"]
    assert it["overall"] == "red"


def test_這次沒失敗_列為已恢復提醒撤銷():
    c = _conn()
    _add(c)
    it = _item(failed=())
    hx.annotate(c, it, now=T0 + timedelta(days=1))
    assert it["exceptions"]["known"] == [] and len(it["exceptions"]["recovered"]) == 1


def test_到期_或_重灌_或_讀不到識別碼_都失效():
    c = _conn()
    _add(c, days=30)
    it = _item()
    hx.annotate(c, it, now=T0 + timedelta(days=31))
    assert it["exceptions"]["known"] == [] and it["exceptions"]["invalid"][0]["invalid_why"] == "已到期"
    it = _item(mid="f" * 32)
    hx.annotate(c, it, now=T0 + timedelta(days=1))
    assert it["exceptions"]["known"] == [] and "重灌" in it["exceptions"]["invalid"][0]["invalid_why"]
    it = _item(mid=None)
    hx.annotate(c, it, now=T0 + timedelta(days=1))
    assert it["exceptions"]["known"] == [] and "識別碼" in it["exceptions"]["invalid"][0]["invalid_why"]


def test_別台_或_撤銷後_不算():
    c = _conn()
    x = _add(c)
    it = _item(ip="10.99.0.6")
    hx.annotate(c, it, now=T0)
    assert it["exceptions"]["known"] == []
    assert hx.remove(c, x["id"], "adam")["removed_by"] == "adam"
    assert hx.remove(c, x["id"], "adam") is None       # 撤銷兩次 → None
    it = _item()
    hx.annotate(c, it, now=T0)
    assert it["exceptions"]["known"] == []
    assert len(hx.list_for(c, "10.99.0.5", include_removed=True)) == 1   # 資料還在（稽核）


def test_同服務重新登記_舊的自動撤銷():
    c = _conn()
    _add(c)
    _add(c, reason="改理由", days=90)
    live = hx.list_for(c, "10.99.0.5")
    assert len(live) == 1 and live[0]["reason"] == "改理由"
    assert len(hx.list_for(c, "10.99.0.5", include_removed=True)) == 2


def test_連不上或非Linux_不比對():
    c = _conn()
    _add(c)
    for it in (_item(reachable=False), _item(platform="aix")):
        hx.annotate(c, it, now=T0)
        assert it["exceptions"] == {"known": [], "recovered": [], "invalid": []}


def test_收集指令有讀識別碼_而且不用sudo():
    seg = [s for s in health_probe._METRICS_CMD.split("echo @@") if s.startswith("MACHINEID")][0]
    assert "cat /etc/machine-id" in seg and "sudo" not in seg


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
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
    db.create_user(c, "adam", auth.hash_password(PW), role="admin")
    db.create_user(c, "uma", auth.hash_password(PW), role="user")
    c.close()

    def login(u):
        cl = TestClient(api.app)
        assert cl.post("/api/auth/login", json={"username": u, "password": PW}).status_code == 200
        return cl
    yield login, p
    api.app.dependency_overrides.clear()


BODY = {"ip": "10.99.0.5", "target": "container-mongodb.service", "reason": "屬巡檢系統", "owner": "巡檢專案",
        "days": 30, "machine_id": MID}


def test_API_管理員登記_列表_撤銷(env):
    login, _p = env
    a = login("adam")
    r = a.post("/api/health-check/exceptions", json=BODY)
    assert r.status_code == 200, r.text
    xid = r.json()["id"]
    assert a.get("/api/health-check/exceptions", params={"ip": "10.99.0.5"}).json()["items"][0]["created_by"] == "adam"
    assert a.post("/api/health-check/exceptions", json={**BODY, "kind": "ntp"}).status_code == 400
    assert a.delete(f"/api/health-check/exceptions/{xid}").status_code == 200
    assert a.delete(f"/api/health-check/exceptions/{xid}").status_code == 404


def test_API_一般帳號_與_登入停用_不能登記(env):
    login, p = env
    u = login("uma")
    assert u.post("/api/health-check/exceptions", json=BODY).status_code == 403
    c = db.get_connection(p)
    db.set_setting(c, "auth_disabled", "1")
    c.close()
    from fastapi.testclient import TestClient
    assert TestClient(api.app).post("/api/health-check/exceptions", json=BODY).status_code == 403


# ===== U13 出現模式：新出現／反覆／持續；以天為單位；重灌清空；最多留 3 天 =====
def _run(c, day, failed, mid=MID):
    it = _item(failed=failed, mid=mid)
    hx.record_and_tag(c, it, now=T0 + timedelta(days=day))
    return it["failed_pattern"]


def test_第一次沒有前例_不標():
    assert _run(_conn(), 0, ["a.service"]) == {}


def test_好好壞_新出現__壞好壞_反覆__壞壞壞_持續3():
    c = _conn()
    _run(c, 0, ["b.service"]); _run(c, 1, ["b.service"])
    p = _run(c, 2, ["a.service", "b.service"])
    assert p["a.service"]["key"] == "new" and p["b.service"]["label"] == "持續（連 3 次以上）"
    c = _conn()
    _run(c, 0, ["a.service"]); _run(c, 1, [])
    assert _run(c, 2, ["a.service"])["a.service"]["key"] == "flap"


def test_同一天連按_只算一次():
    c = _conn()
    _run(c, 0, []); _run(c, 1, ["a.service"])
    for _ in range(3):
        p = hx.record_and_tag(c, it := _item(failed=["a.service"]), now=T0 + timedelta(days=1, hours=2)) or it["failed_pattern"]
    assert p["a.service"]["key"] == "new"          # 上次（前一天）沒壞 → 仍是新出現，不會被同日重按灌成持續


def test_重灌後舊紀錄不算_也清掉():
    c = _conn()
    _run(c, 0, ["a.service"]); _run(c, 1, ["a.service"])
    assert _run(c, 2, ["a.service"], mid="e" * 32) == {}
    assert c.execute("SELECT COUNT(*) FROM health_failed_hist WHERE machine_id=?", (MID,)).fetchone()[0] == 0


def test_超過30天的不算_每台最多留3天():
    c = _conn()
    _run(c, 0, ["a.service"])
    assert _run(c, 40, ["a.service"]) == {}
    for d in range(41, 46):
        _run(c, d, [])
    assert c.execute("SELECT COUNT(*) FROM health_failed_hist").fetchone()[0] == 3



# ===== Antigravity 檢核修正 =====
def test_沒有識別碼或全零_不能登記():
    for m in (None, "0" * 32):
        with pytest.raises(hx.ExceptionError, match="識別碼"):
            _add(_conn(), machine_id=m)


def test_服務狀態沒查到_不比對也不記():
    c = _conn()
    _add(c)
    it = _item(failed=(), coverage={"missing": [{"key": "services"}]})
    hx.annotate(c, it, now=T0)
    hx.record_and_tag(c, it, now=T0)
    assert it["exceptions"]["recovered"] == []
    assert c.execute("SELECT COUNT(*) FROM health_failed_hist").fetchone()[0] == 0


def test_失效但這次沒失敗_放已恢復可撤銷():
    c = _conn()
    _add(c)
    it = _item(failed=())
    hx.annotate(c, it, now=T0 + timedelta(days=40))
    assert it["exceptions"]["invalid"] == [] and it["exceptions"]["recovered"][0]["invalid_why"] == "已到期"


def test_讀不到識別碼_不標模式():
    c = _conn()
    _run(c, 0, ["a.service"])
    assert _run(c, 1, ["a.service"], mid=None) == {}


def test_模式附日期():
    c = _conn()
    _run(c, 0, [])
    p = _run(c, 1, ["a.service"])
    assert "2026-12-06" in p["a.service"]["detail"]


def test_API_列表也只給管理員(env):
    login, _p = env
    assert login("uma").get("/api/health-check/exceptions", params={"ip": "10.99.0.5"}).status_code == 403
