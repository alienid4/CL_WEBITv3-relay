"""SI-3（2.083.3）：1.5 資料來源過期／沒收到／失敗／讀不到 → Teams 一則；同來源同日同狀態只一次；預設關；判定跟 1.5 同一份。"""
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import credential_store  # noqa: E402
import db  # noqa: E402
import dailycheck_report as dr  # noqa: E402
import teams_notify as tn  # noqa: E402

T0 = datetime(2026, 12, 7, 10, 0, 0)
SRCS = [{"no": 2, "key": "lastpoll", "name": "WhatsUp 上次輪循", "status": "過期", "at": "2026-12-07 08:00:00", "next": "120 分鐘沒更新"},
        {"no": 4, "key": "vmware", "name": "VMware（vROps）", "status": "正常", "at": "", "next": "不用處理"}]


@pytest.fixture()
def conn(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setattr(credential_store, "KEY_PATH_DEFAULT", str(Path(tmp) / "k.key"))
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        tn.ensure(c)
        yield c
        c.close()


def _cfg(**kw):
    return {**tn.DEFAULTS, "enabled": True, **kw}


def test_預設關_不排(conn, monkeypatch):
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: SRCS)
    assert tn.enqueue_source_stale(conn, _cfg(), T0) == []
    assert tn.DEFAULTS["source_stale_notify"] is False


def test_不正常的來源排一則_正常的不排_同日同狀態不重排(conn, monkeypatch):
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: SRCS)
    keys = tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0)
    assert keys == ["src:lastpoll:2026-12-07:過期"]
    assert tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0) == []
    row = conn.execute("SELECT kind, title FROM teams_notify_delivery WHERE event_key = ?", (keys[0],)).fetchone()
    assert row[0] == "source_stale" and "WhatsUp 上次輪循" in row[1]


def test_狀態變了再發一次(conn, monkeypatch):
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: SRCS)
    tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0)
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: [{**SRCS[0], "status": "讀不到", "next": "讀取失敗：OSError"}])
    assert tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0) == ["src:lastpoll:2026-12-07:讀不到"]


def test_關掉這類通知_未送的取消(conn, monkeypatch):
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: SRCS)
    tn.save_settings(conn, _cfg(source_stale_notify=True))
    tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0)
    tn.save_settings(conn, _cfg(source_stale_notify=False))
    assert conn.execute("SELECT status FROM teams_notify_delivery WHERE kind='source_stale'").fetchone()[0] == "cancelled"


def test_取消後再打開_當天重發一次(conn, monkeypatch):
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: SRCS)
    tn.save_settings(conn, _cfg(source_stale_notify=True))
    tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0)
    tn.save_settings(conn, _cfg(source_stale_notify=False))          # 取消未送出的
    assert tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0) == ["src:lastpoll:2026-12-07:過期:r1"]
    assert tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0) == []


def test_中途出錯退回自己寫的(conn, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(dr, "_sources_now", lambda *a, **k: SRCS + [{"no": 5, "key": "storage", "name": "Unity", "status": "失敗", "at": "", "next": ""}])
    real = tn._card
    calls = {"n": 0}
    def card(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("x")
        return real(*a, **k)
    monkeypatch.setattr(tn, "_card", card)
    with pytest.raises(RuntimeError):
        tn.enqueue_source_stale(conn, _cfg(source_stale_notify=True), T0)
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM teams_notify_delivery WHERE kind='source_stale'").fetchone()[0] == 0
