"""U139（2026-12-20）6.2 設備收集：沒在用的設備分三層（後端）。⚠ 危險區 D3＋D4。

不對任何真實主機連線：全程只讀寫假庫；連線函式一律換成「被呼叫就失敗」。位址只用 10.99.x。

釘住：
  (A) device_reach 的 alive_at：逾時不清、refused／進到登入層才算、遷移可重跑
  (B) 設備證據進 existence：30 天內、只對資產庫已有的現役機器、不生新機器、不算已納管；開關關＝輸出與改前逐欄相同
  (C) 三層分類每一條規則
  (D) 帳：改前列數＝現役 N＋退役 X＋合併重複 Y－新納入 Z；頁首每個數字＝同一支 list_for 的筆數
  (E) 開關關＝四個清單端點與改前相同；測連線白名單；人工確認；兩個開關端點；快取
"""
import importlib.util
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import device_proof  # noqa: E402
import device_reach  # noqa: E402
import device_scope  # noqa: E402
import existence  # noqa: E402
import fleet_cache  # noqa: E402
import scan_scope  # noqa: E402


def ago(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture(autouse=True)
def _no_real_connect(monkeypatch):
    """這個檔的所有測試都不可以對任何主機發連線。"""
    def boom(*a, **k):
        raise AssertionError("測試不可以真的連線")
    monkeypatch.setattr(device_reach, "tcp_check", boom)
    monkeypatch.setattr(device_reach, "check_many", boom)
    monkeypatch.setattr(device_reach.socket, "create_connection", boom)


def _hw(c, serial, host, ip, model="Brocade G620", **kw):
    return db.insert_hardware(c, asset_serial=serial, hostname=host, ip=ip, device_model=model, **kw)


def seed_san(c):
    """SAN 一組：每條分層規則各一台，另有退役、合併重複、多位址、收過未登記。"""
    _hw(c, "CIA-S1", "san-a", "10.99.5.1")                      # 收集成功 2 天前 → device → 在用
    _hw(c, "CIA-S1b", "san-a", "10.99.5.1")                     # 同主機名同位址 → 合併重複
    _hw(c, "CIA-S2", "san-b", "10.99.5.2")                      # 只有 CIA；網段 5.0/24 掃過、別台活著 → 疑似沒在用
    _hw(c, "CIA-S3", "san-c", "10.99.6.3")                      # 只有 CIA；網段沒掃 → 待確認
    _hw(c, "CIA-S4", "san-d", "10.99.7.4")                      # 只有 CIA；網段掃過但整段沒別台活著 → 待確認
    _hw(c, "CIA-S5", "san-e", "10.99.5.5", asset_status="報廢")  # 退役
    _hw(c, "CIA-S7", "san-f", "10.99.5.7,10.99.5.8")            # 多位址；第二個位址收集成功 → 在用（舊清單對不上）
    _hw(c, "DYN-S9", "san-g", "10.99.5.9")                      # 沒有 CIA、DY 40 天前 → none → 疑似沒在用
    _hw(c, "CIA-S10", "san-h", "10.99.5.10,10.99.6.10")         # 兩個位址：一個網段掃過有別台、一個沒掃 → 待確認（每一個位址）
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.1','sw1',?)", (ago(2),))
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.8','sw7',?)", (ago(3),))
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.9.9','swz',?)", (ago(3),))   # 沒登記
    hid = c.execute("SELECT id FROM hardware WHERE asset_serial='DYN-S9'").fetchone()[0]
    c.execute("INSERT INTO source_record (source, source_key, payload, collected_at, resolved_status, resolved_hardware_id) "
              "VALUES ('dynassets','k9','{}',?, 'new', ?)", (ago(40), hid))
    # 另一台（非 SAN）DY 1 天前＝DY 最新一次匯入在這時候；SAN S9 那筆 40 天前就不在最新一次裡
    oid = db.insert_hardware(c, asset_serial="DYN-OTHER", hostname="other-srv", ip="10.99.20.1")
    c.execute("INSERT INTO source_record (source, source_key, payload, collected_at, resolved_status, resolved_hardware_id) "
              "VALUES ('dynassets','k99','{}',?, 'new', ?)", (ago(1), oid))
    scan_scope._ensure(c)
    t = ago(1)
    for cidr in ("10.99.5.0/24", "10.99.7.0/24"):
        c.execute("INSERT INTO scan_coverage (scan_time,cidr,source,ok,created_at) VALUES (?,?,?,1,?)", (t, cidr, "x", t))
    c.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) VALUES (?, '10.99.5.50', 'other-host', 1)", (t,))
    c.commit()


@pytest.fixture()
def dbp(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    seed_san(c)
    c.close()
    return p


@pytest.fixture()
def conn(dbp):
    c = db.get_connection(dbp)
    yield c
    c.close()


def _by_ip(model, ip):
    return next(g for g in model["groups"] if ip in g["ips"])


def _set(c, key, val):
    db.set_setting(c, key, val)


def _switches_off(c):
    """U204（2026-12-30）起兩個開關沒設定值＝開；驗「關掉時跟改前相同」的測試要明確設成關。"""
    _set(c, "device_scope_layers", "0")
    _set(c, "existence_device_evidence", "0")


# ============================================================ (A) device_reach alive_at
def test_A1_測連線ok與refused算有回應_逾時不通不算(conn):
    rows = [{"ip": "10.99.1.1", "status": "ok", "port": 22, "elapsed_s": 0, "at": ago(1)},
            {"ip": "10.99.1.2", "status": "refused", "port": 22, "elapsed_s": 0, "at": ago(1)},
            {"ip": "10.99.1.3", "status": "timeout", "port": 22, "elapsed_s": 10, "at": ago(1)},
            {"ip": "10.99.1.4", "status": "unreach", "port": 22, "elapsed_s": 0, "at": ago(1)},
            {"ip": "10.99.1.5", "status": "dns", "port": 22, "elapsed_s": 0, "at": ago(1)},
            {"ip": "10.99.1.6", "status": "other", "port": 22, "elapsed_s": 0, "at": ago(1)}]
    device_reach.save_results(conn, "san", rows, "t")
    got = {r["ip"]: r["alive_at"] for r in conn.execute("SELECT ip, alive_at FROM device_reach WHERE kind='san'")}
    assert got["10.99.1.1"] and got["10.99.1.2"]
    assert not any(got[f"10.99.1.{i}"] for i in (3, 4, 5, 6))


def test_A2_一次逾時不抹掉時效內的證據(conn):
    t0 = ago(2)
    device_reach.save_results(conn, "san", [{"ip": "10.99.1.1", "status": "ok", "port": 22, "elapsed_s": 0, "at": t0}], "t")
    device_reach.save_results(conn, "san", [{"ip": "10.99.1.1", "status": "timeout", "port": 22, "elapsed_s": 10, "at": ago(0)}], "t")
    r = conn.execute("SELECT reach_status, alive_at, alive_src FROM device_reach WHERE ip='10.99.1.1'").fetchone()
    assert r["reach_status"] == "timeout"                       # 最新狀態照實寫
    assert r["alive_at"] == t0 and r["alive_src"] == "reach"    # 但最後一次有回應的時間還在


@pytest.mark.parametrize("kind,alive", [("ok", True), ("auth", True), ("hostkey", True), ("cipher", True), ("cmd_timeout", True),
                                        ("other", False), ("timeout", False), ("unreach", False), ("dns", False)])
def test_A3_SAN_HMC收集嘗試進到登入或金鑰層才算(conn, kind, alive):
    msg = {"ok": "ok", "auth": "Permission denied", "hostkey": "Host key verification failed", "cipher": "主機金鑰類型談不攏",
           "cmd_timeout": "收集逾時", "other": "SSH 連線中斷", "timeout": "Connection timed out",
           "unreach": "No route to host", "dns": "Could not resolve hostname"}[kind]
    device_reach.record_attempt(conn, "hmc", "10.99.2.1", kind == "ok", msg, "t")
    r = conn.execute("SELECT attempt_kind, alive_at FROM device_reach WHERE ip='10.99.2.1'").fetchone()
    assert r["attempt_kind"] == kind
    assert bool(r["alive_at"]) is alive


def test_A4_Flash與VIOS失敗紀錄_進到登入層記下_connect不算(conn):
    import flash_collector
    import vios_collector

    flash_collector.ensure(conn)
    vios_collector.ensure_columns(conn)
    flash_collector.record_failure(conn, "10.99.3.1", "auth", "認證失敗", "t")
    flash_collector.record_failure(conn, "10.99.3.2", "connect", "連不上", "t")
    vios_collector.record_failure(conn, "10.99.3.3", "notvios", "找不到指令", "t")
    vios_collector.record_failure(conn, "10.99.3.4", "paused", "進盤中", "t")
    got = {r["ip"]: r["alive_at"] for r in conn.execute("SELECT ip, alive_at FROM device_reach")}
    assert got.get("10.99.3.1") and got.get("10.99.3.3")
    assert not got.get("10.99.3.2") and not got.get("10.99.3.4")
    # 後來連不上，不抹掉
    flash_collector.record_failure(conn, "10.99.3.1", "connect", "連不上", "t")
    assert conn.execute("SELECT alive_at FROM device_reach WHERE ip='10.99.3.1'").fetchone()[0] == got["10.99.3.1"]


def test_A5_遷移可重跑_舊庫補欄回填_資料不變(tmp_path):
    p = tmp_path / "old.db"
    db.init_db(p)
    c = db.get_connection(p)
    # 做成舊庫：沒有 alive 欄
    c.execute("DROP TABLE device_reach")
    c.execute("CREATE TABLE device_reach (kind TEXT NOT NULL, ip TEXT NOT NULL, reach_status TEXT, reach_port INTEGER, "
              "reach_elapsed_s REAL, reach_detail TEXT, reach_at TEXT, reach_by TEXT, attempt_at TEXT, attempt_kind TEXT, "
              "attempt_message TEXT, attempt_by TEXT, PRIMARY KEY (kind, ip))")
    t_ok, t_att = ago(5), ago(4)
    c.execute("INSERT INTO device_reach (kind, ip, reach_status, reach_at) VALUES ('san','10.99.1.1','ok',?)", (t_ok,))
    c.execute("INSERT INTO device_reach (kind, ip, reach_status, reach_at) VALUES ('san','10.99.1.2','timeout',?)", (t_ok,))
    c.execute("INSERT INTO device_reach (kind, ip, attempt_at, attempt_kind) VALUES ('hmc','10.99.1.3',?, 'auth')", (t_att,))
    c.execute("INSERT INTO device_reach (kind, ip, attempt_at, attempt_kind) VALUES ('hmc','10.99.1.4',?, 'timeout')", (t_att,))
    c.execute("INSERT INTO flash_system (ip, last_attempt_at, last_kind) VALUES ('10.99.1.5', ?, 'auth')", (t_att,))
    c.commit()
    before = [tuple(r) for r in c.execute("SELECT kind, ip, reach_status, reach_at, attempt_at, attempt_kind FROM device_reach "
                                          "WHERE ip != '10.99.1.5' ORDER BY kind, ip")]
    c.close()
    for _ in range(2):                                           # 跑兩次都成功、結果一樣
        db.init_db(p)
        c = db.get_connection(p)
        got = {r["ip"]: (r["alive_at"], r["alive_src"]) for r in c.execute("SELECT * FROM device_reach")}
        assert got["10.99.1.1"] == (t_ok, "reach") and got["10.99.1.3"] == (t_att, "attempt")
        assert got["10.99.1.5"] == (t_att, "attempt")
        assert got["10.99.1.2"] == (None, None) and got["10.99.1.4"] == (None, None)
        after = [tuple(r) for r in c.execute("SELECT kind, ip, reach_status, reach_at, attempt_at, attempt_kind FROM device_reach "
                                             "WHERE ip != '10.99.1.5' ORDER BY kind, ip")]
        assert after == before                                   # 既有資料不變
        c.close()


# ============================================================ (B) 設備證據進 existence
def test_B1_證據只算時效內_三種來源(conn):
    c = conn
    device_reach.save_results(c, "hmc", [{"ip": "10.99.4.1", "status": "refused", "port": 22, "elapsed_s": 0, "at": ago(5)},
                                         {"ip": "10.99.4.2", "status": "ok", "port": 22, "elapsed_s": 0, "at": ago(40)}], "t")
    device_reach.record_attempt(c, "san", "10.99.4.3", False, "Permission denied", "t")
    cut = ago(30)
    ev = {(e["kind"], e["ip"]): e["src"] for e in device_proof.evidence(c, cut)}
    assert ev[("san", "10.99.5.1")] == "collect"
    assert ev[("hmc", "10.99.4.1")] == "reach"
    assert ("hmc", "10.99.4.2") not in ev                       # 40 天前＝過了時效
    assert ev[("san", "10.99.4.3")] == "attempt"


def test_B2_device級70分_排在scan後cia_only前_不是已納管(conn):
    rules = existence.load_rules()
    assert rules["device_level"]["score"] == 70 == rules["levels"]["scan"]["score"] == rules["levels"]["collect_stale"]["score"]
    assert existence.LEVEL_ORDER_DEVICE == ("onboarded", "inventory", "collect_stale", "scan", "device", "cia_only", "none")
    out = existence.compute(conn, device_evidence=True)
    m = {x["hostname"]: x for x in out["machines"] if x["hostname"]}
    assert m["san-a"]["level"] == "device" and m["san-a"]["counted"] and not m["san-a"]["onboarded"]
    assert m["san-a"]["collect"] is None                         # 不是「收集帳號連得上」
    assert "device" in m["san-a"]["evidence"] and "onboarded" not in m["san-a"]["evidence"]


def test_B3_已有其他證據的機器等級不變_只有cia_only與none會升(conn):
    off = {m["key"]: m for m in existence.compute(conn, device_evidence=False)["machines"]}
    on = {m["key"]: m for m in existence.compute(conn, device_evidence=True)["machines"]}
    assert set(off) == set(on)                                   # 不另生新機器
    for k, m in on.items():
        if m["level"] != off[k]["level"]:
            assert off[k]["level"] in ("cia_only", "none") and m["level"] == "device", k
    assert any(m["level"] == "device" for m in on.values())


def test_B4_不生新機器_收過沒登記的不進全站台數(conn):
    on = existence.compute(conn, device_evidence=True)
    assert all(m["ip"] != "10.99.9.9" for m in on["machines"])


def test_B5_時效外的收集成功不算(conn):
    conn.execute("UPDATE san_switch SET collected_at = ? WHERE ip = '10.99.5.1'", (ago(31),))
    conn.commit()
    on = {m["hostname"]: m for m in existence.compute(conn, device_evidence=True)["machines"] if m["hostname"]}
    assert on["san-a"]["level"] == "cia_only"


def test_B10_排序_scan與onboarded比device強_device不搶等級(conn):
    c = conn
    _hw(c, "CIA-S50", "san-s50", "10.99.5.80")                       # 掃描活著＋設備收集成功 → scan（不是 device）
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.80','s50',?)", (ago(1),))
    c.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) SELECT MAX(scan_time), '10.99.5.80', 'san-s50', 1 FROM scan_history")
    _hw(c, "CIA-S51", "san-s51", "10.99.5.81", collect_ok=1, collect_checked_at=ago(1))   # 已納管＋設備收集成功 → onboarded
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.81','s51',?)", (ago(1),))
    c.commit()
    m = {x["hostname"]: x for x in existence.compute(c, device_evidence=True)["machines"] if x["hostname"]}
    assert m["san-s50"]["level"] == "scan" and "device" in m["san-s50"]["evidence"]
    assert m["san-s51"]["level"] == "onboarded" and m["san-s51"]["onboarded"]


