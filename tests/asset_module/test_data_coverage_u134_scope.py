"""U134（2026-12-18 使用者定口徑「應該只要收已納管的」）：資料覆蓋率的「應收」只算已納管四態，未納管移到範圍外。

- 應收＝有資料＋資料過期＋收集失敗＋已納管尚無資料；未納管跟不支援、排除並排在範圍外，三格各自有筆數、可下鑽。
- 百分比＝有資料 ÷ 應收；應收 0 → None（畫面「—」），不可 0%／100%、不可除以零。
- 「從沒收集過」（1.2 每日異動、摘要信）仍是未納管＋已納管尚無資料，台數不受本次口徑影響。
- verify_numbers 的不變式要抓得到「未納管放回分母」「範圍外漏算未納管」「下鑽與格子不同」「百分比分母用母體」。
全部假資料（10.99.x），不連任何機器。
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import db  # noqa: E402
import data_coverage as dc  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

NOW = datetime.now()
RHEL = "Red Hat Enterprise Linux 9"


def _t(days: float) -> str:
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def _hw(conn, sn, host, ip, os_=RHEL, ok=None, checked=None, err=None):
    db.insert_hardware(conn, asset_serial=sn, hostname=host, ip=ip, os=os_, asset_status="使用中",
                       collect_ok=ok, collect_checked_at=checked, collect_error=err)


def _acct(conn, ip, sn, seen):
    conn.execute("INSERT INTO host_account (ip, asset_serial, username, last_seen, first_seen) VALUES (?,?,?,?,?)",
                 (ip, sn, "root", seen, seen))


def _new(tmp_path, name="u.db"):
    p = tmp_path / name
    db.init_db(p)
    return db.get_connection(p)


def _seed(c):
    """有資料 1、過期 1、收集失敗 1、已納管尚無資料 1、未納管 3、不支援 1（VMware）、排除 1。"""
    _hw(c, "L-OK", "ok01", "10.99.7.1", ok=1, checked=_t(0))
    _acct(c, "10.99.7.1", "L-OK", _t(1))
    _hw(c, "L-STALE", "stale01", "10.99.7.2", ok=1, checked=_t(0))
    _acct(c, "10.99.7.2", "L-STALE", _t(30))
    _hw(c, "L-FAIL", "fail01", "10.99.7.3", ok=1, checked=_t(0))
    c.execute("INSERT INTO collect_ssh_trace (asset_serial, ip, connected, transport_error, cmd_total, cmd_ok, cmd_failed, "
              "collected_at) VALUES ('L-FAIL','10.99.7.3',0,'Connection timed out',0,0,0,?)", (_t(0),))
    _hw(c, "L-PEND", "pend01", "10.99.7.4", ok=1, checked=_t(0))
    for i in (5, 6, 7):
        _hw(c, f"L-UNM{i}", f"unm0{i}", f"10.99.7.{i}")
    _hw(c, "E-1", "esx01", "10.99.7.8", os_="VMware ESXi 8.0.3")
    _hw(c, "L-EXCL", "excl01", "10.99.7.9", ok=1, checked=_t(0))
    db.set_setting(c, "account_exclude_serials", "L-EXCL")
    c.commit()


@pytest.fixture()
def conn(tmp_path):
    c = _new(tmp_path)
    _seed(c)
    yield c
    c.close()


def test_分組_應收只有已納管四態_未納管在範圍外():
    assert dc.IN_SCOPE == (dc.OK, dc.STALE, dc.FAILED, dc.PENDING)
    assert dc.OUT_SCOPE == (dc.UNMANAGED, dc.UNSUPPORTED, dc.EXCLUDED)
    assert len(dc.STATES) == 7 and set(dc.STATES) == set(dc.IN_SCOPE) | set(dc.OUT_SCOPE)
    assert dc.NEVER == (dc.PENDING, dc.UNMANAGED), "從沒收集過的定義不在本單範圍，不可跟著改"


def test_應收不含未納管_百分比分母是應收(conn):
    r = dc.coverage(conn, "account")
    c = r["counts"]
    assert (c["ok"], c["stale"], c["failed"], c["pending"]) == (1, 1, 1, 1)
    assert (c["unmanaged"], c["unsupported"], c["excluded"]) == (3, 1, 1)
    assert r["scope_total"] == 4, "應收＝已納管四態，未納管 3 台不算"
    assert r["out_of_scope"] == 5 and r["out_of_scope_counts"] == {"unmanaged": 3, "unsupported": 1, "excluded": 1}
    assert r["pct"] == 25.0, "1 ÷ 4，不是 1 ÷ 7（含未納管）也不是 1 ÷ 9（母體）"
    assert r["scope_total"] + r["out_of_scope"] == len(r["rows"]) == 9
    assert r["in_scope_states"] == ["ok", "stale", "failed", "pending"]
    assert r["out_scope_states"] == ["unmanaged", "unsupported", "excluded"]
    assert "應收" in r["formula"] and "未納管 3" in r["formula"] and "不支援 1" in r["formula"] and "排除 1" in r["formula"]


def test_下鑽筆數等於格子_應收與範圍外清單(conn):
    r = dc.coverage(conn, "account")
    scope = dc.drill(conn, "account", "scope")["rows"]
    out = dc.drill(conn, "account", "out")["rows"]
    assert len(scope) == r["scope_total"] and not [x for x in scope if x["state"] == dc.UNMANAGED]
    assert len(out) == r["out_of_scope"] and sum(1 for x in out if x["state"] == dc.UNMANAGED) == 3
    for st in dc.STATES:
        assert len(dc.drill(conn, "account", st)["rows"]) == r["counts"][st], st
    assert {x["serial"] for x in dc.drill(conn, "account", "unmanaged")["rows"]} == {"L-UNM5", "L-UNM6", "L-UNM7"}
    never = dc.drill(conn, "account", "never")["rows"]
    assert len(never) == r["counts"]["pending"] + r["counts"]["unmanaged"] == 4


def test_drill_states_與參數檢查():
    assert dc.drill_states("scope") == {"ok", "stale", "failed", "pending"}
    assert dc.drill_states("out") == {"unmanaged", "unsupported", "excluded"}
    assert dc.drill_states("never") == {"pending", "unmanaged"}
    assert dc.drill_states("unmanaged") == {"unmanaged"}
    with pytest.raises(ValueError):
        dc.drill_states("bogus")


def test_全部未納管_應收0_百分比不給數字也不除以零(tmp_path):
    c = _new(tmp_path)
    for i in (1, 2, 3):
        _hw(c, f"U-{i}", f"u0{i}", f"10.99.8.{i}")
    c.commit()
    for kind in dc.KINDS:
        r = dc.coverage(c, kind)
        assert r["scope_total"] == 0 and r["pct"] is None, kind
        assert r["out_of_scope"] == 3 == len(r["rows"]), kind      # 基線偏移是「排除」、效能圖表是「不支援」，其餘是未納管
    r = dc.coverage(c, "account")
    assert r["counts"]["unmanaged"] == 3 and r["valid"] == 0
    c.close()


def test_只有不支援_應收0_百分比不給數字(tmp_path):
    c = _new(tmp_path)
    _hw(c, "E-1", "esx01", "10.99.8.11", os_="VMware ESXi 8.0.3")
    _hw(c, "N-1", "sw01", "10.99.8.12", os_="Cisco IOS XE")
    c.commit()
    r = dc.coverage(c, "account")
    assert r["counts"]["unsupported"] == 2 and r["scope_total"] == 0 and r["pct"] is None
    assert r["out_of_scope_counts"] == {"unmanaged": 0, "unsupported": 2, "excluded": 0}
    c.close()


def test_從沒收集過台數不受口徑影響(conn):
    import daily_digest as dd
    nc = dd.never_collected(conn)
    r = dc.coverage(conn, dd.NEVER_KIND)
    assert nc["count"] == r["counts"]["unmanaged"] + r["counts"]["pending"]
    assert nc["unmanaged"] == r["counts"]["unmanaged"] and nc["pending"] == r["counts"]["pending"]


def test_作業系統未知的未納管主機_不進應收(tmp_path):
    """W-FIX-B（審查突變 B2）：作業系統未知、從沒納管成功的主機＝未納管（範圍外），不可偷偷放回應收。"""
    c = _new(tmp_path)
    _hw(c, "U-UNK", "unk01", "10.99.8.31", os_="")
    _hw(c, "L-PEND", "pend01", "10.99.8.32", ok=1, checked=_t(0))
    c.commit()
    for kind in ("account", "software", "service", "eos_sw"):
        r = dc.coverage(c, kind)
        row = next(x for x in r["rows"] if x["serial"] == "U-UNK")
        assert row["family"] == "未知" and row["state"] == dc.UNMANAGED, (kind, row)
        assert r["scope_total"] == 1 and r["counts"]["unmanaged"] == 1, (kind, r["counts"])
    c.close()


def test_單台判定不變_主機履歷頁籤(conn):
    """for_host 只回這台落哪一格，不受分母改動影響（未納管的仍是未納管）。"""
    import v2_hosts
    keys = {m["serial"]: m["key"] for m in v2_hosts.machines(conn)}
    st = dc.for_host(conn, keys["L-UNM5"], "account")
    assert st["state"] == dc.UNMANAGED and st["state_label"] == "未納管"
    assert dc.for_host(conn, keys["L-OK"], "account")["state"] == dc.OK


# ---------------------------------------------------------------- verify_numbers：正常全綠、造假會紅
def _vn_fails_with(conn, monkeypatch, mutate):
    import verify_numbers as vn
    real = dc.coverage

    def fake(c, kind, now=None):
        out = real(c, kind, now)
        if kind == "account":
            mutate(out)
        return out
    before, start = vn.FAILS, len(vn.RESULTS)
    monkeypatch.setattr(dc, "coverage", fake)
    try:
        vn.check_data_coverage(conn)
        return {x["name"] for x in vn.RESULTS[start:] if x["ok"] is False and x["page"] == "資料覆蓋率[account]"}
    finally:
        monkeypatch.setattr(dc, "coverage", real)
        vn.FAILS = before


#: 不變式名稱（改寬任何一條，對應的造假測試就會紅）
N_SCOPE = "應收 = 有資料＋資料過期＋收集失敗＋已納管尚無資料"
N_OUT = "範圍外 = 未納管＋不支援＋排除"
N_PCT = "百分比 = 有資料 ÷ 應收（應收 0 不給百分比）"
N_ALL7 = "七種狀態齊全、各格相加 = 母體台數"
N_UNM = "未納管不在應收內（下鑽「應收」清單也沒有）"
N_DRILL = "應收／範圍外兩個總數 = 下鑽筆數"


def test_verify_numbers_新口徑全綠(conn):
    import verify_numbers as vn
    before, checks = vn.FAILS, vn.CHECKS
    vn.check_data_coverage(conn)
    assert vn.FAILS == before, [x for x in vn.RESULTS if x["ok"] is False][-5:]
    names = {x["name"] for x in vn.RESULTS[-(vn.CHECKS - checks):]}
    for want in (N_SCOPE, N_UNM, N_ALL7, N_PCT, N_DRILL, N_OUT):
        assert want in names, want


def test_verify_numbers_未納管放回分母會紅(conn, monkeypatch):
    def m(o):
        o["scope_total"] += o["counts"]["unmanaged"]
        o["out_of_scope"] -= o["counts"]["unmanaged"]
        o["pct"] = round(o["valid"] * 100.0 / o["scope_total"], 1)
    bad = _vn_fails_with(conn, monkeypatch, m)
    assert {N_SCOPE, N_PCT, N_OUT, N_DRILL} <= bad, bad


def test_verify_numbers_範圍外漏算未納管會紅(conn, monkeypatch):
    def m(o):
        o["out_of_scope"] = o["counts"]["unsupported"] + o["counts"]["excluded"]
    bad = _vn_fails_with(conn, monkeypatch, m)
    assert {N_OUT, N_DRILL} <= bad, bad


def test_verify_numbers_百分比分母用母體會紅(conn, monkeypatch):
    def m(o):
        o["pct"] = round(o["valid"] * 100.0 / len(o["rows"]), 1)
    assert N_PCT in _vn_fails_with(conn, monkeypatch, m)


def test_verify_numbers_應收0卻給0百分比會紅(tmp_path, monkeypatch):
    c = _new(tmp_path)
    _hw(c, "U-1", "u01", "10.99.8.21")
    c.commit()

    def m(o):
        o["pct"] = 0.0
    assert N_PCT in _vn_fails_with(c, monkeypatch, m)
    c.close()


def test_verify_numbers_下鑽清單與格子不同會紅(conn, monkeypatch):
    real = dc.drill_states
    monkeypatch.setattr(dc, "drill_states", lambda s: real(s) | ({dc.UNMANAGED} if s == "scope" else set()))
    bad = _vn_fails_with(conn, monkeypatch, lambda o: None)
    assert {N_UNM, N_DRILL} <= bad, bad


N_UNK = "作業系統未知不算不支援（留在分母）"


def test_verify_numbers_作業系統未知算成不支援會紅(conn, monkeypatch):
    """W-FIX-B（審查突變 B3）：這條不變式不可改成恆真。造一台作業系統未知卻落「不支援」，一定要紅。"""
    def m(o):
        x = next(r for r in o["rows"] if r["state"] == dc.UNMANAGED)
        x["family"], x["state"] = "未知", dc.UNSUPPORTED
        o["counts"][dc.UNMANAGED] -= 1
        o["counts"][dc.UNSUPPORTED] += 1
    assert N_UNK in _vn_fails_with(conn, monkeypatch, m)


def test_verify_numbers_作業系統未知不算不支援_正常時是綠的(conn):
    import verify_numbers as vn
    before, start = vn.FAILS, len(vn.RESULTS)
    try:
        vn.check_data_coverage(conn)
        hit = [x for x in vn.RESULTS[start:] if x["name"] == N_UNK]
    finally:
        vn.FAILS = before
    assert hit and all(x["ok"] is True for x in hit)


def test_verify_numbers_少一種狀態會紅(conn, monkeypatch):
    def m(o):
        o["counts"].pop("unmanaged")
    assert N_ALL7 in _vn_fails_with(conn, monkeypatch, m)


# ---------------------------------------------------------------- API：格子＝下鑽
@pytest.fixture()
def client(tmp_path):
    p = tmp_path / "api.db"
    db.init_db(p)
    c = db.get_connection(p)
    _seed(c)
    c.close()

    def _get_db():
        x = db.get_connection(p)
        try:
            yield x
        finally:
            x.close()

    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "v", "role": "viewer"}
    try:
        yield TestClient(api.app, raise_server_exceptions=False)
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


def test_API_應收與範圍外三格都點得開(client):
    j = client.get("/api/v2/coverage", params={"kind": "account"}).json()
    assert j["scope_total"] == 4 and j["pct"] == 25.0 and j["out_of_scope"] == 5
    for st in ("unmanaged", "unsupported", "excluded"):
        d = client.get("/api/v2/coverage", params={"kind": "account", "state": st}).json()
        assert len(d["rows"]) == j["counts"][st] == j["out_of_scope_counts"][st], st
    assert len(client.get("/api/v2/coverage", params={"kind": "account", "state": "scope"}).json()["rows"]) == 4
    assert len(client.get("/api/v2/coverage", params={"kind": "account", "state": "out"}).json()["rows"]) == 5
