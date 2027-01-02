"""U112（2.121.0）：6.1 待納管每列加 OS（os_text）、來源（os_source：實測／DYN／CIA／無）、篩選群組（os_group）。

使用者 12-16：「把欄位讓出來給 OS…在還沒拿到之前，先預估它的 OS 是什麼版本…篩選欄還要能篩選是什麼樣的 OS」。
守的事：
1. 來源優先序 實測 ＞ DYN（RVTools）＞ CIA；沒有任何 OS＝「無」、群組「未登記」。
2. 跟主機頁同源：顯示字樣＝主機頁標題徽章那支（type_badge＋os_logo）。
3. 群組：Linux 取主版號（RHEL 8.10 → RHEL 8）、分不出版本＝Linux（版本不明）；Windows／AIX 照 2.1 版本統計。
4. 整批算：查詢次數不隨列數增加；不連任何主機。
全部假資料（10.99.x）。"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import collected_os  # noqa: E402
import db  # noqa: E402
import fleet_cache  # noqa: E402
import v2_onboard  # noqa: E402


@pytest.fixture()
def conn(monkeypatch):
    monkeypatch.setattr(fleet_cache, "enabled", lambda: False)
    collected_os._CACHE.clear()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()
            collected_os._CACHE.clear()


def _hw(c, serial, ip, os_=None, model=None, collect_ok=0, os_cia=None):
    db.insert_hardware(c, asset_serial=serial, ip=ip, hostname="h-" + serial.lower(), os=os_, device_model=model,
                       asset_status="使用中")
    if collect_ok or os_cia:
        c.execute("UPDATE hardware SET collect_ok=?, os_cia=? WHERE asset_serial=?", (collect_ok, os_cia, serial))
    c.commit()


def _marks(c, *pairs):
    return v2_onboard.os_marks(c, [{"ip": ip, "asset_serial": s} for s, ip in pairs])


def test_CIA登記_預估_版本與群組(conn):
    _hw(conn, "A", "10.99.1.1", "Red Hat Enterprise Linux 8.10")
    _hw(conn, "C", "10.99.1.3", "Microsoft Windows Server 2016 Standard")
    _hw(conn, "E", "10.99.1.5", "AIX 7.2")
    _hw(conn, "F", "10.99.1.6", "Linux")
    m = _marks(conn, ("A", "10.99.1.1"), ("C", "10.99.1.3"), ("E", "10.99.1.5"), ("F", "10.99.1.6"))
    assert m["10.99.1.1"] == {"os_text": "RHEL 8.10", "os_source": "CIA", "os_group": "RHEL 8"}
    assert m["10.99.1.3"] == {"os_text": "Windows Server 2016", "os_source": "CIA", "os_group": "Windows Server 2016"}
    assert m["10.99.1.5"]["os_group"] == "AIX 7.2"
    assert m["10.99.1.6"]["os_group"] == v2_onboard.OS_GROUP_LINUX_UNKNOWN


def test_沒有OS_無_未登記_沒登記的位址也一樣(conn):
    _hw(conn, "D", "10.99.1.4")
    m = _marks(conn, ("D", "10.99.1.4"), (None, "10.99.1.99"))
    for ip in ("10.99.1.4", "10.99.1.99"):
        assert m[ip] == {"os_text": None, "os_source": "無", "os_group": "未登記"}


def test_實測優先於CIA(conn):
    _hw(conn, "H", "10.99.1.8", "Red Hat Enterprise Linux 9.4", collect_ok=1, os_cia="Red Hat Enterprise Linux 8")
    m = _marks(conn, ("H", "10.99.1.8"))["10.99.1.8"]
    assert m == {"os_text": "RHEL 9.4", "os_source": "實測", "os_group": "RHEL 9"}


def test_F1_收過但OS等於CIA原值_非strong_標CIA不標實測(conn):
    """審查者實測：登記「…(64-bit)」（VMware 客體類型字樣）、collect_ok=1、沒有 os_cia → collected_os 回 collect／strong=False。"""
    _hw(conn, "W1", "10.99.8.1", "Red Hat Enterprise Linux 8 (64-bit)", collect_ok=1)
    _hw(conn, "W2", "10.99.8.2", "Microsoft Windows Server 2016 (64-bit)", collect_ok=1)
    real = collected_os.measured_map(conn)
    assert real["W1"]["source"] == "collect" and real["W1"]["strong"] is False, real.get("W1")
    m = _marks(conn, ("W1", "10.99.8.1"), ("W2", "10.99.8.2"))
    assert m["10.99.8.1"]["os_source"] == "CIA" and m["10.99.8.1"]["os_text"] == "RHEL 8"
    assert m["10.99.8.2"]["os_source"] == "CIA"


@pytest.mark.parametrize("strong", [True, False, None, "缺"])
def test_F1_rvtools不論strong是什麼都是DYN(conn, monkeypatch, strong):
    _hw(conn, "R", "10.99.8.11", "Windows Server 2012")
    e = {"platform": "linux", "os": "Red Hat Enterprise Linux 8 (64-bit)", "source": "rvtools"}
    if strong != "缺":
        e["strong"] = strong
    monkeypatch.setattr(collected_os, "measured_map", lambda c: {"R": e})
    assert _marks(conn, ("R", "10.99.8.11"))["10.99.8.11"]["os_source"] == "DYN"


@pytest.mark.parametrize("strong", [None, "缺", False, 1, "true"])
def test_F1_strong缺或不是True_不是實測(conn, monkeypatch, strong):
    _hw(conn, "S", "10.99.8.21", "Red Hat Enterprise Linux 8.6")
    e = {"platform": "linux", "os": "Red Hat Enterprise Linux 8.6", "source": "collect"}
    if strong != "缺":
        e["strong"] = strong
    monkeypatch.setattr(collected_os, "measured_map", lambda c: {"S": e})
    assert _marks(conn, ("S", "10.99.8.21"))["10.99.8.21"]["os_source"] == "CIA"


def test_DYN預估優先於CIA_實測優先於DYN(conn, monkeypatch):
    """measured_map 給 RVTools（source=rvtools）＝DYN；給收集的＝實測。CIA 有字也不蓋過它們。"""
    _hw(conn, "R", "10.99.2.1", "Windows Server 2012")          # CIA 寫的是別的
    _hw(conn, "S", "10.99.2.2", "Windows Server 2012")
    monkeypatch.setattr(collected_os, "measured_map", lambda c: {
        # U112-F1：替身照 collected_os 真資料的形狀補 strong（RVTools 那筆真資料是 strong=False，收集確定的是 True）
        "R": {"platform": "linux", "os": "Red Hat Enterprise Linux 8 (64-bit)", "source": "rvtools", "strong": False},
        "S": {"platform": "linux", "os": "Red Hat Enterprise Linux 8.6", "source": "collect", "strong": True}})
    m = _marks(conn, ("R", "10.99.2.1"), ("S", "10.99.2.2"))
    assert m["10.99.2.1"]["os_source"] == "DYN" and m["10.99.2.1"]["os_group"] == "RHEL 8"
    assert m["10.99.2.2"] == {"os_text": "RHEL 8.6", "os_source": "實測", "os_group": "RHEL 8"}


def test_跟主機頁標題同源(conn):
    import v2_views
    _hw(conn, "A", "10.99.3.1", "Red Hat Enterprise Linux 8.10")
    _hw(conn, "H", "10.99.3.2", "Red Hat Enterprise Linux 9.4", collect_ok=1, os_cia="Red Hat Enterprise Linux 8")
    m = _marks(conn, ("A", "10.99.3.1"), ("H", "10.99.3.2"))
    for s, ip in (("A", "10.99.3.1"), ("H", "10.99.3.2")):
        page = v2_views.machine(conn, s)
        assert page["badge"]["version_label"] == m[ip]["os_text"], (s, page["badge"]["version_label"], m[ip])


def test_用位址找登記_退役那筆不搶現役(conn):
    _hw(conn, "OLD", "10.99.4.1", "Microsoft Windows Server 2008")
    conn.execute("UPDATE hardware SET asset_status='報廢' WHERE asset_serial='OLD'")
    conn.commit()
    _hw(conn, "NEW", "10.99.4.1", "Red Hat Enterprise Linux 8.10")
    assert _marks(conn, (None, "10.99.4.1"))["10.99.4.1"]["os_text"] == "RHEL 8.10"


def test_整批算_查詢次數不隨列數增加(conn):
    for i in range(40):
        _hw(conn, f"N{i}", f"10.99.5.{i + 1}", "Red Hat Enterprise Linux 8.10")
    collected_os._CACHE.clear()

    def count(n):
        seen = []
        conn.set_trace_callback(seen.append)
        try:
            _marks(conn, *[(f"N{i}", f"10.99.5.{i + 1}") for i in range(n)])
        finally:
            conn.set_trace_callback(None)
        return sum(1 for s in seen if "hardware" in s.lower())
    collected_os._CACHE.clear()
    few = count(2)
    collected_os._CACHE.clear()
    many = count(40)
    assert many == few, (few, many)


def test_pending每列都有三個欄位(conn, monkeypatch):
    _hw(conn, "A", "10.99.6.1", "Red Hat Enterprise Linux 8.10")
    payload = {"results": [{"ip": "10.99.6.1", "tab": "ssh", "status": "needs_credential", "route": "ssh", "asset_serial": "A"},
                           {"ip": "10.99.6.2", "tab": "storage", "status": "not_onboardable", "route": "ssh"}],
               "actionable_tabs": list(cd.ACTIONABLE_TABS), "tab_label": dict(cd.TAB_LABEL), "merged": None, "run": None}
    monkeypatch.setattr(cd, "latest_run", lambda c, run_id=None: payload)
    o = {r["ip"]: r for r in v2_onboard.pending(conn)["results"]}
    assert o["10.99.6.1"]["os_text"] == "RHEL 8.10" and o["10.99.6.1"]["os_source"] == "CIA"
    assert o["10.99.6.2"]["os_source"] == "無" and o["10.99.6.2"]["os_group"] == "未登記"


def test_不連任何主機(conn, monkeypatch):
    import manage_state
    import subprocess

    def _boom(*a, **k):
        raise AssertionError("OS 預估只讀資料庫，不可連線")
    monkeypatch.setattr(manage_state, "probe_uname", _boom)
    monkeypatch.setattr(manage_state, "probe_collect", _boom)
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **k: _boom() if "ssh" in str(argv).lower() else real(argv, *a, **k))
    _hw(conn, "A", "10.99.7.1", "Red Hat Enterprise Linux 8.10")
    assert _marks(conn, ("A", "10.99.7.1"))["10.99.7.1"]["os_source"] == "CIA"


class _Conn:
    """包一層：讀 hardware 那句丟指定的資料庫錯誤，其餘照常（measured_map 改成替身，不受影響）。"""
    def __init__(self, real, exc):
        self._real, self._exc = real, exc

    def execute(self, sql, *a):
        if "FROM hardware" in sql:
            raise self._exc
        return self._real.execute(sql, *a)

    def __getattr__(self, k):
        return getattr(self._real, k)


@pytest.mark.parametrize("exc", [__import__("sqlite3").OperationalError("database is locked"),
                                 __import__("sqlite3").OperationalError("disk I/O error"),
                                 __import__("sqlite3").DatabaseError("database disk image is malformed")])
def test_AGY_資料庫錯誤往上丟_不吞成未登記(conn, monkeypatch, exc):
    monkeypatch.setattr(collected_os, "measured_map", lambda c: {})
    with pytest.raises(type(exc)):
        v2_onboard.os_marks(_Conn(conn, exc), [{"ip": "10.99.9.1", "asset_serial": None}])


def test_AGY_沒有hardware表_才當沒有登記(conn, monkeypatch):
    import sqlite3
    monkeypatch.setattr(collected_os, "measured_map", lambda c: {})
    got = v2_onboard.os_marks(_Conn(conn, sqlite3.OperationalError("no such table: hardware")), [{"ip": "10.99.9.1", "asset_serial": None}])
    assert got["10.99.9.1"]["os_source"] == "無"