def _load_before():
    spec = importlib.util.spec_from_file_location("u139_existence_before", Path(__file__).with_name("u139_existence_before.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["u139_existence_before"] = mod
    spec.loader.exec_module(mod)
    mod.RULES_PATH = BACKEND / "existence_rules.json"
    return mod


def test_B6_開關關_全站存在性輸出與改前逐欄相同(conn):
    _switches_off(conn)
    old = _load_before()
    now = datetime.now()                                          # 兩邊用同一個時間，免得跨秒時 cutoff 差一秒而偶爾紅
    old_out = old._compute(conn, now)
    new_out = existence.compute(conn, now=now, device_evidence=False)
    new_default = existence.compute(conn)                        # 開關明確設成關（用快取、自己的時間，只比內容）
    for out in (new_out, new_default):
        assert out["machines"] == old_out["machines"]
        assert out["summary"] == old_out["summary"]
        assert list(out["summary"]["by_level"]) == list(old.LEVEL_ORDER)
        assert list(out["summary"]["level_score"]) == list(old.LEVEL_ORDER)
        assert list(out["summary"]["level_label"]) == list(old.LEVEL_ORDER)
        if out is new_out:
            assert out["cutoff_onboarded"] == old_out["cutoff_onboarded"] and out["cutoff_evidence"] == old_out["cutoff_evidence"]
        assert "device_level" not in out["rules"]
        assert out["rules"] == {k: v for k, v in old_out["rules"].items() if k not in ("device_level", "_說明3", "invalid_serials", "_說明4")}   # 對外輸出的 rules 與改前真正相同（A5 新增的無效序號清單只給 6.2 用，輸出不含）
    for b in existence.BUCKETS:
        assert existence.machines_in(conn, b)["items"] == [m for m in old_out["machines"] if old.in_bucket(m, b)]


def test_B7_開關開_多一級device_鍵齊全(conn):
    out = existence.compute(conn, device_evidence=True)
    s = out["summary"]
    assert list(s["by_level"]) == list(existence.LEVEL_ORDER_DEVICE)
    assert s["level_score"]["device"] == 70 and "30 天" in s["level_label"]["device"]
    assert sum(s["by_level"].values()) == s["counted"] + s["suspect_offline"]
    assert s["by_level"]["device"] >= 1


def test_B8_全站開關讀app_settings_沒設定時開_明確設關才關(conn):
    assert existence.device_evidence_enabled(conn) is True and device_scope.layers_enabled(conn) is True
    assert existence.compute(conn)["summary"]["by_level"]["device"] >= 1
    assert existence.compute(conn, device_evidence=False)["summary"]["by_level"].get("device") is None   # 呼叫端指定優先
    with pytest.raises(ValueError):
        existence.machines_in(conn, "all", "device", device_evidence=False)
    assert existence.machines_in(conn, "all", "device")["total"] >= 1
    _switches_off(conn)
    assert existence.device_evidence_enabled(conn) is False and device_scope.layers_enabled(conn) is False
    assert "device" not in existence.compute(conn)["summary"]["by_level"]
    for value, want in (("1", True), ("0", False), ("false", False), ("", True)):      # 空白＝沒設定
        _set(conn, "existence_device_evidence", value)
        _set(conn, "device_scope_layers", value)
        assert existence.device_evidence_enabled(conn) is want and device_scope.layers_enabled(conn) is want, value


def test_B8b_極舊庫沒有app_settings表_當沒設定_開():
    c = sqlite3.connect(":memory:")
    assert existence.device_evidence_enabled(c) is True and device_scope.layers_enabled(c) is True
    c.close()


def test_B9_快取_開關切換後立刻看得到_兩種各自一份(dbp):
    fleet_cache.clear()
    c = db.get_connection(dbp)
    try:
        _set(c, "existence_device_evidence", "0")
        with fleet_cache.request_scope(c):
            a = existence.compute(c)["summary"]["by_level"]
        assert "device" not in a
        db.set_setting(c, "existence_device_evidence", "1")
        c2 = db.get_connection(dbp)
        with fleet_cache.request_scope(c2):
            b = existence.compute(c2)["summary"]["by_level"]
            six = existence.compute(c2, device_evidence=True)["summary"]["by_level"]
        assert "device" in b and b == six
        c2.close()
        db.set_setting(c, "existence_device_evidence", "0")
        c3 = db.get_connection(dbp)
        assert "device" not in existence.compute(c3)["summary"]["by_level"]
        c3.close()
        # 預設參數的兩種旗標走同一個快取機制（_compute_default 有被快取包住）
        assert hasattr(existence._compute_default, "__wrapped_uncached__")
    finally:
        c.close()


# ============================================================ (C) 分層規則
def test_C1_規則1_人工確認優先(conn):
    m = device_scope.build(conn, "san")
    g3 = _by_ip(m, "10.99.6.3")
    assert g3["layer"] == "pending"
    device_scope.set_marks(conn, "san", [g3["key"]], "in_use", "確定在用", "admin")
    assert _by_ip(device_scope.build(conn, "san"), "10.99.6.3")["layer"] == "in_use"
    g1 = _by_ip(m, "10.99.5.1")
    assert g1["layer"] == "in_use"
    r = device_scope.set_marks(conn, "san", [g1["key"]], "not_in_use", "停用", "admin")       # A7：系統看得到的設備，不可標沒在用
    assert r["affected"] == 0 and [x["key"] for x in r["rejected"]] == [g1["key"]] and "6.2 收集" in r["rejected"][0]["reason"]
    g4 = _by_ip(m, "10.99.7.4")                                                              # 只有 CIA、網段掃過但整段沒別台活著 → 待確認
    assert g4["layer"] == "pending" and g4["can_mark_not_in_use"] is True
    device_scope.set_marks(conn, "san", [g4["key"]], "not_in_use", "停用", "admin")
    g4b = _by_ip(device_scope.build(conn, "san"), "10.99.7.4")
    assert g4b["layer"] == "suspect" and g4b["reason"] == "mark_not_in_use" and g4b["mark"]["state"] == "not_in_use"


def test_C2_規則2_收過但沒登記是在用(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.9.9")
    assert g["layer"] == "in_use" and g["reason"] == "collected_unregistered" and not g["registered"]


def test_C2b_沒登記只嘗試過_留在待確認(conn):
    import flash_collector

    flash_collector.ensure(conn)
    flash_collector.record_failure(conn, "10.99.8.8", "connect", "連不上", "t")
    g = _by_ip(device_scope.build(conn, "flash"), "10.99.8.8")
    assert g["layer"] == "pending" and g["reason"] == "unregistered_attempt_only"
    flash_collector.record_failure(conn, "10.99.8.9", "auth", "認證失敗", "t")                # 進到登入層＝有主機回應
    assert _by_ip(device_scope.build(conn, "flash"), "10.99.8.9")["layer"] == "in_use"


def test_C3_規則3_有存在證據是在用(conn):
    m = device_scope.build(conn, "san")
    for ip, reason in (("10.99.5.1", "level_device"), ("10.99.5.8", "level_device")):
        g = _by_ip(m, ip)
        assert g["layer"] == "in_use" and g["reason"] == reason
    # 其他等級：掃描活著
    _hw(conn, "CIA-S20", "san-x", "10.99.5.60")
    conn.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) SELECT scan_time, '10.99.5.60', 'san-x', 1 "
                 "FROM scan_history LIMIT 1")
    conn.commit()
    g = _by_ip(device_scope.build(conn, "san"), "10.99.5.60")
    assert g["layer"] == "in_use" and g["reason"] == "level_scan"


def test_C4_規則4_cia_only三種結果(conn):
    m = device_scope.build(conn, "san")
    assert _by_ip(m, "10.99.5.2")["layer"] == "suspect"
    assert _by_ip(m, "10.99.5.2")["reason"] == "cia_only_scanned_absent"
    assert _by_ip(m, "10.99.6.3")["reason"] == "cia_only_segment_unscanned"
    assert _by_ip(m, "10.99.7.4")["reason"] == "cia_only_segment_no_other_alive"
    seg = _by_ip(m, "10.99.5.2")["segments"][0]
    assert seg["net"] == "10.99.5.0/24" and seg["alive_others"] >= 1 and seg["scanned_at"]


def test_C4b_每一個位址都要掃過有別台活著_任一個不行就待確認(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.6.10")
    assert g["layer"] == "pending" and g["reason"] == "cia_only_segment_unscanned"
    assert [s["covered"] for s in g["segments"]] == [True, False]


def test_C4c_沒有合法位址_待確認(conn):
    _hw(conn, "CIA-S30", "san-z", "N/A")
    g = next(x for x in device_scope.build(conn, "san")["groups"] if "san-z" in x["hostnames"])
    assert g["layer"] == "pending" and g["reason"] == "cia_only_no_address"


def test_C5_規則5_none是疑似沒在用_寫明最後看到(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.5.9")
    assert g["layer"] == "suspect" and g["reason"] == "none_seen_before"
    assert "以前有來源建檔，最新一次已沒看到" in g["reason_text"] and "沒有任何來源看到" not in g["reason_text"]
    assert "最後看到" in g["reason_text"] and "DY" in g["reason_text"]


def test_C6_退役排除_不分層(conn):
    m = device_scope.build(conn, "san")
    ret = _by_ip(m, "10.99.5.5")
    assert ret["retired"] and ret["layer"] is None
    assert all(g["layer"] for g in m["active"]) and ret not in m["active"]


def test_C7_叢集VIP照存在證據分層_不另列一類(conn):
    c = conn
    _hw(c, "CIA-S40", "san-vipowner", "10.99.5.70", big_ip_vip="10.99.5.71")
    db.insert_hardware(c, asset_serial="DYN-VIP", hostname=None, ip="10.99.5.71", device_model="Brocade G620")
    c.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) SELECT MAX(scan_time), '10.99.5.71', NULL, 1 FROM scan_history")
    c.commit()
    m = device_scope.build(c, "san")
    g = _by_ip(m, "10.99.5.71")
    ex = {x["key"]: x for x in existence.compute(c, device_evidence=True)["machines"]}
    assert any(ex[k]["cluster_vip"] for k in g["base_keys"] if k in ex)      # 全站判為叢集 VIP
    assert g["layer"] == "in_use" and g["reason"] == "level_scan"            # 照它的存在證據分層
    assert g in m["active"]


# ============================================================ (D) 帳與下鑽
def test_D1_帳_改前列數等於N加X加Y減Z(conn):
    for kind in device_scope.KINDS:
        m = device_scope.build(conn, kind)
        h = device_scope.header(m)
        assert h["debug"]["old_rows"] == h["n_active"] + h["retired"] + h["merged"] - h["new"], (kind, h)
        assert h["debug"]["bridge_ok"] and h["debug"]["unmapped_legacy"] == 0
    h = device_scope.header(device_scope.build(conn, "san"))
    assert (h["debug"]["old_rows"], h["n_active"], h["retired"], h["merged"], h["new"]) == (9, 8, 1, 1, 1)
    assert h["in_use"] + h["pending"] + h["suspect"] == h["n_active"]
    assert h["new_unregistered"] == 1


def test_D2_頁首每個數字等於list_for筆數_每筆可列出(conn):
    m = device_scope.build(conn, "san")
    h = device_scope.header(m)
    for k, s in (("in_use", "in_use"), ("pending", "pending"), ("suspect", "suspect"), ("n_active", "all"), ("work", "work"),
                 ("retired", "retired"), ("merged", "merged"), ("new", "new"), ("uncollected", "uncollected"), ("untested", "untested")):
        assert h[k] == len(device_scope.list_for(m, s)), k
    mg = device_scope.list_for(m, "merged")[0]
    assert mg["asset_serial"] in ("CIA-S1", "CIA-S1b") and mg["into_ip"] == "10.99.5.1"
    with pytest.raises(ValueError):
        device_scope.list_for(m, "bogus")


def test_D3_未收集與尚未測只算待處理_且都在待處理裡(conn):
    m = device_scope.build(conn, "san")
    work = {g["key"] for g in device_scope.list_for(m, "work")}
    susp = {g["key"] for g in device_scope.list_for(m, "suspect")}
    for s in ("uncollected", "untested"):
        keys = {g["key"] for g in device_scope.list_for(m, s)}
        assert keys <= work and not (keys & susp)
    assert len(device_scope.list_for(m, "uncollected")) <= len(work)


def test_D4_母體_位址拆開_SAN多位址對得上收集列(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.5.8")
    assert g["collected"] and "10.99.5.7" in g["ips"]


def test_D5_machine_key分組_同台只算一台_不自寫去重(conn):
    m = device_scope.build(conn, "san")
    assert sum(1 for g in m["active"] if "san-a" in g["hostnames"]) == 1
    src = (BACKEND / "device_scope.py").read_text(encoding="utf-8")
    assert "system_stats.machine_key" in src


# ============================================================ (E) 開關、端點、白名單、人工確認
@pytest.fixture()
def client(dbp, monkeypatch):
    import api
    import onboard_eligibility
    import quiet_window
    from fastapi.testclient import TestClient

    def _get_db():
        c = db.get_connection(dbp)
        try:
            yield c
        finally:
            c.close()
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda conn, now=None: False)
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (raw, None))
    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}
    try:
        yield TestClient(api.app, raise_server_exceptions=False)
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


URLS = {"san": "/api/san/switches", "hmc": "/api/hmc/consoles", "flash": "/api/flash/systems", "vios": "/api/vios/hosts"}


def _legacy_payload(c, kind):
    """改前的清單端點回傳（直接用舊函式＋attach 重組；跟路由裡開關關時走的是同一條舊路）。"""
    import flash_collector
    import hmc_collector
    import san_collector
    import vios_collector

    fn = {"san": san_collector.list_switches, "hmc": hmc_collector.list_consoles,
          "flash": flash_collector.list_systems, "vios": vios_collector.list_hosts}[kind]
    return device_reach.attach(c, kind, fn(c), with_attempt=kind in ("san", "hmc"), add_unlisted=kind == "hmc")


def test_E1_開關關_四個清單端點與改前相同_開再關回到相同(client, dbp):
    c = db.get_connection(dbp)
    _hw(c, "CIA-H1", "hmc-1", "10.99.8.1", model="HMC 7063")
    _hw(c, "CIA-F1", "flash-1", "10.99.8.2", model="IBM FlashSystem 5300")
    _hw(c, "CIA-V1", "vios-1", "10.99.8.3", model="VIOS")
    _switches_off(c)
    c.close()
    first = {}
    for kind, url in URLS.items():
        j = client.get(url).json()
        c = db.get_connection(dbp)
        legacy = _legacy_payload(c, kind)
        c.close()
        assert j["items"] == json.loads(json.dumps(legacy, default=str)), kind
        assert "header" not in j and "layers" not in j and "scope" not in j, kind
        first[kind] = j
    client.put("/api/device-scope/settings", json={"device_scope_layers": True, "existence_device_evidence": True})
    for kind, url in URLS.items():
        j = client.get(url).json()
        assert j["layers"] is True and "header" in j, kind
        assert all("layer" in i and "basis" in i for i in j["items"] if not i.get("unlisted")), kind
    client.put("/api/device-scope/settings", json={"device_scope_layers": False, "existence_device_evidence": False})
    for kind, url in URLS.items():
        assert client.get(url).json() == first[kind], kind
    c = db.get_connection(dbp)
    out = existence.compute(c)
    assert "device" not in out["summary"]["by_level"] and "device_level" not in out["rules"]
    c.close()


def test_E2_SAN開時頁首與清單(client):
    client.put("/api/device-scope/settings", json={"device_scope_layers": True})
    j = client.get("/api/san/switches").json()
    h = j["header"]
    assert (h["in_use"], h["pending"], h["suspect"]) == (3, 3, 2) and j["total"] == h["n_active"] == 8
    assert len(j["items"]) == h["n_active"]
    for scope in ("in_use", "pending", "suspect", "work", "retired", "new", "merged", "uncollected", "untested"):
        r = client.get(f"/api/san/switches?scope={scope}").json()
        assert len(r["items"]) == h[{"in_use": "in_use", "pending": "pending", "suspect": "suspect", "work": "work",
                                      "retired": "retired", "new": "new", "merged": "merged", "uncollected": "uncollected",
                                      "untested": "untested"}[scope]], scope
    assert client.get("/api/san/switches?scope=zzz").status_code == 400
    it = next(i for i in j["items"] if i["ip"] == "10.99.5.2")
    assert it["layer"] == "suspect" and it["basis"]["segments"][0]["net"] == "10.99.5.0/24"


def test_E3_測連線白名單_關不變_開時新母體_退役不可測(client, dbp):
    c = db.get_connection(dbp)
    _switches_off(c)
    off = device_reach.allowed_targets(c, "san")
    assert "10.99.5.1" in off and "10.99.5.5" in off and "10.99.5.8" not in off   # 舊：整串位址、含退役、沒登記不在
    db.set_setting(c, "device_scope_layers", "1")
    on = device_reach.allowed_targets(c, "san")
    c.close()
    assert "10.99.5.8" in on and "10.99.9.9" in on and "10.99.5.2" in on and "10.99.6.3" in on   # 三層都可測、收過未登記可測
    assert "10.99.5.5" not in on                                                  # 退役不可測
    r = client.post("/api/device-reach/test", json={"kind": "san", "ips": ["10.99.5.5"]})
    assert r.status_code == 400


def test_E4_人工確認_設定取消一輪_歷史兩筆_匯入不沖掉(client, dbp):
    client.put("/api/device-scope/settings", json={"device_scope_layers": True})
    j = client.get("/api/san/switches").json()
    key = next(i["scope_key"] for i in j["items"] if i["ip"] == "10.99.6.3")
    r = client.post("/api/device-scope/marks", json={"kind": "san", "keys": [key, "nope"], "state": "in_use", "note": "已確認"})
    assert r.status_code == 200 and r.json()["affected"] == 1 and [x["key"] for x in r.json()["rejected"]] == ["nope"]
    assert r.json()["rejected"][0]["reason"] and r.json()["rejected_keys"] == ["nope"]
    it = next(i for i in client.get("/api/san/switches").json()["items"] if i["ip"] == "10.99.6.3")
    assert it["layer"] == "in_use" and it["basis"]["mark"]["by"] == "tester" and it["basis"]["mark"]["note"] == "已確認"
    # CIA／DY 匯入（整批砍掉重建資產庫）不會沖掉人工確認
    c = db.get_connection(dbp)
    rows = [dict(x) for x in c.execute("SELECT * FROM hardware")]
    c.execute("DELETE FROM hardware")
    for x in rows:
        x.pop("id", None)
        db.insert_hardware(c, **{k: v for k, v in x.items() if v is not None})
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 1
    c.close()
    it = next(i for i in client.get("/api/san/switches").json()["items"] if i["ip"] == "10.99.6.3")
    assert it["layer"] == "in_use"
    r = client.post("/api/device-scope/marks/clear", json={"kind": "san", "keys": [key]})
    assert r.json()["affected"] == 1
    it = next(i for i in client.get("/api/san/switches").json()["items"] if i["ip"] == "10.99.6.3")
    assert it["layer"] == "pending" and it["basis"]["mark"] is None            # 取消＝回到系統自動判定
    hist = client.get(f"/api/device-scope/marks/history?kind=san&key={key}").json()["items"]
    assert [h["action"] for h in hist] == ["clear", "set"] and hist[0]["before_state"] == "in_use" and hist[1]["note"] == "已確認"
    c = db.get_connection(dbp)
    acts = [x[0] for x in c.execute("SELECT action FROM activity_log WHERE path LIKE '/api/device-scope/marks%' AND action LIKE '6.2 設備%' ORDER BY id")]
    c.close()
    assert len(acts) == 2 and "確定在用" in acts[0] and "取消" in acts[1]
    assert client.post("/api/device-scope/marks", json={"kind": "fabric", "keys": [key], "state": "in_use"}).status_code == 400
    assert client.post("/api/device-scope/marks", json={"kind": "san", "keys": [key], "state": "maybe"}).status_code == 400


def test_E5_新端點掛登入與管理員權限_不連主機():
    import access_policy

    for m, p in (("POST", "/api/device-scope/marks"), ("POST", "/api/device-scope/marks/clear"), ("PUT", "/api/device-scope/settings")):
        assert (m, p) in access_policy.ADMIN_WRITE, (m, p)
    src = (BACKEND / "routers" / "flash.py").read_text(encoding="utf-8")
    a = src.index("U139（2026-12-20）6.2 沒在用的設備三層")
    block = src[a:]
    assert "tcp_check" not in block and "check_many" not in block and "socket" not in block


