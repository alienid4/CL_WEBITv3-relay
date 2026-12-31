"""2.123.0 B2：登記的位址欄是「沒填」的寫法（-、N/A、空白…）時，指名收集與批次收集**不試連線**。

起因：2.122.x 審查實跑——位址欄寫 `-` 或 `N/A` 的登記走指名收集（collect_facts_into_assets only_serial）或
批次收集（collect_facts_into_assets 不指名）時，程式拿那個字當連線目標試一次（名稱解析失敗、照實記失敗）。
規則：佔位字＝onboard_eligibility.is_blank_name（不改它）；`na`、`n.a.` 不算佔位字，行為不變（照名字處理）。
回的原因沿用 onboard_eligibility.NO_TARGET_WHY（位址、主機名都沒有）；主機名有值時位址仍是空的，沿用「沒有 IP」那句。

例子位址一律 10.99.x、主機名虛構；收集、平台判斷、名稱解析、socket 全換成會記錄的假函式，斷言零次連線。
"""
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import fleet_cache  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

RHEL = "Red Hat Enterprise Linux 9.4"
BLANK_IPS = ["-", "--", "N/A", "n/a", "無", "不明", "未知", " - "]
NAMES = ["srv-app01", "", "N/A"]          # 主機名有值、空白、佔位字


@pytest.fixture
def net(monkeypatch):
    """最底層都換成會記錄的假函式：facts 收集、WinRM 收集、平台判斷、名稱解析、socket。"""
    import facts_collector

    calls: list = []
    monkeypatch.setattr(oe, "_resolve_ips", lambda p: (calls.append(("dns", p)) or set()))
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: (calls.append(("rev", ip)) or set()))
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda *a, **k: (calls.append(("platform", a[1])) or "linux"))
    monkeypatch.setattr(manage_state, "_runner_for", lambda ip, *a, **k: (calls.append(("runner", ip)) or (lambda cmd: "")))
    monkeypatch.setattr(manage_state, "_save_trace", lambda *a, **k: None)
    monkeypatch.setattr(manage_state, "_collect_windows", lambda c, ip, s, f: (calls.append(("winrm", ip)) or None))

    def fake_collect(run, ip, platform):
        calls.append(("collect", ip))
        return {"hostname": "x", "os": RHEL}
    monkeypatch.setattr(facts_collector, "collect", fake_collect)

    def no_sock(*a, **k):
        calls.append(("socket", a[:1]))
        raise OSError("測試不准連線")
    monkeypatch.setattr(socket, "create_connection", no_sock)
    monkeypatch.setattr(socket.socket, "connect", lambda self, *a: no_sock(*a))
    return calls


def _conn(tmp_path, ip, hostname):
    fleet_cache.clear()
    p = tmp_path / f"w{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("INSERT INTO hardware (asset_serial, ip, hostname, os, asset_status, collect_ok) VALUES (?,?,?,?,?,1)",
              ("H1", ip, hostname, RHEL, "使用中"))
    c.commit()
    fleet_cache.clear()
    return c


def _connects(calls):
    return [x for x in calls if x[0] in ("collect", "runner", "winrm", "socket", "platform")]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("ip", BLANK_IPS)
def test_指名_位址是佔位字_不試連線(tmp_path, net, ip, name):
    c = _conn(tmp_path, ip, name)
    try:
        r = manage_state.collect_facts_into_assets(c, only_serial="H1")
    finally:
        c.close()
    assert _connects(net) == [], net
    assert r["updated"] == 0 and r["candidates"] == 0
    f = r["failed"][0]
    if oe.is_blank_name(name):
        assert (f["skipped"], f["error"]) == ("error", oe.NO_TARGET_WHY)
    else:
        assert f["skipped"] == "no_ip" and "沒有 IP" in f["error"]


@pytest.mark.parametrize("name", NAMES)
def test_指名_位址空白_照舊沒有IP_不試連線(tmp_path, net, name):
    c = _conn(tmp_path, "   ", name)
    try:
        r = manage_state.collect_facts_into_assets(c, only_serial="H1")
    finally:
        c.close()
    assert _connects(net) == []
    assert r["failed"][0]["skipped"] == "no_ip"


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("ip", BLANK_IPS)
def test_批次_位址是佔位字_不試連線(tmp_path, net, ip, name):
    c = _conn(tmp_path, ip, name)
    try:
        r = manage_state.collect_facts_into_assets(c)
    finally:
        c.close()
    assert _connects(net) == [], net
    assert r["updated"] == 0 and r["candidates"] == 0
    f = r["failed"][0]
    assert f["asset_serial"] == "H1"
    if oe.is_blank_name(name):
        assert (f["skipped"], f["error"]) == ("error", oe.NO_TARGET_WHY)
    else:
        assert f["skipped"] == "no_ip"


