"""Q93 WhatsUp Gold 目前告警：用假 transport 測輪詢、差異、歷史、部分失敗、機密、模組關閉。

⚠️ 回應是依官方文件形狀手造的假資料，不是真實 WhatsUp Gold 的回應；真實格式要在公司網路實測。
"""
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import credential_store  # noqa: E402
import db  # noqa: E402
import integration_http as ih  # noqa: E402
import whatsup_constants as C  # noqa: E402
import whatsup_service as wu  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

FAKE_PW = "wug-pw-for-test-4321"
FAKE_SESSION = "wug-access-token-0123456789-abcdefghij-0123456789-abcdefghij"
URL = "https://wug.example.local:9644"


def dev(i, name, ip, state, group=None):
    d = {"id": i, "name": name, "networkAddress": ip, "worstState": state, "bestState": state}
    if group:
        d["groupName"] = group
    return d


def default_devices():
    return [dev(1, "sw-core-01", "10.99.0.1", "Down"), dev(2, "web01", "10.99.1.10", "Up"),
            dev(3, "db01", "10.99.1.20", "Warning"), dev(4, "nas01", "10.99.1.30", "Maintenance"),
            dev(5, "ups-a", "10.99.0.50", "Unresponsive")]


class FakeWug:
    def __init__(self, devices=None, bad_login=False, fail_on=(), page_size=None):
        self.devices = devices if devices is not None else default_devices()
        self.bad_login, self.fail_on, self.page_size = bad_login, tuple(fail_on), page_size
        self.calls = []

    def request(self, method, url, *, headers=None, json_body=None, form=None, params=None, timeout=30.0):
        path = urlsplit(url).path
        self.calls.append({"method": method, "path": path, "params": params, "form": form, "headers": headers or {}})
        R = ih.HttpResult
        if path == C.TOKEN_PATH:
            if self.bad_login:
                return R(400, {"error": "invalid_grant", "error_description": f"bad {form['password']}"}, "")
            return R(200, {"token_type": "bearer", "access_token": FAKE_SESSION, "expires_in": 3600}, "")
        if (headers or {}).get("Authorization") != f"Bearer {FAKE_SESSION}":
            return R(401, {"error": "no token"}, "")
        for frag in self.fail_on:
            if frag in path or (params and frag in json.dumps(params)):
                return R(500, {"message": f"boom {FAKE_SESSION}"}, "")
        if path == C.DEVICES_OVERVIEW_PATH or path == C.GROUP_DEVICES_PATH:
            card = params.get("view") == "card"
            items = [dict(d, groupName=("機房A" if d["id"] in (1, 3) else "機房B")) if card else d for d in self.devices]
            size = self.page_size or len(items)
            start = int(params.get("pageId") or 0)
            chunk = items[start:start + size]
            nxt = str(start + size) if start + size < len(items) else None
            return R(200, {"data": {"devices": chunk}, "paging": {"size": len(chunk), "nextPageId": nxt}}, "")
        if path.startswith("/api/v1/devices/") and path.endswith("/status"):
            did = int(path.split("/")[4])
            return R(200, {"data": {"deviceId": did, "worstState": "Down", "lastStateChange": f"2026-10-29T08:0{did}:00Z",
                                    "downActiveMonitors": [{"name": "Ping"}, {"name": "CPU"}]}}, "")
        return R(404, None, "")

    def close(self):
        pass


def _setup(tmp, **kw):
    db_path = Path(tmp) / "t.db"
    db.init_db(db_path)
    conn = db.get_connection(db_path)
    wu.KEY_PATH = str(Path(tmp) / "cred.key")
    fake = FakeWug(**kw)
    ih.TRANSPORT_FACTORY = lambda ca: fake
    conn.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='whatsup_api'")
    conn.commit()
    credential_store.save(conn, wu.CRED_NAME, "whatsup", "svc_wug", FAKE_PW, key_path=wu.KEY_PATH)   # 帳密在收集憑證庫（舊固定名稱，不設選擇也能解析）
    wu.save_config(conn, url=URL, ca_bundle="", enabled=False, interval_min=5)
    return conn, fake, db_path


def _cleanup():
    ih.TRANSPORT_FACTORY = ih.HttpxTransport
    wu.KEY_PATH = credential_store.KEY_PATH_DEFAULT


