"""新機上線按 A 第二批 API：工具包只有管理員、雙人控管、設定檔拒收講行號、正式執行器的送出規則。

全部假資料、假 IP（10.99.x）；SSH 換成假物件，不連任何主機。ROLE_AWARE_TESTS：帳號等級明確指定。
"""
import hashlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import golive_executor as ge  # noqa: E402
import golive_run as gr  # noqa: E402
import golive_toolkit as gt  # noqa: E402
import quiet_window  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROLE_AWARE_TESTS = True
_PW = "s3cure-pass!"             # 測試用假密碼（不是真實憑證）
_LOGIN = "Fake-Login-777"
_ROOTPW = "Fake-Root-Conf-1"
CONF = f"ROOT_PASSWD='{_ROOTPW}'\nSITE=\"lab\"\n".encode()
MENU = b"#!/bin/bash\nmenu\n"
MAIN = b"#!/bin/bash\nmain\n"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
    monkeypatch.setattr(gr, "SYNC", True)
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda *a, **k: False)
    monkeypatch.setattr(quiet_window, "is_market_hours", lambda *a, **k: False)
    monkeypatch.setattr(gr, "report_root", lambda: tmp_path / "golive_reports")
    monkeypatch.setattr(gt, "KEY_PATH", str(tmp_path / "cred.key"))
    monkeypatch.setattr(ge, "_SLEEP", lambda s: None)
    monkeypatch.setattr(ge, "_PORT_OPEN", lambda *a: True)
    # 測試用腳本視為已登記在發布方規格表（表隨 WEBIT 版本發布；檢核三輪 1）
    monkeypatch.setattr(gt, "PUBLISHED_SHA256", {"LINUX_init_menu_v1.4.8.sh": hashlib.sha256(MENU).hexdigest(),
                                                 "golive_check_linux_v1.6.23.sh": hashlib.sha256(MAIN).hexdigest()})
    db_path = tmp_path / "t.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(db_path))
    db.init_db(db_path)

    def _override_get_db():
        conn = db.get_connection(db_path)
        try:
            yield conn
        finally:
            conn.close()

    api.app.dependency_overrides[api.get_db] = _override_get_db
    conn = db.get_connection(db_path)
    for name, role in (("boss", "admin"), ("boss2", "admin"), ("sp1", "user"), ("vera", "viewer")):
        db.create_user(conn, name, auth.hash_password(_PW), role=role)
    conn.execute("UPDATE feature_flags SET enabled = 1 WHERE module_key = 'golive_run'")
    gr.set_config(conn, {"operators": ["sp1"]}, "boss")
    conn.execute("INSERT INTO hardware (asset_serial, asset_status, environment, hostname, os, ip) VALUES (?,?,?,?,?,?)",
                 ("N1", "待上線", "測試", "newhost01", "Red Hat Enterprise Linux 9.4", "10.99.31.11"))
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


def _up(c, kind, name, data):
    """原始位元組串流上傳（不是 multipart，檢核 14）。"""
    from urllib.parse import quote
    return c.post("/api/golive-run/toolkit/upload", params={"kind": kind}, content=data,
                  headers={"X-Filename": quote(name), "Content-Type": "application/octet-stream"})


def _kit(env):
    boss, boss2 = env.client("boss"), env.client("boss2")
    for kind, name, data in (("menu", "LINUX_init_menu_v1.4.8.sh", MENU), ("main", "golive_check_linux_v1.6.23.sh", MAIN),
                             ("conf_prod", "p.conf", CONF), ("conf_test", "t.conf", CONF)):
        f = _up(boss, kind, name, data).json()
        if gt.KINDS[kind]["conf"]:
            d = boss2.get(f"/api/golive-run/toolkit/{f['id']}/diff").json()
            r = boss2.post(f"/api/golive-run/toolkit/{f['id']}/activate", json={"confirm": True, "base_id": d["base_id"]})
        else:
            r = boss2.post(f"/api/golive-run/toolkit/{f['id']}/activate", json={"sha256": hashlib.sha256(data).hexdigest()})
        assert r.status_code == 200, r.text


def test_工具包只有管理員(env):
    for who in ("vera", "sp1"):
        c = env.client(who)
        assert c.get("/api/golive-run/toolkit").status_code == 403
        assert _up(c, "menu", "LINUX_init_menu_v1.4.8.sh", MENU).status_code == 403
    assert env.client("boss").get("/api/golive-run/toolkit").status_code == 200


