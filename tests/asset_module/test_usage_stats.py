"""系統使用概況（U68）：每人每月使用天數、次數、時間、登入次數、最常用功能。

守的是「數字怎麼算」與「加總＝下鑽」，不是只看 200：
1. 5 分鐘一格、同一格多次請求只算一次
2. 停 30 分鐘以上才算下一次；跨午夜沒停就是同一次，算在開始那天
3. 每天的時間／次數加起來＝當月（加總＝下鑽）
4. 左上「在線人數」自動查詢不算使用；登入停用的假帳號不算人
5. 排除帳號只影響統計，改回來就恢復；改設定有稽核
6. 只有管理員看得到
7. 功能標頭只收選單路徑，不收網址參數
"""
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import usage_stats as us  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

_PW = "test-password-123"


def _db(tmp):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return p


def _reset():
    with us._lock:
        us._pending.clear()


def _hit(user, ts, page="/v2/hosts", path="/api/x"):
    us.record(user, path, page, now=datetime.strptime(ts, "%Y-%m-%d %H:%M"))


class _FlushDay(date):
    """寫入當下固定在測試資料那一週：flush 會清掉「今天往前 RETAIN_DAYS 天」以前的列，
    用真實今天的話，2028-01 起這裡寫死的 2026-11／12 資料一寫進去就被清掉。"""

    @classmethod
    def today(cls):
        return cls(2026, 12, 7)


def _flushed(db_path):
    conn = db.get_connection(db_path)
    try:
        with mock.patch.object(us, "date", _FlushDay):
            us.flush(conn)
    finally:
        conn.close()


def _month(db_path, month="2026-12"):
    conn = db.get_connection(db_path)
    try:
        return us.month_stats(conn, month)
    finally:
        conn.close()


def _user(db_path, u, month="2026-12"):
    conn = db.get_connection(db_path)
    try:
        return us.user_month(conn, u, month)
    finally:
        conn.close()


def test_同一格多次請求只算一格_停30分鐘以上才算新的一次():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        p = _db(tmp)
        for t in ("09:00", "09:01", "09:04"):        # 同一格（09:00–09:05）
            _hit("amy", f"2026-12-01 {t}")
        _hit("amy", "2026-12-01 09:30")               # 空 5 格（25 分）→ 同一次
        _hit("amy", "2026-12-01 10:05")               # 09:35 起空 6 格（30 分）→ 新的一次
        _flushed(p)
        m = _month(p)
        u = m["users"][0]
        assert u["username"] == "amy"
        assert u["minutes"] == 15 and u["sessions"] == 2 and u["days"] == 1


def test_跨午夜沒停是同一次_算在開始那天_每天加總等於當月():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        p = _db(tmp)
        _hit("bob", "2026-12-01 23:50")
        _hit("bob", "2026-12-01 23:55")
        _hit("bob", "2026-12-02 00:00")
        _hit("bob", "2026-12-02 15:00")
        _hit("bob", "2026-12-05 08:00", page="/v2/onboard")
        _flushed(p)
        m = _month(p)["users"][0]
        d = _user(p, "bob")
        by = {x["day"]: x for x in d["days"]}
        assert by["2026-12-01"]["sessions"] == 1 and by["2026-12-02"]["sessions"] == 1
        assert m["sessions"] == 3 == sum(x["sessions"] for x in d["days"])
        assert m["minutes"] == 25 == sum(x["minutes"] for x in d["days"])
        assert m["days"] == 3 == d["totals"]["days"]
        assert by["2026-12-01"]["first"] == "23:50" and by["2026-12-01"]["last"] == "24:00"


def test_在線人數自動查詢與登入停用假帳號都不算():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        p = _db(tmp)
        _hit("amy", "2026-12-01 09:00", path="/api/online")
        _hit("(未登入·登入已停用)", "2026-12-01 09:00")
        _flushed(p)
        assert _month(p)["users"] == []


def test_功能只收選單路徑_不收網址參數():
    assert us.clean_page("/v2/hosts") == "/v2/hosts"
    assert us.clean_page("/v2/hosts?q=10.99.0.1") == ""
    assert us.clean_page("https://x/v2") == ""
    assert us.clean_page(None) == ""


def test_分兩次寫入會合併不會蓋掉_功能排行與人數():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        p = _db(tmp)
        _hit("amy", "2026-12-03 09:00", page="/v2/hosts")
        _flushed(p)
        _hit("amy", "2026-12-03 09:00", page="/v2/hosts")   # 同一格再來一次：不重複算
        _hit("amy", "2026-12-03 09:10", page="/v2/onboard")
        _hit("cat", "2026-12-03 09:10", page="/v2/hosts")
        _flushed(p)
        m = _month(p)
        amy = next(x for x in m["users"] if x["username"] == "amy")
        assert amy["minutes"] == 10
        pages = {x["page"]: x for x in m["pages"]}
        assert pages["/v2/hosts"]["minutes"] == 10 and pages["/v2/hosts"]["users"] == 2
        assert pages["/v2/onboard"]["users"] == 1
        assert m["totals"]["minutes"] == sum(x["minutes"] for x in m["users"])


