"""2.112.0 上次輪循直連：168.13 自己抓 WhatsUp 群組報表，寫進 wug_lp_batch（1.5 每日檢查吃的那張表）。

⚠️ 假 WhatsUp 回應是照 9.26 收集腳本（wug_lastpoll_collect.ps1 v8）讀的欄位手造，不是真實回應；真實格式以 221／168.13 實測為準。
"""
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import credential_store  # noqa: E402
import db  # noqa: E402
import integration_http as ih  # noqa: E402
import whatsup_constants as C  # noqa: E402
import whatsup_service as wu  # noqa: E402
import wug_lastpoll as lp  # noqa: E402
import wug_lastpoll_direct as wd  # noqa: E402

TOKEN = "".join(["wug-access-", "fake-", "0123456789-abcdefghij-" * 2])    # 假 token，測試用
PW = "wug-pw-direct-9876"
URL = "https://wug.example.local:9644"
CPU_PATH = "1-xServer (重要系統/交易)"

GROUPS = [{"id": 1, "name": "My Network", "parentGroupId": None},
          {"id": 10, "name": CPU_PATH, "parentGroupId": 1},
          {"id": 11, "name": "AP", "parentGroupId": 10},
          {"id": 12, "name": "DB", "parentGroupId": 10},
          {"id": 20, "name": "Server", "parentGroupId": 1},
          {"id": 30, "name": "5-Infra(主機類_Windows/Linux)", "parentGroupId": 1}]


def _dev(i):
    return {"id": i, "name": f"srv{i:03d}", "networkAddress": f"10.0.0.{i % 250}"}


class FakeWug:
    """群組 10 底下 AP(101..160)＋DB(161..230)；群組 20、30 各 3 台。CPU 報表每次最多 cpu_cap 台（模擬 WhatsUp 上限）。"""

    def __init__(self, cpu_cap=100, fail=()):
        self.cpu_cap, self.fail = cpu_cap, tuple(fail)
        self.calls = []
        self.members = {11: [_dev(i) for i in range(101, 161)], 12: [_dev(i) for i in range(161, 231)],
                        10: [], 20: [_dev(i) for i in (1, 2, 3)], 30: [_dev(i) for i in (4, 5, 6)], 1: []}

    def tree(self, gid):
        out = [gid]
        for g in GROUPS:
            if g["parentGroupId"] == gid:
                out += self.tree(g["id"])
        return out

    def devs(self, gid, hier):
        ids = self.tree(gid) if hier else [gid]
        return [d for k in ids for d in self.members.get(k, [])]

    def request(self, method, url, *, headers=None, json_body=None, form=None, params=None, timeout=30.0):
        path = urlsplit(url).path
        params = dict(params or {})
        self.calls.append((method, path, params))
        R = ih.HttpResult
        if path == C.TOKEN_PATH:
            return R(200, {"token_type": "bearer", "access_token": TOKEN, "expires_in": 3600}, "")
        if (headers or {}).get("Authorization") != f"Bearer {TOKEN}":
            return R(401, {}, "")
        for f in self.fail:
            if f in path:
                return R(500, {"message": "boom"}, "")
        if path == "/api/v1/device-groups/-":
            return R(200, {"data": {"groups": GROUPS}, "paging": {"size": len(GROUPS)}}, "")
        parts = path.split("/")
        if path.startswith("/api/v1/device-groups/") and path.endswith("/devices"):
            gid = int(parts[4])
            return R(200, {"data": {"devices": self.devs(gid, params.get("returnHierarchy") == "true")}, "paging": {}}, "")
        if "/devices/reports/" in path:
            gid = int(parts[4])
            kind = parts[-1]
            ds = self.devs(gid, params.get("returnHierarchy") == "true")
            if kind == "cpu-utilization":
                ds = ds[:self.cpu_cap]
                rows = [{"id": d["id"], "deviceName": d["name"], "cpu": "CPU", "pollTimeUtc": "2026-12-14T06:00:00Z",
                         "timeFromLastPollSeconds": 60, "avgPercent": 0.25, "maxPercent": 0.5} for d in ds]
            elif kind == "memory-utilization":
                rows = [{"id": d["id"], "deviceName": d["name"], "memory": "Physical Memory", "pollTimeUtc": "2026-12-14T06:00:00Z",
                         "timeFromLastPollSeconds": 60, "avgPercent": 0.4, "maxPercent": 0.6, "avgUsed": 4096, "size": 8192} for d in ds]
            else:
                rows = [{"id": d["id"], "deviceName": d["name"], "disk": "C:\\", "pollTimeUtc": "2026-12-14T06:00:00Z",
                         "timeFromLastPollSeconds": 60, "avgPercent": 0.7, "maxPercent": 0.7, "avgUsed": 70, "size": 100} for d in ds]
            # 分頁：每頁 50 列
            start = int(params.get("pageId") or 0)
            chunk = rows[start:start + 50]
            nxt = str(start + 50) if start + 50 < len(rows) else None
            return R(200, {"data": chunk, "paging": {"nextPageId": nxt}}, "")
        if path.startswith("/api/v1/devices/") and path.endswith("/reports/cpu-utilization"):
            did = parts[4]
            return R(200, {"data": [{"id": int(did), "deviceName": f"srv{int(did):03d}", "cpu": "CPU", "pollTimeUtc": "2026-12-14T06:00:00Z",
                                     "timeFromLastPollSeconds": 60, "avgPercent": 0.3, "maxPercent": 0.3}]}, "")
        return R(404, None, "")

    def close(self):
        pass


