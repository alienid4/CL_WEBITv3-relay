"""U109：6.1 納管作業進頁要快（待納管那支算快）＋ U108 補一處文字。

使用者（2026-12-16，公司正式機 2.120.0）：「點 6.1 都會卡一下」。量測（PC、合成資料、公司規模）找到的重複計算：
  1. 同一次讀取把整批位址的作業系統大類算兩遍（collect_dispatch._latest_run_impl 重判一次、_attach_os_class 又一次）
  2. 業務系統對照表（host_biz.index）同一個請求算兩遍（U108 設備證據一次、待納管業務系統欄一次）
  3. 實測 OS 逐台迴圈裡每台都讀一次「RVTools 可不可以校正」設定檔
  4. 作業系統大類每列重比對規則（同一組輸入一定判出同一類）
這裡驗：拿掉重複後結果不變、跨請求快取遇到資料變動（新收集結果、登記變動、人工搬移、納管成功）一律回新資料、
頁籤數字＝列數、畫面用到的欄位都還在；E：作業系統登記成伺服器、業務系統卻全是設備類的列，原因欄句尾補一段提醒。
全部用 10.99.x 與虛構名稱；不連任何主機（只讀既有收集結果）。
"""
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import collected_os  # noqa: E402
import db  # noqa: E402
import fleet_cache  # noqa: E402
import host_biz  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import os_class  # noqa: E402
import os_override  # noqa: E402
import pipeline  # noqa: E402
import v2_onboard  # noqa: E402

# W-U108-F1：已納管的位址不套設備證據（_ssh_onboarded 判）。conftest 預設把這道閘門打開＝每台都當已納管，
# 這裡的假主機都沒有納管紀錄、驗的又是「沒納管的設備」，所以用真的閘門（同 test_u108_device_not_ssh_pending）
REAL_SSH_GATE = True

OLD_NEXT = cd.GATED_NEXT_ONBOARD
OLD_MSG = f"{cd.GATED_HEAD}webit3scan 試登入（避免在對方主機留下登入失敗紀錄）。{OLD_NEXT}"
RUN_AT = "2026-12-16 01:00:00"


@pytest.fixture
def dbp(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBIT3_FLEET_CACHE", "1")
    fleet_cache.clear()
    collected_os._CACHE.clear()
    p = tmp_path / "u109.db"
    db.init_db(p)
    c = db.get_connection(p)
    for api, name in (("Z-STO", "儲存設備"), ("Z-NET", "網路設備"), ("Z-APP", "示範交易系統")):
        c.execute("INSERT INTO business_system (api_id, name) VALUES (?, ?)", (api, name))
    c.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, target_count, status, started_at, finished_at, "
              "heartbeat_at) VALUES ('manual', 'tester', 0, 'ok', ?, ?, ?)", (RUN_AT, RUN_AT, RUN_AT))
    c.commit()
    c.close()
    yield p
    fleet_cache.clear()
    collected_os._CACHE.clear()


def _conn(p):
    return db.get_connection(p)


def _seed(p, ip, serial, *, os="Red Hat Enterprise Linux 8", api="Z-APP", host=None, result=True,
          status=cd.STATUS_NEEDS_CREDENTIAL, route=cd.ROUTE_SSH, message=OLD_MSG):
    c = _conn(p)
    db.insert_hardware(c, asset_serial=serial, ip=ip, hostname=host or f"demo-{serial.lower()}", os=os, api_id=api,
                       environment="正式", asset_status="使用中")
    if result:
        run = c.execute("SELECT MAX(id) FROM collect_dispatch_run").fetchone()[0]
        c.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, asset_serial, hostname, "
                  "registered, message, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (run, ip, 1, "22", route, status, serial, host or f"demo-{serial.lower()}", 1, message, RUN_AT))
        c.commit()
    c.close()


def _settle():
    """寫完等一下：fleet_cache 不存「WAL 0.2 秒內剛被寫過」的結果（寫入進行中的保險）。"""
    time.sleep(fleet_cache.RECENT_WRITE_S + 0.1)


def _pending(p):
    """跟正式端點同一個進入點（routers.v2.v2_onboard_pending：請求範圍＋待納管計算），每次一條新連線＝一個新請求。"""
    import routers.v2 as v2r
    c = _conn(p)
    try:
        return v2r.v2_onboard_pending(session=None, conn=c)
    finally:
        c.close()


