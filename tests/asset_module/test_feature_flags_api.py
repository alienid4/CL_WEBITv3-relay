"""S13 done_when 驗證：checks 全 PASS。
覆蓋D28功能模組開關：清單/切換，以及「系統設定」自己刻意不列入避免自鎖死。
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import auth  # noqa: E402
import db  # noqa: E402
import api  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

_STUB_CREDENTIAL = "test-password-123"


def _client(tmp):
    db_path = Path(tmp) / "test.db"
    db.init_db(db_path)

    def _override_get_db():
        conn = db.get_connection(db_path)
        try:
            yield conn
        finally:
            conn.close()

    api.app.dependency_overrides[api.get_db] = _override_get_db
    return TestClient(api.app), db_path


def _login(client, db_path, username="tester", password=_STUB_CREDENTIAL):
    conn = db.get_connection(db_path)
    try:
        db.create_user(conn, username, auth.hash_password(password))
    finally:
        conn.close()
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200


def test_feature_flag_endpoints_require_login():
    with tempfile.TemporaryDirectory() as tmp:
        client, _db_path = _client(tmp)
        try:
            assert client.get("/api/feature-flags").status_code == 401
            assert client.put("/api/feature-flags/dashboard", json={"enabled": False}).status_code == 401
        finally:
            api.app.dependency_overrides.clear()


def test_list_seeds_default_modules_all_enabled():
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        try:
            _login(client, db_path)
            resp = client.get("/api/feature-flags")
            assert resp.status_code == 200
            rows = resp.json()
            keys = {r["module_key"] for r in rows}
            # 這條刻意寫死完整清單，當「新功能忘了加開關」的守門測試：
            # 新做一個模組卻沒進 feature_flags，等於在系統設定裡關不掉
            # （2026-08-15 就是這樣，一個多月新增的 6 個模組全都關不掉）。
            assert keys == {
                "dashboard", "assets", "import", "topology", "services", "accounts",
                "golive", "documents", "segments", "data_quality", "eos", "adopt",
                "pipeline", "blast", "restore", "report_system", "activity", "file_transfer",
                "vrops_api", "whatsup_api", "storage_api", "host_relations", "ad_ldap", "golive_run", "ocp_api",
            }
            # 預設關閉的模組，各有各的理由：
            #   blast（MICS切片2）2026-08-18 拍板：等使用者驗證過再手動開
            #   restore（資料庫還原）2026-08-19 拍板：平時就該關著，要用才開、用完關回去
            #   report_system（系統組報告）2026-08-21：照新規則「新模組一律預設關閉」，
            #     由使用者驗過內容再自己開，不要一部署就出現在同事的選單上
            # activity（在線人數與操作紀錄）刻意**不在** DEFAULT_OFF：它不是
            # 「多一個功能頁」而是「這台系統有沒有在留痕」。預設關掉的話，出事要查
            # 的時候才發現沒開，那段時間的紀錄永遠補不回來。
            #   file_transfer（檔案傳送／批次指令，Q94）2026-10-29：使用者定「預設關閉，需要時再打開」
            #   vrops_api／whatsup_api（Q92／Q93 外部系統 API 整合）2026-10-29：未在公司網路實測前預設關閉
            #   host_relations（主機關聯探索）2026-11-08：規格第 10 節 P0 全過、使用者驗收前不開
            #   ad_ldap（AD 人員名單 LDAPS 每日同步）2026-11-19：服務帳號建好、公司網路實測前不開
            #   golive_run（新機上線按 A）2026-12-06：執行端還是示範模式，接真的工具並實測前不開
            #   ocp_api（OCP 叢集 API 唯讀收集）2026-12-15：唯讀權杖、防火牆 6443、公司網路實測前不開
            DEFAULT_OFF = {"blast", "restore", "report_system", "file_transfer", "vrops_api", "whatsup_api", "storage_api",
                           "host_relations", "ad_ldap", "golive_run", "ocp_api"}
            enabled_map = {r["module_key"]: r["enabled"] for r in rows}
            for k in DEFAULT_OFF:
                assert enabled_map[k] == 0, k
            assert all(v == 1 for k, v in enabled_map.items() if k not in DEFAULT_OFF)
        finally:
            api.app.dependency_overrides.clear()


def test_settings_module_is_not_toggleable():
    """D28精神延伸：系統設定是切換開關的畫面本身，不能被自己鎖死，所以根本不在清單裡，
    連嘗試關閉都要404，不是「關閉了但沒效果」這種容易誤用的設計。
    """
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        try:
            _login(client, db_path)
            resp = client.put("/api/feature-flags/settings", json={"enabled": False})
            assert resp.status_code == 404
        finally:
            api.app.dependency_overrides.clear()


def test_toggle_module_off_and_back_on():
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        try:
            _login(client, db_path)

            off_resp = client.put("/api/feature-flags/import", json={"enabled": False})
            assert off_resp.status_code == 200
            assert off_resp.json()["enabled"] == 0

            listed = client.get("/api/feature-flags").json()
            import_flag = next(r for r in listed if r["module_key"] == "import")
            assert import_flag["enabled"] == 0

            on_resp = client.put("/api/feature-flags/import", json={"enabled": True})
            assert on_resp.json()["enabled"] == 1
        finally:
            api.app.dependency_overrides.clear()


def test_toggle_unknown_module_is_404():
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        try:
            _login(client, db_path)
            resp = client.put("/api/feature-flags/no-such-module", json={"enabled": False})
            assert resp.status_code == 404
        finally:
            api.app.dependency_overrides.clear()


if __name__ == "__main__":
    test_feature_flag_endpoints_require_login()
    test_list_seeds_default_modules_all_enabled()
    test_settings_module_is_not_toggleable()
    test_toggle_module_off_and_back_on()
    test_toggle_unknown_module_is_404()
    print("S13 test_feature_flags_api.py: PASS")


def test_未驗收的模組_登入停用時不能匿名打開_管理員可以():
    """2026-12-05：主機關聯探索驗收報告寫「維持關閉」，卻在 221 登入停用期間被匿名打開。
    標「未上線驗證／未實機驗證」的模組：登入停用時打不開（關掉不擋）；登入的管理員可以。"""
    with tempfile.TemporaryDirectory() as tmp:
        client, db_path = _client(tmp)
        try:
            conn = db.get_connection(db_path)
            db.set_setting(conn, "auth_disabled", "1")
            conn.close()
            r = client.put("/api/feature-flags/host_relations", json={"enabled": True})
            assert r.status_code == 403, r.text
            assert client.put("/api/feature-flags/host_relations", json={"enabled": False}).status_code == 200
            assert client.put("/api/feature-flags/dashboard", json={"enabled": True}).status_code == 200   # 一般模組不受影響
            conn = db.get_connection(db_path)
            db.set_setting(conn, "auth_disabled", "0")
            conn.close()
            admin = TestClient(api.app)
            _login(admin, db_path, username="admin")
            r = admin.put("/api/feature-flags/host_relations", json={"enabled": True})
            assert r.status_code == 200 and r.json()["enabled"]
        finally:
            api.app.dependency_overrides.clear()