def test_E6_開關端點_寫稽核_讀回_兩個預設都開(client, dbp):
    j = client.get("/api/device-scope/settings").json()
    assert j == {"device_scope_layers": True, "existence_device_evidence": True}
    j = client.get("/api/san/switches").json()
    assert j["layers"] is True and "header" in j                       # 沒設定值：清單就是三層
    r = client.put("/api/device-scope/settings", json={"device_scope_layers": False})
    assert r.status_code == 200 and r.json()["before"]["device_scope_layers"] is True and r.json()["after"]["device_scope_layers"] is False
    j = client.get("/api/san/switches").json()
    assert "layers" not in j and "header" not in j                     # 明確設成關：回到舊清單
    assert client.put("/api/device-scope/settings", json={}).status_code == 400
    c = db.get_connection(dbp)
    row = c.execute("SELECT username, action FROM activity_log WHERE path='/api/device-scope/settings'").fetchone()
    c.close()
    assert row["username"] == "tester" and "device_scope_layers" in row["action"]


def test_E7_耗時量測用的整個流程不連線_且四類都能建模(conn):
    for kind in device_scope.KINDS:
        m = device_scope.build(conn, kind)
        assert device_scope.header(m)["debug"]["bridge_ok"]


def test_E8_三層分類不受全站開關影響(conn):
    a = {g["key"]: g["layer"] for g in device_scope.build(conn, "san")["active"]}
    _set(conn, "existence_device_evidence", "1")
    b = {g["key"]: g["layer"] for g in device_scope.build(conn, "san")["active"]}
    assert a == b


def test_E9_schema兩邊一致_人工確認表(tmp_path):
    p = tmp_path / "m.db"
    db.init_db(p)
    db.init_db(p)
    c = db.get_connection(p)
    cols = {t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")] for t in ("device_scope_mark", "device_scope_mark_history")}
    c.execute("DROP TABLE device_scope_mark")
    c.execute("DROP TABLE device_scope_mark_history")
    device_scope.ensure_mark_tables(c)
    assert {t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")] for t in cols} == cols
    c.close()


# ============================================================ (F) verify_numbers 不變式
def _run_verify(c):
    import verify_numbers as vn

    vn.FAILS = 0
    vn.CHECKS = 0
    vn.RESULTS.clear()
    vn.check_device_scope(c)
    return vn.FAILS, vn.CHECKS, [r for r in vn.RESULTS if r["ok"] is False]


def test_F1_verify_numbers_設備三層_兩個開關任何狀態都0紅(conn):
    for layers, evidence in (("0", "0"), ("1", "0"), ("0", "1"), ("1", "1")):
        _set(conn, "device_scope_layers", layers)
        _set(conn, "existence_device_evidence", evidence)
        fails, checks, bad = _run_verify(conn)
        assert fails == 0 and checks > 60, (layers, evidence, bad)


def test_F2_verify_numbers_抓得到帳對不上(conn, monkeypatch):
    real = device_scope.list_for

    def broken(model, scope):                       # 把待確認少列一台：頁首「pending」不等於清單列數
        out = real(model, scope)
        return out[:-1] if scope == "pending" and out else out
    monkeypatch.setattr(device_scope, "list_for", broken)
    fails, _c, bad = _run_verify(conn)
    assert fails > 0 and any("pending" in r["name"] or "待確認" in r["name"] or "N" in r["name"] for r in bad)


# ============================================================ (G) W-U139-A2 必修 1：「近期掃過」要有時效
def _scan(c, t, cidr, alive):
    scan_scope._ensure(c)
    c.execute("INSERT INTO scan_coverage (scan_time,cidr,source,ok,created_at) VALUES (?,?,?,1,?)", (t, cidr, "x", t))
    for ip in alive:
        c.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) VALUES (?,?,?,1)", (t, ip, "h-" + ip))
    c.commit()


def _g(m, host):
    return next(g for g in m["groups"] if host in g["hostnames"])


def test_G1_網段很久沒掃_別台當時活著也只能待確認(conn):
    c = conn
    _scan(c, ago(400), "10.99.40.0/24", ["10.99.40.1"])
    _hw(c, "CIA-N1", "san-late", "10.99.40.20")
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-late")
    assert g["layer"] == "pending" and g["reason"] == "cia_only_segment_scan_stale"
    assert ago(400)[:10] in g["reason_text"] and "已超過 30 天" in g["reason_text"]
    s = g["segments"][0]
    assert s["fresh"] is False and s["stale_days"] == 30 and s["scanned_at"][:10] == ago(400)[:10]
    h = device_scope.header(device_scope.build(c, "san"))
    assert h["scan_stale"] == 1 and len(device_scope.list_for(device_scope.build(c, "san"), "scan_stale")) == 1


def test_G2_時效邊界內外各一支(conn):
    c = conn
    _scan(c, ago(29.5), "10.99.41.0/24", ["10.99.41.1"])
    _scan(c, ago(30.5), "10.99.42.0/24", ["10.99.42.1"])
    _hw(c, "CIA-N2", "san-in", "10.99.41.20")
    _hw(c, "CIA-N3", "san-out", "10.99.42.20")
    c.commit()
    m = device_scope.build(c, "san")
    assert _g(m, "san-in")["layer"] == "suspect" and _g(m, "san-in")["segments"][0]["fresh"] is True
    assert _g(m, "san-out")["layer"] == "pending" and _g(m, "san-out")["reason"] == "cia_only_segment_scan_stale"


def test_G3_時效設定改了結果跟著變_用的是2_1的幾天算舊(conn):
    c = conn
    _scan(c, ago(20), "10.99.43.0/24", ["10.99.43.1"])
    _hw(c, "CIA-N4", "san-20d", "10.99.43.20")
    c.commit()
    assert _g(device_scope.build(c, "san"), "san-20d")["layer"] == "suspect"          # 預設 30 天：20 天前還算近期
    db.set_setting(c, "dispatch_stale_days", "10")
    g = _g(device_scope.build(c, "san"), "san-20d")
    assert g["layer"] == "pending" and g["reason"] == "cia_only_segment_scan_stale" and "已超過 10 天" in g["reason_text"]
    import collect_dispatch
    assert device_scope.build(c, "san")["stale_days"] == collect_dispatch.stale_days(c) == 10        # 同一個數字、不是另訂的


def test_G4_多位址_每一個網段都要有別台活著才算疑似_任一個沒有就待確認(conn):
    c = conn
    _scan(c, ago(1), "10.99.44.0/24", ["10.99.44.1"])             # 有別台活著
    _scan(c, ago(1), "10.99.45.0/24", [])                         # 掃過但整段沒別台活著
    _hw(c, "CIA-N5", "san-two", "10.99.44.20,10.99.45.20")
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-two")
    assert g["layer"] == "pending" and g["reason"] == "cia_only_segment_no_other_alive"
    assert [s["alive_others"] > 0 for s in g["segments"]] == [True, False]


def test_G5_涵蓋網段挑最近一次掃的_不是最舊的(conn):
    c = conn
    _scan(c, ago(1), "10.99.46.0/24", ["10.99.46.1"])             # 近一天、/24、別台活著
    _scan(c, ago(10), "10.99.0.0/16", [])                         # 舊一點、/16、當時沒別台活著
    _hw(c, "CIA-N6", "san-pick", "10.99.46.20")
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-pick")
    assert g["segments"][0]["net"] == "10.99.46.0/24" and g["layer"] == "suspect"


# ============================================================ (H) 必修 2：人工確認的鍵要穩定
def _mark_in_use(c, host, note="防火牆申請中"):
    g = _g(device_scope.build(c, "san"), host)
    device_scope.set_marks(c, "san", [g["key"]], "in_use", note, "admin")
    return g["key"]


def test_H1_P2_CIA改主機名_鍵變了_確認列進對不到機器_不沿用(conn):
    """A7 反轉（原本改名後靠序號對上）：鍵只看主機名＋位址，鍵變了就對不到，請人重新確認；兩種確認用同一條對法。"""
    c = conn
    _scan(c, ago(1), "10.99.50.0/24", ["10.99.50.1"])
    _hw(c, "CIA-P2", "san-old-name", "10.99.50.20")
    c.commit()
    old_key = _mark_in_use(c, "san-old-name")
    assert _g(device_scope.build(c, "san"), "san-old-name")["layer"] == "in_use"
    c.execute("UPDATE hardware SET hostname='SAN-NEW-NAME' WHERE asset_serial='CIA-P2'")
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "SAN-NEW-NAME")
    assert g["mark"] is None and g["reason"] != "mark_in_use" and g["layer"] != "in_use"
    assert device_scope.header(m)["orphan_marks"] == 1 and [o["scope_key"] for o in m["orphans"]] == [old_key]
    assert m["orphans"][0]["reason_text"] == "登記變了，請重新確認" and m["orphans"][0]["same_addr_now"]["hostname"] == "SAN-NEW-NAME"
    assert [r[0] for r in c.execute("SELECT machine_key FROM device_scope_mark WHERE kind='san'")] == [old_key]      # 讀清單不動庫
    device_scope.set_marks(c, "san", [g["key"]], "in_use", "防火牆申請中", "admin")                                  # 管理員用新鍵重新確認
    m2 = device_scope.build(c, "san")
    assert _g(m2, "SAN-NEW-NAME")["reason"] == "mark_in_use" and [o["scope_key"] for o in m2["orphans"]] == [old_key]   # 舊鍵那筆仍列在對不到的，由人取消
    assert device_scope.clear_marks(c, "san", [old_key], "admin", orphan=True)["affected"] == 1
    assert device_scope.header(device_scope.build(c, "san"))["orphan_marks"] == 0


def test_H2_P3_多登記一列共用位址_序號集合變了_確認列進對不到機器_組鍵不變(conn):
    """A7：組鍵固定取組內最先登記那列的鍵（不看確認、不因多登記一列而跳）；但這一組的有效序號集合變了，舊確認就對不上。"""
    c = conn
    _scan(c, ago(1), "10.99.51.0/24", ["10.99.51.1"])
    _hw(c, "CIA-P3", "san-zzz", "10.99.51.20")
    c.commit()
    key = _mark_in_use(c, "san-zzz")
    _hw(c, "CIA-P3b", "san-aaa", "10.99.51.20")
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-zzz")
    assert len(g["hostnames"]) == 2 and g["key"] == key and g["mark"] is None
    assert device_scope.header(m)["orphan_marks"] == 1 and m["orphans"][0]["scope_key"] == key


def test_H3_沒標記的組鍵_對多登記一列穩定(conn):
    c = conn
    _hw(c, "CIA-K1", "san-kkk", "10.99.52.20")
    c.commit()
    k1 = _g(device_scope.build(c, "san"), "san-kkk")["key"]
    _hw(c, "CIA-K2", "san-aaa-k", "10.99.52.20")                  # 排序較前的新一列
    c.commit()
    assert _g(device_scope.build(c, "san"), "san-kkk")["key"] == k1


def test_H4_序號與位址都對不到_成為孤兒_頁首數得到_清單列得出_可取消(client, dbp):
    client.put("/api/device-scope/settings", json={"device_scope_layers": True})
    c = db.get_connection(dbp)
    _hw(c, "CIA-O1", "san-orphan", "10.99.53.20")
    c.commit()
    c.close()
    j = client.get("/api/san/switches").json()
    key = next(i["scope_key"] for i in j["items"] if i["ip"] == "10.99.53.20")
    assert client.post("/api/device-scope/marks", json={"kind": "san", "keys": [key], "state": "in_use", "note": "待申請"}).status_code == 200
    c = db.get_connection(dbp)
    c.execute("UPDATE hardware SET hostname='gone', asset_serial='CIA-O9', ip='10.99.53.99' WHERE asset_serial='CIA-O1'")
    c.commit()
    c.close()
    j = client.get("/api/san/switches").json()
    assert j["header"]["orphan_marks"] == 1
    o = client.get("/api/san/switches?scope=orphan_marks").json()["items"]
    assert len(o) == 1 and o[0]["scope_key"] == key and o[0]["serials"] == ["CIA-O1"] and o[0]["addrs"] == ["10.99.53.20"]
    assert o[0]["by"] == "tester" and o[0]["note"] == "待申請" and o[0]["at"]
    r0 = client.post("/api/device-scope/marks/clear", json={"kind": "san", "keys": [key]}).json()                 # A8：沒帶 orphan 旗標不刪孤兒
    assert r0["affected"] == 0 and r0["skipped"] == [key] and r0["skipped_reason"] == "找不到這台設備，請重新整理"
    assert client.get("/api/san/switches").json()["header"]["orphan_marks"] == 1
    assert client.post("/api/device-scope/marks/clear", json={"kind": "san", "keys": [key], "orphan": True}).json()["affected"] == 1
    assert client.get("/api/san/switches").json()["header"]["orphan_marks"] == 0


def test_H1b_序號也變了_位址沒變_換了一台_確定在用也不沿用(conn):
    """A4 改寫（原本是「序號也變了、位址沒變、用位址對上」）：兩邊都有序號、完全沒有交集＝換了一台，不可把舊的確認套到新設備。"""
    c = conn
    _hw(c, "CIA-P2b", "san-addr-old", "10.99.50.40")
    c.commit()
    old_key = _mark_in_use(c, "san-addr-old")
    c.execute("UPDATE hardware SET hostname='san-addr-new', asset_serial='CIA-P2b-NEW' WHERE asset_serial='CIA-P2b'")
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-addr-new")
    assert g["mark"] is None and g["reason"] != "mark_in_use"
    o = [x for x in m["orphans"] if x["scope_key"] == old_key]
    assert device_scope.header(m)["orphan_marks"] == 1 and len(o) == 1
    assert o[0]["same_addr_now"]["scope_key"] == g["key"] and o[0]["same_addr_now"]["hostname"] == "san-addr-new"
    assert o[0]["same_addr_now"]["serials"] == ["CIA-P2b-NEW"]


def test_K11_verify_numbers_seen判錯會紅_等價於存在性證據代碼(conn, monkeypatch):
    real = device_scope._checked

    def bad(g, ctx, reach):
        out = real(g, ctx, reach)
        for c in out:
            if c["source"] == "scan" and not c["seen"]:
                c["seen"], c["seen_at"], c["source_latest"] = True, ago(1), ago(1)    # 沒有任何證據代碼說看到，卻標成看到
        return out
    monkeypatch.setattr(device_scope, "_checked", bad)
    fails, _n, badl = _run_verify(conn)
    assert fails > 0 and any("存在性證據代碼" in r["name"] for r in badl)


# ============================================================ (L) W-U139-A4：位址被別台重用、讀清單不寫庫、同一台多筆確認
def _swap_device(c, old_serial, new_serial, new_host, ip, delete_old=False):
    if delete_old:
        c.execute("DELETE FROM hardware WHERE asset_serial=?", (old_serial,))
        _hw(c, new_serial, new_host, ip)
    else:
        c.execute("UPDATE hardware SET hostname=?, asset_serial=? WHERE asset_serial=?", (new_host, new_serial, old_serial))
    c.commit()


def test_L1_P5_舊設備確認沒在用_新設備沿用同位址_不可被藏成疑似(conn):
    c = conn
    _scan(c, ago(1), "10.99.70.0/24", ["10.99.70.1"])
    _hw(c, "CIA-P5", "san-p5", "10.99.70.20")
    c.commit()
    g0 = _g(device_scope.build(c, "san"), "san-p5")
    device_scope.set_marks(c, "san", [g0["key"]], "not_in_use", "已報廢", "admin")
    assert _g(device_scope.build(c, "san"), "san-p5")["layer"] == "suspect"
    _swap_device(c, "CIA-P5", "CIA-P5-NEW", "san-p5-new", "10.99.70.20")
    m = device_scope.build(c, "san")
    g = _g(m, "san-p5-new")
    assert g["mark"] is None and g["reason"] != "mark_not_in_use"
    assert [o["scope_key"] for o in m["orphans"]] == [g0["key"]] and m["orphans"][0]["same_addr_now"]["hostname"] == "san-p5-new"
    # 之後這台收集成功，也不會被舊確認壓住
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.70.20','sw-p5',?)", (ago(1),))
    c.commit()
    assert _g(device_scope.build(c, "san"), "san-p5-new")["layer"] == "in_use"


def test_L2_P5b_舊列刪掉_新列沿用位址_同樣不沿用(conn):
    c = conn
    _hw(c, "CIA-P5B", "san-p5b", "10.99.71.20")
    c.commit()
    g0 = _g(device_scope.build(c, "san"), "san-p5b")
    device_scope.set_marks(c, "san", [g0["key"]], "not_in_use", "已報廢", "admin")
    _swap_device(c, "CIA-P5B", "CIA-P5B-NEW", "san-p5b-new", "10.99.71.20", delete_old=True)
    m = device_scope.build(c, "san")
    g = _g(m, "san-p5b-new")
    assert g["mark"] is None and g["reason"] != "mark_not_in_use" and len(m["orphans"]) == 1


def test_L3_A5_舊確認沒存序號_鍵也變了_不再靠位址_兩種都變孤兒(conn):
    """A4 的 L3（無序號時確定在用靠位址沿用）依 A5 反轉：完全不靠位址對，鍵變了又沒有序號可對＝列進對不到機器的確認，請人重新確認。"""
    c = conn
    _hw(c, "CIA-P6a", "san-p6a", "10.99.72.20")
    _hw(c, "CIA-P6b", "san-p6b", "10.99.72.30")
    c.commit()
    ka = _g(device_scope.build(c, "san"), "san-p6a")["key"]
    kb = _g(device_scope.build(c, "san"), "san-p6b")["key"]
    device_scope.set_marks(c, "san", [ka], "in_use", "在用", "admin")
    device_scope.set_marks(c, "san", [kb], "not_in_use", "停用", "admin")
    c.execute("UPDATE device_scope_mark SET serials='[]'")                    # 舊確認沒存序號
    _swap_device(c, "CIA-P6a", "CIA-P6a-NEW", "san-p6a-new", "10.99.72.20")
    _swap_device(c, "CIA-P6b", "CIA-P6b-NEW", "san-p6b-new", "10.99.72.30")
    m = device_scope.build(c, "san")
    ga, gb = _g(m, "san-p6a-new"), _g(m, "san-p6b-new")
    assert ga["mark"] is None and gb["mark"] is None and ga["reason"] != "mark_in_use" and gb["reason"] != "mark_not_in_use"
    assert sorted(o["scope_key"] for o in m["orphans"]) == sorted([ka, kb])
    assert all(o["reason_text"] == "登記變了，請重新確認" for o in m["orphans"])