def _ips(res, tab=None):
    # 沒指定頁簽＝待納管（可處理三條路 SSH／WinRM／Push Agent）。U113 起回應也帶大型主機／儲存／網路另外三份清單，
    # 「待納管」的意思不變，所以只認 actionable_tabs（不是放寬成全部列）
    return sorted(r["ip"] for r in res["results"]
                  if (r["tab"] in res["actionable_tabs"] if tab is None else r["tab"] == tab))


def _warm(p):
    """先算一次、再確認第二次是跨請求快取命中——證明後面「資料變了就回新的」驗的真的是快取失效，不是本來就沒快取。"""
    _settle()
    _pending(p)         # 第一次讀會順手建幾張還沒有的輔助表（讀取路徑的 CREATE TABLE IF NOT EXISTS）＝檔案變了，不算
    _settle()
    first = _pending(p)
    h0 = fleet_cache.STATS["hit"]
    second = _pending(p)
    assert fleet_cache.STATS["hit"] > h0, "第二次應該命中跨請求快取"
    assert second == first
    return first


# ---------- B：快取失效綁資料變動 ----------

def test_快取_新收集結果進來_待納管立刻跟著變(dbp):
    _seed(dbp, "10.99.80.1", "C-1")
    before = _warm(dbp)
    assert _ips(before) == ["10.99.80.1"]
    _seed(dbp, "10.99.80.2", "C-2")                     # 新一筆收集結果
    after = _pending(dbp)
    assert _ips(after) == ["10.99.80.1", "10.99.80.2"]
    assert after["counts"]["pending"] == 2


def test_快取_資產登記改了_待納管立刻跟著變(dbp):
    _seed(dbp, "10.99.80.3", "R-1", api="Z-APP")
    before = _warm(dbp)
    assert before["results"][0]["biz"] == "示範交易系統"
    c = _conn(dbp)
    c.execute("UPDATE hardware SET api_id = 'Z-NET', os = NULL WHERE asset_serial = 'R-1'")   # 登記改成網路設備
    c.commit()
    c.close()
    after = _pending(dbp)
    assert _ips(after) == []                            # 歸網路設備頁簽、不再列在待納管
    d = cd.latest_run(_conn(dbp))
    assert {r["ip"]: r["tab"] for r in d["results"]}["10.99.80.3"] == cd.TAB_NETWORK


def test_快取_人工搬移分類_待納管立刻跟著變(dbp):
    _seed(dbp, "10.99.80.4", "M-1", host="demo-m1")
    before = _warm(dbp)
    assert _ips(before, cd.TAB_SSH) == ["10.99.80.4"]
    c = _conn(dbp)
    os_override.set_override(c, "demo-m1", "10.99.80.4", "M-1", pipeline.OS_STORAGE, None, "U109 測試", "tester")
    c.close()
    after = _pending(dbp)
    assert _ips(after) == []


def test_快取_納管成功一台_立刻從待納管消失(dbp):
    _seed(dbp, "10.99.80.5", "O-1")
    _seed(dbp, "10.99.80.6", "O-2")
    before = _warm(dbp)
    assert _ips(before) == ["10.99.80.5", "10.99.80.6"]
    c = _conn(dbp)
    c.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) "
              "VALUES ('10.99.80.5', 'linux', 'manual', 1, 'verify', 'ok', '2026-12-16 09:00:00')")
    c.commit()
    c.close()
    after = _pending(dbp)
    assert _ips(after) == ["10.99.80.6"]
    assert after["counts"]["pending"] == 1


# ---------- B：同一次請求不重複算 ----------

def test_同一次請求_業務系統對照表與作業系統大類各只算一次(dbp, monkeypatch):
    _seed(dbp, "10.99.81.1", "D-1", api="Z-STO", os=None)       # 會觸發 U108 設備證據（要讀業務系統對照表）
    _seed(dbp, "10.99.81.2", "D-2")
    _settle()
    n = {"biz": 0, "cls": 0}
    real_index, real_cls = host_biz.index, cd.os_class_by_ip

    def _index(conn):
        n["biz"] += 1
        return real_index(conn)

    def _cls(conn, ips):
        n["cls"] += 1
        return real_cls(conn, ips)
    monkeypatch.setattr(host_biz, "index", _index)
    monkeypatch.setattr(cd, "os_class_by_ip", _cls)
    fleet_cache.clear()
    res = _pending(dbp)                                 # 冷：收集結果、設備證據、待納管業務系統欄全部現算
    assert n == {"biz": 1, "cls": 1}
    assert {r["ip"]: r["tab"] for r in cd.latest_run(_conn(dbp))["results"]}["10.99.81.1"] == cd.TAB_STORAGE
    assert _ips(res) == ["10.99.81.2"]


