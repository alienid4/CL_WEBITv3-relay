"""長官總覽（WR-N2／N3，2.084.0）：數字＝來源頁同一份計算；容量沒資料是 None；燈號規則；月快照一個月只寫一次；滿兩季才有較上季。"""
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import brief  # noqa: E402
import db  # noqa: E402


@pytest.fixture()
def conn():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        yield c
        c.close()


def test_空庫_黃燈_容量是None_沒有趨勢(conn):
    b = brief.build(conn, now=datetime(2026, 12, 7, 8, 0))
    assert b["light"] == "yellow" and b["quarter"] == "2026Q4"     # 空庫沒有運作中伺服器，不能亮綠燈
    assert b["values"]["capacity"] is None
    assert all(t is None for t in b["trend"].values())


def test_燈號_硬體故障紅_已過EOS黃(conn, monkeypatch):
    base = {"eos_expired": 0, "eos_upcoming": 0, "spof": 0, "hw_fault": 0, "onboard_pct": 50.0, "onboard_den": 10, "capacity": None}
    monkeypatch.setattr(brief, "metrics", lambda c: {"values": {**base, "hw_fault": 2}, "errors": {}})
    assert brief.build(conn)["light"] == "red"
    monkeypatch.setattr(brief, "metrics", lambda c: {"values": {**base, "eos_expired": 3}, "errors": {}})
    assert brief.build(conn)["light"] == "yellow"
    monkeypatch.setattr(brief, "metrics", lambda c: {"values": {**base, "spof": None}, "errors": {"risk": "OSError"}})
    assert brief.build(conn)["light"] == "yellow"       # 讀不到不能說沒事


def test_月快照一個月只寫一次_滿兩季有較上季(conn, monkeypatch):
    vals = {"eos_expired": 10, "eos_upcoming": 20, "spof": 1, "hw_fault": 0, "onboard_pct": 60.0, "capacity": None}
    monkeypatch.setattr(brief, "metrics", lambda c: {"values": dict(vals), "errors": {}})
    assert brief.snapshot(conn, datetime(2026, 10, 1, 9, 0)) is True
    assert brief.snapshot(conn, datetime(2026, 10, 15, 9, 0)) is False
    vals["eos_expired"] = 12
    t = brief.build(conn, now=datetime(2026, 12, 7, 8, 0))["trend"]["eos_expired"]
    assert t == {"since": "2026-10-01", "prev": 10, "delta": 2}       # 較本季初（10 月那筆）


def test_算不出來的不寫_下一輪補(conn, monkeypatch):
    vals = {"eos_expired": None, "eos_upcoming": None, "spof": 1, "hw_fault": 0, "onboard_pct": 60.0, "capacity": None}
    monkeypatch.setattr(brief, "metrics", lambda c: {"values": dict(vals), "errors": {"eos": "OSError"}})
    assert brief.snapshot(conn, datetime(2026, 10, 1, 9, 0)) is True
    vals["eos_expired"], vals["eos_upcoming"] = 5, 6
    assert brief.snapshot(conn, datetime(2026, 10, 1, 9, 1)) is True          # 補上 EOS
    assert brief.snapshot(conn, datetime(2026, 10, 1, 9, 2)) is False
    assert conn.execute("SELECT COUNT(*) FROM brief_snapshot WHERE value IS NULL").fetchone()[0] == 0


def test_build_只讀_不建表(conn):
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='brief_snapshot'").fetchone() is None
    brief.build(conn)
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='brief_snapshot'").fetchone() is None


def test_API_要登入(conn):
    import api
    from fastapi.testclient import TestClient
    assert TestClient(api.app).get("/api/v2/brief").status_code in (401, 403)


def test_汰換路線圖_依年份分組_更遠與查無另計():
    s = {"host_os": {"items": [
        {"name": "RHEL 7", "status": "expired", "eos_date": "2024-06-30", "count": 3},
        {"name": "RHEL 8", "status": "upcoming", "eos_date": "2027-05-31", "count": 5},
        {"name": "RHEL 9", "status": "ok", "eos_date": "2032-05-31", "count": 7},
        {"name": "怪 OS", "status": "unknown", "eos_date": None, "count": 2},
        {"name": "零台", "status": "ok", "eos_date": "2028-01-01", "count": 0}]},
         "hardware": {"items": [{"name": "DL380 G9", "status": "upcoming", "eos_date": "2027-01", "count": 4}]}}
    r = brief.roadmap(s, datetime(2026, 12, 7))
    by = {x["key"]: x for x in r["rows"]}
    assert list(by) == ["expired", "2026", "2027", "2028", "2029"]
    assert (by["expired"]["os"], by["2027"]["os"], by["2027"]["hw"]) == (3, 5, 4)
    assert r["later"] == 7 and r["unknown"] == 2
    assert [i["name"] for i in by["2027"]["items"]] == ["DL380 G9", "RHEL 8"]