def _two_key_group(c, host_a, ser_a, host_b, ser_b, ip):
    """兩列登記共用同一個位址、主機名不同＝併成一組、組內有兩把鍵。回傳 (組, 組鍵, 另一把鍵)。"""
    _hw(c, ser_a, host_a, ip)
    _hw(c, ser_b, host_b, ip)
    c.commit()
    g = _g(device_scope.build(c, "san"), host_a)
    others = [k for k in g["base_keys"] if k != g["key"]]
    assert len(g["base_keys"]) == 2 and len(others) == 1
    return g, g["key"], others[0]


def test_L4_P6_同一組兩把鍵各有確認_others_列出_取消一次清整組(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-px", "CIA-P6x", "san-py", "CIA-P6y", "10.99.73.20")
    device_scope.set_marks(c, "san", [kx], "in_use", "甲", "admin")
    _raw_mark(c, ky, "in_use", ["CIA-P6x", "CIA-P6y"], ["10.99.73.20"], ago(0.5), "乙")        # 同一組另一把鍵也有確認，序號集合相同
    m = device_scope.build(c, "san")
    g = _g(m, "san-px")
    mk = g["mark"]
    assert mk and mk["conflict"] is None and mk["effective"] and mk["matched_by"] == "key"
    assert len(mk["others"]) == 1 and {mk["key"], mk["others"][0]["key"]} == {kx, ky} and m["orphans"] == []
    assert mk["others"][0]["by"] == "admin" and mk["others"][0]["at"]
    r = device_scope.clear_marks(c, "san", [g["key"]], "admin")
    assert r["affected"] == 2 and sorted(r["keys"]) == sorted([kx, ky])
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0
    m2 = device_scope.build(c, "san")
    assert _g(m2, "san-px")["mark"] is None and m2["orphans"] == []
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='clear'").fetchone()[0] == 2


def test_L5_讀清單不寫庫_連打兩次GET前後資料庫內容雜湊不變(client, dbp):
    import hashlib
    c = db.get_connection(dbp)
    _scan(c, ago(1), "10.99.74.0/24", ["10.99.74.1"])
    _hw(c, "CIA-G1", "san-get", "10.99.74.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-get")["key"]
    device_scope.set_marks(c, "san", [k], "in_use", "x", "admin")
    c.execute("UPDATE hardware SET hostname='san-get-new' WHERE asset_serial='CIA-G1'")        # 待重新對上的標記
    db.set_setting(c, "device_scope_layers", "1")
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()

    def digest():
        cc = db.get_connection(dbp)
        try:
            return hashlib.sha256("\n".join(cc.iterdump()).encode("utf-8")).hexdigest()
        finally:
            cc.close()
    before = digest()
    for _ in range(2):
        for kind, url in URLS.items():
            assert client.get(url).status_code == 200, kind
    assert digest() == before
    cc = db.get_connection(dbp)
    assert cc.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='rematch'").fetchone()[0] == 0
    assert [r[0] for r in cc.execute("SELECT machine_key FROM device_scope_mark")] == [k]
    cc.close()


def test_L6_build與apply不寫庫_total_changes不變(conn):
    c = conn
    _hw(c, "CIA-G2", "san-g2", "10.99.75.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-g2")["key"]
    device_scope.set_marks(c, "san", [k], "in_use", "x", "admin")
    c.execute("UPDATE hardware SET hostname='san-g2-new' WHERE asset_serial='CIA-G2'")        # 鍵變了 → 對不到機器
    c.commit()
    n0 = c.total_changes
    m = device_scope.build(c, "san")
    device_scope.apply(c, "san", [], "all", model=m)
    assert c.total_changes == n0 and _g(m, "san-g2-new")["mark"] is None and [o["scope_key"] for o in m["orphans"]] == [k]


def test_L7_管理員再按確定_用組鍵寫_另一把鍵的確認一併收掉_歷史含改前狀態_取消也一併清(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-g3", "CIA-G3", "san-g3b", "CIA-G3b", "10.99.76.20")
    _raw_mark(c, ky, "in_use", ["CIA-G3", "CIA-G3b"], ["10.99.76.20"], ago(1), "甲")            # 只有另一把鍵有確認
    g = _g(device_scope.build(c, "san"), "san-g3")
    assert g["mark"]["key"] == ky and g["key"] == kx and g["mark"]["effective"]
    device_scope.set_marks(c, "san", [kx], "in_use", "乙", "boss")                              # 用組鍵再按一次：另一把鍵收掉
    assert [r[0] for r in c.execute("SELECT machine_key FROM device_scope_mark")] == [kx]
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='rematch'")]
    assert len(h) == 1 and h[0]["machine_key"] == ky and h[0]["before_state"] == "in_use" and h[0]["before_note"] == "甲"
    assert f"<<{ky}>>" in h[0]["note"] and f"<<{kx}>>" in h[0]["note"]
    _raw_mark(c, ky, "in_use", ["CIA-G3", "CIA-G3b"], ["10.99.76.20"], ago(0.5), "丙")
    r = device_scope.clear_marks(c, "san", [kx], "boss")                                          # 取消：兩把鍵的確認一併清
    assert r["affected"] == 2 and sorted(r["keys"]) == sorted([kx, ky])
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0


def test_L8_Q2_一組已有確認_另一把鍵的同狀態確認也對到它_只有一筆生效_其餘在others(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-q2", "CIA-Q2", "san-q2b", "CIA-Q2b", "10.99.77.20")
    device_scope.set_marks(c, "san", [kx], "in_use", "甲", "admin")
    _raw_mark(c, ky, "in_use", ["CIA-Q2", "CIA-Q2b"], ["10.99.77.20"], ago(0.5), "乙")
    m = device_scope.build(c, "san")
    g = _g(m, "san-q2")
    assert g["mark"]["key"] in (kx, ky) and len(g["mark"]["others"]) == 1 and m["orphans"] == [] and device_scope.header(m)["orphan_marks"] == 0
    _raw_mark(c, "ghost-q2", "in_use", ["CIA-Q2", "CIA-Q2b"], ["10.99.77.20"], ago(0.4), "鍵不在這一組")      # 鍵不在這一組 → 不靠序號硬對，列孤兒
    m = device_scope.build(c, "san")
    assert [o["scope_key"] for o in m["orphans"]] == ["ghost-q2"] and len(_g(m, "san-q2")["mark"]["others"]) == 1


def test_L9_Q3_序號對到兩組_不沿用_也不改用位址去猜(conn):
    c = conn
    _hw(c, "CIA-Q3a", "san-q3a", "10.99.78.20")
    _hw(c, "CIA-Q3b", "san-q3b", "10.99.78.30")
    c.commit()
    c.execute("INSERT INTO device_scope_mark (machine_key, kind, state, note, marked_by, marked_at, serials, addrs) "
              "VALUES ('ghost-q3','san','in_use','x','admin',?,?,?)", (ago(1), json.dumps(["CIA-Q3a", "CIA-Q3b"]), json.dumps(["10.99.78.20"])))
    c.commit()
    m = device_scope.build(c, "san")
    assert _g(m, "san-q3a")["mark"] is None and _g(m, "san-q3b")["mark"] is None
    assert [o["scope_key"] for o in m["orphans"]] == ["ghost-q3"]


def test_L10_Q6_收集帳號只有collect_stale也算看到_checked的seen等價於存在性證據(conn):
    c = conn
    _hw(c, "CIA-Q6", "san-q6", "10.99.79.20")
    c.execute("UPDATE hardware SET collect_ok=1, collect_checked_at=? WHERE asset_serial='CIA-Q6'", (ago(20),))   # 超過 7 天、30 天內＝collect_stale
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-q6")
    ev = {e["src"] for e in g["evidence"]}
    assert "account_collect" in ev and _ck(g)["account_collect"]["seen"] is True
    fails, _n, bad = _run_verify(c)
    assert fails == 0, bad


def test_L11_Q9_另一把鍵寫入時組鍵已有確認_只收一次舊鍵_歷史不重複(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-q9", "CIA-Q9", "san-q9b", "CIA-Q9b", "10.99.80.20")
    _raw_mark(c, ky, "in_use", ["CIA-Q9", "CIA-Q9b"], ["10.99.80.20"], ago(1), "舊的")
    _raw_mark(c, kx, "in_use", ["CIA-Q9", "CIA-Q9b"], ["10.99.80.20"], ago(0.1), "新鍵已有")
    device_scope.set_marks(c, "san", [kx], "not_in_use", "再按", "admin")
    rows = [tuple(r) for r in c.execute("SELECT machine_key, state, note FROM device_scope_mark")]
    assert rows == [(kx, "not_in_use", "再按")]
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='rematch'").fetchone()[0] == 1


def test_L12_db_init_ensure在回填之前_任一步出錯整段rollback(tmp_path):
    src = (BACKEND / "db.py").read_text(encoding="utf-8")
    i = src.index("device_scope.ensure_mark_tables(conn)")
    assert i < src.index("device_reach.backfill_alive(conn)"), "ensure_mark_tables 必須排在 backfill_alive 之前"


def test_H5_一筆確認不可同時套到兩台_序號對到兩組就不沿用(conn):
    c = conn
    _hw(c, "CIA-T1", "san-t1", "10.99.54.20")
    _hw(c, "CIA-T2", "san-t2", "10.99.54.20")                     # 共用位址 → 同一組
    c.commit()
    key = _mark_in_use(c, "san-t1")
    c.execute("UPDATE hardware SET hostname='san-t1x', ip='10.99.54.21' WHERE asset_serial='CIA-T1'")
    c.execute("UPDATE hardware SET hostname='san-t2x', ip='10.99.54.22' WHERE asset_serial='CIA-T2'")   # 拆成兩台
    c.commit()
    m = device_scope.build(c, "san")
    t1, t2 = _g(m, "san-t1x"), _g(m, "san-t2x")
    assert t1 is not t2 and t1["mark"] is None and t2["mark"] is None
    assert device_scope.header(m)["orphan_marks"] == 1 and m["orphans"][0]["scope_key"] == key


def test_H6_位址對到兩組也不沿用(conn):
    c = conn
    _hw(c, "CIA-U1", "san-u1", "10.99.55.20")
    c.commit()
    key = _mark_in_use(c, "san-u1")
    c.execute("UPDATE hardware SET hostname='u1-new', asset_serial='CIA-U1new', ip='10.99.55.30' WHERE asset_serial='CIA-U1'")
    c.execute("UPDATE device_scope_mark SET serials='[]', addrs='[\"10.99.55.30\",\"10.99.55.31\"]'")
    _hw(c, "CIA-U2", "san-u2", "10.99.55.31")                      # 另一台也在標記當時的位址裡
    c.commit()
    m = device_scope.build(c, "san")
    assert _g(m, "u1-new")["mark"] is None and _g(m, "san-u2")["mark"] is None and device_scope.header(m)["orphan_marks"] == 1


def test_H7_舊庫的人工確認表補欄_跑兩次標記不變_舊標記沒存序號_請人重新確認(tmp_path):
    p = tmp_path / "old.db"
    db.init_db(p)
    c = db.get_connection(p)
    _hw(c, "CIA-M1", "san-m1", "10.99.56.20")
    c.execute("DROP TABLE device_scope_mark")
    c.execute("CREATE TABLE device_scope_mark (machine_key TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, note TEXT, "
              "marked_by TEXT, marked_at TEXT NOT NULL, PRIMARY KEY (machine_key, kind))")
    key = _g(device_scope.build(c, "san"), "san-m1")["key"]
    c.execute("INSERT INTO device_scope_mark VALUES (?, 'san', 'in_use', '舊的', 'old', ?)", (key, ago(3)))
    c.commit()
    before = [tuple(r) for r in c.execute("SELECT machine_key, kind, state, note, marked_by, marked_at FROM device_scope_mark")]
    c.close()
    for _ in range(2):
        db.init_db(p)
        c = db.get_connection(p)
        assert "serials" in [r[1] for r in c.execute("PRAGMA table_info(device_scope_mark)")]
        assert [tuple(r) for r in c.execute("SELECT machine_key, kind, state, note, marked_by, marked_at FROM device_scope_mark")] == before
        c.close()
    c = db.get_connection(p)
    assert c.execute("SELECT serials FROM device_scope_mark").fetchone()[0] is None          # 舊標記回填不到就留空
    m = device_scope.build(c, "san")
    assert _g(m, "san-m1")["mark"] is None and _g(m, "san-m1")["layer"] == "pending"          # A7：當時沒存序號＝對不上，不往寬鬆方向猜
    assert [o["scope_key"] for o in m["orphans"]] == [key]
    assert c.execute("SELECT serials FROM device_scope_mark").fetchone()[0] is None          # 讀清單不回填（不寫庫）
    device_scope.set_marks(c, "san", [key], "in_use", "舊的", "old")                          # 管理員再按一次才補上序號（同鍵覆寫舊的，歷史有註明）
    r = c.execute("SELECT serials, addrs, state, note FROM device_scope_mark").fetchone()
    assert json.loads(r["serials"]) == ["CIA-M1"] and json.loads(r["addrs"]) == ["10.99.56.20"] and r["state"] == "in_use" and r["note"] == "舊的"
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='overwrite'").fetchone()[0] == 1
    assert _g(device_scope.build(c, "san"), "san-m1")["reason"] == "mark_in_use"
    c.close()


def test_H8_一次最多勾幾台_超過回400(client):
    r = client.post("/api/device-scope/marks", json={"kind": "san", "keys": [f"k{i}" for i in range(501)], "state": "in_use"})
    assert r.status_code == 400
    r = client.post("/api/device-scope/marks/clear", json={"kind": "san", "keys": [f"k{i}" for i in range(501)]})
    assert r.status_code == 400


# ============================================================ (I) 補強：數字核對、頁首、六個突變的最小測試
def test_I1_S1_共用位址不同主機名_合併成一台_數字核對獨立算得出(conn):
    c = conn
    _hw(c, "CIA-R4a", "san-zz", "10.99.60.20")
    _hw(c, "CIA-R4b", "san-aa", "10.99.60.20")
    c.commit()
    m = device_scope.build(c, "san")
    assert len([g for g in m["active"] if "10.99.60.20" in g["ips"]]) == 1
    assert device_scope.header(m)["debug"]["bridge_ok"]
    for layers in ("0", "1"):
        _set(c, "device_scope_layers", layers)
        fails, _n, bad = _run_verify(c)
        assert fails == 0, bad


def test_I2_S1_數字核對抓得到模型算錯台數(conn, monkeypatch):
    real = device_scope.header

    def wrong(model):
        h = real(model)
        h["n_active"] += 1
        h["in_use"] += 1                                          # 三層相加仍然成立，只有獨立算得出來
        return h
    monkeypatch.setattr(device_scope, "header", wrong)
    fails, _n, bad = _run_verify(conn)
    assert fails > 0 and any("獨立" in r["name"] for r in bad)


def test_I3_S4_頁首每個數字都有對應清單範圍_診斷值在debug(conn):
    m = device_scope.build(conn, "san")
    h = device_scope.header(m)
    dbg = h.pop("debug")
    assert set(dbg) >= {"old_rows", "unmapped_legacy", "bridge_ok"}
    scope_of = {"n_active": "all"}
    for k, v in h.items():
        assert v == len(device_scope.list_for(m, scope_of.get(k, k))), k
    assert not ({"old_rows", "unmapped_legacy", "bridge_ok"} & set(h))


def test_I4_R3_舊庫沒有alive欄_逾時不算有回應(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "o.db")
    c.execute("CREATE TABLE device_reach (kind TEXT NOT NULL, ip TEXT NOT NULL, reach_status TEXT, reach_at TEXT, "
              "attempt_at TEXT, attempt_kind TEXT, PRIMARY KEY (kind, ip))")
    for ip, st in (("10.99.70.1", "ok"), ("10.99.70.2", "refused"), ("10.99.70.3", "timeout"), ("10.99.70.4", "unreach")):
        c.execute("INSERT INTO device_reach (kind, ip, reach_status, reach_at) VALUES ('san', ?, ?, ?)", (ip, st, ago(1)))
    got = {e["ip"] for e in device_proof.evidence(c, ago(30), ("san",))}
    assert got == {"10.99.70.1", "10.99.70.2"}


def test_I5_R6_只屬於退役的嘗試位址_不放行測連線(conn):
    c = conn
    _hw(c, "CIA-RT", "san-ret", "10.99.71.20", asset_status="報廢")
    device_reach.record_attempt(c, "san", "10.99.71.20", True, "ok", "t")
    device_reach.record_attempt(c, "san", "10.99.71.99", True, "ok", "t")      # 沒登記但嘗試過：放行
    c.commit()
    out = device_scope.allowed_addresses(c, "san")
    assert "10.99.71.20" not in out and "10.99.71.99" in out


def test_I6_R8_回填不會拿舊時間蓋掉新時間(conn):
    import flash_collector
    c = conn
    flash_collector.ensure(conn)
    new, old = ago(1), ago(9)
    c.execute("INSERT INTO device_reach (kind, ip, alive_at, alive_src) VALUES ('flash','10.99.72.1',?, 'reach')", (new,))
    c.execute("INSERT INTO flash_system (ip, last_attempt_at, last_kind) VALUES ('10.99.72.1', ?, 'auth')", (old,))
    c.commit()
    device_reach.backfill_alive(c)
    assert c.execute("SELECT alive_at, alive_src FROM device_reach WHERE ip='10.99.72.1'").fetchone()[:] == (new, "reach")


def test_I7_S7_開關關時全站rules不含說明3與device_level(conn):
    _switches_off(conn)
    assert not ({"device_level", "_說明3"} & set(existence.compute(conn)["rules"]))
    assert {"device_level", "_說明3"} <= set(existence.compute(conn, device_evidence=True)["rules"])


# ============================================================ (K) W-U139-A3：依據要列出「查了哪些來源」
CHECKED_SOURCES = ["dynassets", "vcenter", "scan", "account_collect", "device_collect", "device_reach"]
A2_LAYERS = {  # A2 完成時（提交 b79e1ea0）seed_san 逐台的分層結果；加欄位前後必須逐台相同
    "san-a|10.99.5.1": ("in_use", "level_device"), "san-b|10.99.5.2": ("suspect", "cia_only_scanned_absent"),
    "san-c|10.99.6.3": ("pending", "cia_only_segment_unscanned"), "san-d|10.99.7.4": ("pending", "cia_only_segment_no_other_alive"),
    "san-f|10.99.5.7,10.99.5.8": ("in_use", "level_device"), "san-g|10.99.5.9": ("suspect", "none_seen_before"),
    "san-h|10.99.5.10,10.99.6.10": ("pending", "cia_only_segment_unscanned"), "sn:ip:10.99.9.9": ("in_use", "collected_unregistered"),
}


def _ck(g):
    return {c["source"]: c for c in g["checked"]}


def test_K1_疑似沒在用_每個來源都有一筆_全沒看到_查過的有時間(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.5.2")
    assert g["layer"] == "suspect" and [c["source"] for c in g["checked"]] == CHECKED_SOURCES
    assert not any(c["seen"] or c["seen_at"] for c in g["checked"])
    ck = _ck(g)
    assert ck["dynassets"]["source_latest"] and ck["dynassets"]["label"] == "DY" and ck["scan"]["source_latest"] and ck["scan"]["covered"] is True
    assert ck["scan"]["label"] == "網路掃描" and ck["vcenter"]["source_latest"] is None            # vCenter 這個庫沒匯過＝沒查過，不是沒看到


def test_K2_在用的設備_看到的來源seen與時間對得上依據(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.5.1")
    c = _ck(g)["device_collect"]
    ev = next(e for e in g["evidence"] if e["src"] == "device_collect")
    assert c["seen"] is True and c["seen_at"] == ev["at"] and c["source_latest"] == ev["at"]
    assert not _ck(g)["scan"]["seen"]


def test_K3_網段沒掃描涵蓋_掃描那筆是沒查過_不算沒看到(conn):
    s = _ck(_by_ip(device_scope.build(conn, "san"), "10.99.6.3"))["scan"]
    assert s["source_latest"] is None and s["covered"] is False and s["seen"] is False and s["seen_at"] is None


def test_K4_合併重複_登記資料全部列出_保管人欄位有才帶(conn):
    c = conn
    c.execute("UPDATE hardware SET custodian='王小明', usage_unit='資訊部' WHERE asset_serial='CIA-S1'")
    c.commit()
    ra = _by_ip(device_scope.build(c, "san"), "10.99.5.1")
    ra = device_scope._registered_as(ra)
    assert ra["serials"] == ["CIA-S1", "CIA-S1b"] and ra["hostnames"] == ["san-a"] and ra["ips"] == ["10.99.5.1"]
    r1 = next(r for r in ra["rows"] if r["asset_serial"] == "CIA-S1")
    r2 = next(r for r in ra["rows"] if r["asset_serial"] == "CIA-S1b")
    assert r1["custodian"] == "王小明" and r1["usage_unit"] == "資訊部" and "custodian" not in r2 and "owner" not in r1


def test_K5_開關關時沒有checked與registered_as_開時每列都有(client):
    client.put("/api/device-scope/settings", json={"device_scope_layers": False, "existence_device_evidence": False})
    j = client.get("/api/san/switches").json()
    assert all("checked" not in str(i) and "registered_as" not in str(i) for i in j["items"]) and "header" not in j
    client.put("/api/device-scope/settings", json={"device_scope_layers": True})
    j = client.get("/api/san/switches").json()
    for i in j["items"]:
        if i.get("unlisted"):
            continue
        assert [c["source"] for c in i["basis"]["checked"]] == CHECKED_SOURCES and "rows" in i["basis"]["registered_as"], i["ip"]


def test_K6_分層結果與A2完成時逐台相同(conn):
    m = device_scope.build(conn, "san")
    assert {g["key"]: (g["layer"], g["reason"]) for g in m["active"]} == A2_LAYERS


def test_K7_以前看過現在沒看到_seen為假_以前的時間放seen_before_at(conn):
    g = _by_ip(device_scope.build(conn, "san"), "10.99.5.9")
    c = _ck(g)["dynassets"]
    ev = next(e for e in g["evidence"] if e["src"] == "inv:dynassets")
    assert c["seen"] is False and c["seen_at"] is None and c["seen_before_at"] == ev["at"] and c["source_latest"]


def test_K8_查證清單不逐台查詢(conn, monkeypatch):
    for i in range(30):
        _hw(conn, f"CIA-X{i}", f"san-x{i}", f"10.99.5.{100 + i}")
    conn.commit()
    n = {"sql": 0}
    real = device_scope._checked

    def counted(g, ctx, reach):
        conn.set_trace_callback(lambda s: n.__setitem__("sql", n["sql"] + 1))
        try:
            return real(g, ctx, reach)
        finally:
            conn.set_trace_callback(None)
    monkeypatch.setattr(device_scope, "_checked", counted)
    m = device_scope.build(conn, "san")
    assert len(m["active"]) >= 38 and n["sql"] == 0


def test_K9_account_collect與device_collect分開_依據來源代碼不重名(conn):
    c = conn
    c.execute("UPDATE hardware SET collect_ok=1, collect_checked_at=? WHERE asset_serial='CIA-S2'", (ago(2),))
    c.commit()
    g = _by_ip(device_scope.build(c, "san"), "10.99.5.2")
    assert [e["src"] for e in g["evidence"]].count("collect") == 0 and any(e["src"] == "account_collect" for e in g["evidence"])
    assert _ck(g)["account_collect"]["seen"] is True and _ck(g)["device_collect"]["seen"] is False


def test_K10_verify_numbers_查證清單矛盾會紅(conn, monkeypatch):
    real = device_scope._checked

    def bad(g, ctx, reach):
        out = real(g, ctx, reach)
        for c in out:
            if c["source"] == "device_collect":
                c["seen"], c["seen_at"] = False, None                     # 依據說看到、查證清單說沒看到
        return out
    monkeypatch.setattr(device_scope, "_checked", bad)
    fails, _n, badl = _run_verify(conn)
    assert fails > 0 and any("查證清單" in r["name"] or "依據" in r["name"] for r in badl)



# ============================================================ (M) W-U139-A5：寧可請人重新確認，不可藏錯
def _raw_mark(c, key, state, serials, addrs, at, note="x", by="admin"):
    c.execute("INSERT INTO device_scope_mark (machine_key, kind, state, note, marked_by, marked_at, serials, addrs) "
              "VALUES (?,'san',?,?,?,?,?,?)", (key, state, note, by, at, json.dumps(serials), json.dumps(addrs)))
    c.commit()


def _mark_ni(c, host, note="已報廢"):
    g = _g(device_scope.build(c, "san"), host)
    device_scope.set_marks(c, "san", [g["key"]], "not_in_use", note, "admin")
    return g["key"]


def test_M0_序號正規化_無效值不拿來對_清單來自設定檔():
    bad = device_scope._invalid_serials()
    assert {"-", "N/A", "NA", "無", "NONE", "NULL", "0"} <= set(bad)
    for v in ("", "   ", None, "-", " - ", "n/a", "N/A", "na", "無", "None", "NULL", "0"):
        assert device_scope._norm_serial(v, bad) is None, v
    assert device_scope._norm_serial(" sn-1 ", bad) == "SN-1"
    assert "invalid_serials" in existence.load_rules()                       # 放在設定檔，不寫死在程式


def test_M1_情境1_同主機名同IP只換序號_鍵相同_舊確認沒在用不生效_列孤兒(conn):
    c = conn
    _scan(c, ago(1), "10.99.81.0/24", ["10.99.81.1"])
    _hw(c, "CIA-M1", "san-m1", "10.99.81.20")
    c.commit()
    k = _mark_ni(c, "san-m1")
    m0 = device_scope.build(c, "san")
    assert _g(m0, "san-m1")["reason"] == "mark_not_in_use" and _g(m0, "san-m1")["mark"]["effective"]       # 正向：登記沒變 → 有效
    c.execute("UPDATE hardware SET asset_serial='CIA-M1-NEW' WHERE asset_serial='CIA-M1'")
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-m1")
    assert g["key"] == k and g["mark"] is None and g["reason"] != "mark_not_in_use"                          # 鍵相同、序號換了 → 不生效
    o = m["orphans"][0]
    assert o["scope_key"] == k and o["reason_text"] == "登記變了，請重新確認" and o["same_key_now"]["hostname"] == "san-m1"
    assert o["same_key_now"]["serials"] == ["CIA-M1-NEW"] and o["state"] == "not_in_use"


def test_M2_情境2_舊機標沒在用未退役_新機共用IP併成一組_不生效(conn):
    c = conn
    _hw(c, "CIA-M2", "san-m2-old", "10.99.82.20")
    c.commit()
    k = _mark_ni(c, "san-m2-old")
    _hw(c, "CIA-M2N", "san-m2-new", "10.99.82.20")                    # 新機沿用同一個 IP → 併成一組
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-m2-new")
    assert len([x for x in m["active"] if "10.99.82.20" in x["ips"]]) == 1 and g is _g(m, "san-m2-old")
    assert g["mark"] is None and g["reason"] != "mark_not_in_use" and [o["scope_key"] for o in m["orphans"]] == [k]
    assert m["orphans"][0]["same_key_now"]["scope_key"] == g["key"]


def test_M3_情境3_無效序號不拿來對(conn):
    c = conn
    _hw(c, "-", "san-m3a", "10.99.83.20")
    _hw(c, "N/A", "san-m3b", "10.99.83.30")
    c.commit()
    m = device_scope.build(c, "san")
    ga, gb = _g(m, "san-m3a"), _g(m, "san-m3b")
    assert ga["serials_n"] == frozenset() and gb["serials_n"] == frozenset()
    assert ga["can_mark_not_in_use"] is False and ga["cannot_reason"] == "這台沒有資產序號，無法確認是哪一台"
    r = device_scope.set_marks(c, "san", [ga["key"]], "not_in_use", "x", "admin")           # 沒有有效序號：不可標沒在用
    assert r["affected"] == 0 and r["rejected"] == [{"key": ga["key"], "reason": "這台沒有資產序號，無法確認是哪一台"}]
    ka = ga["key"]
    device_scope.set_marks(c, "san", [ka], "in_use", "x", "admin")                           # 確定在用沒有這個限制
    assert json.loads(c.execute("SELECT serials FROM device_scope_mark WHERE machine_key=?", (ka,)).fetchone()[0]) == []
    assert _g(device_scope.build(c, "san"), "san-m3a")["reason"] == "mark_in_use"            # 兩邊都沒有效序號＝相等
    _raw_mark(c, "ghost-m3", "in_use", ["-", "n/a"], ["10.99.83.30"], ago(1))                    # 鍵不在任何一組：不靠無效序號、位址去對 san-m3b
    m = device_scope.build(c, "san")
    assert _g(m, "san-m3b")["mark"] is None and [o["scope_key"] for o in m["orphans"]] == ["ghost-m3"]


def test_M4_情境4_兩台共用序號_拆分後只剩一台_沒在用不跨鍵(conn):
    c = conn
    _hw(c, "SHARED-S1", "san-m4a", "10.99.84.20")
    _hw(c, "SHARED-S2", "san-m4b", "10.99.84.20")                      # 共用位址併成一組、序號兩個
    c.commit()
    k = _mark_ni(c, "san-m4a")
    assert json.loads(c.execute("SELECT serials FROM device_scope_mark").fetchone()[0]) == ["SHARED-S1", "SHARED-S2"]
    c.execute("UPDATE hardware SET ip='10.99.84.21' WHERE asset_serial='SHARED-S2'")                              # 拆成兩台
    c.commit()
    m = device_scope.build(c, "san")
    ga, gb = _g(m, "san-m4a"), _g(m, "san-m4b")
    assert ga is not gb and ga["mark"] is None and gb["mark"] is None
    assert ga["reason"] != "mark_not_in_use" and gb["reason"] != "mark_not_in_use" and [o["scope_key"] for o in m["orphans"]] == [k]
    _raw_mark(c, "ghost-m4", "in_use", ["SHARED-S1", "SHARED-S2"], [], ago(1))                                    # 確定在用：序號對到兩組也不沿用
    assert "ghost-m4" in [o["scope_key"] for o in device_scope.build(c, "san")["orphans"]]


def test_M5_情境5_沒登記設備_不可標沒在用_可標確定在用_取消得掉(conn):
    c = conn
    m = device_scope.build(c, "san")
    g = _by_ip(m, "10.99.9.9")
    assert not g["registered"] and g["layer"] == "in_use" and g["can_mark_not_in_use"] is False
    r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "外來設備", "admin")
    assert r["affected"] == 0 and r["rejected"][0]["reason"] == "這台沒有資產序號，無法確認是哪一台"
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0
    device_scope.set_marks(c, "san", [g["key"]], "in_use", "外來設備", "admin")
    m = device_scope.build(c, "san")
    g = _by_ip(m, "10.99.9.9")
    assert g["reason"] == "mark_in_use" and g["mark"]["effective"] and m["orphans"] == []
    r = device_scope.clear_marks(c, "san", [g["key"]], "boss")
    assert r["affected"] == 1 and r["skipped"] == [] and c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='clear'")]
    assert len(h) == 1 and h[0]["before_state"] == "in_use" and h[0]["before_note"] == "外來設備"
    assert _by_ip(device_scope.build(c, "san"), "10.99.9.9")["reason"] == "collected_unregistered"


def test_M6_情境6_標沒在用之後收集成功_不生效_conflict是alive_回到在用且留在待處理(conn):
    c = conn
    k = _mark_ni(c, "san-b")                                                       # 10.99.5.2：只有 CIA、掃描沒看到 → 疑似沒在用，可標
    m = device_scope.build(c, "san")
    g = _g(m, "san-b")
    assert g["reason"] == "mark_not_in_use" and g["mark"]["conflict"] is None and device_scope.header(m)["mark_conflicts"] == 0   # 反向：沒有證據
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.2),))
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-b")
    assert g["layer"] == "in_use" and g["reason"] != "mark_not_in_use" and g["mark"]["effective"] is False
    assert g["mark"]["conflict"] == "alive" and g["mark"]["conflict_source"] == "device_collect" and g["mark"]["conflict_at"]
    assert g["mark"]["conflict_text"].startswith("6.2 收集 ") and "成功收到這台" in g["mark"]["conflict_text"]
    assert g["mark"]["key"] == k and device_scope.header(m)["mark_conflicts"] == 1
    assert [x["key"] for x in device_scope.list_for(m, "mark_conflicts")] == [g["key"]]
    assert g["key"] in {x["key"] for x in device_scope.list_for(m, "work")}          # 留在待處理
    it = device_scope.apply(c, "san", device_reach.attach(c, "san", device_reach._list_items(c, "san")), "mark_conflicts", model=m)
    assert it["total"] and it["header"]["mark_conflicts"] == 1


def test_M6b_確定在用不受之後的活著證據影響_也不算衝突(conn):
    c = conn
    g = _g(device_scope.build(c, "san"), "san-b")
    device_scope.set_marks(c, "san", [g["key"]], "in_use", "x", "admin")
    c.execute("UPDATE device_scope_mark SET marked_at=?", (ago(1),))
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.2),))
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-b")
    assert g["reason"] == "mark_in_use" and g["mark"]["conflict"] is None