def test_只挑告警狀態_Up與Maintenance不算():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            r = wu.poll(conn, "manual", "admin")
            assert r["status"] == "ok" and r["devices"] == 5 and r["alerts"] == 3 and r["new"] == 3
            cur = wu.current_alerts(conn)
            names = {x["name"]: x for x in cur["rows"]}
            assert set(names) == {"sw-core-01", "db01", "ups-a"}
            a = names["sw-core-01"]
            assert a["ip"] == "10.99.0.1" and a["state"] == "當機" and a["group_name"] == "機房A"
            assert a["problem"] == "Ping、CPU" and a["since"] == "2026-10-29 08:01:00"
            assert [x["__no"] for x in cur["rows"]] == [1, 2, 3] and cur["stale"] is False
        finally:
            _cleanup(); conn.close()


def test_用OAuth密碼授權與Bearer_只讀():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            wu.poll(conn)
            tok = fake.calls[0]
            assert tok["path"] == C.TOKEN_PATH and tok["form"]["grant_type"] == "password"
            assert all(c["method"] == "GET" for c in fake.calls[1:])
            assert all(c["headers"]["Authorization"] == f"Bearer {FAKE_SESSION}" for c in fake.calls[1:])
        finally:
            _cleanup(); conn.close()


def test_差異_新增_狀態改變_解除_都進歷史():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            wu.poll(conn)
            ds = default_devices()
            ds[0] = dev(1, "sw-core-01", "10.99.0.1", "Up")            # 解除
            ds[1] = dev(2, "web01", "10.99.1.10", "Critical")          # 新增
            ds[2] = dev(3, "db01", "10.99.1.20", "Down")               # 警告 → 當機
            fake.devices = ds
            r = wu.poll(conn)
            assert r["new"] == 1 and r["cleared"] == 1
            ev = [(h["event"], h["name"]) for h in wu.history(conn)]
            assert ("cleared", "sw-core-01") in ev and ("new", "web01") in ev and ("changed", "db01") in ev
            changed = next(h for h in wu.history(conn) if h["event"] == "changed")
            assert changed["old_state"] == "警告" and changed["new_state"] == "當機"
            assert {x["name"] for x in wu.current_alerts(conn)["rows"]} == {"web01", "db01", "ups-a"}
            n_hist = len(wu.history(conn))
            wu.poll(conn)                                                  # 沒變化 → 不重複寫歷史
            assert len(wu.history(conn)) == n_hist
        finally:
            _cleanup(); conn.close()


def test_翻頁抓完整份():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp, page_size=2)
        try:
            r = wu.poll(conn)
            assert r["devices"] == 5 and r["alerts"] == 3
            pages = [c["params"].get("pageId") for c in fake.calls if c["path"] == C.DEVICES_OVERVIEW_PATH]
            assert pages == [None, "2", "4"]
        finally:
            _cleanup(); conn.close()


def test_抓失敗不清掉舊告警_標過期():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            wu.poll(conn)
            fake.fail_on = (C.DEVICES_OVERVIEW_PATH,)
            r = wu.poll(conn)
            assert r["status"] == "failed" and FAKE_SESSION not in json.dumps(r, ensure_ascii=False)
            cur = wu.current_alerts(conn)
            assert len(cur["rows"]) == 3                      # 舊的還在，沒被當成解除
            assert cur["stale"] is True and "失敗" in cur["stale_reason"]
            assert not [h for h in wu.history(conn) if h["event"] == "cleared"]
        finally:
            _cleanup(); conn.close()


def test_登入失敗_訊息不含密碼():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp, bad_login=True)
        try:
            r = wu.poll(conn)
            assert r["status"] == "failed" and FAKE_PW not in json.dumps(r, ensure_ascii=False)
            t = wu.check_connection(conn)
            assert t["ok"] is False and FAKE_PW not in t["message"]
            assert FAKE_PW not in json.dumps(wu.runs(conn), ensure_ascii=False)
            assert wu.current_alerts(conn)["stale"] is True
        finally:
            _cleanup(); conn.close()


def test_單台狀態失敗是部分成功_群組失敗也是():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp, fail_on=("/devices/1/status", "card"))
        try:
            r = wu.poll(conn)
            assert r["status"] == "partial" and r["alerts"] == 3
            assert any("sw-core-01" in w for w in r["warnings"]) and any("群組" in w for w in r["warnings"])
            row = next(x for x in wu.current_alerts(conn)["rows"] if x["name"] == "sw-core-01")
            assert row["problem"] == "" and row["group_name"] == ""
        finally:
            _cleanup(); conn.close()


