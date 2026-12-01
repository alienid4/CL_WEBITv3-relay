"""2.074.0：EOS 總覽／下鑽／通知／月報查 EOS 的 OS＝主機頁畫面主值（實測優先）。

主機頁（routers/assets.py）早就用 measured_mismatch.os_view(...)["effective"] 查 EOS，但 8.3 清單、到期通知、月報還在用
登記值（168.13：CIA 寫 RHEL 9、機器自己講 RHEL 10.2）。同一台在兩個地方 EOS 不一樣。
"""
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import eos_notify as en  # noqa: E402
import measured_mismatch as mm  # noqa: E402
import normalize  # noqa: E402


def test_輕量版_effective_os_跟主機頁_os_view_同一個答案():
    hw = {"asset_serial": "S1", "os": "Windows Server 2016", "os_cia": "Windows Server 2016"}
    cases = [None,
             {"os": "Red Hat Enterprise Linux 10.2", "strong": True, "source": "collect"},
             {"os": "Red Hat Enterprise Linux 8", "strong": False, "source": "collect"},
             {"os": "CentOS 7", "strong": False, "source": mm.SRC_RVTOOLS},
             {"os": "", "strong": True, "source": "collect"}]
    for m in cases:
        assert mm.effective_os(hw, m) == mm.os_view(hw, m)["effective"], m


def test_AIX_oslevel_與_CoreOS_建置版號_正規化():
    assert normalize.normalize_os("aix 7200-05-09-2446", None, None)["canonical"] == "AIX 7.2"
    assert normalize.normalize_os("AIX 7300-02-01-2346", None, None)["canonical"] == "AIX 7.3"
    assert normalize.normalize_os("Red Hat Enterprise Linux CoreOS 418.94.202501221327-0", None, None)["canonical"] == "Red Hat CoreOS 4.18"
    assert normalize.normalize_os("Red Hat Enterprise Linux CoreOS 4.16", None, None)["canonical"] == "Red Hat CoreOS 4.16"


def _db(tmp, os_text, measured_version):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    db.insert_hardware(c, asset_serial="S1", hostname="lx1", ip="10.99.1.18", os=os_text, asset_status="使用中", owner="王小明")
    c.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = '2026-12-01 10:00:00', os_cia = ? WHERE asset_serial = 'S1'",
              (os_text,))
    cols = {r[1] for r in c.execute("PRAGMA table_info(host_account)")}
    row = {"asset_serial": "S1", "ip": "10.99.1.18", "username": "root", "os_family": "rhel", "os_id": "rhel",
           "os_version": measured_version, "last_seen": "2026-12-01 01:00:00"}
    row = {k: v for k, v in row.items() if k in cols}
    c.execute(f"INSERT INTO host_account ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    c.commit()
    return c


def _os_item(c):
    cands, _ = en.eos_candidates(c, date(2026, 12, 1))
    return [x for x in cands if x["track"] == en.TRACK_OS]


def test_通知用實測OS_不同版本用新名字():
    with tempfile.TemporaryDirectory() as tmp:
        c = _db(tmp, "Red Hat Enterprise Linux 7 (64-bit)", "9.4")     # 登記 7、機器講 9.4：EOS 日期不同＝真的是不同版本
        try:
            items = _os_item(c)
            # 2.075.0：項目名＝EOS 條目名（小版升級不換名）；實測完整版號與登記值留在 item_aliases 認舊鍵
            assert items and items[0]["item"] == "Red Hat Enterprise Linux 9", items
        finally:
            c.close()


def test_通知只是換寫法_EOS日期相同就沿用舊項目名_不重寄():
    with tempfile.TemporaryDirectory() as tmp:
        c = _db(tmp, "RHEL 9", "9.4")      # 登記「RHEL 9」、機器講 9.4：同一個版本，項目名沿用改版前的
        try:
            old = normalize.normalize_os("RHEL 9", c, None)["canonical"]
            items = _os_item(c)
            assert items and items[0]["item"] == old, (items, old)
        finally:
            c.close()