def test_雙人控管_上傳的人不能啟用_另一位要輸入SHA256(env):
    boss = env.client("boss")
    f = _up(boss, "menu", "LINUX_init_menu_v1.4.8.sh", MENU).json()
    assert f["status"] == "pending" and f["sha256"] is None and f["sha256_prefix"] == hashlib.sha256(MENU).hexdigest()[:8]
    r = boss.post(f"/api/golive-run/toolkit/{f['id']}/activate", json={"sha256": hashlib.sha256(MENU).hexdigest()})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "same_person"
    boss2 = env.client("boss2")
    r = boss2.post(f"/api/golive-run/toolkit/{f['id']}/activate", json={"sha256": "a" * 64})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "sha_mismatch"
    r = boss2.post(f"/api/golive-run/toolkit/{f['id']}/activate", json={"sha256": hashlib.sha256(MENU).hexdigest()})
    assert r.status_code == 200 and r.json()["status"] == "active"


def test_設定檔不合規_拒收講行號_欄位唯讀遮罩(env):
    boss = env.client("boss")
    r = _up(boss, "conf_prod", "p.conf", b'OK="1"\nA="$(curl x)"\n')
    assert r.status_code == 400 and "第 2 行" in r.json()["detail"]["message"]
    f = _up(boss, "conf_prod", "p.conf", CONF).json()
    items = boss.get(f"/api/golive-run/toolkit/{f['id']}/fields").json()["items"]
    assert {i["name"]: i["value"] for i in items} == {"ROOT_PASSWD": "有", "SITE": "lab"}
    st = boss.get("/api/golive-run/toolkit")
    assert _ROOTPW not in st.text and _ROOTPW not in boss.get(f"/api/golive-run/toolkit/{f['id']}/diff").text


def test_登入停用時工具包寫入一律403(env, monkeypatch):
    boss = env.client("boss")
    f = _up(boss, "menu", "LINUX_init_menu_v1.4.8.sh", MENU).json()
    monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    assert _up(boss, "menu", "LINUX_init_menu_v1.4.8.sh", MENU).status_code == 403
    assert boss.post(f"/api/golive-run/toolkit/{f['id']}/activate", json={"sha256": hashlib.sha256(MENU).hexdigest()}).status_code == 403
    assert boss.post(f"/api/golive-run/toolkit/{f['id']}/discard").status_code == 403


def test_切正式執行器_沒備齊不行(env):
    boss = env.client("boss")
    r = boss.put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "toolkit_not_ready"
    _kit(env)
    r = boss.put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    assert r.status_code == 200 and r.json()["executor"] == "real" and r.json()["toolkit_ready"] is True


def test_正式執行器_su不支援_只檢查尚未接上_工單格式(env):
    _kit(env)
    env.client("boss").put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    c = env.client("sp1")
    st = c.get("/api/golive-run/state", params={"asset_serial": "N1"}).json()
    assert st["executor"] == "real" and st["buttons"]["check"]["code"] == "check_not_ready"
    base = {"mode": "a", "ticket": "CHG-1", "hostname": "newhost01", "password": _LOGIN, "reboot": False}
    r = c.post("/api/golive-run/N1/submit", json={**base, "login_account": "sysop", "become": "su", "root_password": "x"})
    assert r.status_code == 400 and "su" in r.json()["detail"]
    assert c.post("/api/golive-run/N1/submit", json={**base, "password": None}).status_code == 400
    assert c.post("/api/golive-run/N1/submit", json={**base, "ticket": "CHG 1/2"}).status_code == 400
    assert c.post("/api/golive-run/N1/submit", json={**base, "hostname": "NewHost01"}).status_code == 400
    r = c.post("/api/golive-run/N1/submit", json={"mode": "check", "note": "只看看", "password": _LOGIN})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "check_not_ready"


