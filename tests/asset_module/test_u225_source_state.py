"""U225：首頁「全系統資料來源」沒啟用的來源是「待設定」，不算沒收到、不算異常；六種狀態加總＝來源總數。"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import relay_import as ri  # noqa: E402
import source_state as ss  # noqa: E402
import v2_today  # noqa: E402
import verify_numbers as vn  # noqa: E402

TS = (ROOT / "APP" / "asset-module" / "frontend" / "utils" / "todayFocus.ts").read_text(encoding="utf-8")


def _rows():
    """15 個來源：4 正常（含預期的尚未匯入）、1 沒收到、10 沒啟用。"""
    data = [{"key": k, "state": s} for k, s in (("alerts", None), ("incidents", None), ("changes", "未收集"), ("track", None), ("opening", "尚未匯入"))]
    relay = [{"key": f"relay:{i}", "state": ss.relay_state({"status": "never", "unconfigured": True})} for i in range(10)]
    return data + relay


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def test_15個來源_4正常_1沒收到_10待設定():
    assert ss.count(_rows()) == {"正常": 4, "過期": 0, "失敗": 0, "只收到一半": 0, "沒收到": 1, "待設定": 10}


def test_中繼沒啟用或沒填資料夾_沒收到過的是待設定_啟用後是沒收到(conn, tmp_path):
    def states():
        return {ss.relay_state(v) for v in ri.sources_view(conn)}
    assert states() == {"待設定"}
    db.set_setting(conn, ri.ENABLED_KEY, "1")
    assert states() == {"待設定"}                       # 啟用但沒填資料夾
    db.set_setting(conn, ri.DIR_KEY, str(tmp_path))
    assert states() == {"沒收到"}


def test_前端對照表跟後端同一張():
    body = re.search(r"SOURCE_BUCKET: Record<string, string> = \{(.*?)\}", TS).group(1)
    assert dict(re.findall(r"([^\s,:']+): '([^']+)'", body)) == ss.BUCKET
    assert "EXPECTED_SOURCE_STATES = ['休市', '尚未匯入']" in TS and ss.EXPECTED == ("休市", "尚未匯入")
    assert set(ss.BUCKET.values()) | {"正常"} == set(ss.STATES)


def test_verify_numbers_不變式_正確0紅_弄錯一格要紅(conn, monkeypatch):
    monkeypatch.setattr(ss, "home_rows", lambda c: _rows())
    before = vn.FAILS
    vn.check_home_sources(conn)
    assert vn.FAILS == before, vn.RESULTS[-1]
    real = ss.count
    monkeypatch.setattr(ss, "count", lambda rows: {**real(rows), "待設定": real(rows)["待設定"] - 1})
    vn.check_home_sources(conn)
    assert vn.FAILS == before + 1 and vn.RESULTS[-1]["ok"] is False
    monkeypatch.setattr(ss, "count", real)
    monkeypatch.setattr(ss, "home_rows", lambda c: _rows() + [{"key": "x", "state": "怪狀態"}])
    vn.check_home_sources(conn)
    assert vn.FAILS == before + 2
    monkeypatch.setattr(vn, "FAILS", before)


def test_真的首頁清單_每個狀態字都認得(conn):
    rows = ss.home_rows(conn)
    assert len(rows) == len(v2_today.today(conn, record=False)["sources"]) + len([v for v in ri.sources_view(conn) if v["implemented"]])
    assert all(ss.bucket(r["state"]) for r in rows), rows


def test_有填資料夾沒啟用_手動匯入被拒收過_不可藏成待設定(conn, tmp_path):
    db.set_setting(conn, ri.DIR_KEY, str(tmp_path))
    name = next(n for n, a in ri.ADAPTERS.items() if a.implemented)
    ri.ensure(conn)
    conn.execute("INSERT INTO relay_import_batches (source, batch_id, status, imported_at) VALUES (?, 'bad-1', 'rejected', '2026-11-02 06:00:00')", (name,))
    conn.commit()
    v = {x["source"]: x for x in ri.sources_view(conn)}[name]
    assert v["unconfigured"] is False and ss.relay_state(v) == "沒收到", v
