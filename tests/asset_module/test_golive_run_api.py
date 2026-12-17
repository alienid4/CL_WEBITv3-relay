"""新機上線按 A（golive_run）的 API：權限、名單、鎖定、解鎖稽核、登入停用、排隊、報告下載。

全部假資料、假 IP（10.99.x）；執行端是示範執行器，不連任何主機。ROLE_AWARE_TESTS：帳號等級明確指定。
"""
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import golive_run as gr  # noqa: E402
import quiet_window  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROLE_AWARE_TESTS = True
_PW = "s3cure-pass!"          # 測試用假密碼（不是真實憑證）
_FAKE_LOGIN = "TopSecret-123"   # 送出時的假登入密碼，確認不落地


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
    monkeypatch.setattr(gr, "SYNC", True)
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda *a, **k: False)
    monkeypatch.setattr(quiet_window, "is_market_hours", lambda *a, **k: False)
    monkeypatch.setattr(gr, "report_root", lambda: tmp_path / "golive_reports")
    db_path = tmp_path / "t.db"
    db.init_db(db_path)

    def _override_get_db():
        conn = db.get_connection(db_path)
        try:
            yield conn
        finally:
            conn.close()

    api.app.dependency_overrides[api.get_db] = _override_get_db
    conn = db.get_connection(db_path)
    for name, role in (("boss", "admin"), ("sp1", "user"), ("sp2", "user"), ("vera", "viewer")):
        db.create_user(conn, name, auth.hash_password(_PW), role=role)
    conn.execute("UPDATE feature_flags SET enabled = 1 WHERE module_key = 'golive_run'")
    gr.set_config(conn, {"operators": ["sp1"]}, "boss")
    for serial, status, env_ in (("N1", "待上線", "測試"), ("N2", "使用中", "正式"), ("N3", "待上線", "正式")):
        conn.execute("INSERT INTO hardware (asset_serial, asset_status, environment, hostname, os, ip) VALUES (?,?,?,?,?,?)",
                     (serial, status, env_, f"new-{serial.lower()}", "Red Hat Enterprise Linux 9.4", f"10.99.31.{serial[1:]}"))
    conn.commit()
    conn.close()

    class E:
        path = db_path

        def client(self, name):
            c = TestClient(api.app)
            r = c.post("/api/auth/login", json={"username": name, "password": _PW})
            assert r.status_code == 200, r.text
            return c

        def conn(self):
            return db.get_connection(db_path)

    yield E()
    api.app.dependency_overrides.pop(api.get_db, None)


def _a(c, serial="N1", **kw):
    body = {"mode": "a", "ticket": "CHG-1", "hostname": "newhost01", "edr": True, "reboot": True, **kw}
    return c.post(f"/api/golive-run/{serial}/submit", json=body)


def test_看狀態_只能看的帳號不行_一般帳號可以(env):
    assert env.client("vera").get("/api/golive-run/state", params={"asset_serial": "N1"}).status_code == 403
    r = env.client("sp1").get("/api/golive-run/state", params={"asset_serial": "N1"})
    assert r.status_code == 200
    d = r.json()
    assert d["buttons"]["a"]["ok"] is True and d["is_operator"] is True and d["executor"] == "demo"
    assert d["operators"] == []                     # 名單只給管理員看


def test_按A_排隊到完成_報告入庫_密碼不落地(env):
    c = env.client("sp1")
    r = _a(c, password=_FAKE_LOGIN)
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    j = c.get(f"/api/golive-run/jobs/{jid}").json()
    assert j["status"] == "ok" and j["simulated"] == 1 and j["reboot"] == 1 and j["reboot_back"] == 1
    assert set(j["reports"]) == {"report.html", "result.json", "SHA256SUMS"}
    assert j["options"]["hostname"] == "newhost01" and j["options"]["edr"] is True
    # 報告下載：附件、隔離
    d = c.get(f"/api/golive-run/jobs/{jid}/report/report.html")
    assert d.status_code == 200 and "attachment" in d.headers["content-disposition"]
    assert d.headers["content-security-policy"] == "sandbox"
    assert c.get(f"/api/golive-run/jobs/{jid}/report/..%2F..%2Ft.db").status_code == 404
    # 密碼不在資料庫任何地方
    raw = Path(env.path).read_bytes()
    assert _FAKE_LOGIN.encode() not in raw
    # 示範結果不改鎖定
    st = c.get("/api/golive-run/state", params={"asset_serial": "N1"}).json()
    assert st["buttons"]["lock"]["tool_pw_state"] is None
    # 紀錄：誰、哪張工單、做了什麼
    a = c.get("/api/golive-run/audit", params={"asset_serial": "N1"}).json()["items"]
    assert {x["action"] for x in a} >= {"submit", "finish", "report_download"}
    assert all("TopSecret" not in str(x) for x in a)


