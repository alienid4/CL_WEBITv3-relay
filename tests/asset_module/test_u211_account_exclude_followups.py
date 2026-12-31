"""U211：帳號盤點「排除／納回」四項小修。
① 資料庫忙碌回 503 中文訊息、資料不留一半 ③ 位址前後帶定位字元／全形空白時，核對跟畫面同一個判法
④ set_host_excluded 會先提交呼叫端未提交的寫入（現況釘住）。
"""
import sqlite3

import pytest

from test_u151_account_latest_per_host import make  # noqa: F401 - 沿用假機隊
from test_u151_account_latest_per_host import _no_vmware_lookup  # noqa: F401
from test_u204_account_unreachable import _audit, _probe_fail, _second_row, _snapshot, _vn

import account_inventory
import activity
import db

_BUSY = "資料庫忙碌，請稍後重試"


@pytest.fixture
def web(tmp_path):
    """登入好的 API＋同一個庫的連線；路由用的連線不等鎖（busy_timeout=0），測試不必真的等 5 秒。"""
    import api
    import auth
    from fastapi.testclient import TestClient

    p = tmp_path / "t.db"
    db.init_db(p)

    left_open: list[bool] = []                  # 每條路由連線關閉前還在不在交易中

    def _ov():
        c = db.get_connection(p)
        c.execute("PRAGMA busy_timeout = 0")
        try:
            yield c
        finally:
            left_open.append(c.in_transaction)  # 要在 close 之前記：close 會自動回滾，事後看不出來
            c.close()

    api.app.dependency_overrides[api.get_db] = _ov
    c = db.get_connection(p)
    try:
        db.create_user(c, "tester", auth.hash_password("test-password-123"))
        db.insert_hardware(c, asset_serial="A-1", hostname="h", ip="10.99.0.101", collect_ok=1)
        c.execute("INSERT INTO host_account (ip, asset_serial, username) VALUES ('10.99.0.101','A-1','root')")
        c.commit()
        client = TestClient(api.app, raise_server_exceptions=False)
        assert client.post("/api/auth/login",
                           json={"username": "tester", "password": "test-password-123"}).status_code == 200
        yield client, c, p, left_open
    finally:
        c.close()
        api.app.dependency_overrides.clear()


def _state(c):
    return (c.execute("SELECT COUNT(*) FROM host_account").fetchone()[0],
            c.execute("SELECT COUNT(*) FROM activity_log WHERE action LIKE 'account_%'").fetchone()[0],
            sorted(account_inventory.get_excluded_serials(c)))


def _put(client, exclude=True):
    return client.put("/api/accounts/exclude", json={"asset_serial": "A-1", "exclude": exclude})


def test_資料庫被別的寫入佔住_回503中文_什麼都沒改(web):
    client, c, p, _left = web
    before = _state(c)
    other = sqlite3.connect(p)
    try:
        other.execute("BEGIN IMMEDIATE")
        r = _put(client)
    finally:
        other.rollback()
        other.close()
    assert (r.status_code, r.json()) == (503, {"detail": _BUSY}), r.text
    assert r.headers["Retry-After"] == "3"
    assert _state(c) == before
    assert _put(client).status_code == 200                      # 放開之後重試就成功


def _err(message, code=None):
    e = sqlite3.OperationalError(message)
    if code is not None:
        e.sqlite_errorcode = code
    return e


@pytest.mark.parametrize("error,status", [
    (_err("database is locked"), 503), (_err("database table is locked: host_account"), 503),
    (_err("database schema is locked: main"), 503), (_err("database is busy"), 503),
    (_err("no such column: x"), 500), (_err("no such column: is_locked"), 500),
    (_err("no such table: busy_queue"), 500), (_err('near "locked": syntax error'), 500),
    (_err("x", 5), 503), (_err("x", 6 | (1 << 8)), 503),          # 有錯誤碼只看主碼
    (_err("database is locked", 1), 500),
], ids=str)
def test_做到一半才出錯_整筆回滾_只有忙碌轉503(web, monkeypatch, error, status):
    client, c, _p, left_open = web
    before = _state(c)
    real = activity.log

    def boom(conn, **kw):
        if str(kw.get("action", "")).startswith("account_"):     # 這時帳號資料已刪、排除清單已寫、還沒提交
            raise error
        return real(conn, **kw)

    monkeypatch.setattr(activity, "log", boom)
    left_open.clear()
    r = _put(client)
    assert r.status_code == status, r.text
    assert (r.json()["detail"] == _BUSY) if status == 503 else (_BUSY not in r.text)
    assert _state(c) == before
    assert left_open and not any(left_open), left_open          # 回傳前自己回滾，不靠關連線