def _setup(tmp, **kw):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    conn = db.get_connection(p)
    wu.KEY_PATH = str(Path(tmp) / "cred.key")
    fake = FakeWug(**kw)
    ih.TRANSPORT_FACTORY = lambda ca: fake
    conn.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='whatsup_api'")
    conn.commit()
    credential_store.save(conn, wu.CRED_NAME, "whatsup", "svc_wug", PW, key_path=wu.KEY_PATH)
    wu.save_config(conn, url=URL, ca_bundle="", enabled=True, interval_min=5)
    wd.RUN_IN_BACKGROUND = False
    wd.FILL_PAUSE_S = 0
    return conn, fake


def _cleanup():
    ih.TRANSPORT_FACTORY = ih.HttpxTransport
    wu.KEY_PATH = credential_store.KEY_PATH_DEFAULT
    wd.RUN_IN_BACKGROUND = True
    wd.FILL_PAUSE_S = 0.1
    wd._state["running"] = False


def test_抓一次_寫成完整批次_1點5吃得到():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            r = wd.run_once(conn, "test")
            assert r["status"] == "ok", r
            assert r["batch_id"].startswith("wuglp_direct_")
            b = lp.latest_complete(conn)
            assert b and b["batch_id"] == r["batch_id"]
            # 只做 GET（外加登入）
            assert all(m == "GET" for m, path, _ in fake.calls if path != C.TOKEN_PATH)
            last = wd.last_status(conn)
            assert last["status"] == "ok" and last["calls"] > 0
        finally:
            _cleanup(); conn.close()


def test_CPU_頂到上限會拆子群組_130台全收():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            snap, counts, _ = wd.collect(wu._open_client(conn)[0], [CPU_PATH])
            g = snap["groups"][0]
            assert g["ok"] and len(g["members"]) == 130
            cpu = g["metrics"]["cpu"]
            assert cpu["ok"], cpu["error"]
            assert len({r["id"] for r in cpu["rows"]}) == 130
            assert counts[0]["members"] == 130 and counts[0]["cpu"] == 130
            assert g["metrics"]["disk"]["ok"] and len(g["metrics"]["disk"]["rows"]) == 130
        finally:
            _cleanup(); conn.close()


def test_葉子群組也頂上限_逐台補():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp, cpu_cap=40)
        old = wd.CPU_CAP_DEVICES
        try:
            wd.CPU_CAP_DEVICES = 40
            snap, _, _ = wd.collect(wu._open_client(conn)[0], [CPU_PATH])
            cpu = snap["groups"][0]["metrics"]["cpu"]
            assert cpu["ok"], cpu["error"]
            assert len({r["id"] for r in cpu["rows"]}) == 130
            assert cpu["filled_one_by_one"] == 130 - 80
        finally:
            wd.CPU_CAP_DEVICES = old
            _cleanup(); conn.close()


def test_群組名稱對不到_回錯誤與相近名稱_整批不完整():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            snap, _, _ = wd.collect(wu._open_client(conn)[0], ["1-xServer"])
            g = snap["groups"][0]
            assert not g["ok"] and "找不到" in g["error"]
        finally:
            _cleanup(); conn.close()


