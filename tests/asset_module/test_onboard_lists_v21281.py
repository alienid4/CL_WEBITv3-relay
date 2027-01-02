"""2.128.11：特殊系統與 Windows 後端擋下（不連線）、三份清單的匯出限管理員／留紀錄／台數一致。假資料 10.99.x。"""
import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import api
import auth
import db
import onboard_engine
import onboard_pwguard


_STUB = "FAKE-PW-not-real-login-1"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_DB_PATH", str(tmp_path / "asset.db"))
    monkeypatch.delenv("WEBIT3_WINDOWS_ONBOARD", raising=False)
    db.init_db()
    conn = db.get_connection()
    calls = []
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda *a, **k: calls.append(a) or (255, "Permission denied"))
    monkeypatch.setattr(onboard_engine, "_ssh_connect", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("不該連線")))
    def _override():
        c = db.get_connection()
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _override
    db.create_user(conn, "admin", auth.hash_password(_STUB))
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": _STUB}).status_code == 200
    yield client, conn, calls
    api.app.dependency_overrides.clear()
    conn.close()


def _asset(conn, sn, ip, os_text):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status) VALUES (?,?,?,?,?)",
                 (sn, sn.lower(), ip, os_text, "使用中"))
    conn.commit()


def test_windows_is_not_attempted(env):
    client, conn, calls = env
    r = client.post("/api/onboard/windows", json={"ip": "10.99.50.1"})
    assert r.status_code == 400 and "不嘗試登入 Windows" in r.json()["detail"]
    r = client.post("/api/onboard", json={"ip": "10.99.50.1", "platform": "windows", "username": "u", "password": "FAKE-PW-not-real"})
    assert r.status_code == 400 and "不嘗試登入 Windows" in r.json()["detail"]
    assert calls == []


def test_special_system_is_not_connected(env):
    client, conn, calls = env
    _asset(conn, "SN-U1", "10.99.50.2", "Ubuntu 22.04")
    r = client.post("/api/onboard", json={"ip": "10.99.50.2", "platform": "linux", "username": "root", "password": "FAKE-PW-not-real"})
    assert r.status_code == 400 and "特殊系統" in r.json()["detail"]
    r = client.post("/api/onboard/batch-probe", json={"ips": ["10.99.50.2"], "username": "root", "passwords": ["FAKE-PW-not-real"]})
    assert "特殊系統" in r.json()["results"][0]["error"]
    assert calls == []


def _rows(resp):
    ws = load_workbook(io.BytesIO(resp.content)).active
    return [list(x) for x in ws.iter_rows(values_only=True)]


def test_owner_list_export_release_and_log(env):
    client, conn, _calls = env
    _asset(conn, "SN-R1", "10.99.50.3", "RHEL 8")
    onboard_pwguard.finish("10.99.50.3", "root", "FAKE-PW-not-real", "rejected")
    resp = client.get("/api/v2/onboard/lists")
    assert resp.status_code == 200, resp.text
    got = resp.json()
    assert [(o["ip"], o["tried"], o["hostname"]) for o in got["owner"]] == [("10.99.50.3", 1, "sn-r1")]
    r = client.get("/api/v2/onboard/lists/owner/export")
    assert r.status_code == 200 and len(_rows(r)) == 1 + len(got["owner"])
    assert conn.execute("SELECT COUNT(*) FROM activity_log WHERE action = 'export' AND path LIKE '%lists/owner/export%'").fetchone()[0] == 1
    assert client.post("/api/v2/onboard/lists/owner/release", json={"ip": "10.99.50.3", "username": "root"}).json() == {"released": 1}
    assert client.get("/api/v2/onboard/lists").json()["owner"] == []


def test_network_list_matches_failure_category(env):
    client, conn, _calls = env
    for ip in ("10.99.51.1", "10.99.51.2", "10.99.52.1"):
        conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, ok, stage, message, created_at) "
                     "VALUES (?, 'linux', 'root', 'manual', 0, 'connect', ?, '2027-01-01 10:00:00')",
                     (ip, "連不到這台的 22 埠（逾時）"))
    conn.commit()
    net = client.get("/api/v2/onboard/lists").json()["network"]
    assert [(n["subnet"], n["count"]) for n in net] == [("10.99.51.0/24", 2), ("10.99.52.0/24", 1)]
    fails = client.get("/api/onboard/failures").json()
    assert sum(n["count"] for n in net) == fails["summary"]["by_category"]["防火牆或網路不通"]
    assert len(_rows(client.get("/api/v2/onboard/lists/network/export"))) == 1 + len(net)
    assert client.get("/api/v2/onboard/lists/special/export").status_code == 200


def test_onboarded_count_equals_tab_rows(env):
    import v2_hosts

    _client, conn, _calls = env
    _asset(conn, "SN-C1", "10.99.53.1", "RHEL 8")
    _asset(conn, "SN-C2", "10.99.53.2", "RHEL 8")
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'SN-C1'")
    conn.commit()
    want = v2_hosts.listing(conn, tab="onboarded", size=0)["total"]
    assert v2_hosts.onboarded_count(conn) == want
    assert _client.get("/api/v2/onboard/onboarded-count").json() == {"total": want}
