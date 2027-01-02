"""原文只給管理員（端點層）：納管／收集／設備／掃描的錯誤原文，管理員照舊、其他身分只拿固定句。假資料。

讀取層名單外、通用探測（test_raw_leak_guard）種不到的形狀在這裡逐端點打：記憶體進度、組字後的句子、
設備分段清單、POST 批次查詢。下層函式換成固定回傳的替身，同一個物件重複回傳——順便驗遮罩不會改到原物件。
"""
from __future__ import annotations

import copy
import json

import pytest

import batch_onboard_service
import collect_account_migration
import collect_dispatch
import collect_log
import device_scope
import flash_collector
import hmc_schedule
import iis_inventory
import onboard_engine
import onboard_failures
import pipeline
import post_onboard
import raw_mask
import san_fabric
import san_schedule
import scan_diagnosis
import scan_service
import storage_collect
import storage_health
import storage_unity as su
import v2_onboard
import vios_collector
import win_onboard
from test_raw_mask import env  # noqa: F401 - 共用三身分與假資料

ROLE_AWARE_TESTS = True
#: 假原文：帶帳號名與位址，非管理員的回應裡三樣都不可以出現
RAW = "FAKE-RAW fakeacct@10.99.7.7 denied"
NOTICE = raw_mask.NOTICE


def _clean(body) -> None:
    text = json.dumps(body, ensure_ascii=False)
    for piece in ("FAKE-RAW", "fakeacct", "10.99.7.7"):
        assert piece not in text, text


def _fixed(monkeypatch, module, name, value):
    monkeypatch.setattr(module, name, lambda *a, **k: value)
    return value


def _both(env, url, who="vera", method="get", **kw):
    """先打唯讀／一般、再打管理員（順序固定：原物件若被改掉，管理員這次就看不到原文）。"""
    low = env.client(who)
    r1 = getattr(low, method)(url, **kw)
    assert r1.status_code == 200, f"{url}: {r1.status_code} {r1.text}"
    r2 = getattr(env.client("boss"), method)(url, **kw)
    assert r2.status_code == 200, f"{url}: {r2.status_code} {r2.text}"
    _clean(r1.json())
    assert "FAKE-RAW" in json.dumps(r2.json(), ensure_ascii=False), f"{url}: 管理員應該看得到原文：{r2.text}"
    return r1.json(), r2.json()


