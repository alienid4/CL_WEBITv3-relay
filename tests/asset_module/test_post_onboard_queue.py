"""多台排隊收六樣（2026-10-20）：兩個入口共用 post_onboard.enqueue。

1. 2-1「開始收集」第一次把一台收成功 → 自動收一輪六樣（以前只有其他納管入口會收）。
   只有第一次：已經有 post_onboard 紀錄的台，重跑收集不再重收。
2. 2-1「已納管主機」勾選多台 →「收集全部」。

都不能一次轟一大批（一條執行緒逐台）、單台出事不能拖垮整批或拖垮收集本身。
"""
import sys
import tempfile
from pathlib import Path

from datetime import datetime as datetime_

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import collect_log  # noqa: E402
import db  # noqa: E402
import post_onboard  # noqa: E402

PORTS = {"10.99.0.1": [22], "10.99.0.2": [22], "10.99.0.3": [22]}


def _conn(tmp):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _seed(conn, ip, serial):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, environment="正式", asset_status="使用中")


def _run(conn, ips, enq):
    return cd.run_dispatch(conn, ips, prober=lambda ip: PORTS.get(ip),
                           ssh_prober=lambda ip: (True, None), post_onboard_enqueue=enq)


def test_開始收集第一次收成功的台_排進六樣收集():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.99.0.1", "SN-1")
        _seed(conn, "10.99.0.2", "SN-2")
        calls = []
        _run(conn, "10.99.0.1 10.99.0.2 10.99.0.3",
             lambda db_path, serials, by=None, source=None: calls.append((list(serials), source)))
        assert calls == [(["SN-1", "SN-2"], "onboard")], "沒登記的 10.99.0.3 沒有序號，不排"
        conn.close()


def test_已經收過六樣的台_重跑收集不再重收():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.99.0.1", "SN-1")
        _seed(conn, "10.99.0.2", "SN-2")
        collect_log.record(conn, "post_onboard", "SN-1", True, "納管後自動收集：收到 全部")
        # 另一台只有用 IP 記過（批次納管那條是用 IP 當 target）也算收過
        collect_log.record(conn, "post_onboard", "10.99.0.2", False, "沒收到 帳號")
        calls = []
        _run(conn, "10.99.0.1 10.99.0.2",
             lambda db_path, serials, by=None, source=None: calls.append(list(serials)))
        assert calls == []
        conn.close()


def test_排隊那步炸掉不影響這次收集_而且留紀錄():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.99.0.1", "SN-1")

        def boom(*a, **k):
            raise RuntimeError("queue down")

        out = _run(conn, "10.99.0.1", boom)
        assert out["results"][0]["status"] == cd.STATUS_COLLECTED
        msgs = [r["message"] for r in collect_log.recent(conn, kinds=["post_onboard"])]
        assert any("queue down" in m for m in msgs), "排不進去不可以靜默"
        conn.close()


def test_注入假收集器又沒指定排隊函式時_不會去跑真的六樣():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.99.0.1", "SN-1")
        before = post_onboard.queue_status()["total"]
        cd.run_dispatch(conn, "10.99.0.1", prober=lambda ip: PORTS.get(ip),
                        ssh_prober=lambda ip: (True, None))
        assert post_onboard.queue_status()["total"] == before
        conn.close()


# ── 隊伍本身 ──

def _reset_queue():
    with post_onboard._q_lock:
        post_onboard._queue.clear()
        post_onboard._queued.clear()
        post_onboard._q_state.update(running=False, total=0, done=0, ok=0, failed=0, deferred=0,
                                     current=None)