def test_不在名單上_不能按也不能標PAM(env):
    c = env.client("sp2")
    r = _a(c)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_operator"
    assert c.post("/api/golive-run/N1/pam-mark", json={"note": "x"}).status_code == 403


def test_只能看的帳號_寫入全擋(env):
    c = env.client("vera")
    assert _a(c).status_code == 403
    assert c.post("/api/golive-run/N1/pam-mark", json={}).status_code == 403
    assert c.post("/api/golive-run/N1/unlock", json={"granted_to": "sp1", "ticket": "T", "reason": "原因說明"}).status_code == 403


def test_使用中主機_A鎖住_只檢查可以(env):
    c = env.client("sp1")
    st = c.get("/api/golive-run/state", params={"asset_serial": "N2"}).json()
    assert st["buttons"]["a"]["ok"] is False and st["buttons"]["lock"]["code"] == "in_use"
    r = _a(c, "N2")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "locked"
    r = c.post("/api/golive-run/N2/submit", json={"mode": "check", "note": "主管要求再檢查"})
    assert r.status_code == 200, r.text
    j = c.get(f"/api/golive-run/jobs/{r.json()['job_id']}").json()
    assert j["reboot"] == 0 and j["mode"] == "check"


def test_正式環境A要工單號(env):
    c = env.client("sp1")
    r = _a(c, "N3", ticket="", note="測試一下")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "need_ticket"


def test_標記PAM鎖A_解鎖限管理員_單次_留稽核(env):
    sp, boss = env.client("sp1"), env.client("boss")
    assert sp.post("/api/golive-run/N1/pam-mark", json={"note": "已交 PAM"}).status_code == 200
    assert _a(sp).json()["detail"]["code"] == "locked"
    # 一般帳號不能解鎖
    assert sp.post("/api/golive-run/N1/unlock", json={"granted_to": "sp1", "ticket": "CHG-9", "reason": "標錯了要重跑"}).status_code == 403
    # 管理員：原因太短、指定的人不在名單 → 拒
    assert boss.post("/api/golive-run/N1/unlock", json={"granted_to": "sp1", "ticket": "CHG-9", "reason": "x"}).status_code == 400
    assert boss.post("/api/golive-run/N1/unlock", json={"granted_to": "sp2", "ticket": "CHG-9", "reason": "標錯了要重跑"}).status_code == 403
    r = boss.post("/api/golive-run/N1/unlock", json={"granted_to": "sp1", "ticket": "CHG-9", "reason": "標錯了要重跑"})
    assert r.status_code == 200, r.text
    assert _a(sp).json()["detail"]["code"] == "unlock_ticket"     # 票綁工單 CHG-9
    assert _a(sp, ticket="CHG-9").status_code == 200              # 用掉這張票
    assert _a(sp, ticket="CHG-9").json()["detail"]["code"] == "locked"   # 單次：再按就又鎖
    acts = [x["action"] for x in sp.get("/api/golive-run/audit", params={"asset_serial": "N1"}).json()["items"]]
    assert "pam_mark" in acts and "unlock_grant" in acts


def test_撤銷解鎖票(env):
    sp, boss = env.client("sp1"), env.client("boss")
    sp.post("/api/golive-run/N1/pam-mark", json={})
    uid = boss.post("/api/golive-run/N1/unlock", json={"granted_to": "sp1", "ticket": "CHG-9", "reason": "標錯了要重跑"}).json()["id"]
    assert sp.post("/api/golive-run/unlock-revoke", json={"unlock_id": uid}).status_code == 403
    assert boss.post("/api/golive-run/unlock-revoke", json={"unlock_id": uid}).status_code == 200
    assert boss.post("/api/golive-run/unlock-revoke", json={"unlock_id": uid}).status_code == 409
    assert _a(sp).json()["detail"]["code"] == "locked"


