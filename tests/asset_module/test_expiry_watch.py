"""到期預警（expiry_watch.py，戰情室預防中心第 4 線 2026-12-04）：EOS／憑證／保固合約合一。

守的事：燈號門檻邊界（EOS 180/90、憑證 60/30 提醒＋14 紅、合約 180/90）、依剩餘天數排序、項次固定、
沒有到期日放「缺到期日」不猜、數字卡＝清單（加總＝下鑽）、憑證人名非管理員遮罩、門檻可改且驗證、API 權限。
測試資料一律虛構（10.99.x、192.0.2.x、example.test、虛構人名）。
"""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import certs  # noqa: E402
import daily_risk as dr  # noqa: E402
import eos_notify as en  # noqa: E402
import expiry_watch as ew  # noqa: E402
from test_daily_risk import _conn, _fleet  # noqa: E402

TODAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 4, 12, 0, 0)
CFG = ew.DEFAULTS


@pytest.mark.parametrize("kind,days,light", [
    ("eos", 181, None), ("eos", 180, "yellow"), ("eos", 91, "yellow"), ("eos", 90, "red"), ("eos", 0, "red"), ("eos", -1, "expired"),
    ("contract", 181, None), ("contract", 180, "yellow"), ("contract", 90, "red"),
    ("cert", 61, None), ("cert", 60, "yellow"), ("cert", 31, "yellow"), ("cert", 30, "yellow"), ("cert", 15, "yellow"),
    ("cert", 14, "red"), ("cert", -3, "expired"),
])
def test_燈號門檻邊界(kind, days, light):
    assert ew.light_of(kind, days, CFG)[0] == light


def test_憑證提醒階段文字():
    assert ew.light_of("cert", 45, CFG)[1] == "60 天提醒"
    assert ew.light_of("cert", 20, CFG)[1] == "30 天提醒"
    assert ew.light_of("cert", None, CFG) == (None, "")


def _fake_eos(monkeypatch, items):
    def fake(conn, today):
        return [{"track": en.TRACK_OS, "mk": f"mk{i}", "hostname": f"h{i}", "ip": f"10.99.9.{i}", "asset_serial": f"S{i}",
                 "environment": "正式", "item": "Red Hat Enterprise Linux 7", "eos_date": (today + timedelta(days=d)).isoformat(),
                 "eos_date_text": (today + timedelta(days=d)).isoformat(), "date_precision": "day", "days_left": d,
                 "owners": own, "owner_why": en.NO_SOFTWARE, "ap_source": "業務系統" if own else None, "systems": []}
                for i, (d, own) in enumerate(items)], {}
    monkeypatch.setattr(en, "eos_candidates", fake)