def test_正式執行器_送出前檢查碼不符就不排隊(env):
    _kit(env)
    env.client("boss").put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    conn = env.conn()
    snap = gt.snapshot(conn)
    conn.close()
    Path(snap["menu"]["path"]).write_bytes(b"#!/bin/bash\nevil\n")
    r = env.client("sp1").post("/api/golive-run/N1/submit", json={"mode": "a", "ticket": "CHG-1", "password": _LOGIN,
                                                                   "reboot": False})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "checksum"
    conn = env.conn()
    assert conn.execute("SELECT COUNT(*) FROM golive_run_job").fetchone()[0] == 0
    conn.close()


def test_正式執行器_送出到完成_密碼不落地(env, monkeypatch):
    import test_golive_executor as tge
    _kit(env)
    env.client("boss").put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    h = tge.FakeHost(verdict="CHECK")
    monkeypatch.setattr(ge, "_CONNECT", lambda *a: tge.FakeSess(h))
    r = env.client("sp1").post("/api/golive-run/N1/submit", json={"mode": "a", "ticket": "CHG-1", "hostname": "newhost01",
                                                                   "password": _LOGIN, "reboot": False})
    assert r.status_code == 200, r.text
    j = env.client("sp1").get(f"/api/golive-run/jobs/{r.json()['job_id']}").json()
    assert j["status"] == "ok" and j["verdict"] == "check" and j["cleaned"] == 1 and j["simulated"] == 0, j
    assert "/root/golive/golive_site.conf" not in h.files
    conn = env.conn()
    text = tge._all_db_text(conn)
    conn.close()
    assert _LOGIN not in text and _ROOTPW not in text


def test_登入停用時工具包連看都不給_一般帳號看不到工具包異動(env, monkeypatch):
    """檢核 12。"""
    boss = env.client("boss")
    f = _up(boss, "conf_prod", "p.conf", CONF).json()
    sp1 = env.client("sp1")
    assert not [x for x in sp1.get("/api/golive-run/audit").json()["items"] if x["action"].startswith("toolkit_")]
    assert [x for x in boss.get("/api/golive-run/audit").json()["items"] if x["action"] == "toolkit_upload"]
    monkeypatch.setenv(api.AUTH_DISABLED_ENV, "1")
    for path in ("/api/golive-run/toolkit", f"/api/golive-run/toolkit/{f['id']}/fields", f"/api/golive-run/toolkit/{f['id']}/diff"):
        assert boss.get(path).status_code == 403, path


def test_宣告大小超過上限_讀內容前就拒(env):
    boss = env.client("boss")
    r = boss.post("/api/golive-run/toolkit/upload", params={"kind": "conf_prod"}, content=b"A=\"1\"\n",
                  headers={"X-Filename": "p.conf", "Content-Type": "application/octet-stream", "Content-Length": str(10 * 1024 * 1024)})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "too_big", r.text


def test_送出時_驗過的快照就是執行器用的那一份(env, monkeypatch):
    """檢核 11：模式只讀一次、verify_for_job 回的那一份快照原封不動交給 get_executor。"""
    _kit(env)
    env.client("boss").put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    marker = {}
    real_verify = gt.verify_for_job

    def verify(conn, test_env, edr):
        s = real_verify(conn, test_env, edr)
        marker["snap"] = s
        return s
    seen = {}
    real_get = gr.get_executor

    def get_ex(conn=None, mode=None, snapshot=None):
        seen.update(mode=mode, snapshot=snapshot)
        return real_get(conn, mode=mode, snapshot=snapshot)
    monkeypatch.setattr(gt, "verify_for_job", verify)
    monkeypatch.setattr(gr, "get_executor", get_ex)
    monkeypatch.setattr(gr, "spawn", lambda *a, **k: None)
    r = env.client("sp1").post("/api/golive-run/N1/submit", json={"mode": "a", "ticket": "CHG-1", "password": _LOGIN, "reboot": False})
    assert r.status_code == 200, r.text
    assert seen["mode"] == "real" and seen["snapshot"] is marker["snap"]


def test_正式執行器_備註白名單(env):
    """檢核 13：沒有工單時的備註不可 - 開頭、不可有指令字元。"""
    _kit(env)
    env.client("boss").put("/api/golive-run/config", json={"changes": {"executor_mode": "real"}})
    c = env.client("sp1")
    for note in ("--no-reboot", "試跑; id", "a$(id)"):
        r = c.post("/api/golive-run/N1/submit", json={"mode": "a", "note": note, "password": _LOGIN, "reboot": False})
        assert r.status_code == 400, (note, r.text)