def test_隊伍逐台跑_單台失敗不拖垮其他台_去重():
    _reset_queue()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        seen = []
        live = {"now": 0, "max": 0}

        def runner(conn, serial, by, source):
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
            seen.append(serial)
            live["now"] -= 1
            return {"A": "ok", "B": "failed", "C": "deferred"}[serial]

        out = post_onboard.enqueue(p, ["A", "B", "A", "C", ""], by="tester", source="manual",
                                   _runner=runner, _sync=True)
        assert out["added"] == 3
        st = post_onboard.queue_status()
        assert seen == ["A", "B", "C"], "照勾選順序、重複的只跑一次"
        assert live["max"] == 1, "一次只跑一台"
        assert (st["total"], st["done"], st["ok"], st["failed"], st["deferred"]) == (3, 3, 1, 1, 1)
        assert st["running"] is False and st["pending"] == 0


def test_隊伍裡某台整輪炸掉_記一筆失敗紀錄後繼續下一台(monkeypatch):
    _reset_queue()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        ran = []

        def fake_exclusive(conn, serial, by=None, source="onboard"):
            ran.append(serial)
            if serial == "BAD":
                raise RuntimeError("kaboom")
            return [{"job": "spec", "label": "硬體規格", "ok": True, "message": ""}]

        monkeypatch.setattr(post_onboard, "run_exclusive", fake_exclusive)
        post_onboard.enqueue(p, ["BAD", "GOOD"], by="tester", source="manual", _sync=True)
        assert ran == ["BAD", "GOOD"]
        st = post_onboard.queue_status()
        assert (st["ok"], st["failed"]) == (1, 1)
        conn = db.get_connection(p)
        msgs = [r["message"] for r in collect_log.recent(conn, kinds=["post_onboard"])]
        conn.close()
        assert any("kaboom" in m and "手動收集全部" in m for m in msgs)


# ── API ──

_PW = "test-password-123"


def _client(tmp):
    from fastapi.testclient import TestClient

    import api
    import auth

    db_path = Path(tmp) / "test.db"
    db.init_db(db_path)

    def _override_get_db():
        c = db.get_connection(db_path)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _override_get_db
    client = TestClient(api.app)
    c = db.get_connection(db_path)
    try:
        db.create_user(c, "tester", auth.hash_password(_PW))
    finally:
        c.close()
    assert client.post("/api/auth/login", json={"username": "tester", "password": _PW}).status_code == 200
    return client, db_path


def test_收集全部端點_排進隊伍_不存在的序號另外列出(monkeypatch):
    import api

    captured = {}

    def fake_enqueue(db_path, serials, by=None, source="onboard", **k):
        captured.update(serials=list(serials), by=by, source=source)
        return {"added": len(serials), "already": 0, **post_onboard.queue_status()}

    monkeypatch.setattr(post_onboard, "enqueue", fake_enqueue)
    with tempfile.TemporaryDirectory() as tmp:
        client, p = _client(tmp)
        try:
            c = db.get_connection(p)
            _seed(c, "10.99.0.1", "SN-1")
            c.close()
            r = client.post("/api/onboard/post-collect-batch",
                            json={"asset_serials": ["SN-1", "NOPE", "SN-1"]})
            assert r.status_code == 200, r.text
            assert captured == {"serials": ["SN-1"], "by": "tester", "source": "manual"}
            assert r.json()["missing"] == ["NOPE"]
            assert client.post("/api/onboard/post-collect-batch",
                               json={"asset_serials": []}).status_code == 400
            q = client.get("/api/onboard/post-collect-queue")
            assert q.status_code == 200 and "total" in q.json() and len(q.json()["jobs"]) == len(post_onboard.JOBS)
        finally:
            api.app.dependency_overrides.clear()


def test_隊伍收到字串路徑也開得了庫():
    """開始收集傳來的是 PRAGMA database_list 給的字串路徑；get_connection 只吃 Path，
    沒轉的話隊伍一開就 AttributeError、整批默默不見（實際踩過，這條釘住）。"""
    _reset_queue()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        post_onboard.enqueue(str(p), ["A"], source="manual",
                             _runner=lambda c, s, b, src: "ok", _sync=True)
        st = post_onboard.queue_status()
        assert st["error"] is None and (st["done"], st["ok"]) == (1, 1)