def test_M7_情境7_同一組一筆在用一筆沒在用_都不生效_conflict是contradict(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-m7", "CIA-M7", "san-m7b", "CIA-M7b", "10.99.87.20")
    _raw_mark(c, kx, "not_in_use", ["CIA-M7", "CIA-M7b"], ["10.99.87.20"], ago(1), "沒在用")
    _raw_mark(c, ky, "in_use", ["CIA-M7", "CIA-M7b"], [], ago(2), "在用")
    m = device_scope.build(c, "san")
    g = _g(m, "san-m7")
    assert g["mark"]["conflict"] == "contradict" and g["mark"]["effective"] is False and g["reason"] not in ("mark_in_use", "mark_not_in_use")
    assert len(g["mark"]["others"]) == 2 and device_scope.header(m)["mark_conflicts"] == 1
    r = device_scope.clear_marks(c, "san", [g["key"]], "admin")                       # 取消：兩筆一起清
    assert r["affected"] == 2 and device_scope.header(device_scope.build(c, "san"))["mark_conflicts"] == 0


def test_M8_情境8_孤兒清單取消只清那一筆_不清到別組(conn):
    c = conn
    _hw(c, "CIA-M8", "san-m8", "10.99.88.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-m8")["key"]
    device_scope.set_marks(c, "san", [k], "in_use", "對得上的", "admin")
    _raw_mark(c, "ghost-a", "in_use", ["NOPE-1"], [], ago(1))
    _raw_mark(c, "ghost-b", "not_in_use", ["NOPE-2"], [], ago(1))
    r = device_scope.clear_marks(c, "san", ["ghost-a"], "admin", orphan=True)
    assert r["affected"] == 1 and r["keys"] == ["ghost-a"]
    assert sorted(x[0] for x in c.execute("SELECT machine_key FROM device_scope_mark")) == sorted([k, "ghost-b"])
    r = device_scope.clear_marks(c, "san", [k], "admin", orphan=True)                  # 孤兒語意不可清到有對上別組的確認
    assert r["affected"] == 0 and r["skipped"] == [k]
    r = device_scope.clear_marks(c, "san", ["ghost-b"], "admin")                       # A8：沒帶旗標、鍵不是任何一組 → skipped，孤兒還在
    assert r["affected"] == 0 and r["skipped"] == ["ghost-b"] and r["skipped_reason"] == "找不到這台設備，請重新整理"
    r = device_scope.clear_marks(c, "san", ["ghost-b"], "admin", orphan=True)
    assert r["affected"] == 1 and [x[0] for x in c.execute("SELECT machine_key FROM device_scope_mark")] == [k]


def test_M8b_設備列取消_該組沒有對上的確認_一律skipped_不落到刪同鍵孤兒(conn):
    c = conn
    _hw(c, "CIA-M8b", "san-m8b", "10.99.89.20")
    c.commit()
    k = _mark_ni(c, "san-m8b")
    c.execute("UPDATE hardware SET asset_serial='CIA-M8b-NEW' WHERE asset_serial='CIA-M8b'")        # 鍵相同、序號換了 → 孤兒，孤兒鍵＝組鍵
    c.commit()
    r = device_scope.clear_marks(c, "san", [k], "admin", orphan=False)                              # 設備列取消：這組沒有對上的確認
    assert r["affected"] == 0 and r["skipped"] == [k] and c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 1
    r = device_scope.clear_marks(c, "san", [k], "admin", orphan=True)                               # 孤兒取消才清得掉
    assert r["affected"] == 1 and c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0


def test_M9_情境9_同一組換一把鍵寫_用組鍵查歷史_看得到另一把鍵的紀錄(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-m9", "CIA-M9", "san-m9b", "CIA-M9b", "10.99.90.20")
    _raw_mark(c, ky, "in_use", ["CIA-M9", "CIA-M9b"], ["10.99.90.20"], ago(1), "甲")
    device_scope._hist(c, ky, "san", "set", "in_use", "甲", None, None, "admin", ago(1))
    c.commit()
    assert [h["action"] for h in device_scope.mark_history(c, "san", kx)] == ["set"]               # 還沒重按：靠對到的另一把鍵接上
    device_scope.set_marks(c, "san", [kx], "in_use", "乙", "admin")
    hist = device_scope.mark_history(c, "san", kx)
    acts = [(h["action"], h["machine_key"]) for h in hist]
    assert ("set", ky) in acts and ("set", kx) in acts and ("rematch", ky) in acts
    assert any(f"<<{ky}>>" in (h["note"] or "") and f"<<{kx}>>" in (h["note"] or "") for h in hist if h["action"] == "rematch")
    assert [h["action"] for h in device_scope.mark_history(c, "san", ky)].count("set") == 2
    assert device_scope.mark_history(c, "san", "no-such-key") == []


def test_M10_情境10_兩條連線同時一個確認一個取消_後到的放棄_歷史與標記一致(dbp):
    import threading
    c0 = db.get_connection(dbp)
    _hw(c0, "CIA-M10", "san-m10", "10.99.91.20")
    c0.commit()
    k = _g(device_scope.build(c0, "san"), "san-m10")["key"]
    device_scope.set_marks(c0, "san", [k], "in_use", "甲", "admin")
    c0.close()
    res = {}
    bar = threading.Barrier(2)

    def do_set():
        c = db.get_connection(dbp)
        bar.wait()
        try:
            res["set"] = device_scope.set_marks(c, "san", [k], "in_use", "乙", "A")
        except device_scope.MarkConflictError as exc:
            res["set_err"] = str(exc)
        c.close()

    def do_clear():
        c = db.get_connection(dbp)
        bar.wait()
        try:
            res["clear"] = device_scope.clear_marks(c, "san", [k], "B")
        except device_scope.MarkConflictError as exc:
            res["clear_err"] = str(exc)
        c.close()
    ts = [threading.Thread(target=f) for f in (do_set, do_clear)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert ("set" in res) != ("set_err" in res) and ("clear" in res) != ("clear_err" in res)         # 各自要嘛成功、要嘛整批放棄
    assert "set" in res or "clear" in res                                                          # 先拿到鎖的一定成功
    c = db.get_connection(dbp)
    marks = [tuple(r) for r in c.execute("SELECT machine_key, note FROM device_scope_mark")]
    n_clear = c.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='clear'").fetchone()[0]
    n_set = c.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='set'").fetchone()[0]
    assert n_clear == (res["clear"]["affected"] if "clear" in res else 0)                          # 歷史取消筆數＝回傳的 affected
    assert n_set == 1 + (res["set"]["affected"] if "set" in res else 0)
    if "set" in res and "clear" in res:                                                            # 兩個都成功（後到的重新 build 過）：看最後一筆動作
        assert len(marks) == (1 if _set_after_clear(c) else 0)
    elif "clear" in res:
        assert marks == []
    else:
        assert marks == [(k, "乙")]
    for e in (res.get("set_err"), res.get("clear_err")):
        assert e is None or e.startswith(device_scope.CONFLICT_TEXT)
    c.close()


def _set_after_clear(c):
    ids = {r["action"]: r["id"] for r in c.execute("SELECT action, max(id) AS id FROM device_scope_mark_history GROUP BY action")}
    return ids.get("set", 0) > ids.get("clear", 0)


def test_M11_過期快照_鎖內重讀發現被改過_整批放棄回MarkConflictError_什麼都不寫(conn, monkeypatch):
    c = conn
    _hw(c, "CIA-M11", "san-m11", "10.99.92.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-m11")["key"]
    device_scope.set_marks(c, "san", [k], "in_use", "甲", "admin")
    stale = device_scope.build(c, "san")
    device_scope.set_marks(c, "san", [k], "in_use", "乙", "admin")                  # 另一個人先按了：同鍵內容變了
    h0 = c.execute("SELECT COUNT(*) FROM device_scope_mark_history").fetchone()[0]
    monkeypatch.setattr(device_scope, "build", lambda *a, **kw: stale)               # 這個人手上是過期的畫面
    with pytest.raises(device_scope.MarkConflictError, match="資料剛被別人改過，請重新整理"):
        device_scope.clear_marks(c, "san", [k], "B")
    with pytest.raises(device_scope.MarkConflictError):
        device_scope.set_marks(c, "san", [k], "in_use", "丙", "B")
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark_history").fetchone()[0] == h0
    assert [tuple(r) for r in c.execute("SELECT machine_key, note FROM device_scope_mark")] == [(k, "乙")]


def test_M12_set_marks的改前狀態記被覆寫那把鍵自己的內容_覆寫同組其他確認(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-m12", "CIA-M12", "san-m12b", "CIA-M12b", "10.99.93.20")
    _raw_mark(c, kx, "in_use", ["CIA-M12", "CIA-M12b"], [], ago(2), "舊的（組鍵）")
    _raw_mark(c, ky, "in_use", ["CIA-M12", "CIA-M12b"], [], ago(1), "新的（另一把鍵，才是生效的）")
    assert _g(device_scope.build(c, "san"), "san-m12")["mark"]["note"] == "新的（另一把鍵，才是生效的）"
    device_scope.set_marks(c, "san", [kx], "in_use", "改一下", "admin")
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='set'")]
    assert len(h) == 1 and h[0]["before_note"] == "舊的（組鍵）" and h[0]["before_state"] == "in_use"        # A8：改前＝被覆寫那把鍵自己的內容（不是別把鍵的）


def test_M13_覆寫衝突中的確認_改前狀態記它的真實內容(conn):
    c = conn
    k = _mark_ni(c, "san-b")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.2),))
    c.commit()
    r = device_scope.set_marks(c, "san", [k], "not_in_use", "再標一次", "admin")                 # 現在系統看得到 → 拒絕
    assert r["affected"] == 0 and "6.2 收集" in r["rejected"][0]["reason"]
    device_scope.set_marks(c, "san", [k], "in_use", "改成確定在用", "admin")                     # 改標確定在用：改前＝那筆沒生效的
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='set' ORDER BY id DESC")]
    assert h[0]["before_state"] == "not_in_use" and h[0]["before_note"] == "已報廢"            # A8：先前那筆因系統看得到而沒生效，但它是這把鍵既有的列 → 改前記它的真實內容


def test_M14_讀清單不寫庫_有孤兒與衝突時連打兩次GET雜湊不變(client, dbp):
    import hashlib
    c = db.get_connection(dbp)
    k = _mark_ni(c, "san-b")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.2),))
    _raw_mark(c, "ghost-m14", "in_use", ["NOPE"], [], ago(1))
    db.set_setting(c, "device_scope_layers", "1")
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()

    def digest():
        cc = db.get_connection(dbp)
        try:
            return hashlib.sha256("\n".join(cc.iterdump()).encode("utf-8")).hexdigest()
        finally:
            cc.close()
    before = digest()
    for _ in range(2):
        for kind, url in URLS.items():
            assert client.get(url).status_code == 200, kind
    assert digest() == before