def test_登入停用_寫入一律不開放(env, monkeypatch):
    c = env.client("sp1")
    monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    for r in (_a(c), c.post("/api/golive-run/N1/pam-mark", json={}),
              c.post("/api/golive-run/N1/unlock", json={"granted_to": "sp1", "ticket": "T", "reason": "原因說明"}),
              c.put("/api/golive-run/config", json={"changes": {"unlock_minutes": 60}})):
        assert r.status_code == 403, r.text
    st = c.get("/api/golive-run/state", params={"asset_serial": "N1"}).json()
    assert st["buttons"]["a"]["code"] == "auth_disabled"


def test_同一台排隊中不能再送_可取消(env, monkeypatch):
    monkeypatch.setattr(gr, "spawn", lambda *a, **k: None)      # 留在排隊中
    c = env.client("sp1")
    jid = _a(c).json()["job_id"]
    r = _a(c)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "busy"
    assert env.client("sp2").post(f"/api/golive-run/jobs/{jid}/cancel").status_code == 403   # 不是送出的人
    assert c.post(f"/api/golive-run/jobs/{jid}/cancel").status_code == 200
    assert c.post(f"/api/golive-run/jobs/{jid}/cancel").status_code == 409


def test_上個行程留下的工作標中斷(env, monkeypatch):
    monkeypatch.setattr(gr, "spawn", lambda *a, **k: None)
    c = env.client("sp1")
    jid = _a(c).json()["job_id"]
    conn = env.conn()
    conn.execute("UPDATE golive_run_job SET queued_at = '2000-01-01 00:00:00' WHERE id = ?", (jid,))
    conn.commit()
    conn.close()
    assert c.get(f"/api/golive-run/jobs/{jid}").json()["status"] == "interrupted"


def test_非root登入要選切換方式_帳號格式檢查(env):
    c = env.client("sp1")
    assert _a(c, login_account="sysop").status_code == 400
    assert _a(c, login_account="bad name;rm").status_code == 400
    r = _a(c, login_account="sysop", become="sudo")
    assert r.status_code == 200
    assert env.client("sp1").get(f"/api/golive-run/jobs/{r.json()['job_id']}").json()["login_account"] == "sysop"


def test_主機名格式檢查(env):
    assert _a(env.client("sp1"), hostname="bad host;").status_code == 400


def test_盤中要人工確認(env, monkeypatch):
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda *a, **k: True)
    c = env.client("sp1")
    r = c.post("/api/golive-run/N2/submit", json={"mode": "check", "note": "主管要求再檢查"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == quiet_window.CONFIRM_CODE
    r = c.post("/api/golive-run/N2/submit", params={"confirm_in_window": True}, json={"mode": "check", "note": "主管要求再檢查"})
    assert r.status_code == 200, r.text


def test_設定只有管理員(env):
    assert env.client("sp1").get("/api/golive-run/config").status_code == 403
    assert env.client("sp1").put("/api/golive-run/config", json={"changes": {"unlock_minutes": 60}}).status_code == 403
    boss = env.client("boss")
    r = boss.put("/api/golive-run/config", json={"changes": {"unlock_minutes": 60, "operators": ["sp1", "sp2"]}})
    assert r.status_code == 200 and r.json()["unlock_minutes"] == 60 and r.json()["operators"] == ["sp1", "sp2"]
    assert boss.put("/api/golive-run/config", json={"changes": {"unlock_minutes": 9999}}).status_code == 400


def test_異動紀錄_改設定那幾筆只給管理員(env):
    env.client("boss").put("/api/golive-run/config", json={"changes": {"operators": ["sp1", "sp2"]}})
    assert not [x for x in env.client("sp1").get("/api/golive-run/audit").json()["items"] if x["action"].startswith("config_")]
    assert [x for x in env.client("boss").get("/api/golive-run/audit").json()["items"] if x["action"] == "config_operators"]


def test_驗證錯誤不回顯密碼(env):
    r = env.client("sp1").post("/api/golive-run/N1/submit", json={"mode": "a", "ticket": "CHG-1", "password": "Pw-abc-555", "edr": "maybe"})
    assert r.status_code == 422 and "Pw-abc-555" not in r.text
