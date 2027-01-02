"""U224：vROps 漏回一部分資源時，收得到的照收、缺的逐個記下來、標「只收到一半」；多出／重複／全缺仍整類失敗。

⚠️ 回應是手造的假資料，沒有對真實 vROps 跑過。
"""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_aria_dailycheck_direct import C, SAT, VCID, FakeAria, _batch, build_world, env  # noqa: E402,F401

import aria_dailycheck as ad  # noqa: E402
import aria_dailycheck_direct as add  # noqa: E402
import auth  # noqa: E402
import daily_check as dc  # noqa: E402
import db  # noqa: E402
import integration_http as ih  # noqa: E402

GONE = ("h7", "h8", "h9")
AT_MS = int(dt.datetime(2026, 11, 1, 21, 50, tzinfo=dt.timezone.utc).timestamp() * 1000)      # 台北 2026-11-02 05:50


class Omit(FakeAria):
    """最新指標的回應少掉 omit_stats 這幾個資源。"""

    def __init__(self, world, omit_stats=(), **kw):
        super().__init__(world, **kw)
        self.omit_stats = set(omit_stats)

    def request(self, method, url, **kw):
        r = super().request(method, url, **kw)
        if url.endswith(C.RESOURCES_STATS_LATEST) and r.status == 200:
            return ih.HttpResult(200, {"values": [v for v in r.body["values"] if v["resourceId"] not in self.omit_stats]}, "")
        return r


def _world(n_hosts=50):
    w = build_world(n_hosts=n_hosts)
    w["adapters"][0]["lastCollected"] = AT_MS
    return w


def _run(env, world=None, **kw):
    f = Omit(world or _world(), **kw)
    env.mp.setattr(ih, "TRANSPORT_FACTORY", lambda ca: f)
    out = add.run_snapshot(env.conn, "manual", "admin")
    return out, _batch(env.conn)


def _sum(b):
    return json.loads(b["summary_json"])


def _n_hosts(env, b):
    return env.conn.execute("SELECT COUNT(*) FROM aria_dc_host WHERE batch_id=?", (b["batch_id"],)).fetchone()[0]


def test_全到_50台_完整批次(env):
    out, b = _run(env)
    assert (out["status"], out["complete"], out["partial"], _n_hosts(env, b)) == ("ok", True, False, 50), out
    assert "missing" not in _sum(b)["hosts"] and "partial" not in _sum(b)


def test_50缺3_不用任何設定就收47台_缺的三個列得出來_不算直抓成功(env):
    out, b = _run(env, omit_stats=GONE)
    assert (out["status"], out["complete"], out["partial"], out["error_class"]) == ("incomplete", False, True, "partial"), out
    assert _n_hosts(env, b) == 47 and b["complete"] == 0
    s = _sum(b)
    assert s["partial"] is True and s["hosts"]["ok"] is True and s["hosts"]["rows"] == 47
    assert [(m["id"], m["name"], m["from"], m["vcid"]) for m in s["hosts"]["missing"]] == [(i, f"esxi{i[1:]}.example.test", "最新指標", VCID) for i in GONE]
    assert len(out["problems"]) == 1 and out["problems"][0].startswith("ESXi 主機只收到一半：缺 3 個") and "影響：" in out["problems"][0]
    st = add.status(env.conn)
    assert st["last_ok"] is None and st["last_partial"]["batch_id"] == b["batch_id"]
    assert st["last"]["partial"] is True and [m["id"] for m in st["last"]["missing"]] == list(GONE)
    assert add._adopted_today(env.conn, SAT(6, 5)) is None      # 排程照樣再試
    assert dc.vm_pick_use(env.conn, dc.settings(env.conn), SAT(6, 5))["batch_id"] == b["batch_id"]


def test_50缺49_收1台_只收到一半(env):
    out, b = _run(env, omit_stats=[f"h{i}" for i in range(49)])
    assert (out["complete"], out["partial"], _n_hosts(env, b)) == (False, True, 1), out
    assert len(_sum(b)["hosts"]["missing"]) == 49


def test_全缺_整類失敗(env):
    out, b = _run(env, omit_stats=[f"h{i}" for i in range(50)])
    assert out["partial"] is False and _n_hosts(env, b) == 0
    assert any("缺 50、" in p for p in out["problems"]), out["problems"]


@pytest.mark.parametrize("kw,word", [({"extra_id": True}, "額外 1"), ({"dup_ids": ("h1",)}, "重複 1")])
def test_多出或重複_整類失敗(env, kw, word):
    out, b = _run(env, **kw)
    assert out["status"] == "incomplete" and out["partial"] is False and _n_hosts(env, b) == 0
    assert any("ESXi 主機讀取失敗" in p and word in p for p in out["problems"]), out["problems"]
    assert _sum(b)["hosts"]["ok"] is False


@pytest.mark.parametrize("kw,word", [({"extra_id": True}, "額外 1"), ({"dup_ids": ("h1",)}, "重複 1")])
def test_缺3又多出或重複_整類失敗_不算只收到一半(env, kw, word):
    out, b = _run(env, omit_stats=GONE, **kw)
    assert out["partial"] is False and _n_hosts(env, b) == 0, out
    assert any(word in p for p in out["problems"]), out["problems"]