def test_寫入失敗放回記憶體_下次再寫():
    _reset()
    _hit("amy", "2026-12-04 09:00")

    class Boom:
        def execute(self, *a, **k):
            raise RuntimeError("locked")

        def rollback(self):
            pass

    try:
        us.flush(Boom())
    except RuntimeError:
        pass
    assert ("amy", "2026-12-04") in us._pending
    _reset()


def _client(tmp):
    p = _db(tmp)

    def _override():
        conn = db.get_connection(p)
        try:
            yield conn
        finally:
            conn.close()

    api.app.dependency_overrides[api.get_db] = _override
    conn = db.get_connection(p)
    try:
        db.create_user(conn, "admin", auth.hash_password(_PW), role="admin")
        db.create_user(conn, "joe", auth.hash_password(_PW), role="user")
        conn.commit()
    finally:
        conn.close()
    return TestClient(api.app), p


def _login(c, u):
    r = c.post("/api/auth/login", json={"username": u, "password": _PW})
    assert r.status_code == 200, r.text


def test_API_只有管理員_排除帳號可還原且留稽核_登入次數另列():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        c, p = _client(tmp)
        try:
            _login(c, "joe")
            assert c.get("/api/v2/usage").status_code == 403
            assert c.get("/api/v2/usage/user?username=joe").status_code == 403
            c.post("/api/auth/logout")
            _login(c, "admin")
            month = datetime.now().strftime("%Y-%m")
            r = c.get("/api/v2/usage", headers={"X-Webit-Page": "/v2/settings"})
            assert r.status_code == 200, r.text
            body = r.json()
            names = {x["username"] for x in body["users"]}
            assert {"admin", "joe"} <= names            # 兩人都登入過（joe 只有登入次數也要列）
            admin = next(x for x in body["users"] if x["username"] == "admin")
            assert admin["logins"] >= 1 and admin["minutes"] >= 5
            csrf = c.cookies.get(auth.CSRF_COOKIE_NAME)
            r = c.put("/api/v2/usage/settings", json={"exclude": ["joe", " joe ", ""]}, headers={"X-CSRF-Token": csrf})
            assert r.status_code == 200 and r.json()["excluded"] == ["joe"]
            body = c.get(f"/api/v2/usage?month={month}").json()
            assert "joe" not in {x["username"] for x in body["users"]} and body["excluded"] == ["joe"]
            c.put("/api/v2/usage/settings", json={"exclude": []}, headers={"X-CSRF-Token": csrf})
            assert "joe" in {x["username"] for x in c.get("/api/v2/usage").json()["users"]}
            conn = db.get_connection(p)
            try:
                acts = [r[0] for r in conn.execute("SELECT action FROM activity_log WHERE path = '/api/v2/usage/settings'")]
            finally:
                conn.close()
            assert any("joe" in a for a in acts)
        finally:
            api.app.dependency_overrides.clear()
            _reset()


def test_月份亂填不會500_一律當本月():
    now = datetime.now().strftime("%Y-%m")
    for bad in ("2026-13", "2026-00", "0001-01", "abc", None, "2026-1"):
        assert us._month_ok(bad) == now
    assert us._month_ok("2026-11") == "2026-11"


def test_跨月夜班_新月份月初重新算一次_不會有時間卻0次():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        p = _db(tmp)
        _hit("dan", "2026-11-30 23:55")
        _hit("dan", "2026-12-01 00:00")
        _flushed(p)
        assert _month(p, "2026-11")["users"][0]["sessions"] == 1
        dec = _month(p, "2026-12")["users"][0]
        assert dec["sessions"] == 1 and dec["minutes"] == 5
        assert _user(p, "dan")["totals"]["sessions"] == 1


def test_同一天功能種類有上限_其餘歸其他():
    _reset()
    with tempfile.TemporaryDirectory() as tmp:
        p = _db(tmp)
        for i in range(us.MAX_PAGES + 5):
            _hit("eve", "2026-12-06 10:00", page=f"/v2/fake{i}")
        _flushed(p)
        pages = {x["page"] for x in _month(p)["pages"]}
        assert len(pages) == us.MAX_PAGES + 1 and us.OTHER_PAGE in pages


def test_require_auth只記記憶體_不在請求裡寫資料庫():
    src = (ROOT / "APP" / "asset-module" / "backend" / "_app_shared.py").read_text(encoding="utf-8")
    block = src[src.index("usage_stats.record("):][:200]
    assert "flush" not in block