# (網址, 模組, 函式, 下層回傳, 一般／唯讀該拿到固定句的位置)
STUBS = [
    ("/api/onboard/progress?ip=10.99.2.1", onboard_engine, "progress_of",
     {"running": True, "lines": ["step1", RAW]}, lambda b: b["lines"]),
    ("/api/onboard/windows/state?ips=10.99.2.1", win_onboard, "state_map",
     {"10.99.2.1": {"status": "failed", "last_message": RAW}}, lambda b: b["items"]["10.99.2.1"]["last_message"]),
    ("/api/onboard/batch-auto/status", batch_onboard_service, "status",
     {"run": {"error": RAW}, "results": [{"fail_reason": RAW, "detail": RAW}]},
     lambda b: [b["run"]["error"], b["results"][0]["fail_reason"], b["results"][0]["detail"]]),
    ("/api/flash/systems", flash_collector, "list_systems",
     [{"ip": "10.99.2.21", "collected": True, "last_message": RAW}], lambda b: b["items"][0]["last_message"]),
    ("/api/flash/systems/10.99.2.21", flash_collector, "detail",
     {"ip": "10.99.2.21", "last_message": RAW, "data": {"failed": [RAW], "problems": {"lsvdisk": RAW}}},
     lambda b: [b["last_message"], b["data"]["failed"][0], b["data"]["problems"]["lsvdisk"]]),
    ("/api/vios/hosts/10.99.2.22", vios_collector, "detail",
     {"ip": "10.99.2.22", "last_message": RAW, "data": {"failed": {"lsmap": RAW}}},
     lambda b: [b["last_message"], b["data"]["failed"]["lsmap"]]),
    ("/api/san/schedule", san_schedule, "status",
     {"rows": [{"ip": "10.99.2.21", "message": RAW}], "breaker": {"message": RAW}},
     lambda b: [b["rows"][0]["message"], b["breaker"]["message"]]),
    ("/api/hmc/schedule", hmc_schedule, "status",
     {"rows": [{"ip": "10.99.2.22", "message": RAW}], "breaker": {"message": RAW}},
     lambda b: [b["rows"][0]["message"], b["breaker"]["message"]]),
    ("/api/san/fabrics", san_fabric, "overview",
     {"fabrics": [], "switches": [{"chassis_reason": RAW, "cmd_status": {"chassisshow": {"ok": False, "reason": RAW}}}]},
     lambda b: [b["switches"][0]["chassis_reason"], b["switches"][0]["cmd_status"]["chassisshow"]["reason"]]),
    ("/api/san/fabrics/detail", san_fabric, "detail",
     {"members": [{"chassis_reason": RAW}], "isls": [], "zones": []}, lambda b: b["members"][0]["chassis_reason"]),
    ("/api/collect/dispatch/latest", collect_dispatch, "latest_run",
     {"run": {"error": RAW}, "results": [{"message": RAW, "win": {"last_message": RAW}}]},
     lambda b: [b["run"]["error"], b["results"][0]["message"], b["results"][0]["win"]["last_message"]]),
    ("/api/v2/onboard/pending", v2_onboard, "pending",
     {"results": [{"message": RAW, "win": {"last_message": RAW}, "ocp": {"message": RAW}}],
      "not_actionable_rows": [{"message": RAW}]},
     lambda b: [b["results"][0]["message"], b["results"][0]["win"]["last_message"],
                b["results"][0]["ocp"]["message"], b["not_actionable_rows"][0]["message"]]),
    ("/api/scan/status", scan_service, "latest_status", {"status": "failed", "error": RAW}, lambda b: b["error"]),
    ("/api/services/iis?asset_serial=A-1", iis_inventory, "for_asset", {"sites": [], "note": RAW},
     lambda b: b["note"]),
]


def _flat(value):
    return value if isinstance(value, list) else [value]


@pytest.mark.parametrize("url,module,name,data,pick", STUBS, ids=[s[0] for s in STUBS])
def test_設備與進度類端點(env, monkeypatch, url, module, name, data, pick):  # noqa: F811
    _fixed(monkeypatch, module, name, data)
    # 清單分層會把沒登記的假設備濾掉，這裡只看遮罩
    monkeypatch.setattr(device_scope, "apply", lambda conn, kind, items, scope: {"items": items})
    before = copy.deepcopy(data)
    low, _admin = _both(env, url)
    assert _flat(pick(low)) and set(_flat(pick(low))) == {NOTICE}, low
    # 有些端點本來就在下層回傳上加鍵（can_admin、連線測試結果），所以只比原文有沒有少
    assert json.dumps(data).count("FAKE-RAW") == json.dumps(before).count("FAKE-RAW"), "遮罩改到了下層回傳的原物件"


