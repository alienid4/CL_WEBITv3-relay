"""每週自動範圍「試算」與點漏斗數字看清單：整次共用一份登記索引（W-WK2，2026-12-31）。

正式機試算轉了近 3 分鐘沒結果：建議排除段裡每個位址都整表重建一次資產索引。
改共用之後**逐位址結果必須完全不變**（VMware 天條、排除網段判定）。
"""
import contextlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly as dw  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

REAL_SSH_GATE = True   # 驗的就是真的資格判定，不吃 conftest 的預設放行
LINUX = "Red Hat Enterprise Linux 8"
#: 建議排除段裡應該放回（已納管、不是 VMware）的
OK_IPS = ["10.99.3.1", "10.99.3.2"]
#: 只靠 vCenter 名單比對（vmware_targets）才擋得下來的
LIST_ONLY = ["10.99.3.10", "10.99.3.11", "10.99.3.22", "10.99.3.30"]


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    rows = [("A", "10.99.3.1", "host-a"), ("B", "10.99.3.2", "host-b"),
            ("C", "10.99.3.10", "host-c"),                 # 位址在 vCenter 名單
            ("D", "10.99.3.11", "listed-esx.corp.test"),   # 登記的主機名在名單
            ("E", "10.99.3.22,10.99.3.23", "host-e")]      # 同一格另一個位址在名單
    for sn, ip, host in rows:
        c.execute("INSERT INTO hardware (asset_serial, ip, hostname, os, collect_ok, asset_status, created_at) "
                  "VALUES (?,?,?,?,1,'使用中','2025-01-01 00:00:00')", (sn, ip, host, LINUX))
    for i, h in enumerate(["10.99.3.10", "listed-esx.corp.test", "10.99.3.23"]):
        c.execute("INSERT INTO source_record (source, source_key, payload) VALUES ('vcenter', ?, ?)",
                  (str(i), json.dumps({"esxi_host": h})))
    # 另一筆 ESXi 登記的主機名欄填的就是這個位址（自動建的登記常這樣）：只有「主機名對照」對得到
    for sn, ip, host, os_, ok in [("F", "10.99.3.30", "host-f", LINUX, 1),
                                  ("G", "10.99.8.8", "10.99.3.30", "VMware ESXi 8", None)]:
        c.execute("INSERT INTO hardware (asset_serial, ip, hostname, os, collect_ok, asset_status, created_at) "
                  "VALUES (?,?,?,?,?,'使用中','2025-01-01 00:00:00')", (sn, ip, host, os_, ok))
    c.execute("INSERT INTO network_segment (cidr, raw_cidr, category, environment, scan_excluded) "
              "VALUES ('10.99.3.0/24','10.99.3.0/24','SERVER','測試',1)")
    c.commit()
    yield c
    c.close()


def _count(monkeypatch, name):
    calls = []
    real = getattr(oe, name)

    def spy(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(oe, name, spy)
    return calls


@pytest.mark.parametrize("adv", [False, True])
def test_試算整次只建一次登記索引(conn, monkeypatch, adv):
    index = _count(monkeypatch, "_hw_index")
    names = _count(monkeypatch, "_esxi_host_names")
    dw.auto_range(conn, [], adv, count_managed=True)
    assert len(index) == 1 and len(names) == 1, (len(index), len(names))


@pytest.mark.parametrize("adv", [False, True])
def test_結果跟逐位址重建完全相同_名單上的照擋(conn, monkeypatch, adv):
    shared = dw.auto_range(conn, [], adv, with_lists=True, count_managed=True)
    with monkeypatch.context() as m:
        m.setattr(oe, "use_vmware_index", lambda c: contextlib.nullcontext())
        plain = dw.auto_range(conn, [], adv, with_lists=True, count_managed=True)
    assert shared == plain
    assert [ip for ip, _ in shared["lists"]["advice_managed"]] == OK_IPS
    assert not set(LIST_ONLY) & set(shared["ips"])


def test_共用索引不會被前一個位址改髒(conn):
    ips = OK_IPS + LIST_ONLY + ["10.99.3.23"]
    alone = [bool(oe.vmware_targets(conn, [ip], resolve=False)) for ip in ips]
    assert alone == [False, False, True, True, True, True, True]
    with oe.use_vmware_index(conn):
        for _ in range(3):
            assert [bool(oe.vmware_targets(conn, [ip], resolve=False)) for ip in ips] == alone


def test_點漏斗數字看清單也只建一次(conn, monkeypatch):
    index = _count(monkeypatch, "_hw_index")
    out = dw.detail(conn, "never_probed", envs="", advice_managed=False)
    assert len(index) == 1 and out["total"] == len(out["items"])


def test_範圍結束後看得到新資料(conn):
    with oe.use_vmware_index(conn):
        assert not oe.vmware_targets(conn, ["10.99.3.1"], resolve=False)
    conn.execute("INSERT INTO source_record (source, source_key, payload) VALUES ('vcenter','new',?)",
                 (json.dumps({"esxi_host": "10.99.3.1"}),))
    conn.commit()
    assert oe.vmware_targets(conn, ["10.99.3.1"], resolve=False)
    assert dw.auto_range(conn, [], True)["ips"] == ["10.99.3.2", "10.99.8.8"]   # 8.8 不在排除段


def test_索引第一次建不起來_照舊當判不出來_下一個再試(conn, monkeypatch):
    real = oe._hw_index
    calls = []

    def flaky(c):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("假的讀取失敗")
        return real(c)

    monkeypatch.setattr(oe, "_hw_index", flaky)
    with oe.use_vmware_index(conn), cd._use_asset_index(conn):
        got = [cd._ssh_onboarded(conn, ip, None) for ip in OK_IPS]
    assert got == [False, True], "判不出來＝不試；失敗不可以被記成空索引"


def test_實際收集不用試算的共用索引(conn, monkeypatch):
    """U235④：收集當下每一台照舊重讀登記（人剛改成 VMware 的要擋得到）。"""
    seen = []
    real = cd._do_import

    def imp(c, ip, asset):
        seen.append(oe._VM_INDEX.get())
        return real(c, ip, asset)

    monkeypatch.setattr(cd, "_do_import", imp)
    cd.run_dispatch(conn, "10.99.200.1-3", prober=lambda ip: None, batch_size=10)
    assert seen == [None, None, None]


def test_別條連線不共用索引(conn, tmp_path, monkeypatch):
    other = db.get_connection(tmp_path / "t.db")
    index = _count(monkeypatch, "_hw_index")
    try:
        with oe.use_vmware_index(conn):
            oe.vmware_targets(conn, ["10.99.3.1"])
            oe.vmware_targets(conn, ["10.99.3.2"])
            assert len(index) == 1
            oe.vmware_targets(other, ["10.99.3.1"])
            oe.vmware_targets(other, ["10.99.3.1"])
        assert len(index) == 3, len(index)
    finally:
        other.close()