def test_沒有請求範圍時照舊現算_不把對照表留給別人(dbp):
    _seed(dbp, "10.99.81.3", "D-3")
    c = _conn(dbp)
    a = host_biz.scoped_index(c)
    b = host_biz.scoped_index(c)
    assert a == b and a is not b                       # 範圍外每次現算（不跨請求共用同一個物件）
    with fleet_cache.request_scope(c):
        x = host_biz.scoped_index(c)
        assert host_biz.scoped_index(c) is x            # 範圍內同一個
    c.close()


def test_實測OS_RVTools開關整次計算只讀一次(dbp, monkeypatch):
    for i in range(5):
        _seed(dbp, f"10.99.82.{i + 1}", f"V-{i}", result=False)
    n = {"k": 0}

    def _flag():
        n["k"] += 1
        return True
    monkeypatch.setattr(collected_os, "_rvtools_can_correct_os", _flag)
    monkeypatch.setattr(fleet_cache, "enabled", lambda: False)
    collected_os._CACHE.clear()
    collected_os._measured_map(_conn(dbp))
    assert n["k"] == 1


# ---------- B：作業系統大類的備忘 ----------

def test_大類備忘_結果跟逐筆現算完全一樣():
    cfg = os_class.load_rules()
    samples = [("Red Hat Enterprise Linux 8", None, None, None, None), ("Windows Server 2019", "PowerEdge R740", None, None, None),
               (None, "ProLiant DL380", "H2-第二類系統設備", "示範用途", None), ("", None, None, None, "linux"),
               ("AIX 7.2", None, None, None, None), (None, None, None, None, None), ("儲存設備", None, None, None, None)]
    for s in samples * 3:
        assert os_class.classify(*s) == os_class.classify_with(cfg, os_class._COMPILED, *s)


def test_大類備忘_型別不同不共用一格_規則換了就重算(monkeypatch):
    cfg = {"rules": [{"class": "甲", "field": "os", "contains": ["true"]}], "unknown_values": [],
           "fallback_known": "乙", "fallback_empty": "丙"}
    monkeypatch.setattr(os_class, "load_rules", lambda: cfg)
    monkeypatch.setattr(os_class, "_COMPILED", os_class.compile_rules(cfg))
    assert os_class.classify(os=True) == "甲"           # "true"
    assert os_class.classify(os=1) == "乙"              # "1"：跟 True 雜湊相等，但不可拿到「甲」
    cfg2 = {**cfg, "rules": [{"class": "丁", "field": "os", "contains": ["true"]}]}
    monkeypatch.setattr(os_class, "load_rules", lambda: cfg2)
    monkeypatch.setattr(os_class, "_COMPILED", os_class.compile_rules(cfg2))
    assert os_class.classify(os=True) == "丁"           # 規則物件換了：不可回舊結果


# ---------- B：數字與列同一份計算、畫面欄位都在 ----------

def test_頁籤數字等於各頁籤列數(dbp):
    _seed(dbp, "10.99.83.1", "T-1")
    _seed(dbp, "10.99.83.2", "T-2", os="Windows Server 2019", route=cd.ROUTE_WINRM, status="win_pending",
          message="Windows 還沒納管")
    _seed(dbp, "10.99.83.3", "T-3")
    _seed(dbp, "10.99.83.9", "T-9", status="collected", message="以 webit3scan 連得上")   # 已收到的不算待納管（同一頁簽）
    res = _pending(dbp)
    for t, n in res["counts"]["by_tab"].items():
        assert n == sum(1 for r in res["results"] if r["tab"] == t), t
    assert res["counts"]["pending"] == sum(res["counts"]["by_tab"][t] for t in res["actionable_tabs"])
    assert res["counts"]["pending"] == 3


