"""W-FIX-B（獨立審查必修 1）：6.1 已納管「VM／實體」欄改看後端明確欄位 vm_kind，不再從「類型」字樣拆。

起因：類型（type）只有確定是 VM 才加「（虛擬機）」，沒加的不等於實體——對帳橋的「無法判斷」「帳外待確認」
「重複登記」「端點」等都被畫面標成「實體」，匯出也一樣。
口徑：vm_kind ∈ vm／physical／unknown，來源＝對帳橋角色（count_bridge.vm_kind_by_machine），不另寫判斷：
  vm＝角色 vm（＝v2_views.vm_keys，跟 type 的「（虛擬機）」同一個定義）；
  physical＝只有實體設備角色（伺服器／儲存／網路／其他、一體機元件、同箱元件、ESXi）；
  其餘（LPAR、管理口、端點、帳外待確認、無法判斷、疑似登記錯誤…）＝unknown（畫面「—」）。
全部假資料（10.99.x），不連任何機器。
"""
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import count_bridge  # noqa: E402
import db  # noqa: E402
import v2_hosts  # noqa: E402

NOW = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

#: 序號 → (人工指定的對帳橋角色, 預期 vm_kind)
CASES = {
    "S-VM": ("vm", "vm"),
    "S-PHY": ("phys_server", "physical"),
    "S-STO": ("phys_storage", "physical"),
    "S-ESX": ("esxi", "physical"),
    "S-UNK": ("unknown", "unknown"),
    "S-OFF": ("offbook_pending", "unknown"),
    "S-END": ("endpoint", "unknown"),
    "S-LPAR": ("lpar", "unknown"),
    "S-MGMT": ("mgmt_orphan", "unknown"),
    "S-SUS": ("frame_suspect", "unknown"),
}


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    count_bridge.ensure_tables(c)
    for n, (sn, (role, _)) in enumerate(CASES.items(), 1):
        db.insert_hardware(c, asset_serial=sn, hostname=f"h{n:02d}", ip=f"10.99.9.{n}", os="Red Hat Enterprise Linux 9",
                           collect_ok=1, collect_checked_at=NOW, asset_status="使用中")
        c.execute("INSERT INTO count_role_override (asset_serial, role, note, updated_by, updated_at) VALUES (?,?,?,?,?)",
                  (sn, role, "測試", "t", NOW))
    # 審查重現：掃描來的帳外主機、沒有任何 VM 訊號（不給人工指定，走自動判斷）
    db.insert_hardware(c, asset_serial="AUTO-10.99.9.99", hostname="scanned01", ip="10.99.9.99",
                       os="Red Hat Enterprise Linux 9", collect_ok=1, collect_checked_at=NOW, asset_status="使用中")
    c.commit()
    yield c
    c.close()


def _by_serial(c):
    return {m["serial"]: m for m in v2_hosts.machines(c)}


def test_每種角色對到的vm_kind(conn):
    ms = _by_serial(conn)
    got = {sn: ms[sn]["vm_kind"] for sn in CASES}
    assert got == {sn: want for sn, (_, want) in CASES.items()}


def test_類型沒有虛擬機字樣_不等於實體(conn):
    """審查重現：判斷不出虛實的那幾台，type 一樣沒有「（虛擬機）」——所以不能靠 type 推實體。"""
    ms = _by_serial(conn)
    for sn in ("S-UNK", "S-OFF", "S-END", "S-LPAR"):
        assert "虛擬機" not in ms[sn]["type"], sn
        assert ms[sn]["vm_kind"] == "unknown", sn
    auto = ms["AUTO-10.99.9.99"]
    assert "虛擬機" not in auto["type"] and auto["vm_kind"] != "physical", auto


def test_vm_kind跟type的虛擬機字樣同一個定義(conn):
    """新增欄位不改既有欄位：vm＝type 帶「（虛擬機）」，反之亦然（兩者都來自對帳橋角色 vm）。"""
    for m in v2_hosts.machines(conn):
        assert (m["vm_kind"] == "vm") == ("（虛擬機" in m["type"]), m["serial"]
        assert m["vm_kind"] in count_bridge.VM_KINDS


def test_只看對帳橋角色_不另寫判斷():
    items = [{"machine_key": "a", "role": "phys_server"}, {"machine_key": "a", "role": "duplicate"},
             {"machine_key": "b", "role": "duplicate"}, {"machine_key": "c", "role": "vm"},
             {"machine_key": "c", "role": "phys_server"}, {"machine_key": "d", "role": "unknown"}]
    assert count_bridge.vm_kind_by_machine(items) == {"a": "physical", "b": "unknown", "c": "vm", "d": "unknown"}
    assert set(count_bridge.VM_KIND_PHYSICAL_ROLES) <= set(count_bridge.ROLE_KEYS)
    assert "vm" not in count_bridge.VM_KIND_PHYSICAL_ROLES and "unknown" not in count_bridge.VM_KIND_PHYSICAL_ROLES


def test_API_已納管頁籤每列都有vm_kind(conn, tmp_path):
    import api
    from fastapi.testclient import TestClient

    p = tmp_path / "t.db"

    def _get_db():
        x = db.get_connection(p)
        try:
            yield x
        finally:
            x.close()

    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "v", "role": "viewer"}
    try:
        j = TestClient(api.app).get("/api/v2/hosts", params={"tab": "all", "size": 0}).json()
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)
    by = {r["serial"]: r for r in j["rows"]}
    assert all("vm_kind" in r for r in j["rows"])
    assert {sn: by[sn]["vm_kind"] for sn in CASES} == {sn: want for sn, (_, want) in CASES.items()}


def test_對帳橋補列_找不到主機列的預設vm_kind是unknown不是physical(conn):
    """bridge_rows 找不到那台主機列（by_key 查無）時的補列預設：判斷不出就是 unknown，不可默默當成實體。"""
    items = [{"role": "vm", "machine_key": "no-such-key", "hostname": "ghost01", "ip": "10.99.9.200", "asset_serial": "G-1", "side": "ASSET"}]
    rows = v2_hosts.bridge_rows(conn, [], items, "vm")
    assert len(rows) == 1 and rows[0]["serial"] == "G-1"
    assert rows[0]["vm_kind"] == "unknown"