def test_密碼加密存放_稽核不含密碼():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            assert wu.get_config(conn)["has_password"] and FAKE_PW not in json.dumps(wu.get_config(conn))
            row = conn.execute("SELECT kind, secret_enc FROM collect_credential WHERE name=?", (wu.CRED_NAME,)).fetchone()
            assert row["kind"] == "whatsup" and FAKE_PW not in row["secret_enc"]
            wu.poll(conn)
            audit = json.dumps([dict(r) for r in conn.execute("SELECT * FROM credential_use_audit")])
            assert wu.CRED_NAME in audit and FAKE_PW not in audit
        finally:
            _cleanup(); conn.close()


def test_排程tick():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            assert wu.tick(conn)["status"] == "disabled"
            wu.save_config(conn, url=URL, ca_bundle="", enabled=True, interval_min=5)
            assert wu.tick(conn)["status"] == "ok"
            assert wu.tick(conn)["status"] == "not_due"
        finally:
            _cleanup(); conn.close()


def test_沒抓過就標過期_空清單不是沒事():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake, _ = _setup(tmp)
        try:
            cur = wu.current_alerts(conn)
            assert cur["rows"] == [] and cur["stale"] is True and "尚未" in cur["stale_reason"]
        finally:
            _cleanup(); conn.close()


# ===== API =====

def _client(tmp):
    db_path = Path(tmp) / "api.db"
    db.init_db(db_path)

    def _dep():
        c = db.get_connection(db_path)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _dep
    return TestClient(api.app), db_path


def _login(client, db_path, username):
    conn = db.get_connection(db_path)
    try:
        db.create_user(conn, username, auth.hash_password("test-password-123"))
    finally:
        conn.close()
    assert client.post("/api/auth/login", json={"username": username, "password": "test-password-123"}).status_code == 200


def test_模組關閉_所有端點403():
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        wu.KEY_PATH = str(Path(tmp) / "cred.key")
        try:
            assert client.get("/api/integrations/whatsup/alerts").status_code == 401
            _login(client, db_path, "admin")
            for m, p in (("get", "/api/integrations/whatsup"), ("put", "/api/integrations/whatsup"), ("post", "/api/integrations/whatsup/test"),
                         ("post", "/api/integrations/whatsup/poll"), ("get", "/api/integrations/whatsup/alerts"),
                         ("get", "/api/integrations/whatsup/history"), ("get", "/api/integrations/whatsup/runs")):
                kw = {"json": {}} if m == "put" else {}
                assert getattr(client, m)(p, **kw).status_code == 403, p
        finally:
            api.app.dependency_overrides.clear(); _cleanup()


def test_API流程_設定_測試_輪詢_看告警():
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        fake = FakeWug()
        ih.TRANSPORT_FACTORY = lambda ca: fake
        wu.KEY_PATH = str(Path(tmp) / "cred.key")
        try:
            conn = db.get_connection(db_path)
            conn.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='whatsup_api'"); conn.commit(); conn.close()
            _login(client, db_path, "oncall")
            assert client.get("/api/integrations/whatsup/alerts").status_code == 200       # 一般登入者可看
            assert client.put("/api/integrations/whatsup", json={"url": URL, "username": "u", "password": FAKE_PW}).status_code == 403
            assert client.post("/api/integrations/whatsup/poll").status_code == 403
            client.post("/api/auth/logout")
            _login(client, db_path, "admin")
            _c = db.get_connection(db_path)
            credential_store.save(_c, "wug-api", "whatsup", "svc_wug", FAKE_PW, key_path=wu.KEY_PATH); _c.close()
            r = client.put("/api/integrations/whatsup", json={"url": URL, "credential": "wug-api", "interval_min": 5})
            assert r.status_code == 200 and FAKE_PW not in r.text and r.json()["has_password"] is True
            assert client.put("/api/integrations/whatsup", json={"url": "http://plain"}).status_code == 400
            assert client.post("/api/integrations/whatsup/test").json()["ok"] is True
            p = client.post("/api/integrations/whatsup/poll").json()
            assert p["status"] == "ok" and p["alerts"] == 3
            a = client.get("/api/integrations/whatsup/alerts").json()
            assert len(a["rows"]) == 3 and a["stale"] is False and FAKE_PW not in json.dumps(a)
            assert len(client.get("/api/integrations/whatsup/history").json()["rows"]) == 3
            assert len(client.get("/api/integrations/whatsup/runs").json()["rows"]) == 1
        finally:
            api.app.dependency_overrides.clear(); _cleanup()


