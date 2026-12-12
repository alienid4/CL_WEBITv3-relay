"""G9 SAN 資料過舊門檻設定（2.107.0）：讀登入即可、寫只限管理員、範圍 1～3650、改了留操作紀錄（改前→改後）。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import san_path  # noqa: E402

ROLE_AWARE_TESTS = True
PW = "s3cure-pass!"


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
    db.create_user(c, "adam", auth.hash_password(PW), role="admin")
    db.create_user(c, "uma", auth.hash_password(PW), role="user")
    c.close()

    def login(u):
        cl = TestClient(api.app)
        assert cl.post("/api/auth/login", json={"username": u, "password": PW}).status_code == 200
        return cl
    yield login, p
    api.app.dependency_overrides.clear()


def _put(cl, body):
    tok = cl.cookies.get("csrf_token")
    return cl.put("/api/v2/san-impact/settings", json=body, headers={"X-CSRF-Token": tok} if tok else {})


def test_預設_線上14_離線7(env):
    login, _p = env
    r = login("uma").get("/api/v2/san-impact/settings").json()
    assert r["settings"] == {"online": 14, "offline": 7} and r["can_edit"] is False


def test_一般帳號不能改_管理員改了留紀錄(env):
    login, p = env
    assert _put(login("uma"), {"online": 20, "offline": 10}).status_code == 403
    a = login("adam")
    r = _put(a, {"online": 20, "offline": 10})
    assert r.status_code == 200, r.text
    assert r.json()["settings"] == {"online": 20, "offline": 10}
    c = db.get_connection(p)
    assert san_path.stale_days(c) == {"online": 20, "offline": 10}
    log = [x[0] for x in c.execute("SELECT path FROM activity_log WHERE action = 'san_stale_settings'")]
    c.close()
    assert log and "14→20" in log[0] and "7→10" in log[0]


@pytest.mark.parametrize("body", [{"online": 0, "offline": 7}, {"online": 14, "offline": 4000}, {"online": "x", "offline": 7}])
def test_範圍外擋下(env, body):
    login, _p = env
    assert _put(login("adam"), body).status_code == 422


def test_設定值壞掉_用預設(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("INSERT INTO app_settings (key, value) VALUES ('san_stale_days_online', 'abc')")
    assert san_path.stale_days(c)["online"] == 14
    c.close()