def test_操作紀錄可用排除與納回篩選(web):
    client, _c, _p, _left = web
    assert _put(client).status_code == 200
    assert _put(client, False).status_code == 200
    for action in ("account_exclude", "account_include"):
        body = client.get(f"/api/activity?action={action}").json()
        assert body["total"] == 1 and body["rows"][0]["action"] == action


# ---- ③ 位址前後帶定位字元、全形空白 ----
_PAD = "\t{}\u3000"


@pytest.mark.parametrize("case,expected", [
    ("取消納管紀錄帶空白_仍算取消納管", 0),
    ("之後成功納管的紀錄帶空白_解除取消納管", 1),
    ("被排除的同位址登記帶空白_連不到不算", 0),
])
def test_位址帶定位字元與全形空白_核對跟畫面一致(make, case, expected):
    f = make(2)
    f.collect()
    ip = f.ips[0]
    if case.startswith("取消納管"):
        _audit(f, _PAD.format(ip), "revoke", 1, "2026-12-01 01:00:00")
    elif case.startswith("之後"):
        _audit(f, ip, "revoke", 1, "2026-12-01 01:00:00")
        _audit(f, _PAD.format(ip), "manual", 1, "2026-12-02 01:00:00")
    else:
        _second_row(f, "A-1B", _PAD.format(ip), "other-host")
        db.set_setting(f.conn, "account_exclude_serials", "A-1B")
    _probe_fail(f, "A-1")
    assert f.summary()["unreachable_machines"] == expected
    fails, bad = _vn(f)
    assert fails == 0, bad


@pytest.mark.parametrize("first,second,expected", [
    (("manual", ""), ("revoke", None), 1),      # SQLite：NULL 排在空字串前面，最後一筆是 manual
    (("revoke", ""), ("manual", None), 0),
], ids=["空字串成功納管_NULL取消", "空字串取消_NULL成功納管"])
def test_納管紀錄時間是空字串或NULL_兩端取到同一筆(make, first, second, expected):
    f = make(2)
    f.collect()
    for trigger, at in (first, second):
        _audit(f, f.ips[0], trigger, 1, at)
    _probe_fail(f, "A-1")
    assert f.summary()["unreachable_machines"] == expected
    fails, bad = _vn(f)
    assert fails == 0, bad


# ---- ④ 現況釘住 ----
@pytest.mark.parametrize("fail", [False, True], ids=["排除成功", "排除失敗回滾"])
def test_現況釘住_呼叫前未提交的寫入會先被提交(make, fail):
    f = make(1)
    f.collect()
    if fail:
        f.conn.execute("CREATE TRIGGER boom BEFORE INSERT ON activity_log BEGIN SELECT RAISE(ABORT, 'boom'); END")
        f.conn.commit()
    before = _snapshot(f)
    f.conn.execute("UPDATE hardware SET hostname = 'pending-write' WHERE asset_serial = 'A-1'")
    assert f.conn.in_transaction
    if fail:
        with pytest.raises(sqlite3.DatabaseError):
            account_inventory.set_host_excluded(f.conn, "A-1", True)
        assert _snapshot(f) == before                            # 排除本身整筆回滾
    else:
        account_inventory.set_host_excluded(f.conn, "A-1", True)
    assert not f.conn.in_transaction
    other = sqlite3.connect(f.conn.execute("PRAGMA database_list").fetchone()[2])
    try:                                                         # 呼叫端那筆已提交，回滾也收不回來
        assert other.execute("SELECT hostname FROM hardware WHERE asset_serial = 'A-1'").fetchone()[0] \
            == "pending-write"
    finally:
        other.close()