def test_報表失敗_其他指標照收_批次標不完整():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp, fail=("disk-utilization",))
        try:
            r = wd.run_once(conn, "test")
            assert r["status"] == "incomplete", r
            assert TOKEN not in json.dumps(r, ensure_ascii=False) and PW not in json.dumps(r, ensure_ascii=False)
        finally:
            _cleanup(); conn.close()


def test_開關沒開不跑_時間沒到不跑_中繼在送就讓():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            db.set_setting(conn, wu.K_ENABLED, "0"); conn.commit()
            assert wd.tick(conn)["status"] == "disabled"
            db.set_setting(conn, wu.K_ENABLED, "1"); conn.commit()
            now = datetime.now(timezone.utc)
            assert wd.tick(conn, now)["status"] == "ok"
            assert wd.tick(conn, now + timedelta(minutes=5))["status"] == "not_due"
            # 9.26 中繼剛送了一批完整的 → 讓給它
            lp.ensure(conn)
            tpe = (now + timedelta(hours=8)).strftime(lp.FMT)
            conn.execute("INSERT INTO wug_lp_batch (batch_id, collected_at, imported_at, collector_version, complete, problems_json, groups_json) "
                         "VALUES ('wuglp_relay1', ?, ?, 'ps-8', 1, '[]', '[]')", (tpe, tpe))
            conn.commit()
            assert wd.tick(conn, now + timedelta(minutes=31))["status"] == "relay_active"
        finally:
            _cleanup(); conn.close()


def test_帳密沒設_記失敗_十分鐘後重試():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            conn.execute("DELETE FROM collect_credential"); conn.commit()
            now = datetime.now(timezone.utc)
            r = wd.tick(conn, now)
            assert r["status"] == "failed"
            assert wd.tick(conn, now + timedelta(minutes=5))["status"] == "not_due"
            assert wd.tick(conn, now + timedelta(minutes=11))["status"] == "failed"
        finally:
            _cleanup(); conn.close()


def test_呼叫上限到了_停下但已讀的照收():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        old = wd.MAX_CALLS
        try:
            wd.MAX_CALLS = 6
            snap, counts, calls = wd.collect(wu._open_client(conn)[0], [CPU_PATH])
            assert calls == 6
            m = snap["groups"][0]["metrics"]
            assert not all(x["ok"] for x in m.values())
            lp.parse(snap, {"counts": counts})          # 形狀仍然合法
        finally:
            wd.MAX_CALLS = old
            _cleanup(); conn.close()


def test_要抓的群組_取自1點5設定_去重():
    import daily_check as dc
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            gs = wd.wanted_groups(dc.settings(conn))
            assert gs[0] == CPU_PATH and "Server" in gs and len(gs) == len(set(gs))
        finally:
            _cleanup(); conn.close()


def test_VC列還沒設清單_提示下一步():
    import daily_check as dc
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            h = dc._vc_setup_hint(conn, dc.settings(conn))
            assert h and "還沒有完整的 vROps 批次" in h and "加入清單" in h
            assert dc._vc_setup_hint(conn, {"vm_vcenters": [{"name": "VC1", "vcid": "x"}]}) is None
        finally:
            _cleanup(); conn.close()


def test_群組清單讀不到_整次失敗_不寫空批次():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp, fail=("device-groups/-",))
        try:
            r = wd.run_once(conn, "test")
            assert r["status"] == "failed" and "群組清單" in r["message"], r
            assert r["fails"] == 1 and r.get("finished_at")
            lp.ensure(conn)
            assert conn.execute("SELECT COUNT(*) FROM wug_lp_batch").fetchone()[0] == 0
            assert TOKEN not in json.dumps(r, ensure_ascii=False)
        finally:
            _cleanup(); conn.close()


def test_連續失敗_間隔拉長_最多兩小時():
    assert wd._gap_min({"status": "ok"}) == 30
    assert [wd._gap_min({"status": "failed", "fails": n}) for n in (1, 2, 3, 4, 9)] == [10, 20, 40, 80, 120]


def test_開關關著_孤兒抓取中也會清掉():
    with tempfile.TemporaryDirectory() as tmp:
        conn, fake = _setup(tmp)
        try:
            wd._save_last(conn, {"started_at": "2026-12-14T01:00:00+00:00", "status": "running", "message": "抓取中"})
            db.set_setting(conn, wu.K_ENABLED, "0"); conn.commit()
            assert wd.tick(conn)["status"] == "disabled"
            assert wd.last_status(conn)["status"] == "interrupted"
        finally:
            _cleanup(); conn.close()