def test_M15_端點_孤兒取消帶orphan旗標_歷史端點接得起來(client, dbp):
    c = db.get_connection(dbp)
    _raw_mark(c, "ghost-m15", "not_in_use", ["NOPE"], [], ago(1))
    c.close()
    r = client.post("/api/device-scope/marks/clear", json={"kind": "san", "keys": ["ghost-m15"], "orphan": True})
    assert r.status_code == 200 and r.json()["affected"] == 1 and r.json()["keys"] == ["ghost-m15"]
    h = client.get("/api/device-scope/marks/history", params={"kind": "san", "key": "ghost-m15"}).json()["items"]
    assert [x["action"] for x in h] == ["clear"]


def test_M16_verify_來源清單讀規則_來源整筆消失會紅(conn, monkeypatch):
    real = device_scope._checked

    def drop(g, ctx, reach):
        return [c for c in real(g, ctx, reach) if c["source"] != "vcenter"]            # vcenter 整筆從 checked 消失
    monkeypatch.setattr(device_scope, "_checked", drop)
    fails, _n, badl = _run_verify(conn)
    assert fails > 0 and any("存在性證據代碼" in r["name"] for r in badl)


def test_M17_verify_生效的沒在用所在設備自動判定是在用_會紅(conn, monkeypatch):
    c = conn
    _mark_ni(c, "san-b")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.2),))
    c.commit()
    fails, _n, bad = _run_verify(c)
    assert fails == 0, bad                                                            # 正常：有衝突旗標、不因人工確認分層
    real = device_scope.build

    def cheat(*a, **kw):                                                              # 讓這筆「沒在用」照樣生效，蓋過系統看得到的證據
        m = real(*a, **kw)
        for g in m["active"]:
            if g["mark"] and g["mark"]["conflict"] == "alive":
                g["layer"], g["reason"] = "suspect", "mark_not_in_use"
                g["mark"]["effective"], g["mark"]["conflict"] = True, None
        return m
    monkeypatch.setattr(device_scope, "build", cheat)
    fails, _n, bad = _run_verify(c)
    assert fails > 0 and any("自動判定一定不是在用" in r["name"] for r in bad)


def test_M18_兩種確認同一條對法_序號集合不相等就對不上_沒存序號也一樣(conn):
    c = conn
    _hw(c, "CIA-M18", "san-m18", "10.99.94.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-m18")["key"]
    device_scope.set_marks(c, "san", [k], "in_use", "在用", "admin")
    assert _g(device_scope.build(c, "san"), "san-m18")["reason"] == "mark_in_use"                      # 正向：沒變
    for bad_ser in ("[]", json.dumps(["CIA-M18", "OTHER"]), json.dumps(["OTHER"])):                    # A7：沒存、多一個、不同，一律對不上（不再「不相斥就沿用」）
        c.execute("UPDATE device_scope_mark SET serials=?", (bad_ser,))
        m = device_scope.build(c, "san")
        assert _g(m, "san-m18")["mark"] is None and [o["scope_key"] for o in m["orphans"]] == [k], bad_ser
    c.execute("UPDATE device_scope_mark SET serials=?, state='not_in_use'", (json.dumps(["CIA-M18"]),))   # 兩種確認用同一條對法
    assert _g(device_scope.build(c, "san"), "san-m18")["reason"] == "mark_not_in_use"
    c.execute("UPDATE hardware SET asset_serial='CIA-M18-NEW' WHERE asset_serial='CIA-M18'")
    c.commit()
    m = device_scope.build(c, "san")
    assert _g(m, "san-m18")["mark"] is None and [o["scope_key"] for o in m["orphans"]] == [k]
    assert m["orphans"][0]["same_key_now"]["serials"] == ["CIA-M18-NEW"]


# ============================================================ (N) W-U139-A7：「確認沒在用」絕不蓋過系統看得到的設備
def _dy(c, serial, host, ip, at, key):
    """資產庫登記一台並讓它出現在 DY 匯入裡（at＝那次匯入時間）；另一台 DYN-OTHER 同批出現，讓這批成為「最新一次匯入」。"""
    hid = c.execute("SELECT id FROM hardware WHERE asset_serial=?", (serial,)).fetchone()
    if hid is None:
        _hw(c, serial, host, ip)
        hid = c.execute("SELECT id FROM hardware WHERE asset_serial=?", (serial,)).fetchone()
    oid = c.execute("SELECT id FROM hardware WHERE asset_serial='DYN-OTHER'").fetchone()[0]
    for hid_, k in ((hid[0], key), (oid, key + "-o")):
        c.execute("INSERT INTO source_record (source, source_key, payload, collected_at, resolved_status, resolved_hardware_id) "
                  "VALUES ('dynassets',?,'{}',?, 'new', ?)", (k, at, hid_))
    c.commit()


def _ck_of(g, src):
    return next(x for x in g["checked"] if x["source"] == src)


SIX = ("dynassets", "vcenter", "scan", "account_collect", "device_collect", "device_reach")


def test_N1_情境1_舊機新機都沒有有效序號_同鍵_確認沒在用標不上去(conn):
    c = conn
    _scan(c, ago(1), "10.99.101.0/24", ["10.99.101.1"])
    _hw(c, "-", "san-n1", "10.99.101.20")
    _hw(c, "N/A", "san-n1", "10.99.101.20")                                             # 舊機新機同主機名同位址、序號都無效
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-n1")
    assert g["serials_n"] == frozenset() and g["can_mark_not_in_use"] is False
    r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "x", "admin")
    assert r["affected"] == 0 and r["rejected"] == [{"key": g["key"], "reason": "這台沒有資產序號，無法確認是哪一台"}]
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0 and c.execute("SELECT COUNT(*) FROM device_scope_mark_history").fetchone()[0] == 0


def test_N2_情境2_舊機未刪_無序號新機同IP併成一組_有活著證據不生效_沒有任何證據時仍生效是殘餘風險(conn):
    c = conn
    _scan(c, ago(1), "10.99.102.0/24", ["10.99.102.1"])
    _hw(c, "CIA-N2", "san-n2-old", "10.99.102.20")
    c.commit()
    k = _mark_ni(c, "san-n2-old")
    _hw(c, "-", "san-n2-new", "10.99.102.20")                                           # 新機沒有有效序號，併成同一組；有效序號集合仍相等
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-n2-new")
    assert len(g["hostnames"]) == 2 and g["serials_n"] == frozenset({"CIA-N2"}) and g["key"] == k
    assert g["reason"] == "mark_not_in_use" and g["mark"]["effective"]                    # 殘餘風險：新機沒有任何證據時，舊確認還對得上（報告如實寫明）
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.102.20','sw-n2',?)", (ago(0.1),))   # 新機有任何活著證據
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-n2-new")
    assert g["layer"] == "in_use" and g["mark"]["conflict"] == "alive" and g["mark"]["effective"] is False


ALIVE_SOURCES = ("device_collect", "device_reach", "scan", "account_collect")


def _make_alive(c, src, ip="10.99.5.2", serial="CIA-S2"):
    if src == "device_collect":
        c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES (?,'sw-x',?)", (ip, ago(0.1)))
    elif src == "device_reach":
        device_reach.save_results(c, "san", [{"ip": ip, "status": "ok", "port": 22, "elapsed_s": 0, "at": ago(0.1)}], "t")
    elif src == "scan":
        _scan(c, ago(0.1), ".".join(ip.split(".")[:3]) + ".0/24", [ip, ".".join(ip.split(".")[:3]) + ".50"])
    elif src == "account_collect":
        c.execute("UPDATE hardware SET collect_ok=1, collect_checked_at=? WHERE asset_serial=?", (ago(0.1), serial))
    c.commit()


@pytest.mark.parametrize("src", ALIVE_SOURCES)
def test_N3_情境3_標沒在用後任一來源讓自動判定變在用_不生效_留待處理(conn, src):
    c = conn
    k = _mark_ni(c, "san-b")                                                           # 10.99.5.2：疑似沒在用
    assert _g(device_scope.build(c, "san"), "san-b")["reason"] == "mark_not_in_use"
    _make_alive(c, src)
    m = device_scope.build(c, "san")
    g = _g(m, "san-b")
    assert g["layer"] == "in_use" and g["mark"]["conflict"] == "alive" and g["mark"]["conflict_source"] == src, g["mark"]
    assert g["mark"]["effective"] is False and g["reason"] != "mark_not_in_use" and g["mark"]["key"] == k
    assert device_scope.header(m)["mark_conflicts"] == 1 and g["key"] in {x["key"] for x in device_scope.list_for(m, "work")}


def test_N4_情境4_DY每天重匯的設備_一開始就標不上去_原因講出來源(conn):
    c = conn
    _dy(c, "CIA-N4", "san-n4", "10.99.104.20", ago(1), "n4-d0")
    g = _g(device_scope.build(c, "san"), "san-n4")
    assert _ck_of(g, "dynassets")["seen"] is True and g["can_mark_not_in_use"] is False
    r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "x", "admin")
    assert r["affected"] == 0 and r["rejected"][0]["key"] == g["key"]
    assert r["rejected"][0]["reason"] == f"DY {ago(1)[5:10]} 的匯入裡有這台；不能標沒在用，若來源有誤請先更正來源"
    assert g["cannot_reason"] == r["rejected"][0]["reason"] and c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 0
    for d in (0.6, 0.2):                                                                 # DY 再重匯幾次，一樣標不上去
        _dy(c, "CIA-N4", "san-n4", "10.99.104.20", ago(d), f"n4-d{d}")
        assert device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "x", "admin")["affected"] == 0


def test_N5_情境5_標沒在用後證據過期_自動判定回待確認_確認重新生效(conn):
    c = conn
    k = _mark_ni(c, "san-b")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.1),))
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-b")
    assert g["layer"] == "in_use" and g["mark"]["conflict"] == "alive"
    c.execute("UPDATE san_switch SET collected_at=? WHERE ip='10.99.5.2'", (ago(40),))          # 超過時效 → 不再算看得到
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-b")
    assert g["layer"] == "suspect" and g["reason"] == "mark_not_in_use" and g["mark"]["effective"] and g["mark"]["conflict"] is None
    assert g["mark"]["key"] == k and device_scope.header(m)["mark_conflicts"] == 0