def test_三種合一_依剩餘天數排序_項次固定_卡片等於清單(tmp_path, monkeypatch):
    c = _conn(tmp_path)
    _fleet(c)
    _fake_eos(monkeypatch, [(100, ["王小明"]), (400, ["李大華"]), (-10, [])])          # 400 天不列
    dr.save_entry(c, "asset", "A-1", {"contract_end": (TODAY + timedelta(days=30)).isoformat(), "vendor": "範例廠商"}, "admin")
    dr.save_entry(c, "asset", "A-3", {"contract_end": (TODAY + timedelta(days=500)).isoformat()}, "admin")    # 超過 180 不列
    cid = certs.create_item(c, {"name": "www.example.test", "environment": "正式", "endpoint": "192.0.2.1",
                                "infra_owner": "陳執行"}, "u", True)["id"]
    certs.add_observation(c, cid, {"not_after": (NOW + timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S+08:00")}, "u")
    certs.create_item(c, {"name": "nodate.example.test", "environment": "正式", "endpoint": "192.0.2.2"}, "u", True)

    ov = ew.overview(c, today=TODAY, now=NOW, see_people=True)
    rows = ov["rows"]
    assert [r["days_left"] for r in rows] == sorted(r["days_left"] for r in rows)
    assert [r["kind"] for r in rows] == ["eos", "cert", "contract", "eos"]
    assert [r["__no"] for r in rows] == [1, 2, 3, 4]
    assert [r["light"] for r in rows] == ["expired", "red", "red", "yellow"]
    t = ov["tiles"]
    assert t["total"] == len(rows) == sum(t["by_light"].values()) == sum(t["by_kind"].values())
    assert t["by_light"] == {"expired": 1, "red": 2, "yellow": 1}
    assert t["no_owner"] == sum(1 for r in rows if not r["owner"]) == 2      # 過期那筆 EOS、合約那台都沒登記負責人
    # 缺到期日：沒到期資料的憑證、帳內實體機沒填／看不懂合約迄日（VM 不算）
    miss = ov["missing"]
    assert t["missing"] == len(miss) and t["missing_by_kind"]["cert"] == 1
    assert {r["target"] for r in miss if r["kind"] == "contract"} >= {"web02.corp.example.com", "dup"}
    assert not any(r["target"] == "vm01" for r in miss)
    assert all(r["why"] for r in miss)
    # 每筆都有依據與下鑽
    for r in rows:
        assert r["basis"] and r["link"]
    cert = next(r for r in rows if r["kind"] == "cert")
    assert cert["owner"] == "陳執行" and cert["link"] == f"/v2/certs/{cid}"


def test_憑證人名_非管理員遮罩(tmp_path, monkeypatch):
    c = _conn(tmp_path)
    _fake_eos(monkeypatch, [])
    cid = certs.create_item(c, {"name": "a.example.test", "environment": "正式", "endpoint": "192.0.2.3",
                                "infra_owner": "陳執行"}, "u", True)["id"]
    certs.add_observation(c, cid, {"not_after": (NOW + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%S+08:00")}, "u")
    assert ew.overview(c, today=TODAY, now=NOW, see_people=False)["rows"][0]["owner"] == "陳○"


def test_門檻可改_驗證_改了燈號跟著變(tmp_path, monkeypatch):
    c = _conn(tmp_path)
    _fake_eos(monkeypatch, [(200, ["王小明"])])
    assert ew.overview(c, today=TODAY, now=NOW)["rows"] == []
    seen = []
    ew.save_settings(c, {"eos": {"yellow": 365, "red": 30}}, audit_hook=lambda cc, b, a: seen.append((b, a)))
    assert seen and seen[0][1]["eos"] == {"yellow": 365, "red": 30}
    assert ew.overview(c, today=TODAY, now=NOW)["rows"][0]["light"] == "yellow"
    for bad in ({"eos": {"yellow": 90, "red": 90}}, {"cert": {"remind": [10], "red": 14}}, {"contract": {"yellow": 0, "red": 1}},
                {"cert": {"remind": [], "red": 1}}, {"eos": {"yellow": "x", "red": 1}}):
        with pytest.raises(ValueError):
            ew.save_settings(c, bad)
    assert ew.save_settings(c, {"cert": {"remind": [30, 90, 60], "red": 7}})["cert"] == {"remind": [90, 60, 30], "red": 7}


def test_空庫不炸_讀取不寫庫(tmp_path, monkeypatch):
    c = _conn(tmp_path)
    _fake_eos(monkeypatch, [])
    before = c.total_changes
    ov = ew.overview(c, today=TODAY, now=NOW)
    assert ov["rows"] == [] and ov["tiles"]["total"] == 0 and c.total_changes == before


def test_API_讀取登入即可_改門檻要管理員():
    import access_policy as ap
    assert ap.level_for("PUT", "/api/expiry/settings") == ap.ADMIN
    assert ap.level_for("GET", "/api/expiry") == ap.VIEWER
    import routers.expiry as rr
    paths = {(m, a[0]) for m, a, _k, _f in rr.router.collected}
    assert {("get", "/api/expiry"), ("get", "/api/expiry/settings"), ("put", "/api/expiry/settings")} <= paths


def test_verify_numbers_到期預警不變式全過(tmp_path, monkeypatch):
    import verify_numbers as vn
    c = _conn(tmp_path)
    _fleet(c)
    _fake_eos(monkeypatch, [(100, ["王小明"]), (-5, [])])
    dr.save_entry(c, "asset", "A-1", {"contract_end": (date.today() + timedelta(days=20)).isoformat()}, "admin")
    before = vn.FAILS
    vn.check_expiry_watch(c)
    assert vn.FAILS == before


def _registered():
    import api
    return any(getattr(r, "path", "") == "/api/expiry" for r in api.app.routes)


@pytest.mark.skipif(not _registered(), reason="routers/expiry.py 還沒由整合者註冊進 api.py（共用檔），註冊後自動生效")
def test_API_實打_讀取200_管理員改門檻_一般帳號403(tmp_path, monkeypatch):
    import api
    import auth
    import db
    from fastapi.testclient import TestClient
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
    _fake_eos(monkeypatch, [])
    p = tmp_path / "t.db"
    db.init_db(p)

    def _ov():
        cc = db.get_connection(p)
        try:
            yield cc
        finally:
            cc.close()
    api.app.dependency_overrides[api.get_db] = _ov
    try:
        c = db.get_connection(p)
        for n, role in (("admin", "admin"), ("alice", "user")):
            db.create_user(c, n, auth.hash_password("s3cure-pass!"), role=role)
        c.close()

        def cli(n):
            t = TestClient(api.app)
            assert t.post("/api/auth/login", json={"username": n, "password": "s3cure-pass!"}).status_code == 200
            return t
        a, u = cli("admin"), cli("alice")
        r = u.get("/api/expiry")
        assert r.status_code == 200 and r.json()["tiles"]["total"] == 0 and r.json()["can_edit"] is False
        assert u.put("/api/expiry/settings", json={"eos": {"yellow": 200, "red": 60}}).status_code == 403
        assert a.put("/api/expiry/settings", json={"eos": {"yellow": 60, "red": 60}}).status_code == 400
        r = a.put("/api/expiry/settings", json={"eos": {"yellow": 200, "red": 60}})
        assert r.status_code == 200 and r.json()["settings"]["eos"] == {"yellow": 200, "red": 60}
        assert u.get("/api/expiry/settings").json()["settings"]["eos"]["yellow"] == 200
        c = db.get_connection(p)
        assert c.execute("SELECT COUNT(*) FROM activity_log WHERE action='expiry_settings'").fetchone()[0] == 1
        c.close()
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)


def test_沒有負責人判定_空白與破折號都算沒有_卡片與清單一致(tmp_path, monkeypatch):
    c = _conn(tmp_path)
    _fake_eos(monkeypatch, [(10, ["  "]), (20, ["—"]), (30, ["王小明"])])
    ov = ew.overview(c, today=TODAY, now=NOW)
    assert ov["tiles"]["no_owner"] == 2 == sum(1 for r in ov["rows"] if r["owner"] is None)
    assert not ew.has_owner({"owner": " — "}) and ew.has_owner({"owner": "王小明"})


def test_verify_numbers_空庫與缺EOS表都不炸(tmp_path, monkeypatch):
    import sqlite3
    import verify_numbers as vn
    c = _conn(tmp_path)

    def boom(conn, today):
        raise sqlite3.OperationalError("no such table: software")
    monkeypatch.setattr(en, "eos_candidates", boom)
    before = vn.FAILS
    vn.check_expiry_watch(c)
    assert vn.FAILS == before
    assert any("EOS 讀不到" in w for w in ew.overview(c)["warnings"])


def test_權限分級_讀取跟同類頁一致_匯出走共用表格匯出():
    import access_policy as ap
    # 1.3 設備風險、8.3 EOS 追蹤同樣列負責人，都是登入可看；憑證人名另由後端遮罩
    assert ap.level_for("GET", "/api/expiry") == ap.level_for("GET", "/api/risk") == ap.VIEWER
    assert ap.level_for("GET", "/api/expiry/settings") == ap.VIEWER
    assert ap.level_for("PUT", "/api/expiry/settings") == ap.ADMIN
    # 本頁沒有自己的匯出端點：V2Table 匯出走 /api/export/table-xlsx（已登記，viewer 不可）
    assert ap.level_for("POST", "/api/export/table-xlsx") != ap.VIEWER
    import routers.expiry as rr
    assert not [a[0] for _m, a, _k, _f in rr.router.collected if "export" in a[0]]