def test_缺少之外還有別類失敗_整批不算只收到一半(env):
    out, b = _run(env, omit_stats=GONE, fail_plan={C.ALERTS: 99})
    assert out["partial"] is False and "partial" not in _sum(b), out
    assert dc.vm_pick_use(env.conn, dc.settings(env.conn), SAT(6, 5)) is None


def test_只收到一半在報告與通知都不算正常(env):
    import dailycheck_report as dr
    import opening_peak
    _run(env, omit_stats=GONE)
    st = dr.vmware_status(ad.status_view(env.conn, SAT(6, 30)), True, "2026-11-02", "06:30")          # 晨檢報告／Teams 來源判定
    assert st["status"] == "只收到一半" and st["next"].startswith("ESXi 主機只收到一半：缺 3 個"), st      # 不是落到「沒有完整的一批」那段
    assert ad.latest_complete(env.conn) is None                                                        # 月報、趨勢、容量例外只認完整批次
    assert ad.complete_between(env.conn, "2026-11-02 00:00:00", "2026-11-02 23:59:59") is None
    assert "aria_dc" not in Path(opening_peak.__file__).read_text(encoding="utf-8")                    # 開盤尖峰是另一個來源


def test_非管理員看不到缺的資源屬於哪座vCenter(env):
    from test_aria_dailycheck_direct import _client, _login
    _run(env, omit_stats=GONE)
    client = _client(env.tmp, env.db_path)
    try:
        _login(client, env.db_path, "admin")
        assert VCID in client.get("/api/daily-check/vmware").text
        client.post("/api/auth/logout")
        db.create_user(env.conn, "u224_user", auth.hash_password("test-password-123"), role="user")
        env.conn.commit()
        _login(client, env.db_path, "u224_user")
        r = client.get("/api/daily-check/vmware")
        assert r.status_code == 200 and r.json()["limited"] is True
        assert [m["id"] for m in r.json()["latest"]["missing"]] == list(GONE)
        assert "vcid" not in r.text and VCID not in r.text
    finally:
        import api
        api.app.dependency_overrides.clear()


def test_缺的資源讀不到是哪一座_每一座的列都要標(env):
    w = _world()
    for h in w["hosts"][7:10]:
        h["resourceKey"]["resourceIdentifiers"] = []
    _run(env, world=w, omit_stats=GONE)
    dc.save_settings(env.conn, {"vm_vcenters": [{"name": "甲", "vcid": VCID, "expected": [f"esxi{i}.example.test" for i in range(50)]}]}, by="t")
    cfg = dc.settings(env.conn)
    row = dc.rule_vmware(env.conn, cfg, dc.vm_source(env.conn, cfg, SAT(6, 5)), cfg["vm_vcenters"][0], SAT(6, 5).date())
    assert row["stats"]["unreceived"] == 3 and row["stats"]["has_issue"] and "沒有異常" not in row["reason"], row


def test_1_5_用只收到一半的批次_缺的標沒收到_不算缺_要寫說明(env):
    _run(env, omit_stats=GONE)
    dc.save_settings(env.conn, {"vm_vcenters": [{"name": "甲", "vcid": VCID, "expected": [f"esxi{i}" for i in range(50)]}]}, by="t")
    cfg = dc.settings(env.conn)
    src = dc.vm_source(env.conn, cfg, SAT(6, 5))
    assert src["ok"], src
    row = dc.rule_vmware(env.conn, cfg, src, cfg["vm_vcenters"][0], SAT(6, 5).date())
    st = row["stats"]
    assert (st["expected"], st["seen"], st["missing"], st["unreceived"], st["unreceived_expected"]) == (50, 47, 0, 3, 3), row
    assert st["has_issue"] and row["verdict"] == "ref" and "只收到一半" in row["value_text"] and "沒收到" in row["reason"]
    assert sorted(d["name"] for d in row["detail"] if d["state"] == "沒收到") == [f"esxi{i}.example.test" for i in (7, 8, 9)]


def test_警示資源缺_警示列照留_標資源資訊沒收到(env):
    w = _world()
    w["alerts"].append(dict(w["alerts"][0], alertId="a4", resourceId="h1", alertDefinitionName="Host slow"))
    out, b = _run(env, world=w, omit_res=("h0",))
    assert out["partial"] is True, out
    r = env.conn.execute("SELECT res_name, vcid FROM aria_dc_alert WHERE batch_id=? AND alert_id='a1'", (b["batch_id"],)).fetchone()
    assert (r["res_name"], r["vcid"]) == ("資源資訊沒收到", None)
    assert _sum(b)["alerts"]["missing"][0]["id"] == "h0" and "Host down" in _sum(b)["alerts"]["missing"][0]["name"]


def test_缺的資料存放區讀不到是哪一座_這座的列也要標(env):
    """U234③：缺的資料存放區 vcid 空＝每一座都算，不可以默默少掉。"""
    w = _world()
    w["dss"][1]["resourceKey"]["resourceIdentifiers"] = []
    _run(env, world=w, omit_stats=("d1",))
    dc.save_settings(env.conn, {"vm_vcenters": [{"name": "甲", "vcid": VCID, "expected": [f"esxi{i}.example.test" for i in range(50)]}]}, by="t")
    cfg = dc.settings(env.conn)
    row = dc.rule_vmware(env.conn, cfg, dc.vm_source(env.conn, cfg, SAT(6, 5)), cfg["vm_vcenters"][0], SAT(6, 5).date())
    assert row["stats"]["unreceived"] == 1 and row["stats"]["has_issue"], row