def test_N6_情境6_同鍵換序號後對新機按確認_歷史改前狀態是舊孤兒內容(conn):
    c = conn
    _hw(c, "CIA-N6", "san-n6", "10.99.106.20")
    c.commit()
    k = _mark_ni(c, "san-n6", "舊機報廢")
    c.execute("UPDATE hardware SET asset_serial='CIA-N6-NEW' WHERE asset_serial='CIA-N6'")      # 同鍵、換了序號
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-n6")
    assert g["key"] == k and g["mark"] is None and [o["scope_key"] for o in m["orphans"]] == [k]
    device_scope.set_marks(c, "san", [k], "in_use", "新機在用", "admin")
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history ORDER BY id")]
    sets = [x for x in h if x["action"] == "set"][-1]
    assert sets["before_state"] == "not_in_use" and sets["before_note"] == "舊機報廢"            # 改前記那一列真正的內容
    ow = [x for x in h if x["action"] == "overwrite"]
    assert len(ow) == 1 and ow[0]["machine_key"] == k and ow[0]["note"] == "覆蓋了對不到機器的舊確認"
    assert ow[0]["before_state"] == "not_in_use" and ow[0]["before_note"] == "舊機報廢"
    m = device_scope.build(c, "san")
    assert _g(m, "san-n6")["reason"] == "mark_in_use" and m["orphans"] == []


def test_N7_情境7_設備列取消不會刪到同鍵孤兒(conn):
    c = conn
    _hw(c, "CIA-N7", "san-n7", "10.99.107.20")
    c.commit()
    k = _mark_ni(c, "san-n7")
    c.execute("UPDATE hardware SET asset_serial='CIA-N7-NEW' WHERE asset_serial='CIA-N7'")
    c.commit()
    n_h = c.execute("SELECT COUNT(*) FROM device_scope_mark_history").fetchone()[0]
    r = device_scope.clear_marks(c, "san", [k], "admin")                                          # 預設 orphan=False（設備列取消）
    assert r["affected"] == 0 and r["skipped"] == [k]
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 1 and c.execute("SELECT COUNT(*) FROM device_scope_mark_history").fetchone()[0] == n_h


def test_N8_情境8_兩條連線同時寫_後到的回409_資料一致(client, dbp, monkeypatch):
    c = db.get_connection(dbp)
    k = _g(device_scope.build(c, "san"), "san-c")["key"]
    c.close()
    real = device_scope.build
    state = {"n": 0, "round": 1}

    def racing_build(conn_, kind, *a, **kw):                                                  # 慢的那條：build 完才被別人搶先寫入
        m = real(conn_, kind, *a, **kw)
        if state["n"] == 0:
            state["n"] = 1
            c2 = db.get_connection(dbp)
            device_scope.set_marks(c2, "san", [k], "in_use", "搶先的" + str(state["round"]), "other")
            c2.close()
        return m
    monkeypatch.setattr(device_scope, "build", racing_build)
    r = client.post("/api/device-scope/marks", json={"kind": "san", "keys": [k], "state": "in_use", "note": "慢的"})
    assert r.status_code == 409 and r.json()["detail"] == "資料剛被別人改過，請重新整理"
    c = db.get_connection(dbp)
    assert [tuple(x) for x in c.execute("SELECT machine_key, note, marked_by FROM device_scope_mark")] == [(k, "搶先的1", "other")]
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark_history WHERE action='set'").fetchone()[0] == 1
    c.close()
    state["n"] = 0                                                                              # 取消端點同樣
    state["round"] = 2
    r = client.post("/api/device-scope/marks/clear", json={"kind": "san", "keys": [k]})
    assert r.status_code == 409 and r.json()["detail"] == "資料剛被別人改過，請重新整理"
    c = db.get_connection(dbp)
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 1
    c.close()


def test_N9_情境9_改名_鍵變了_兩種確認都變成對不到機器的確認(conn):
    c = conn
    _hw(c, "CIA-N9a", "san-n9a", "10.99.109.20")
    _hw(c, "CIA-N9b", "san-n9b", "10.99.109.30")
    c.commit()
    ka = _mark_in_use(c, "san-n9a")
    kb = _mark_ni(c, "san-n9b")
    c.execute("UPDATE hardware SET hostname='san-n9a-x' WHERE asset_serial='CIA-N9a'")
    c.execute("UPDATE hardware SET hostname='san-n9b-x' WHERE asset_serial='CIA-N9b'")
    c.commit()
    m = device_scope.build(c, "san")
    assert _g(m, "san-n9a-x")["mark"] is None and _g(m, "san-n9b-x")["mark"] is None
    assert sorted(o["scope_key"] for o in m["orphans"]) == sorted([ka, kb]) and device_scope.header(m)["orphan_marks"] == 2
    assert {o["state"] for o in m["orphans"]} == {"in_use", "not_in_use"} and all(o["reason_text"] == "登記變了，請重新確認" for o in m["orphans"])


def test_N10_情境10_沒登記設備_可標確定在用_不可標沒在用_查證清單看得到掃描證據(conn):
    c = conn
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.110.5','swu',?)", (ago(100),))      # 沒登記、很久以前收過 → 不算在窗口內
    _scan(c, ago(0.5), "10.99.110.0/24", ["10.99.110.5", "10.99.110.1"])
    c.commit()
    m = device_scope.build(c, "san")
    g = _by_ip(m, "10.99.110.5")
    assert not g["registered"] and g["can_mark_not_in_use"] is False and g["cannot_reason"] == "這台沒有資產序號，無法確認是哪一台"
    assert _ck_of(g, "scan")["seen"] is True and _ck_of(g, "scan")["seen_at"][:10] == ago(0.5)[:10]       # 用它自己的鍵與位址查到掃描證據
    assert {x["source"] for x in g["checked"]} == set(SIX)
    r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "x", "admin")
    assert r["affected"] == 0 and r["rejected"][0]["reason"] == "這台沒有資產序號，無法確認是哪一台"
    r = device_scope.set_marks(c, "san", [g["key"]], "in_use", "外來", "admin")
    assert r["affected"] == 1 and _by_ip(device_scope.build(c, "san"), "10.99.110.5")["reason"] == "mark_in_use"


def _ra_group(m, ip):
    return next(x for x in m["retired"] if ip in x["ips"])


def test_N11_情境11_退役登記時效內收得到_只標示_不另算一台_不改任何台數(conn):
    c = conn
    m0 = device_scope.build(c, "san")
    h0 = device_scope.header(m0)
    _hw(c, "CIA-N11a", "san-n11a", "10.99.111.20", asset_status="報廢")
    _hw(c, "CIA-N11b", "san-n11b", "10.99.111.30", asset_status="報廢")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.111.20','sw-a',?)", (ago(2),))
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.111.30','sw-b',?)", (ago(45),))
    c.commit()
    m = device_scope.build(c, "san")
    h = device_scope.header(m)
    ga, gb = _ra_group(m, "10.99.111.20"), _ra_group(m, "10.99.111.30")
    assert ga["retired_alive"]["source"] == "device_collect" and ga["retired_alive"]["at"][:10] == ago(2)[:10]
    assert gb["retired_alive"] is None                                                             # 超過時效：只是退役備查
    assert not any("10.99.111.20" in x["ips"] for x in m["active"])                                 # 不另列一台現役
    assert h["retired_alive"] == 1 and h["retired"] == h0["retired"] + 2
    assert all(h[k] == h0[k] for k in ("n_active", "in_use", "pending", "suspect", "new", "work", "merged"))   # 現役台數、新納入都不變
    assert [x["key"] for x in device_scope.list_for(m, "retired_alive")] == [ga["key"]]
    item = device_scope._decorate(ga, {})
    assert item["basis"]["retired_alive"]["source"] == "device_collect"
    assert item["basis"]["retired_alive_text"] == f"登記是退役，但 {ago(2)[5:10]} 還收得到"
    assert not any(g["reason"] == "retired_but_alive" for g in m["groups"])
    fails, _n, bad = _run_verify(c)
    assert fails == 0, bad


def test_N11b_退役加只有測連線有主機回應_收集表沒有列_也要標示(conn):
    c = conn
    _hw(c, "CIA-N11c", "san-n11c", "10.99.112.20", asset_status="報廢")
    c.commit()
    assert device_scope.build(c, "san")["retired"] and device_scope.header(device_scope.build(c, "san"))["retired_alive"] == 0
    device_reach.save_results(c, "san", [{"ip": "10.99.112.20", "status": "ok", "port": 22, "elapsed_s": 0, "at": ago(1)}], "t")
    m = device_scope.build(c, "san")
    g = _ra_group(m, "10.99.112.20")
    assert g["retired_alive"]["source"] == "device_reach" and device_scope.header(m)["retired_alive"] == 1
    assert not any("10.99.112.20" in x["ips"] for x in m["active"])


def test_N11c_退役設備兩個位址都收得到_頁首只算1(conn):
    c = conn
    _hw(c, "CIA-N11d", "san-n11d", "10.99.113.20,10.99.113.21", asset_status="報廢")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.113.20','a',?)", (ago(3),))
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.113.21','b',?)", (ago(1),))
    c.commit()
    m = device_scope.build(c, "san")
    assert device_scope.header(m)["retired_alive"] == 1 and len([g for g in m["retired"] if g["retired_alive"]]) == 1
    assert _ra_group(m, "10.99.113.20")["retired_alive"]["at"][:10] == ago(1)[:10]                 # 取最新一筆


def test_N11d_退役位址已改配給現役設備_不標在退役組(conn):
    c = conn
    _hw(c, "CIA-N11e", "san-n11e-old", "10.99.114.20", asset_status="報廢")
    _hw(c, "CIA-N11f", "san-n11f-new", "10.99.114.20")                                             # 同一個位址現在是現役設備
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.114.20','a',?)", (ago(1),))
    c.commit()
    m = device_scope.build(c, "san")
    assert _ra_group(m, "10.99.114.20")["retired_alive"] is None and device_scope.header(m)["retired_alive"] == 0
    assert _g(m, "san-n11f-new")["layer"] == "in_use"                                              # 現役那台自己看得到


def test_N11e_沒登記_位址只對得到退役組_維持舊行為併在退役組_靠標示看到(conn):
    c = conn
    h0 = device_scope.header(device_scope.build(c, "san"))
    _hw(c, "CIA-N11g", "san-n11g", "10.99.115.20", asset_status="報廢")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.115.20','a',?)", (ago(1),))
    c.commit()
    m = device_scope.build(c, "san")
    g = _ra_group(m, "10.99.115.20")
    assert g["tbl"] and g["retired_alive"] and not any("10.99.115.20" in x["ips"] for x in m["active"])
    h = device_scope.header(m)
    assert h["n_active"] == h0["n_active"] and h["new"] == h0["new"] and h["retired_alive"] == 1


def test_N12_情境12_只有資產登記說它在_其他來源都沒看到_待確認與疑似沒在用都可標確認沒在用_之後被看到就不生效(conn):
    c = conn
    for host, label in (("san-c", "pending"), ("san-b", "suspect")):                       # 10.99.6.3 待確認；10.99.5.2 疑似沒在用
        g = _g(device_scope.build(c, "san"), host)
        assert g["layer"] == label and g["level"] == "cia_only"                             # CIA 本身不算在用
        assert [x["source"] for x in g["checked"]] == list(SIX) and not any(x["seen"] for x in g["checked"])
        assert g["can_mark_not_in_use"] is True and g["cannot_reason"] is None
        r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "確認沒用", "admin")
        assert r["affected"] == 1 and r["rejected"] == []
        g = _g(device_scope.build(c, "san"), host)
        assert g["layer"] == "suspect" and g["reason"] == "mark_not_in_use" and g["mark"]["effective"] is True
        assert [x["source"] for x in g["checked"]] == list(SIX)                              # 標了之後，查證六筆照樣列得出
    _scan(c, ago(0.1), "10.99.5.0/24", ["10.99.5.2", "10.99.5.50"])                          # 之後掃描看得到 san-b
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.6.3','swc',?)", (ago(0.1),))   # 之後 6.2 收集成功 san-c
    c.commit()
    m = device_scope.build(c, "san")
    for host, src in (("san-b", "scan"), ("san-c", "device_collect")):
        g = _g(m, host)
        assert g["layer"] == "in_use" and g["mark"]["conflict"] == "alive" and g["mark"]["conflict_source"] == src
        assert g["mark"]["effective"] is False and g["key"] in {x["key"] for x in device_scope.list_for(m, "work")}
    assert device_scope.header(m)["mark_conflicts"] == 2


def test_N13_一條對法_matched_by只剩key_basis有can_mark與cannot_reason(client, dbp):
    client.put("/api/device-scope/settings", json={"device_scope_layers": True})
    j = client.get("/api/san/switches").json()
    it = {i["ip"]: i for i in j["items"]}
    assert it["10.99.5.1"]["basis"]["can_mark_not_in_use"] is False and "6.2 收集" in it["10.99.5.1"]["basis"]["cannot_reason"]
    assert it["10.99.6.3"]["basis"]["can_mark_not_in_use"] is True and it["10.99.6.3"]["basis"]["cannot_reason"] is None
    key = it["10.99.6.3"]["scope_key"]
    r = client.post("/api/device-scope/marks", json={"kind": "san", "keys": [key, it["10.99.5.1"]["scope_key"]], "state": "not_in_use", "note": "x"})
    assert r.status_code == 200 and r.json()["affected"] == 1
    rj = r.json()["rejected"]
    assert len(rj) == 1 and rj[0]["key"] == it["10.99.5.1"]["scope_key"] and "6.2 收集" in rj[0]["reason"]
    it2 = next(i for i in client.get("/api/san/switches").json()["items"] if i["ip"] == "10.99.6.3")
    assert it2["basis"]["mark"]["matched_by"] == "key" and it2["layer"] == "suspect"


def test_N14_時間戳在拿到寫鎖之後才取_且鎖內不做build(conn, monkeypatch):
    c = conn
    _hw(c, "CIA-N14", "san-n14", "10.99.114.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-n14")["key"]
    seen = {}
    real_now = device_scope._now
    real_build = device_scope.build

    def now():
        seen.setdefault("now_in_tx", []).append(c.in_transaction)
        return real_now()

    def bld(*a, **kw):
        seen.setdefault("build_in_tx", []).append(c.in_transaction)
        return real_build(*a, **kw)
    monkeypatch.setattr(device_scope, "_now", now)
    monkeypatch.setattr(device_scope, "build", bld)
    device_scope.set_marks(c, "san", [k], "in_use", "x", "admin")
    device_scope.clear_marks(c, "san", [k], "admin")
    assert seen["now_in_tx"] == [True, True] and seen["build_in_tx"] == [False, False]
    assert 0 <= device_scope.LAST_LOCK_SECONDS < 5


def test_N15_A6表結構的開發庫_有seen_sources欄_init_db兩次不出錯_既有標記不變_也不讀它(tmp_path):
    p = tmp_path / "a6.db"
    db.init_db(p)
    c = db.get_connection(p)
    _hw(c, "CIA-N15", "san-n15", "10.99.115.20")
    c.commit()
    k = _g(device_scope.build(c, "san"), "san-n15")["key"]
    device_scope.set_marks(c, "san", [k], "in_use", "x", "admin")
    c.execute("ALTER TABLE device_scope_mark ADD COLUMN seen_sources TEXT")                 # 模擬 A6 的表結構
    c.execute("UPDATE device_scope_mark SET seen_sources='[\"dynassets\"]'")
    c.commit()
    cols = "machine_key, kind, state, note, marked_by, marked_at, serials, addrs"
    before = [tuple(r) for r in c.execute(f"SELECT {cols} FROM device_scope_mark")]
    c.close()
    for _ in range(2):
        db.init_db(p)
        c = db.get_connection(p)
        assert [tuple(r) for r in c.execute(f"SELECT {cols} FROM device_scope_mark")] == before
        assert _g(device_scope.build(c, "san"), "san-n15")["reason"] == "mark_in_use"        # 多出來的欄位不讀、不影響
        c.close()


def test_N16_確定在用不受之後的活著證據影響(conn):
    c = conn
    g = _g(device_scope.build(c, "san"), "san-b")
    device_scope.set_marks(c, "san", [g["key"]], "in_use", "x", "admin")
    for src in ALIVE_SOURCES:
        _make_alive(c, src)
        g = _g(device_scope.build(c, "san"), "san-b")
        assert g["reason"] == "mark_in_use" and g["mark"]["conflict"] is None and g["mark"]["effective"], src


def test_N17_組鍵不看確認_兩把鍵的組標前標後鍵不變(conn):
    c = conn
    g0, kx, ky = _two_key_group(c, "san-n17", "CIA-N17", "san-n17b", "CIA-N17b", "10.99.117.20")
    _raw_mark(c, ky, "in_use", ["CIA-N17", "CIA-N17b"], [], ago(1), "只有另一把鍵有確認")
    assert _g(device_scope.build(c, "san"), "san-n17")["key"] == kx
    device_scope.set_marks(c, "san", [kx], "in_use", "x", "admin")
    assert _g(device_scope.build(c, "san"), "san-n17")["key"] == kx


# ============================================================ (P) W-U139-A8：「看得到」統一成一個判斷（seen_any）
def _multi(c, ip1="10.99.121.20", ip2="10.99.121.21", serial="CIA-P1", host="san-p1", net="10.99.121.0/24"):
    """有登記、兩個位址、網段掃過別台活著 → 自動判定疑似沒在用。"""
    _scan(c, ago(1), net, [net.replace(".0/24", ".1")])
    _hw(c, serial, host, f"{ip1},{ip2}")
    c.commit()