def test_批次_佔位字那筆跳過_其他正常的照收(tmp_path, net):
    c = _conn(tmp_path, "-", "")
    c.execute("INSERT INTO hardware (asset_serial, ip, hostname, os, asset_status, collect_ok) VALUES (?,?,?,?,?,1)",
              ("H2", "10.99.9.31", "srv-app02", RHEL, "使用中"))
    c.commit()
    try:
        r = manage_state.collect_facts_into_assets(c)
    finally:
        c.close()
    assert ("collect", "10.99.9.31") in net
    assert [x for x in _connects(net) if x[1] == "-"] == []
    assert r["candidates"] == 1 and r["updated"] == 1


ESXI = "VMware ESXi 7.0.3"


def _conn_row(tmp_path, ip, hostname, os_, status):
    fleet_cache.clear()
    p = tmp_path / f"v{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("INSERT INTO hardware (asset_serial, ip, hostname, os, asset_status, collect_ok) VALUES (?,?,?,?,?,1)",
              ("H1", ip, hostname, os_, status))
    c.commit()
    fleet_cache.clear()
    return c


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("ip", ["-", "N/A", "無"])
def test_指名_VMware加佔位字_原因是vmware_不是沒有IP(tmp_path, net, ip, name):
    """審查 F1：順序是退役→VMware→佔位字；ESXi 位址寫 `-` 照 2.122.1 回 vmware，且零次連線。"""
    c = _conn_row(tmp_path, ip, name, ESXI, "使用中")
    try:
        r = manage_state.collect_facts_into_assets(c, only_serial="H1")
    finally:
        c.close()
    assert _connects(net) == [], net
    assert r["candidates"] == 0
    assert r["failed"][0]["skipped"] == "vmware"


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("ip", ["-", "N/A", "無"])
def test_批次_VMware加佔位字_原因是vmware_不是沒有IP(tmp_path, net, ip, name):
    c = _conn_row(tmp_path, ip, name, ESXI, "使用中")
    try:
        r = manage_state.collect_facts_into_assets(c)
    finally:
        c.close()
    assert _connects(net) == [], net
    assert r["candidates"] == 0
    assert [(f["asset_serial"], f["skipped"]) for f in r["failed"]] == [("H1", "vmware")]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("os_", [RHEL, ESXI])
@pytest.mark.parametrize("ip", ["-", "N/A", "無"])
def test_指名_退役加佔位字_原因是retired(tmp_path, net, ip, os_, name):
    c = _conn_row(tmp_path, ip, name, os_, "報廢")
    try:
        r = manage_state.collect_facts_into_assets(c, only_serial="H1")
    finally:
        c.close()
    assert _connects(net) == [], net
    assert r["candidates"] == 0
    assert r["failed"][0]["skipped"] == "retired"


def _vc_list(c, *names):
    import json

    for n in names:
        c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": n}),))
    c.commit()
    fleet_cache.clear()


@pytest.mark.parametrize("ip", ["-", "N/A"])
def test_批次_OS空白_位址佔位字_主機名在vCenter名單上_原因vmware(tmp_path, net, ip):
    """2.123.0 複審 G3：作業系統欄空白、位址是佔位字、主機名在 vCenter ESXi 名單上 → 批次收集原因 vmware、零次連線。"""
    c = _conn_row(tmp_path, ip, "esx-vc-07", "", "使用中")
    _vc_list(c, "esx-vc-07.example.local")
    try:
        r = manage_state.collect_facts_into_assets(c)
    finally:
        c.close()
    assert _connects(net) == [], net
    assert [(f["asset_serial"], f["skipped"]) for f in r["failed"]] == [("H1", "vmware")]


@pytest.mark.parametrize("ip", ["-", "N/A"])
def test_批次_OS空白_位址佔位字_同名另一筆登記的位址在vCenter名單上_原因vmware(tmp_path, net, ip):
    """只有「主機名比登記與名單」那段（vmware_targets）抓得到：這筆自己沒有任何 VMware 字樣、主機名本身也不在名單上，
    但同名的另一筆登記（沒納管、不在批次裡）位址在 vCenter ESXi 名單上——同一台，天條要擋，原因寫 vmware。"""
    c = _conn_row(tmp_path, ip, "esx-vc-08", "", "使用中")
    c.execute("INSERT INTO hardware (asset_serial, ip, hostname, os, asset_status, collect_ok) VALUES (?,?,?,?,?,0)",
              ("H2", "10.99.7.8", "esx-vc-08", "", "使用中"))
    c.commit()
    _vc_list(c, "10.99.7.8")
    try:
        r = manage_state.collect_facts_into_assets(c)
    finally:
        c.close()
    assert _connects(net) == [], net
    assert [(f["asset_serial"], f["skipped"]) for f in r["failed"]] == [("H1", "vmware")]


@pytest.mark.parametrize("ip", ["na", "n.a.", "NA"])
@pytest.mark.parametrize("path", ["named", "batch"])
def test_位址是na或n_a_行為不變_照名字去收(tmp_path, net, ip, path):
    """na、n.a. 是合法主機名格式（is_blank_name 不算佔位字）：照舊當目標，該解析就解析、該收就收。"""
    c = _conn(tmp_path, ip, "srv-app01")
    try:
        r = manage_state.collect_facts_into_assets(c, only_serial="H1" if path == "named" else None)
    finally:
        c.close()
    assert ("collect", ip) in net
    assert r["candidates"] == 1