def test_沒東西可排時不清掉上一批的進度():
    _reset_queue()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        post_onboard.enqueue(p, ["A", "B"], source="manual", _runner=lambda c, s, b, src: "ok", _sync=True)
        out = post_onboard.enqueue(p, [], source="manual", _runner=lambda c, s, b, src: "ok", _sync=True)
        assert out["added"] == 0
        st = post_onboard.queue_status()
        assert (st["total"], st["done"], st["ok"]) == (2, 2, 2)


# ── U234①：盤中暫停後佇列快照要清掉 ──

def _quiet(tmp, monkeypatch):
    """台北週一 10:00（靜默窗內）的假時鐘；回 (庫路徑, 連線)。"""
    from datetime import datetime

    import quiet_window as qw

    _reset_queue()
    post_onboard._paused_mem.clear()
    qw.set_clock(lambda: datetime(2026, 11, 2, 10, 0))
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return p, db.get_connection(p)


def test_盤中全部暫停後_快照是空的_更版檢查不擋_重啟不誤報_收盤後照樣補跑(monkeypatch):
    import io
    import json

    import quiet_window as qw
    import running_collect_check as rc

    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        ran = []
        try:
            out = post_onboard.enqueue(p, ["S1", "S2", "S3"], source="onboard",
                                       _runner=lambda cn, s, b, src: ran.append(s) or "ok", _sync=True)
            assert ran == [] and out["deferred"] == 3 and out["running"] is False
            assert db.get_setting(c, post_onboard.SNAPSHOT_KEY) == "[]"
            assert json.loads(db.get_setting(c, post_onboard.PAUSED_KEY)) == ["S1", "S2", "S3"]
            live, _ = rc.find_running(c, rc.now_tpe(), None)
            assert [x for x in live if "佇列" in x["label"]] == []
            assert post_onboard.recover_after_restart(c) == [], "暫停的不是被清掉的"
            assert [x["entry"] for x in qw.pending_list(c)] == ["post_onboard_queue"]
            # 收盤後補跑：同樣三台、各一次
            from datetime import datetime
            qw.set_clock(lambda: datetime(2026, 11, 2, 15, 30))
            monkeypatch.setattr(post_onboard, "_queue_one", lambda cn, s, b, src: ran.append(s) or "ok")
            assert post_onboard.requeue_paused(c) == 3
            assert ran == ["S1", "S2", "S3"]
            assert db.get_setting(c, post_onboard.PAUSED_KEY) == "[]"
            assert db.get_setting(c, post_onboard.SNAPSHOT_KEY) == "[]"
        finally:
            qw.set_clock(None)
            c.close()


def test_暫停清單存不進去時_快照保留_重啟才報得出來(monkeypatch):
    import json

    import quiet_window as qw

    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        real = db.set_setting

        def broken(conn, key, value, *a, **k):
            if key == post_onboard.PAUSED_KEY:
                raise RuntimeError("假的寫入失敗")
            return real(conn, key, value, *a, **k)

        monkeypatch.setattr(db, "set_setting", broken)
        try:
            post_onboard.enqueue(p, ["S9"], source="onboard", _runner=lambda *a: "ok", _sync=True)
            assert json.loads(db.get_setting(c, post_onboard.SNAPSHOT_KEY)) == ["S9"]
        finally:
            post_onboard._paused_mem.clear()
            qw.set_clock(None)
            c.close()


def _flaky_paused(monkeypatch, bad: str):
    """只有把 bad 這一台寫進暫停清單那一次失敗（下一台照常寫得進去）。"""
    real = db.set_setting
    left = {"n": 1}

    def flaky(conn, key, value, *a, **k):
        if key == post_onboard.PAUSED_KEY and left["n"] and f'"{bad}"' in value:
            left["n"] -= 1
            raise RuntimeError("假的寫入失敗")
        return real(conn, key, value, *a, **k)

    monkeypatch.setattr(db, "set_setting", flaky)