#: 6.1 待納管畫面（pages/v2/onboard.vue）用到的列欄位：表格、篩選、勾選判斷（canProbe）、Windows 納管、匯出
SCREEN_FIELDS = {"ip", "hostname", "asset_name", "asset_serial", "tab", "status", "collected_at", "open_ports", "message",
                 "route", "guide", "mainframe_onboardable", "win"}
SCREEN_ADDED = {"alive", "environment", "room", "biz", "biz_level", "biz_systems"}


def test_畫面用到的欄位都還在(dbp):
    assert SCREEN_FIELDS <= set(v2_onboard.PENDING_FIELDS)
    _seed(dbp, "10.99.83.4", "F-1")
    row = _pending(dbp)["results"][0]
    assert SCREEN_ADDED <= set(row)
    assert {"ip", "hostname", "asset_serial", "tab", "status", "message", "route"} <= set(row)


# ---------- E：伺服器登記、業務系統全是設備類 → 句尾補一段（U108 補一處） ----------

def _msg(p, ip):
    d = cd.latest_run(_conn(p))
    r = {x["ip"]: x for x in d["results"]}[ip]
    return r


def test_E_伺服器登記_業務系統全是儲存設備_句尾補提醒_頁簽狀態不變(dbp):
    _seed(dbp, "10.99.84.1", "E-1", api="Z-STO")
    r = _msg(dbp, "10.99.84.1")
    assert r["tab"] == cd.TAB_SSH and r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert r["message"].endswith(f"{OLD_NEXT}。業務系統為「儲存設備」——若這台是設備，請用「搬移分類」歸到對的類別")
    assert _ips(_pending(dbp), cd.TAB_SSH) == ["10.99.84.1"]


def test_E_業務系統混著一般系統_不補(dbp):
    _seed(dbp, "10.99.84.2", "E-2", api="Z-STO", host="demo-e2")
    c = _conn(dbp)
    db.insert_hardware(c, asset_serial="E-2b", ip="10.99.84.2", hostname="demo-e2", os="Red Hat Enterprise Linux 8",
                       api_id="Z-APP", environment="正式", asset_status="使用中")
    c.close()
    assert _msg(dbp, "10.99.84.2")["message"] == OLD_MSG


def test_E_人工搬移過的不補(dbp):
    _seed(dbp, "10.99.84.3", "E-3", api="Z-STO", host="demo-e3")
    c = _conn(dbp)
    os_override.set_override(c, "demo-e3", "10.99.84.3", "E-3", pipeline.OS_LINUX, None, "人判斷過", "tester")
    c.close()
    assert "業務系統為" not in _msg(dbp, "10.99.84.3")["message"]


def test_E_存下來時帶提醒_業務系統後來改了_依現在重講(dbp):
    stale = OLD_MSG + "。業務系統為「網路設備」" + cd.GATED_BIZ_HINT_TAIL
    _seed(dbp, "10.99.84.4", "E-4", api="Z-APP", message=stale)
    assert _msg(dbp, "10.99.84.4")["message"] == OLD_MSG
    c = _conn(dbp)
    c.execute("UPDATE hardware SET api_id = 'Z-STO' WHERE asset_serial = 'E-4'")
    c.commit()
    c.close()
    assert _msg(dbp, "10.99.84.4")["message"].endswith("。業務系統為「儲存設備」" + cd.GATED_BIZ_HINT_TAIL)


def test_E_新收集時講的話也一樣(dbp):
    _seed(dbp, "10.99.84.5", "E-5", api="Z-STO", result=False)
    c = _conn(dbp)
    asset = {"ip": "10.99.84.5", "os": "Red Hat Enterprise Linux 8"}
    with oe.use_device_biz(c):
        assert cd._gated_next_step(asset, False, "10.99.84.5").endswith(cd.GATED_BIZ_HINT_TAIL)
        assert cd._gated_next_step(asset, True, "10.99.84.5") == OLD_NEXT
    assert cd._gated_next_step(asset, False, "10.99.84.5") == OLD_NEXT    # 範圍外（沒有對照表）不補
    c.close()


def test_E_不是這個格式的訊息原樣回傳():
    for m in (None, "", "納管失敗（密碼）：x", OLD_MSG + "。其他尾巴", cd.GATED_HEAD + "x。" + cd.GATED_NEXT_UNKNOWN):
        assert cd.regate_message(m, {"os": "Red Hat Enterprise Linux 8"}) == m