# Q91：這個檔案測的是「誰能做什麼」，不套 conftest 的「測試帳號預設 admin」相容層（見 tests/conftest.py）。
ROLE_AWARE_TESTS = True


# ---------------------------------------------------------------- 2026-12-14 直連輪詢也餵首頁告警事件（wug_alert）
class FakeWugFull(FakeWug):
    """多回群組狀態與單台監控明細（首頁告警事件要用）。"""
    def __init__(self, *a, mon_fail=(), group_ok=True, **kw):
        super().__init__(*a, **kw)
        self.mon_fail, self.group_ok = set(mon_fail), group_ok

    def request(self, method, url, **kw):
        path = urlsplit(url).path
        auth_ok = (kw.get("headers") or {}).get("Authorization") == f"Bearer {FAKE_SESSION}"
        if auth_ok and path == C.GROUP_STATUS_PATH:
            self.calls.append({"method": method, "path": path, "params": kw.get("params"), "form": None, "headers": kw.get("headers") or {}})
            if not self.group_ok:
                return ih.HttpResult(500, {"message": "boom"}, "")
            return ih.HttpResult(200, {"data": {"totalDevices": len(self.devices), "stateSummaries": []}}, "")
        if auth_ok and path.startswith("/api/v1/devices/") and path.endswith("/monitors/-"):
            self.calls.append({"method": method, "path": path, "params": kw.get("params"), "form": None, "headers": kw.get("headers") or {}})
            did = int(path.split("/")[4])
            if did in self.mon_fail:
                return ih.HttpResult(500, {"message": "boom"}, "")
            return ih.HttpResult(200, {"data": [{"monitorTypeName": "Ping", "type": "active", "status": "Down at least 5 min",
                                                 "enabled": True, "active": {"actionPolicyName": "P1"}}]}, "")
        return super().request(method, url, **kw)


def _setup_full(tmp, wug_on=True, **kw):
    import wug_alert as wa
    conn, _, db_path = _setup(tmp)
    fake = FakeWugFull(**kw)
    ih.TRANSPORT_FACTORY = lambda ca: fake
    if wug_on:
        wa.save_settings(conn, {**wa.DEFAULTS, "enabled": True}); conn.commit()
    return conn, fake


def _open_events(conn):
    return {(r["wug_device_id"], r["monitor"]): dict(r) for r in conn.execute("SELECT * FROM alert_event WHERE ended_at IS NULL")}


