"""U229②：已納管清單的分類要分得出是不是實測來的。假資料。"""
import tempfile

from test_onboarded_u229 import NOW, _conn, _hw

import manage_state as ms
import os_override


def test_分類是不是實測來的():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            _hw(conn, "W1", "wina", "10.99.0.9", "Windows Server 2022", ok=None, at=None)
            _hw(conn, "L1", "linuxb", "10.99.0.10", "Red Hat Enterprise Linux 9.4")
            _hw(conn, "N1", "never", "10.99.0.11", "Red Hat Enterprise Linux 9", ok=None, at=None)
            # 帳號收集順手收到的 os-release 依位址套用：登記寫 Windows 的那台被判成 Linux，要看得出是實測
            conn.execute("INSERT INTO host_account (ip, username, last_seen, os_id, os_version) "
                         "VALUES ('10.99.0.9', 'root', ?, 'rhel', '9.4')", (NOW,))
            conn.commit()
            by = {i["asset_serial"]: (i["os_type"], i["os_measured"]) for i in ms.summarize(conn)["items"]}
            assert by["W1"] == ("Linux", True)
            assert by["N1"] == ("Linux", False)          # 從沒收過：只是登記值，不可以標實測
            os_override.set_override(conn, "wina", "10.99.0.9", "W1", "Windows", "Linux", "示範", "tester")
            conn.commit()
            by = {i["asset_serial"]: (i["os_type"], i["os_measured"]) for i in ms.summarize(conn)["items"]}
            assert by["W1"] == ("Windows", False)
        finally:
            conn.close()