@pytest.mark.parametrize("bad", ["S1", "S2"])
def test_多台其中一台暫停清單寫失敗_後面的成功不洗掉快照_重啟與更版前檢查都看得到(monkeypatch, bad):
    import json

    import quiet_window as qw
    import running_collect_check as rc

    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        _flaky_paused(monkeypatch, bad)
        try:
            post_onboard.enqueue(p, ["S1", "S2", "S3"], _runner=lambda *a: "ok", _sync=True)
            assert json.loads(db.get_setting(c, post_onboard.SNAPSHOT_KEY)) == [bad]
            assert bad not in json.loads(db.get_setting(c, post_onboard.PAUSED_KEY))
            live, _ = rc.find_running(c, rc.now_tpe(), None)
            assert [x for x in live if "佇列" in x["label"]], "更版前檢查要看得到還有一台沒收"
            post_onboard._paused_mem.clear()                       # 服務重啟：記憶體沒了
            assert post_onboard.recover_after_restart(c) == [bad]
        finally:
            post_onboard._paused_mem.clear()
            qw.set_clock(None)
            c.close()


@pytest.mark.parametrize("bad", ["S1", "S2"])
def test_多台其中一台暫停清單寫失敗_收盤補跑三台各一次_之後不誤報(monkeypatch, bad):
    from datetime import datetime

    import quiet_window as qw
    import running_collect_check as rc

    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        _flaky_paused(monkeypatch, bad)
        ran = []
        try:
            post_onboard.enqueue(p, ["S1", "S2", "S3"], _runner=lambda *a: "ok", _sync=True)
            qw.set_clock(lambda: datetime(2026, 11, 2, 15, 30))
            monkeypatch.setattr(post_onboard, "_queue_one", lambda cn, s, b, src: ran.append(s) or "ok")
            assert post_onboard.requeue_paused(c) == 3
            assert sorted(ran) == ["S1", "S2", "S3"]
            assert post_onboard._paused_mem == set()
            assert db.get_setting(c, post_onboard.PAUSED_KEY) == "[]"
            assert db.get_setting(c, post_onboard.SNAPSHOT_KEY) == "[]"
            live, _ = rc.find_running(c, rc.now_tpe(), None)
            assert [x for x in live if "佇列" in x["label"]] == []
            assert post_onboard.recover_after_restart(c) == []
        finally:
            post_onboard._paused_mem.clear()
            qw.set_clock(None)
            c.close()


def test_補跑途中又被擋且寫不進清單的台_補跑完不被清掉(monkeypatch):
    import json

    import quiet_window as qw

    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        try:
            post_onboard.enqueue(p, ["S1", "S2"], _runner=lambda *a: "ok", _sync=True)
            _flaky_paused(monkeypatch, "S1")                       # 補跑時第一次重寫暫停清單（S1 那台）失敗
            post_onboard.requeue_paused(c)                         # 時鐘仍在盤中：兩台再次被擋
            assert post_onboard._paused_mem == {"S1"}
            assert json.loads(db.get_setting(c, post_onboard.SNAPSHOT_KEY)) == ["S1"]
        finally:
            post_onboard._paused_mem.clear()
            qw.set_clock(None)
            c.close()


def test_記憶體後備的台_改由別次排入收掉或被取消_快照不再留著(monkeypatch):
    from datetime import datetime

    import quiet_window as qw

    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        try:
            post_onboard._paused_mem.add("S7")
            qw.set_clock(lambda: datetime(2026, 11, 2, 15, 30))
            post_onboard.enqueue(p, ["S7"], _runner=lambda *a: "ok", _sync=True)
            assert post_onboard._paused_mem == set()
            assert db.get_setting(c, post_onboard.SNAPSHOT_KEY) == "[]"
        finally:
            post_onboard._paused_mem.clear()
            qw.set_clock(None)
            c.close()


