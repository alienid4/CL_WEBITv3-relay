"""原文只給管理員（第一步）：名單欄依身分讀得到或讀不到，總開關、背景工作、兩支非讀取端點、快取。假資料。"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api
import auth
import config_audit
import db
import raw_mask

ROLE_AWARE_TESTS = True
_PW = "probe-only-pass!9"  # 測試用假密碼
BACKEND = Path(raw_mask.__file__).parent

#: 寫死：名單多一欄或少一欄都要連測試一起改
EXPECTED = {
    "config_audit_run": {"raw"}, "san_switch": {"raw_json"}, "san_import_archive": {"content"},
    "service_collect_runs": {"error"}, "software_collect_runs": {"error"}, "ci_graph_runs": {"error"},
}
WHOLE_OUTPUT = "FAKE-WHOLE-OUTPUT"
NOTICE = "僅管理員可看"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    path = tmp_path / "asset.db"
    db.init_db(path)
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)

    def get_db():
        conn = db.get_connection(path)
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setitem(api.app.dependency_overrides, api.get_db, get_db)
    conn = db.get_connection(path)
    for name, role in (("boss", "admin"), ("alice", "user"), ("vera", "viewer")):
        db.create_user(conn, name, auth.hash_password(_PW), role=role)
    db.insert_hardware(conn, asset_serial="A-1", hostname="demo-h1", ip="10.99.2.1", asset_status="使用中")
    db.insert_hardware(conn, asset_serial="A-2", hostname="demo-h2", ip="10.99.2.2", asset_status="使用中")
    db.insert_hardware(conn, asset_serial="S-1", hostname="demo-san", ip="10.99.2.9", asset_status="使用中",
                       asset_name="SAN Switch")
    conn.execute("UPDATE hardware SET collect_ok = 0, collect_error = 'FAKE-HW-ERR' WHERE asset_serial = 'A-1'")
    conn.execute("UPDATE hardware SET collect_ok = 0, collect_error = '取消納管 FAKE-HW-ERR' "
                 "WHERE asset_serial = 'A-2'")
    config_audit._ensure(conn)
    conn.execute("INSERT INTO config_audit_run (id, imported_at, status, hostname, raw) "
                 "VALUES (1, '2026-01-01 00:00:00', 'ready', 'demo-h1', ?)", (WHOLE_OUTPUT,))
    conn.execute("INSERT INTO san_switch (ip, raw_json, data_json, collected_at) VALUES ('10.99.2.9', ?, '{}', "
                 "'2026-01-01 00:00:00')", (json.dumps({"switchshow": WHOLE_OUTPUT}),))
    import san_collector

    archive_id = san_collector.archive(conn, "10.99.2.9", "online_collect", WHOLE_OUTPUT, True)
    for table in ("service_collect_runs", "software_collect_runs", "ci_graph_runs"):
        conn.execute(f"INSERT INTO {table} (trigger, status, error) VALUES ('manual', 'failed', 'FAKE-RUN-ERR')")
    conn.commit()

    def client(who: str | None):
        c = TestClient(api.app)
        if who:
            r = c.post("/api/auth/login", json={"username": who, "password": _PW})
            assert r.status_code == 200, r.text
            c.headers["X-CSRF-Token"] = c.cookies.get("csrf_token") or ""
        return c

    yield type("Env", (), {"path": path, "conn": conn, "client": staticmethod(client), "archive_id": archive_id})
    conn.close()


def _read(client) -> dict:
    """名單欄目前讀到什麼（走真的端點）。"""
    def get(url):
        r = client.get(url)
        assert r.status_code == 200, f"{url}: {r.status_code} {r.text}"
        return r.json()

    services = get("/api/services/summary")
    software = get("/api/software/summary")
    archive = get("/api/san/switches/10.99.2.9/archive")["items"][0]
    detail = get("/api/config-audit/1")
    switch = get("/api/san/switches/10.99.2.9")
    assert "raw" in detail and "raw_json" in switch and "size" in archive      # 欄位照舊存在
    assert "error" in services["last_run"] and "error" in software["last_run"]
    return {
        "config_audit_run.raw": detail["raw"],
        "san_switch.raw_json": switch["raw_json"],
        "san_import_archive.content": archive["size"],          # 清單只給大小；本體見下面的下載測試
        "service_collect_runs.error": services["last_run"]["error"],
        "software_collect_runs.error": software["last_run"]["error"],
        "ci_graph_runs.error": get("/api/ci/rebuild/status")["error"],
    }


def _visible(client) -> None:
    got = _read(client)
    assert all(got.values()), got


def _hidden(client) -> None:
    got = _read(client)
    assert got == dict.fromkeys(got), got


def test_名單就是這幾欄(env):
    assert {t: set(c) for t, c in raw_mask.MASKED.items()} == EXPECTED
    assert set(_read(env.client("boss"))) == {f"{t}.{c}" for t, cols in EXPECTED.items() for c in cols}


def test_管理員看得到_一般與唯讀看不到(env):
    _visible(env.client("boss"))
    _hidden(env.client("alice"))
    _hidden(env.client("vera"))


def test_快取兩個方向都不串(env):
    _hidden(env.client("vera"))
    _visible(env.client("boss"))
    _hidden(env.client("vera"))


def test_下載原文只有管理員(env):
    url = f"/api/san/archive/{env.archive_id}/text"
    assert env.client("boss").get(url).text == WHOLE_OUTPUT
    assert env.client("vera").get(url).status_code == 403
    conn = db.get_connection(env.path)
    raw_mask.apply(conn)
    row = conn.execute("SELECT * FROM san_import_archive").fetchone()
    assert "content" in row.keys() and row["content"] is None
    conn.close()


@pytest.mark.parametrize("who", ["vera", "alice", None])
def test_登入停用_環境變數_全部看得到(env, monkeypatch, who):
    client = env.client(who)
    monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    _visible(client)


@pytest.mark.parametrize("who", ["vera", "alice", None])
def test_登入停用_系統設定_全部看得到(env, who):
    client = env.client(who)
    env.conn.execute("INSERT INTO app_settings (key, value) VALUES ('auth_disabled', '1')")
    env.conn.commit()
    _visible(client)


def test_登入停用但帶著唯讀登入_也不能改總開關(env, monkeypatch):
    vera = env.client("vera")
    monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    assert vera.put("/api/admin/raw-mask", json={"enabled": False}).status_code == 403
    assert not env.conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (raw_mask.SWITCH_KEY,)).fetchone()


def test_總開關_只有管理員能改_關掉回原行為_有稽核(env):
    boss, vera, alice = env.client("boss"), env.client("vera"), env.client("alice")
    for other in (vera, alice):
        assert other.get("/api/admin/raw-mask").status_code == 403
        assert other.put("/api/admin/raw-mask", json={"enabled": False}).status_code == 403
    assert boss.get("/api/admin/raw-mask").json() == {"enabled": True, "locked": False}     # 預設開
    assert boss.put("/api/admin/raw-mask", json={"enabled": False}).json() == {"enabled": False, "locked": False}
    _visible(vera)
    _visible(alice)
    assert boss.put("/api/admin/raw-mask", json={"enabled": True}).json() == {"enabled": True, "locked": False}
    _hidden(vera)
    actions = [r[0] for r in env.conn.execute(
        "SELECT action FROM activity_log WHERE path = '/api/admin/raw-mask' AND action LIKE '%原文%' ORDER BY id")]
    assert actions == ["關閉原文只給管理員", "打開原文只給管理員"]


def test_背景工作讀得到原文(env):
    _hidden(env.client("vera"))
    conn = db.get_connection(env.path)          # 排程、匯入、verify_numbers 走的路：不經過登入
    assert conn.execute("SELECT raw FROM config_audit_run").fetchone()[0] == WHOLE_OUTPUT
    assert conn.execute("SELECT error FROM ci_graph_runs").fetchone()[0] == "FAKE-RUN-ERR"
    assert not raw_mask.is_applied(conn)
    conn.close()


def test_先查過再裝遮罩也讀不到_欄名不變(env):
    conn = db.get_connection(env.path)
    sql = "SELECT error, status FROM ci_graph_runs"
    assert conn.execute(sql).fetchone()["error"] == "FAKE-RUN-ERR"
    raw_mask.apply(conn)
    row = conn.execute(sql).fetchone()
    assert row.keys() == ["error", "status"] and tuple(row) == (None, "failed")
    assert raw_mask.is_applied(conn)
    conn.close()


def _batch(client) -> dict:
    r = client.post("/api/assets/batch-lookup", json={"terms": ["demo-h1", "demo-h2"]})
    assert r.status_code == 200, r.text
    return {d["asset_serial"]: d["collect_error"] for d in r.json()}


def test_批次查詢不給非管理員收集錯誤原文(env, monkeypatch):
    assert _batch(env.client("boss")) == {"A-1": "FAKE-HW-ERR", "A-2": "取消納管 FAKE-HW-ERR"}
    expected = {"A-1": NOTICE, "A-2": f"已取消納管（詳情{NOTICE}）"}
    vera = env.client("vera")
    assert _batch(vera) == expected
    assert _batch(env.client("alice")) == expected
    monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    assert _batch(vera)["A-1"] == "FAKE-HW-ERR"


def _hardware(env, serial="A-1") -> dict:
    return dict(env.conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (serial,)).fetchone())


def test_存檔資產不回原文(env):
    r = env.client("alice").put("/api/assets/A-1", json={"fields": {"hostname": "demo-h1"}})
    assert r.status_code == 200 and r.json()["hardware"]["collect_error"] == NOTICE, r.text
    boss = env.client("boss").put("/api/assets/A-1", json={"fields": {"hostname": "demo-h1"}})
    assert boss.json()["hardware"]["collect_error"] == "FAKE-HW-ERR"


@pytest.mark.parametrize("who", ["alice", "boss"])
@pytest.mark.parametrize("column,value", [("collect_error", ""), ("collect_error", "改掉"), ("collect_error", NOTICE),
                                          ("collect_ok", 1), ("collect_checked_at", "2000-01-01 00:00:00")])
def test_存檔資產不收收集狀態欄_整筆不寫(env, who, column, value):
    before = _hardware(env)
    r = env.client(who).put("/api/assets/A-1", json={"fields": {column: value, "hostname": "demo-new"}})
    assert r.status_code == 400 and column in r.json()["detail"], r.text
    assert _hardware(env) == before


def test_手動新增也不收收集狀態欄(env):
    r = env.client("boss").post("/api/assets/manual", json={"fields": {"asset_serial": "N-1", "collect_ok": 1}})
    assert r.status_code == 400 and "collect_ok" in r.json()["detail"], r.text
    assert not env.conn.execute("SELECT 1 FROM hardware WHERE asset_serial = 'N-1'").fetchone()


@pytest.mark.parametrize("who", ["alice", "boss"])
def test_一般欄位剛好填固定字樣_照實存(env, who):
    for value in (NOTICE, f"已取消納管（詳情{NOTICE}）"):
        r = env.client(who).put("/api/assets/A-1", json={"fields": {"remark": value}})
        assert r.status_code == 200 and r.json()["updated_fields"] == 1, r.text
        assert _hardware(env)["remark"] == value


def test_批次查詢與存檔資產的回應只有登記過的欄(env):
    """非讀取端點讀取層遮不到：回應多塞任何一欄（例如整份組態輸出）都要紅。登記＝資產表的欄。"""
    columns = {r[1] for r in env.conn.execute("PRAGMA table_info(hardware)")}
    for who in ("alice", "vera"):
        r = env.client(who).post("/api/assets/batch-lookup", json={"terms": ["demo-h1", "demo-h2"]})
        assert r.status_code == 200 and len(r.json()) == 2, r.text
        for row in r.json():
            assert set(row) == columns, set(row) ^ columns
    r = env.client("alice").put("/api/assets/A-1", json={"fields": {"remark": "x"}})
    assert set(r.json()) == {"updated_fields", "hardware"}
    assert set(r.json()["hardware"]) == columns


def test_總開關設定讀不到時當成打開():
    class Broken:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("database is locked")

    assert raw_mask.enabled(Broken()) is True


@pytest.mark.parametrize("how", ["env", "setting"])
@pytest.mark.parametrize("who", ["boss", None])
def test_登入停用時誰都不能改總開關(env, monkeypatch, how, who):
    client = env.client(who)
    if how == "env":
        monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    else:
        env.conn.execute("INSERT INTO app_settings (key, value) VALUES ('auth_disabled', '1')")
        env.conn.commit()
    r = client.put("/api/admin/raw-mask", json={"enabled": False})
    assert r.status_code == 403 and "登入功能停用中" in r.json()["detail"], r.text
    assert not env.conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (raw_mask.SWITCH_KEY,)).fetchone()
    assert client.get("/api/admin/raw-mask").json() == {"enabled": True, "locked": True}


def test_主機頁的SAN區段照列欄位(env):
    def rows(client):
        r = client.get("/api/v2/machine/section", params={"key": "demo-san", "name": "san"})
        assert r.status_code == 200, r.text
        return {x["field"]: x["value"] for x in r.json()["rows"]}

    boss, vera = rows(env.client("boss")), rows(env.client("vera"))
    assert boss.keys() == vera.keys()
    assert WHOLE_OUTPUT in boss["raw_json"] and vera["raw_json"] == NOTICE


def _sql_strings():
    for path in sorted(BACKEND.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield path.name, node.value
            elif isinstance(node, ast.JoinedStr):
                yield path.name, "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)


def test_名單欄用表別名取值時一定有AS_而且沒有RETURNING():
    """遮掉的欄若寫成 `r.error` 沒加 AS，回傳欄名會變成 `r.error`，呼叫端直接出錯。"""
    bad = []
    for name, sql in _sql_strings():
        if not re.search(r"\bSELECT\b|\bUPDATE\b|\bDELETE\b", sql):
            continue
        columns = {c for t, cols in raw_mask.MASKED.items() if re.search(rf"\b{t}\b", sql) for c in cols}
        if not columns:
            continue
        if re.search(r"\bRETURNING\b", sql):
            bad.append((name, "RETURNING", sql[:80]))
        for c in columns:
            if re.search(rf"\b(?!excluded\.)\w+\.{c}\b(?!\s+AS\b)(?=\s*(,|\bFROM\b|$))", sql):
                bad.append((name, c, sql[:80]))
    assert not bad, bad