def test_儲存設備三支(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(su, "module_enabled", lambda conn: True)
    run = {"message": RAW, "sections": [{"section": "pool", "message": RAW}]}
    _fixed(monkeypatch, storage_collect, "get_detail", {"run": run, "latest": run, "rows": []})
    low, _ = _both(env, "/api/storage/devices/1/collected")
    assert [low["run"]["message"], low["latest"]["sections"][0]["message"]] == [NOTICE, NOTICE]
    batch = {"message": RAW, "alert_msg": RAW, "health_msg": RAW}
    _fixed(monkeypatch, storage_health, "get_detail", {"batch": batch, "latest": batch, "history": [batch]})
    low, _ = _both(env, "/api/storage/devices/1/health")
    assert set(low["history"][0].values()) == {NOTICE}
    assert set(low["batch"].values()) == {NOTICE}


def test_HMC_明細缺哪一部分(env):  # noqa: F811
    client = env.client("boss")
    assert client.get("/api/hmc/consoles").status_code == 200      # 建表
    data = {"partial": [f"p740：vfc（{RAW}）"], "systems": [{"name": "p740", "missing": {"vfc": RAW}}]}
    env.conn.execute("INSERT INTO hmc_console (ip, data_json, collected_at) VALUES ('10.99.2.22', ?, "
                     "'2026-01-01 00:00:00')", (json.dumps(data, ensure_ascii=False),))
    env.conn.commit()
    low, _ = _both(env, "/api/hmc/consoles/10.99.2.22")
    assert low["data"]["partial"] == [NOTICE] and low["data"]["systems"][0]["missing"] == {"vfc": NOTICE}
    assert low["data"]["systems"][0]["name"] == "p740"


def test_收集帳號換名下鑽_組在句子裡的原文也換掉(env, monkeypatch):  # noqa: F811
    items = [{"ip": "10.99.2.1", "new_err": RAW, "old_err": None, "why": f"新帳號連不上：{RAW}；舊帳號可用"}]
    _fixed(monkeypatch, collect_account_migration, "detail", items)
    before = copy.deepcopy(items)
    client = env.client("alice")
    low = client.get("/api/collect-account/migration/detail").json()["items"][0]
    assert low["why"] == f"新帳號連不上：{NOTICE}；舊帳號可用" and low["new_err"] == NOTICE and low["old_err"] is None
    assert items == before
    assert env.client("boss").get("/api/collect-account/migration/detail").json()["items"] == before


def test_掃描診斷_依據句子裡的原文也換掉(env, monkeypatch):  # noqa: F811
    run = {"status": "failed", "error": RAW}
    _fixed(monkeypatch, scan_diagnosis, "diagnose", {
        "schedule": {"latest_run": run, "recent_runs": [run]},
        "causes": [{"code": "scan_failed", "evidence": f"昨晚掃描 failed：{RAW}"}]})
    low, _ = _both(env, "/api/scan/diagnosis")
    assert low["causes"][0]["evidence"] == f"昨晚掃描 failed：{NOTICE}"
    assert low["schedule"]["latest_run"]["error"] == NOTICE


def test_掃描診斷做不出來時的例外原文(env, monkeypatch):  # noqa: F811
    out = scan_diagnosis._unavailable(scan_diagnosis._now(), f"資料庫讀取失敗：{RAW}")
    _fixed(monkeypatch, scan_diagnosis, "diagnose", out)
    low, _ = _both(env, "/api/scan/diagnosis")
    assert low["causes"][0]["evidence"] == NOTICE


def test_納管後收集的進度與佇列(env, monkeypatch):  # noqa: F811
    prog = {"done": [{"job": "spec", "message": RAW}], "error": RAW, "message": RAW}
    monkeypatch.setattr(post_onboard, "running_for", lambda s: True)
    _fixed(monkeypatch, post_onboard, "progress_for", prog)
    _fixed(monkeypatch, collect_log, "latest_for",
           {"message": RAW, "detail": {"results": [{"job": "spec", "ok": False, "message": RAW}]}})
    low, _ = _both(env, "/api/onboard/post-collect/A-1")
    assert {low["progress"]["error"], low["progress"]["message"], low["progress"]["done"][0]["message"],
            low["last"]["message"], low["results"][0]["message"]} == {NOTICE}
    assert low["results"][0]["job"] == "spec" and prog["done"][0]["message"] == RAW

    queue = {"items": [], "error": RAW, "current_progress": {"done": [{"message": RAW}]}}
    monkeypatch.setattr(post_onboard, "queue_status", lambda: copy.deepcopy(queue))
    low, _ = _both(env, "/api/onboard/post-collect-queue")
    assert low["error"] == NOTICE and low["current_progress"]["done"][0]["message"] == NOTICE


def test_最後一次納管嘗試_含POST批次查詢(env, monkeypatch):  # noqa: F811
    data = _fixed(monkeypatch, onboard_failures, "last_attempts",
                  {"10.99.2.1": {"ok": False, "fail": {"short": "帳密錯誤", "message": RAW}}})
    for url, method, kw in (("/api/onboard/audit/latest-by-ip?ips=10.99.2.1", "get", {}),
                            ("/api/onboard/audit/latest-by-ip", "post", {"json": {"ips": ["10.99.2.1"]}})):
        for who in ("vera", "alice"):
            low, _ = _both(env, url, who=who, method=method, **kw)
            assert low["10.99.2.1"]["fail"] == {"short": "帳密錯誤", "message": NOTICE}
    assert data["10.99.2.1"]["fail"]["message"] == RAW


def test_納管失敗清單與漏斗(env, monkeypatch):  # noqa: F811
    _fixed(monkeypatch, onboard_failures, "current_failures", [{"ip": "10.99.2.1", "message": RAW}])
    _fixed(monkeypatch, onboard_failures, "summary", {})
    low, _ = _both(env, "/api/onboard/failures")
    assert low["items"][0] == {"ip": "10.99.2.1", "message": NOTICE}
    monkeypatch.setattr(pipeline, "summarize", lambda conn: {"items": [{"error": RAW}], "stages": [], "total": 0})
    import number_proof

    _fixed(monkeypatch, number_proof, "key_numbers", [])
    low, _ = _both(env, "/api/pipeline")
    assert low["items"][0]["error"] == NOTICE


def test_主機清單明細與主機履歷(env):  # noqa: F811
    env.conn.execute("UPDATE hardware SET collect_error = ? WHERE asset_serial = 'A-1'", (RAW,))
    env.conn.execute(
        "INSERT INTO collect_ssh_trace (asset_serial, connected, transport_error, samples, collected_at) "
        "VALUES ('A-1', 0, ?, ?, '2026-01-01 00:00:00')",
        (RAW, json.dumps([{"cmd": "uname -a", "exit_code": 255, "out_head": RAW, "stderr": RAW, "out_len": 0}])))
    env.conn.commit()
    low, _ = _both(env, "/api/assets")
    row = next(r for r in low if r["asset_serial"] == "A-1")
    assert row["collect_error"] == NOTICE

    low, _ = _both(env, "/api/assets/A-1")
    trace = low["collect_trace"]
    assert low["hardware"]["collect_error"] == NOTICE and trace["transport_error"] == NOTICE
    sample = trace["samples"][0]
    assert sample["cmd"] == "uname -a" and sample["exit_code"] == 255 and sample["stderr"] == NOTICE
    low, _ = _both(env, "/api/manage-state")
    low, _ = _both(env, "/api/assets/manual/field-options")
    assert set(low["collect_error"]) <= {NOTICE, "已取消納管（詳情僅管理員可看）"}
    low, _ = _both(env, "/api/v2/machine/section?key=demo-h1&name=cia")
    assert any(r["field"] == "collect_error" and r["value"] == NOTICE for r in low["rows"])


def test_取消納管仍認得出來(env):  # noqa: F811
    rows = env.client("vera").get("/api/assets").json()
    assert "取消納管" in next(r for r in rows if r["asset_serial"] == "A-2")["collect_error"]


def test_共用函式_不改原物件_空值不動():
    src = {"a": {"message": RAW, "n": 1, "empty": "", "none": None}, "rows": [{"message": RAW}]}
    before = copy.deepcopy(src)
    out = raw_mask.hide(src, "a.*", "rows.message", "nothing.here")
    assert src == before
    assert out["a"] == {"message": NOTICE, "n": 1, "empty": "", "none": None} and out["rows"] == [{"message": NOTICE}]
    assert raw_mask.hide_value(f"取消納管 {RAW}") == "已取消納管（詳情僅管理員可看）"
    assert "fakeacct" not in raw_mask.NOTICE and "10." not in raw_mask.NOTICE


# ===== W-B11F：每週收集狀態、WhatsUp 上次輪循直連 =====
STALL = "可能已中斷（超過 60 分鐘沒有動靜）：停在第 2/3 批（已寫入 16/40 台），最後動靜 2027-01-01 10:00:00"


def test_每週收集設定_例外原文只給管理員(env, monkeypatch):  # noqa: F811
    import dispatch_weekly

    why = f"這週每週收集開跑後沒有跑完（failed：{RAW}）"
    blocker = {"kind": "error", "text": f"預檢出錯（{RAW}）"}
    data = _fixed(monkeypatch, dispatch_weekly, "status", {
        "last_run": {"status": "failed", "error": RAW}, "auto": {"count": 0, "error": RAW},
        "last_refusal": {"at": "2027-01-01 10:00:00", "kind": "failed", "reason": why, "blockers": None},
        "pre_check": {"ok": False, "blockers": [blocker]},
        "todo": [{"kind": "error", "text": blocker["text"], "action": "settings"},
                 {"kind": "last_refused", "text": f"上次沒跑（2027-01-01 10:00:00）：{why}", "action": "log"}]})
    before = copy.deepcopy(data)
    low, _ = _both(env, "/api/collect/dispatch/weekly")
    assert low["last_run"]["error"] == low["last_refusal"]["reason"] == low["auto"]["error"] == NOTICE
    assert low["pre_check"]["blockers"][0]["text"] == low["todo"][0]["text"] == NOTICE
    assert low["todo"][1]["text"] == f"上次沒跑（2027-01-01 10:00:00）：{NOTICE}"
    assert data == before


def test_每週收集設定_系統組的中斷句兩者都看得到(env, monkeypatch):  # noqa: F811
    import dispatch_weekly

    why = f"這週每週收集開跑後沒有跑完（interrupted：{STALL}）"
    _fixed(monkeypatch, dispatch_weekly, "status", {
        "last_run": {"status": "interrupted", "error": STALL},
        "last_refusal": {"at": "2027-01-01 11:00:00", "kind": "failed", "reason": why, "blockers": None},
        "todo": [{"kind": "last_refused", "text": f"上次沒跑（2027-01-01 11:00:00）：{why}", "action": "log"}]})
    for who in ("vera", "alice", "boss"):
        body = env.client(who).get("/api/collect/dispatch/weekly").json()
        assert body["last_run"]["error"] == STALL and body["last_refusal"]["reason"] == why
        assert why in body["todo"][0]["text"]


def test_系統句只認整句():
    assert raw_mask.hide_value(STALL) == STALL
    assert raw_mask.hide_value(f"{STALL} {RAW}") == NOTICE
    assert raw_mask.hide_value("可能已中斷：" + RAW) == NOTICE


def test_最近一輪進度_中斷句看得到(env):  # noqa: F811
    env.conn.execute("INSERT INTO collect_dispatch_run (trigger, status, error, started_at) "
                     "VALUES ('weekly', 'interrupted', ?, '2027-01-01 09:00:00')", (STALL,))
    env.conn.commit()
    assert env.client("vera").get("/api/collect/dispatch/progress").json()["run"]["error"] == STALL


def test_上次輪循直連_例外原文只給管理員(env, monkeypatch):  # noqa: F811
    import wug_lastpoll_direct as wd

    data = _fixed(monkeypatch, wd, "last_status", {"status": "failed", "message": RAW, "problems": [RAW]})
    low, _ = _both(env, "/api/daily-check/lastpoll")
    assert low["direct"]["message"] == NOTICE and low["direct"]["problems"] == [NOTICE]
    assert data["message"] == RAW
    _fixed(monkeypatch, wd, "last_status", {"status": "interrupted", "message": "上次執行沒有結束（服務重啟？）"})
    for who in ("vera", "boss"):
        body = env.client(who).get("/api/daily-check/lastpoll").json()
        assert body["direct"]["message"] == "上次執行沒有結束（服務重啟？）"


# ===== W4：已結案的拒跑紀錄（last_refusal_resolved）一樣只給管理員原文 =====
def test_每週收集設定_已結案拒跑紀錄的原文只給管理員(env, monkeypatch):  # noqa: F811
    import dispatch_weekly

    why = f"這週每週收集開跑後沒有跑完（failed：{RAW}）"
    data = _fixed(monkeypatch, dispatch_weekly, "status", {
        "last_refusal_resolved": {"at": "2027-01-01 10:00:00", "kind": "failed", "reason": why, "resolved_at": "x",
                                  "blockers": [{"kind": "error", "text": f"預檢出錯（{RAW}）"}]}})
    before = copy.deepcopy(data)
    low, _ = _both(env, "/api/collect/dispatch/weekly")
    got = low["last_refusal_resolved"]
    assert got["reason"] == got["blockers"][0]["text"] == NOTICE and got["at"] == "2027-01-01 10:00:00"
    assert data == before