@pytest.mark.parametrize("src", ("scan", "device_collect", "device_reach"))
def test_P1_次要位址被看到_不能標沒在用_已標的不生效_不在疑似沒在用(conn, src):
    c = conn
    _multi(c)
    g = _g(device_scope.build(c, "san"), "san-p1")
    assert g["layer"] == "suspect" and g["can_mark_not_in_use"] is True and g["seen_any"] is False
    n_susp = device_scope.header(device_scope.build(c, "san"))["suspect"]
    k = _mark_ni(c, "san-p1")                                                                       # 還沒被看到時可標、生效
    assert _g(device_scope.build(c, "san"), "san-p1")["reason"] == "mark_not_in_use"
    if src == "scan":
        _scan(c, ago(0.1), "10.99.121.0/24", ["10.99.121.1", "10.99.121.21"])
    elif src == "device_collect":
        c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.121.21','sw',?)", (ago(0.1),))
    else:
        device_reach.save_results(c, "san", [{"ip": "10.99.121.21", "status": "ok", "port": 22, "elapsed_s": 0, "at": ago(0.1)}], "t")
    c.commit()
    m = device_scope.build(c, "san")
    g = _g(m, "san-p1")
    assert g["seen_any"] is True and g["layer"] != "suspect" and g["reason"] != "mark_not_in_use"
    assert g["mark"]["conflict"] == "alive" and g["mark"]["effective"] is False and g["mark"]["key"] == k
    assert g["mark"]["conflict_source"] in ("scan", "device_collect", "device_reach", "account_collect") and g["mark"]["conflict_at"]
    assert g["can_mark_not_in_use"] is False and "不能標沒在用" in g["cannot_reason"]
    assert device_scope.header(m)["mark_conflicts"] == 1 and device_scope.header(m)["suspect"] == n_susp - 1
    if src != "scan":
        assert g["mark"]["conflict_source"] == src and "另一個位址 10.99.121.21" in g["cannot_reason"]
    device_scope.clear_marks(c, "san", [g["key"]], "admin")
    r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "x", "admin")                   # 現在寫入被拒
    assert r["affected"] == 0 and r["rejected"][0]["reason"] == g["cannot_reason"]
    fails, _n, bad = _run_verify(c)
    assert fails == 0, bad


def test_P2_同IP另一列不符合種類比對_證據併到別把鍵_仍看得到(conn):
    c = conn
    _scan(c, ago(1), "10.99.122.0/24", ["10.99.122.1"])
    _hw(c, "SRV-P2", "srv-p2", "10.99.122.30", model="X3650")                                      # 不符合 SAN 種類比對的另一列，同 IP
    _hw(c, "CIA-P2", "san-p2", "10.99.122.30")
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-p2")
    assert len(g["extra_keys"]) == 1 and "srv-p2" in g["extra_keys"][0]                             # 同位址的另一把鍵找得回來
    assert g["seen_any"] is False and g["layer"] in ("suspect", "pending")
    _dy(c, "SRV-P2", "srv-p2", "10.99.122.30", ago(0.5), "p2-d0")                                  # DY 看到的是另一列
    g = _g(device_scope.build(c, "san"), "san-p2")
    assert g["seen_any"] is True and g["can_mark_not_in_use"] is False
    assert g["layer"] != "suspect" and "DY" in g["cannot_reason"]
    r = device_scope.set_marks(c, "san", [g["key"]], "not_in_use", "x", "admin")
    assert r["affected"] == 0 and "DY" in r["rejected"][0]["reason"]


def test_P3_自動判定疑似沒在用但另一把鍵看得到_改列待確認seen_elsewhere(conn, monkeypatch):
    """existence 沒把證據算給這一組的鍵（用 extra_keys 找回來），自動判定本來是疑似沒在用 → 改列待確認、理由碼 seen_elsewhere。"""
    c = conn
    _scan(c, ago(1), "10.99.123.0/24", ["10.99.123.1"])
    _hw(c, "SRV-P3", "srv-p3", "10.99.123.30", model="X3650")
    _hw(c, "CIA-P3x", "san-p3", "10.99.123.30")
    c.commit()
    g0 = _g(device_scope.build(c, "san"), "san-p3")
    assert g0["layer"] == "suspect" and g0["reason"] == "cia_only_scanned_absent"
    n_susp = device_scope.header(device_scope.build(c, "san"))["suspect"]
    _dy(c, "SRV-P3", "srv-p3", "10.99.123.30", ago(0.5), "p3-d0")
    real = device_scope.existence.compute

    def split(conn_, *a, **kw):                                                                      # 讓 existence 把 DY 證據只算給另一把鍵（模擬併到別把鍵）
        out = real(conn_, *a, **kw)
        for mm in out["machines"]:
            if "san-p3" in (mm.get("key") or ""):
                mm["level"], mm["level_label"], mm["score"] = "cia_only", "只有 CIA", 0
                mm["evidence"], mm["last_seen"] = [], {}
        return out
    monkeypatch.setattr(device_scope.existence, "compute", split)
    g = _g(device_scope.build(c, "san"), "san-p3")
    assert g["seen_any"] is True and g["layer"] == "pending" and g["reason"] == "seen_elsewhere"
    assert "DY" in g["reason_text"] and "不能判成疑似沒在用" in g["reason_text"]
    assert device_scope.header(device_scope.build(c, "san"))["suspect"] == n_susp - 1


def test_P3b_看得到的疑似設備_自動分層是待確認_原本是在用或待確認的不變(conn):
    c = conn
    _scan(c, ago(1), "10.99.124.0/24", ["10.99.124.1"])
    _hw(c, "CIA-P3b", "san-p3b", "10.99.124.20")
    c.commit()
    assert _g(device_scope.build(c, "san"), "san-p3b")["reason"] == "cia_only_scanned_absent"      # 沒看到：照舊疑似
    g = _g(device_scope.build(c, "san"), "san-c")                                                  # 待確認（網段沒掃）照舊
    assert g["layer"] == "pending" and g["reason"] == "cia_only_segment_unscanned"
    g = _g(device_scope.build(c, "san"), "san-a")                                                  # 在用照舊
    assert g["layer"] == "in_use" and g["seen_any"] is True


def test_P4_invalid_serials新增字樣後_舊的確認沒在用不再生效(conn, monkeypatch):
    c = conn
    _hw(c, "CIA-INV", "san-p4", "10.99.125.20")
    c.commit()
    k = _mark_ni(c, "san-p4")
    assert _g(device_scope.build(c, "san"), "san-p4")["reason"] == "mark_not_in_use"
    old = device_scope._invalid_serials()
    monkeypatch.setattr(device_scope, "_invalid_serials", lambda: frozenset(old | {"CIA-INV"}))     # 設定檔日後新增這個字樣：兩邊都變空集合
    m = device_scope.build(c, "san")
    g = _g(m, "san-p4")
    assert g["serials_n"] == frozenset() and g["mark"] is None and g["reason"] != "mark_not_in_use"
    assert [o["scope_key"] for o in m["orphans"]] == [k]


def test_P5_device_collect過期_seen為假_原因句不引用過期時間(conn):
    c = conn
    _scan(c, ago(1), "10.99.126.0/24", ["10.99.126.1", "10.99.126.20"])                           # 掃描看得到（有效）
    _hw(c, "CIA-P5", "san-p5x", "10.99.126.20")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.126.20','sw',?)", (ago(40),))   # 6.2 收集 40 天前（過期）
    device_reach.save_results(c, "san", [{"ip": "10.99.126.20", "status": "ok", "port": 22, "elapsed_s": 0, "at": ago(40)}], "t")
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-p5x")
    ck = {x["source"]: x for x in g["checked"]}
    for s_ in ("device_collect", "device_reach"):
        assert ck[s_]["seen"] is False and ck[s_]["seen_at"] is None and ck[s_]["stale"] is True, s_
        assert ck[s_]["seen_before_at"][:10] == ago(40)[:10], s_
    assert ck["scan"]["seen"] is True
    assert g["cannot_reason"].startswith("掃描 ") and ago(40)[5:10] not in g["cannot_reason"]
    assert g["seen_any"] is True


def test_P5b_查證清單只有過期的來源_seen_any為假_仍可標沒在用(conn):
    c = conn
    _scan(c, ago(1), "10.99.127.0/24", ["10.99.127.1"])
    _hw(c, "CIA-P5b", "san-p5b2", "10.99.127.20")
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.127.20','sw',?)", (ago(40),))
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-p5b2")
    assert g["seen_any"] is False and g["can_mark_not_in_use"] is True and g["layer"] == "suspect"


def test_P5c_account_collect只有較舊的收集紀錄_照existence算看得到_但標出是舊的(conn):
    c = conn
    _hw(c, "CIA-P5c", "san-p5c", "10.99.128.20")
    c.execute("UPDATE hardware SET collect_ok=1, collect_checked_at=? WHERE asset_serial='CIA-P5c'", (ago(20),))
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-p5c")
    ac = next(x for x in g["checked"] if x["source"] == "account_collect")
    assert ac["seen"] is True and ac["stale"] is True and "較舊" in ac["label"] and g["seen_any"] is True and g["layer"] == "in_use"


def test_P6_覆寫衝突中的確認與同組其他確認_歷史改前內容正確(conn):
    c = conn
    k = _mark_ni(c, "san-b", "原本的備註")                                                           # 先標沒在用
    c.execute("INSERT INTO san_switch (ip, switch_name, collected_at) VALUES ('10.99.5.2','swb',?)", (ago(0.2),))
    c.commit()
    assert _g(device_scope.build(c, "san"), "san-b")["mark"]["conflict"] == "alive"
    device_scope.set_marks(c, "san", [k], "in_use", "改標確定在用", "admin")                         # 覆寫衝突中的確認
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='set' ORDER BY id DESC")][0]
    assert h["before_state"] == "not_in_use" and h["before_note"] == "原本的備註"
    g0, kx, ky = _two_key_group(c, "san-p6", "CIA-P6", "san-p6b", "CIA-P6b", "10.99.129.20")        # 覆寫同組其他確認
    _raw_mark(c, kx, "in_use", ["CIA-P6", "CIA-P6b"], [], ago(3), "kx 自己的備註")
    _raw_mark(c, ky, "in_use", ["CIA-P6", "CIA-P6b"], [], ago(1), "ky 的備註（生效那筆）")
    device_scope.set_marks(c, "san", [kx], "in_use", "新的", "admin")
    hs = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='set' AND machine_key=?", (kx,))]
    assert hs[-1]["before_note"] == "kx 自己的備註"                                                  # 記被覆寫那把鍵自己的，不是 ky 的
    k2 = "san-new-nothing|10.99.129.99"
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark WHERE machine_key=?", (k2,)).fetchone()[0] == 0


def test_P6b_沒有既有列才記空(conn):
    c = conn
    g = _g(device_scope.build(c, "san"), "san-c")
    device_scope.set_marks(c, "san", [g["key"]], "in_use", "第一次", "admin")
    h = [dict(x) for x in c.execute("SELECT * FROM device_scope_mark_history WHERE action='set'")][0]
    assert h["before_state"] is None and h["before_note"] is None


def test_P7_用舊組鍵或已變孤兒的鍵從設備列取消_skipped_孤兒還在(conn):
    c = conn
    _hw(c, "CIA-P7", "san-p7", "10.99.130.20")
    c.commit()
    k = _mark_in_use(c, "san-p7")
    c.execute("UPDATE hardware SET hostname='san-p7-renamed' WHERE asset_serial='CIA-P7'")           # 改名：舊鍵變孤兒、組鍵換了
    c.commit()
    r = device_scope.clear_marks(c, "san", [k], "admin")                                            # 前端拿著舊鍵從設備列取消
    assert r["affected"] == 0 and r["skipped"] == [k] and r["skipped_reason"] == "找不到這台設備，請重新整理"
    assert c.execute("SELECT COUNT(*) FROM device_scope_mark").fetchone()[0] == 1
    r = device_scope.clear_marks(c, "san", [k], "admin", orphan=True)
    assert r["affected"] == 1


def test_P8_讀取端也擋無序號_確認沒在用的序號集合是空就不生效(conn):
    c = conn
    _hw(c, "-", "san-p8", "10.99.131.20")
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-p8")
    _raw_mark(c, g["key"], "not_in_use", [], [], ago(1), "硬塞的")                                    # 繞過寫入端直接塞一筆
    m = device_scope.build(c, "san")
    g = _g(m, "san-p8")
    assert g["mark"] is None and g["reason"] != "mark_not_in_use" and [o["scope_key"] for o in m["orphans"]] == [g["key"]]
    c.execute("UPDATE device_scope_mark SET state='in_use'")                                        # 確定在用不受此限
    c.commit()
    assert _g(device_scope.build(c, "san"), "san-p8")["reason"] == "mark_in_use"


def test_P3c_另一把鍵看得到_existence沒算給這組_已標的沒在用也不生效(conn, monkeypatch):
    """seen_any 比存在性分層更寬：自動判定不是在用、但查證清單有來源看到 → 已標的「確認沒在用」仍要變 conflict＝alive。"""
    c = conn
    _scan(c, ago(1), "10.99.132.0/24", ["10.99.132.1"])
    _hw(c, "SRV-P3c", "srv-p3c", "10.99.132.30", model="X3650")
    _hw(c, "CIA-P3c", "san-p3c", "10.99.132.30")
    c.commit()
    k = _mark_ni(c, "san-p3c")
    _dy(c, "SRV-P3c", "srv-p3c", "10.99.132.30", ago(0.5), "p3c-d0")
    real = device_scope.existence.compute

    def split(conn_, *a, **kw):
        out = real(conn_, *a, **kw)
        for mm in out["machines"]:
            if "san-p3c" in (mm.get("key") or ""):
                mm["level"], mm["level_label"], mm["score"] = "cia_only", "只有 CIA", 0
                mm["evidence"], mm["last_seen"] = [], {}
        return out
    monkeypatch.setattr(device_scope.existence, "compute", split)
    g = _g(device_scope.build(c, "san"), "san-p3c")
    assert g["auto_layer"] != "in_use" and g["seen_any"] is True
    assert g["mark"]["conflict"] == "alive" and g["mark"]["effective"] is False and g["reason"] != "mark_not_in_use" and g["layer"] != "suspect"


def test_P9_verify抓得到看得到的設備被列成疑似沒在用(conn, monkeypatch):
    real = device_scope.build

    def broken(*a, **kw):
        m = real(*a, **kw)
        for g in m["active"]:
            if g["layer"] == "suspect":
                g["seen_any"] = True                                                                 # 假裝看得到卻仍列疑似（查證清單也跟著改，只剩這條不變式能抓）
                g["checked"][0]["seen"] = True
                break
        return m
    monkeypatch.setattr(device_scope, "build", broken)
    fails, _n, bad = _run_verify(conn)
    assert fails > 0 and any("不是疑似沒在用" in r["name"] for r in bad)


# ============================================================ (Q) W-U139-A9：用序號找回別把鍵的證據，序號要先正規化、無效字樣不用
@pytest.mark.parametrize("bad_sn", ("N/A", "-"))
def test_Q1_無效序號字樣不把別台無關主機的證據算成自己的(conn, bad_sn):
    c = conn
    _scan(c, ago(1), "10.99.141.0/24", ["10.99.141.1"])
    _hw(c, bad_sn, "san-q1", "10.99.141.20")                                              # 序號是無效字樣
    other_sn = bad_sn.lower() + " "                                                        # 序號欄位唯一，所以另一台填「同字樣的不同寫法」
    db.insert_hardware(c, asset_serial=other_sn, hostname="srv-q1-other", ip="10.99.142.5", device_model="X3650")
    _dy(c, other_sn, "srv-q1-other", "10.99.142.5", ago(0.5), "q1-d0")                       # 別台有 DY 證據
    c.commit()
    g = _g(device_scope.build(c, "san"), "san-q1")
    assert g["serials_n"] == frozenset() and g["extra_keys"] == []
    assert g["seen_any"] is False and not any(x["seen"] for x in g["checked"])
    assert g["layer"] == "suspect" and g["can_mark_not_in_use"] is False                  # 沒有效序號：不能標（照 A7 規則），但也沒被別台證據改寫成看得到
    assert g["cannot_reason"] == device_scope.NO_SERIAL_TEXT


def test_Q2_同一台兩列序號只差大小寫與空白_證據掛在另一把鍵_看得到(conn):
    c = conn
    _scan(c, ago(1), "10.99.143.0/24", ["10.99.143.1"])
    _hw(c, "abc123", "san-q2", "10.99.143.20")
    db.insert_hardware(c, asset_serial="ABC123 ", hostname="srv-q2-b", ip="10.99.144.9", device_model="X3650")
    _dy(c, "ABC123 ", "srv-q2-b", "10.99.144.9", ago(0.5), "q2-d0")
    g = _g(device_scope.build(c, "san"), "san-q2")
    assert len(g["extra_keys"]) == 1 and "srv-q2-b" in g["extra_keys"][0]
    assert g["seen_any"] is True and g["can_mark_not_in_use"] is False and g["layer"] != "suspect"


def test_Q3_同序號的現役另一列沒填IP_證據掛在那把鍵_看得到(conn):
    c = conn
    _scan(c, ago(1), "10.99.145.0/24", ["10.99.145.1"])
    _hw(c, "QQ-0003", "san-q3", "10.99.145.20")
    db.insert_hardware(c, asset_serial="qq-0003 ", hostname="srv-q3-noip", ip="", device_model="X3650")
    _dy(c, "qq-0003 ", "srv-q3-noip", "", ago(0.5), "q3-d0")
    g = _g(device_scope.build(c, "san"), "san-q3")
    assert len(g["extra_keys"]) == 1 and g["extra_keys"][0].startswith("sn:")                  # 沒位址的列，鍵由序號組成
    assert g["seen_any"] is True and g["can_mark_not_in_use"] is False


def test_Q3b_沒填IP但已退役的列不當證據來源(conn):
    c = conn
    _scan(c, ago(1), "10.99.146.0/24", ["10.99.146.1"])
    _hw(c, "QQ-0004", "san-q3b", "10.99.146.20")
    db.insert_hardware(c, asset_serial="qq-0004", hostname="srv-q3b-old", ip="", device_model="X3650", asset_status="報廢")
    g = _g(device_scope.build(c, "san"), "san-q3b")
    assert g["extra_keys"] == []


def test_Q4_舊清單列數不變_加了沒填IP列後登記列與頁首不變(conn):
    c = conn
    h0 = device_scope.header(device_scope.build(c, "san"))
    db.insert_hardware(c, asset_serial="cia-s1 ", hostname="srv-noip", ip="", device_model="X3650")
    h1 = device_scope.header(device_scope.build(c, "san"))
    assert h0 == h1