# ---- U237①：收盤後補跑跑太久、又進到盤中窗 ----
def _catchup_setup(tmp, monkeypatch):
    """三台在盤中被擋（10:00），回傳 (庫, 連線, 時鐘, 收過的清單, 跑一次補跑, 待補跑狀態)。"""
    import quiet_window as qw
    import scan_service

    p, c = _quiet(tmp, monkeypatch)
    now = [datetime_(2026, 11, 2, 10, 0)]
    qw.set_clock(lambda: now[0])
    post_onboard.enqueue(p, ["S1", "S2", "S3"], _runner=lambda *a: "ok", _sync=True)
    ran = []
    monkeypatch.setattr(post_onboard, "_queue_one", lambda cn, s, b, src: ran.append(s) or "ok")
    state = lambda: c.execute("SELECT state, attempts FROM quiet_window_pending WHERE entry='post_onboard_queue'").fetchone()[:]
    return c, now, ran, lambda: scan_service._quiet_catchup_run(c), lambda: tuple(state())


def _paused(c):
    import json

    return json.loads(db.get_setting(c, post_onboard.PAUSED_KEY))


def _cleanup(c):
    import quiet_window as qw

    post_onboard._paused_mem.clear()
    qw.set_clock(None)
    c.close()


def test_補跑途中又進盤中窗_部分收完部分被擋_留在待補跑_下次收盤收齊每台一次(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            def slow(cn, s, b, src):
                ran.append(s)
                if len(ran) == 1:
                    now[0] = datetime_(2026, 11, 3, 8, 31)          # 第一台收很久，收完已進隔天盤中窗
                return "ok"

            monkeypatch.setattr(post_onboard, "_queue_one", slow)
            now[0] = datetime_(2026, 11, 3, 8, 0)
            catchup()
            assert ran == ["S1"] and _paused(c) == ["S2", "S3"]
            assert state() == ("pending", 0), "還有沒收的，不可以標完成，也不算失敗"
            post_onboard._paused_mem.clear()                        # 服務重啟
            assert post_onboard.recover_after_restart(c) == []
            assert state() == ("pending", 0)
            now[0] = datetime_(2026, 11, 3, 15, 30)
            catchup()
            assert ran == ["S1", "S2", "S3"]
            assert _paused(c) == [] and state() == ("done", 0)
            catchup()
            assert ran == ["S1", "S2", "S3"]
        finally:
            _cleanup(c)


def test_補跑全部收完_標完成(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert ran == ["S1", "S2", "S3"] and _paused(c) == [] and state() == ("done", 0)
        finally:
            _cleanup(c)


@pytest.mark.parametrize("broken_io", [None, "寫不進", "讀不到"])
def test_補跑一開始就全部被擋_留在待補跑_下次收盤收齊每台一次(monkeypatch, broken_io):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            real = post_onboard.enqueue

            def late(*a, **k):                                      # 補跑判斷時在窗外，排到第一台時已進窗
                now[0] = datetime_(2026, 11, 3, 8, 31)
                return real(*a, **k)

            monkeypatch.setattr(post_onboard, "enqueue", late)
            if broken_io == "讀不到":                                # 被擋當下讀暫停清單就炸（第 2～4 次讀＝三台各一次）
                real_get, n = db.get_setting, {"i": 0}

                def bad_get(conn, key, *a, **k):
                    if key == post_onboard.PAUSED_KEY:
                        n["i"] += 1
                        if 2 <= n["i"] <= 4:
                            raise RuntimeError("假的讀取失敗")
                    return real_get(conn, key, *a, **k)

                monkeypatch.setattr(db, "get_setting", bad_get)
            if broken_io == "寫不進":                                # 重寫暫停清單全失敗：只有記憶體記得
                db.set_setting(c, post_onboard.PAUSED_KEY, "[]")
                post_onboard._paused_mem.update(["S1", "S2", "S3"])
                real_set = db.set_setting

                def broken(conn, key, value, *a, **k):
                    if key == post_onboard.PAUSED_KEY and value != "[]":
                        raise RuntimeError("假的寫入失敗")
                    return real_set(conn, key, value, *a, **k)

                monkeypatch.setattr(db, "set_setting", broken)
            now[0] = datetime_(2026, 11, 3, 8, 0)
            catchup()
            assert ran == [] and state() == ("pending", 0)
            monkeypatch.setattr(post_onboard, "enqueue", real)
            now[0] = datetime_(2026, 11, 3, 15, 30)
            catchup()
            assert sorted(ran) == ["S1", "S2", "S3"] and state() == ("done", 0)
        finally:
            _cleanup(c)


# ---- 隊伍工作緒異常結束：沒收到的台不可以從補跑清單消失 ----
def _boom_checkpoint(monkeypatch, on_call: int):
    """隊伍第 on_call 次「這台可以連嗎」丟例外（＝工作緒自己炸掉，不是單台收集失敗）。"""
    import quiet_window as qw

    real, n = qw.checkpoint, {"i": 0}

    def boom(conn, entry, *a, **k):
        if entry == "post_onboard_queue":
            n["i"] += 1
            if n["i"] == on_call:
                raise RuntimeError("假的隊伍故障")
        return real(conn, entry, *a, **k)

    monkeypatch.setattr(qw, "checkpoint", boom)
    return lambda: monkeypatch.setattr(qw, "checkpoint", real)


def _queue_log(c) -> list[str]:
    return [r[0] for r in c.execute("SELECT message FROM collect_attempt_log WHERE kind='post_onboard_queue' AND message LIKE '%異常結束%'")]


def test_補跑中工作緒在第一台後丟例外_沒收的留在待補跑_不標完成_下次收齊每台一次(monkeypatch):
    import running_collect_check as rc

    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            heal = _boom_checkpoint(monkeypatch, 2)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert ran == ["S1"] and _paused(c) == ["S2", "S3"]
            assert state() == ("failed", 1), "不可標完成；算一次失敗（沿用原本的重試上限）"
            assert len(_queue_log(c)) == 1
            assert db.get_setting(c, post_onboard.SNAPSHOT_KEY) == "[]"
            live, _ = rc.find_running(c, rc.now_tpe(), None)
            assert [x for x in live if "佇列" in x["label"]] == []
            post_onboard._paused_mem.clear()                        # 服務重啟
            assert post_onboard.recover_after_restart(c) == []
            heal()
            now[0] = datetime_(2026, 11, 2, 15, 40)
            catchup()
            assert ran == ["S1", "S2", "S3"] and _paused(c) == [] and state() == ("done", 0)
            catchup()
            assert ran == ["S1", "S2", "S3"]
        finally:
            _cleanup(c)


def test_最後一台自己丟例外_那台留著_收完的不重收(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            def last_boom(cn, s, b, src):
                if s == "S3" and "S3" not in ran:
                    ran.append(s)
                    raise RuntimeError("假的故障")
                ran.append(s)
                return "ok"

            monkeypatch.setattr(post_onboard, "_queue_one", last_boom)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert _paused(c) == ["S3"] and state() == ("failed", 1)
            now[0] = datetime_(2026, 11, 2, 15, 40)
            catchup()
            assert ran == ["S1", "S2", "S3", "S3"] and _paused(c) == [] and state() == ("done", 0)
        finally:
            _cleanup(c)


def test_三台都收完之後才丟例外_沒有要留的_照常完成(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            real = post_onboard._queue_pop

            def pop():
                if len(ran) == 3:
                    raise RuntimeError("假的收尾故障")
                return real()

            monkeypatch.setattr(post_onboard, "_queue_pop", pop)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert ran == ["S1", "S2", "S3"] and _paused(c) == [] and state() == ("done", 0)
            assert db.get_setting(c, post_onboard.SNAPSHOT_KEY) == "[]"
            assert post_onboard.queue_status()["running"] is False
        finally:
            _cleanup(c)


def test_一般排入的隊伍炸掉_沒收的進補跑清單並待補跑(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        import quiet_window as qw
        import scan_service

        try:
            now = [datetime_(2026, 11, 2, 15, 30)]
            qw.set_clock(lambda: now[0])
            ran = []
            monkeypatch.setattr(post_onboard, "_queue_one", lambda cn, s, b, src: ran.append(s) or "ok")
            heal = _boom_checkpoint(monkeypatch, 2)
            post_onboard.enqueue(p, ["S1", "S2", "S3"], _sync=True)
            assert ran == ["S1"] and _paused(c) == ["S2", "S3"]
            assert [x["entry"] for x in qw.pending_list(c)] == ["post_onboard_queue"]
            assert len(_queue_log(c)) == 1 and "假的隊伍故障" in _queue_log(c)[0]
            heal()
            scan_service._quiet_catchup_run(c)
            assert ran == ["S1", "S2", "S3"] and _paused(c) == []
        finally:
            _cleanup(c)


@pytest.mark.parametrize("broken", [("_queue_worker",), ("_queue_worker", "_abort_queue")])
def test_隊伍連庫都開不了_台不消失(monkeypatch, broken):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            real = db.get_connection
            fail = {"on": True}

            def bad(*a, **k):
                if fail["on"] and sys._getframe(1).f_code.co_name in broken:
                    raise RuntimeError("假的開庫失敗")
                return real(*a, **k)

            monkeypatch.setattr(db, "get_connection", bad)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert ran == [] and _paused(c) == ["S1", "S2", "S3"] and state() == ("failed", 1)
            fail["on"] = False
            now[0] = datetime_(2026, 11, 2, 15, 40)
            catchup()
            assert ran == ["S1", "S2", "S3"] and _paused(c) == [] and state() == ("done", 0)
        finally:
            _cleanup(c)


def test_隊伍炸掉且清單寫不進去_記憶體與快照仍帶著(monkeypatch):
    import json

    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            real = db.set_setting

            def broken(conn, key, value, *a, **k):
                if key == post_onboard.PAUSED_KEY and value != "[]":
                    raise RuntimeError("假的寫入失敗")
                return real(conn, key, value, *a, **k)

            monkeypatch.setattr(db, "set_setting", broken)
            _boom_checkpoint(monkeypatch, 2)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert post_onboard._paused_mem == {"S2", "S3"} and state() == ("failed", 1)
            assert json.loads(db.get_setting(c, post_onboard.SNAPSHOT_KEY)) == ["S2", "S3"]
        finally:
            _cleanup(c)


def test_正在收的台被取消後隊伍炸掉_不再放回補跑清單(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            def cancel_then_boom(cn, s, b, src):
                post_onboard.cancel(cn, [s])
                raise RuntimeError("假的故障")

            monkeypatch.setattr(post_onboard, "_queue_one", cancel_then_boom)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert _paused(c) == ["S2", "S3"]
        finally:
            _cleanup(c)


def _cancel_in_checkpoint(monkeypatch, target: str, then):
    """在「這台可以連嗎」裡取消 target（＝開收前的那一瞬間），之後丟例外或照原本的判斷（then）。"""
    import quiet_window as qw

    real = qw.checkpoint

    def check(conn, entry, *a, **k):
        if entry == "post_onboard_queue" and post_onboard._q_state["current"] == target:
            post_onboard.cancel(conn, [target])
            if then == "boom":
                raise RuntimeError("假的隊伍故障")
        return real(conn, entry, *a, **k)

    monkeypatch.setattr(qw, "checkpoint", check)
    return lambda: monkeypatch.setattr(qw, "checkpoint", real)


def test_開收前取消又遇隊伍異常_那台不放回_旗標清掉(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            heal = _cancel_in_checkpoint(monkeypatch, "S1", "boom")
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert _paused(c) == ["S2", "S3"]
            assert post_onboard._cancel_running == set()
            heal()
            now[0] = datetime_(2026, 11, 2, 15, 40)
            catchup()
            assert ran == ["S2", "S3"]
        finally:
            post_onboard._cancel_running.clear()
            _cleanup(c)


def test_開收前取消又剛好進盤中窗_不放回暫停清單_旗標清掉(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            _cancel_in_checkpoint(monkeypatch, "S1", "pause")
            post_onboard.enqueue(c.execute("PRAGMA database_list").fetchone()["file"], ["S1", "S4"],
                                 _runner=lambda *a: "ok", _sync=True)
            assert _paused(c) == ["S2", "S3", "S4"]
            assert post_onboard._cancel_running == set() and "S1" not in post_onboard._paused_mem
            st = post_onboard.queue_status()
            assert (st["done"], st["deferred"]) == (2, 1)
        finally:
            post_onboard._cancel_running.clear()
            _cleanup(c)


def test_取消過的台之後又排進同一輪_隊伍炸掉時要保留(monkeypatch):
    _reset_queue()
    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        import quiet_window as qw

        qw.set_clock(lambda: datetime_(2026, 11, 2, 15, 30))
        try:
            def runner(cn, s, b, src):
                if s == "S1":
                    post_onboard.cancel(cn, ["S1"])
                elif s == "S2":
                    post_onboard.enqueue(p, ["S1"])
                else:
                    raise RuntimeError("假的故障")
                return "ok"

            post_onboard.enqueue(p, ["S1", "S2", "S3"], _runner=runner, _sync=True)
            assert _paused(c) == ["S3", "S1"]
        finally:
            _cleanup(c)


def test_補跑收完一台就從暫停清單拿掉_中途服務被砍重啟後不重收(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            seen = {}

            def one(cn, s, b, src):
                seen[s] = _paused(c)          # 這時候服務被砍，庫裡留下的就是這份
                if s == "S2":
                    post_onboard.cancel(cn, ["S2"])
                return "failed" if s == "S1" else "ok"

            monkeypatch.setattr(post_onboard, "_queue_one", one)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert seen == {"S1": ["S1", "S2", "S3"], "S2": ["S2", "S3"], "S3": ["S3"]}
            assert _paused(c) == []
        finally:
            post_onboard._cancel_running.clear()
            _cleanup(c)


def test_補跑時那台別處正在收_或不是補跑排的_暫停清單不提早拿掉(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            now[0] = datetime_(2026, 11, 2, 15, 30)
            p = c.execute("PRAGMA database_list").fetchone()["file"]
            post_onboard.enqueue(p, ["S1"], _runner=lambda *a: "ok", _sync=True)      # 一般排入
            assert _paused(c) == ["S1", "S2", "S3"]
            seen = {}

            def one(cn, s, b, src):
                seen[s] = _paused(c)
                return "deferred" if s == "S1" else "ok"

            monkeypatch.setattr(post_onboard, "_queue_one", one)
            catchup()
            assert seen["S2"] == ["S1", "S2", "S3"]
        finally:
            _cleanup(c)


def test_收完拿不掉清單只記日誌_隊伍照跑完(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c, now, ran, catchup, state = _catchup_setup(tmp, monkeypatch)
        try:
            real = db.set_setting

            def broken(conn, key, value, *a, **k):
                if key == post_onboard.PAUSED_KEY and value != "[]":
                    raise RuntimeError("假的寫入失敗")
                return real(conn, key, value, *a, **k)

            monkeypatch.setattr(db, "set_setting", broken)
            now[0] = datetime_(2026, 11, 2, 15, 30)
            catchup()
            assert ran == ["S1", "S2", "S3"] and state()[0] == "done" and _paused(c) == []
        finally:
            _cleanup(c)


def test_取消過的台排第二次輪到它時隊伍炸掉_要保留(monkeypatch):
    _reset_queue()
    with tempfile.TemporaryDirectory() as tmp:
        p, c = _quiet(tmp, monkeypatch)
        import quiet_window as qw

        qw.set_clock(lambda: datetime_(2026, 11, 2, 15, 30))
        try:
            def runner(cn, s, b, src):
                if s == "S1":
                    post_onboard.cancel(cn, ["S1"])
                else:
                    post_onboard.enqueue(p, ["S1"])
                return "ok"

            _boom_checkpoint(monkeypatch, 3)
            post_onboard.enqueue(p, ["S1", "S2"], _runner=runner, _sync=True)
            assert _paused(c) == ["S1"]
        finally:
            _cleanup(c)