def test_直連輪詢_餵首頁告警事件_第一次不洗Teams():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp)
        try:
            r = wu.poll(conn, "schedule", None)
            assert r["status"] == "ok", r
            ev = _open_events(conn)
            ids = {k[0] for k in ev}
            assert ids == {"1", "3", "4", "5"}          # Down／Warning／Maintenance／Unresponsive；Up 的 web01 不算
            assert all(",quiet," in (e["notified"] or "") for e in ev.values())   # 第一次收到：既有告警不推 Teams
            scan = conn.execute("SELECT kind, complete, devices_seen FROM alert_scan").fetchall()
            assert [tuple(s) for s in scan] == [("scan", 1, 5)]
            # 只問有問題且不是 Maintenance 的設備的監控明細，全部 GET
            mons = [c["path"] for c in fake.calls if c["path"].endswith("/monitors/-")]
            assert sorted(mons) == ["/api/v1/devices/1/monitors/-", "/api/v1/devices/3/monitors/-", "/api/v1/devices/5/monitors/-"]
            assert all(c["method"] == "GET" for c in fake.calls[1:])
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_恢復就結案_新告警不標quiet():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp)
        try:
            wu.poll(conn)
            fake.devices = [dev(1, "sw-core-01", "10.99.0.1", "Up"), dev(2, "web01", "10.99.1.10", "Down"),
                            dev(3, "db01", "10.99.1.20", "Warning"), dev(4, "nas01", "10.99.1.30", "Maintenance"),
                            dev(5, "ups-a", "10.99.0.50", "Unresponsive")]
            wu.poll(conn)
            ev = _open_events(conn)
            assert "1" not in {k[0] for k in ev}                       # sw-core-01 恢復 → 結案
            new = [e for k, e in ev.items() if k[0] == "2"]
            assert new and not any(",quiet," in (e["notified"] or "") for e in new)   # 之後新開的照常推
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_告警功能沒開就不寫事件也不多問():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp, wug_on=False)
        try:
            assert wu.poll(conn)["status"] == "ok"
            import wug_alert as wa
            wa.ensure(conn)
            assert conn.execute("SELECT COUNT(*) FROM alert_event").fetchone()[0] == 0
            assert not [c for c in fake.calls if c["path"].endswith("/monitors/-") or c["path"] == C.GROUP_STATUS_PATH]
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_群組讀不到只開不結案_明細失敗是部分成功():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp, group_ok=False, mon_fail={3})
        try:
            r = wu.poll(conn)
            assert r["status"] == "partial"
            assert any("群組狀態" in w for w in r["warnings"]) and any("監控明細" in w for w in r["warnings"])
            assert conn.execute("SELECT complete FROM alert_scan").fetchone()[0] == 0    # 不完整：不結案
            assert {k[0] for k in _open_events(conn)} >= {"1", "5"}
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_事件寫入出錯不拖垮輪詢(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp)
        try:
            import wug_alert as wa
            monkeypatch.setattr(wa, "apply_snapshot", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
            r = wu.poll(conn)
            assert r["status"] == "partial" and r["alerts"] == 3
            assert any("首頁告警事件寫入失敗" in w for w in r["warnings"])
            assert len(wu.current_alerts(conn)["rows"]) == 3          # 原本的 4.1 目前告警照常更新
        finally:
            _cleanup(); conn.close()


def test_盤中也輪詢_歸C類唯讀監控():
    import quiet_window as qw
    assert qw.ENTRIES["whatsup_poll_tick"]["cls"] == "C"
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp)
        try:
            wu.save_config(conn, url=URL, ca_bundle="", enabled=True, interval_min=5)
            # 不論靜默窗開不開，tick 都直接輪詢（不再回 deferred_quiet_window）
            assert wu.tick(conn)["status"] == "ok"
        finally:
            _cleanup(); conn.close()


def test_心跳門檻跟著直連間隔放寬():
    import wug_alert as wa
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp)
        try:
            cfg = wa.load_settings(conn)
            assert wa.hb_limit_min(conn, cfg) == cfg["heartbeat_min"]            # 直連沒開：照設定
            wu.save_config(conn, url=URL, ca_bundle="", enabled=True, interval_min=10)
            assert wa.hb_limit_min(conn, cfg) == 22                               # 10 分一輪 → 至少 22 分才算中斷
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_中繼最近有送就讓中繼為主():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp)
        try:
            import wug_alert as wa
            from db import _now_local
            wa.ensure(conn)
            conn.execute("INSERT INTO alert_scan (batch_id, snap_at, kind, complete, pages_read, devices_seen, problems, stopped_reason, "
                         "group_json, opened, updated, closed, received_at) VALUES ('relay_x', ?, 'scan', 1, 1, 5, 0, '', '{}', 0, 0, 0, ?)",
                         (_now_local(), _now_local()))
            conn.commit()
            r = wu.poll(conn)
            assert any("以中繼為主" in w for w in r["warnings"])
            assert conn.execute("SELECT COUNT(*) FROM alert_event").fetchone()[0] == 0
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_明細全失敗不寫事件也不刷新心跳():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp, mon_fail={1, 3, 5})
        try:
            import wug_alert as wa
            r = wu.poll(conn)
            assert any("全部讀不到" in w for w in r["warnings"])
            assert not wa._get(conn, wa.K_LAST_RECV, "")
        finally:
            _cleanup(); conn.close()


def test_直連輪詢_連續失敗就停手不狂打(monkeypatch):
    devs = [dev(i, f"d{i}", f"10.99.2.{i}", "Down") for i in range(1, 21)]
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup_full(tmp, devices=devs, mon_fail=set(range(1, 21)))
        try:
            r = wu.poll(conn)
            mons = [c for c in fake.calls if c["path"].endswith("/monitors/-")]
            assert len(mons) == wu.MONITOR_FAIL_STREAK
            assert any("先停手" in w for w in r["warnings"])
        finally:
            _cleanup(); conn.close()
