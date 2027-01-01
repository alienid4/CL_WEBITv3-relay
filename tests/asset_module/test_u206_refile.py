"""U206④：掛在退役序號上的舊列，下一次批次收集成功後改掛回現役那筆（整包要的結果）。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import service_inventory  # noqa: E402
import software_inventory  # noqa: E402

IP = "10.99.6.1"


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    for serial, status in (("A-OLD", "報廢"), ("Z-LIVE", "使用中")):
        db.insert_hardware(c, asset_serial=serial, hostname="app1", ip=IP, asset_status=status, collect_ok=1)
    c.execute("INSERT INTO scan_history (ip, scan_ok, open_ports, scan_time) VALUES (?,1,'22','2026-07-21 10:00:00')",
              (IP,))
    c.commit()
    try:
        yield c
    finally:
        c.close()


def _pkg(name):
    return {"name": name, "version": "1", "arch": "x86_64", "vendor": "v", "installed_at": None}


def _rows(conn, table, cols):
    return sorted(tuple(r) for r in conn.execute(f"SELECT {cols}, asset_serial, gone_at IS NULL FROM {table}"))


def test_套件舊列改掛現役_異動只有真的那幾筆(conn):
    software_inventory.upsert_packages(conn, IP, "A-OLD", [_pkg("bash"), _pkg("curl"), _pkg("oldtool")], "ssh_rpm")
    assert software_inventory.software_summary(conn)["hosts"] == 0      # 掛在退役：統計看不到

    out = "SRC=rpm\n" + "".join(f"PKG\t{n}\t1\tx86_64\t1700000000\tv\n" for n in ("bash", "curl", "newtool"))
    r = software_inventory.collect_software(conn, runner=lambda host, cmd: out)

    assert r["status"] == "ok"
    assert _rows(conn, "host_package", "name") == [
        ("bash", "Z-LIVE", 1), ("curl", "Z-LIVE", 1), ("newtool", "Z-LIVE", 1),
        ("oldtool", "A-OLD", 0),                                       # 這次沒收到：只標消失，序號不動
    ]
    changes = sorted((x["change"], x["name"], x["asset_serial"]) for x in conn.execute("SELECT * FROM package_change"))
    assert changes == [("added", "newtool", "Z-LIVE"), ("removed", "oldtool", "Z-LIVE")]
    assert software_inventory.software_summary(conn)["hosts"] == 1


def _svc(port):
    return {"proto": "tcp", "port": port, "bind": "0.0.0.0"}


def test_服務舊列改掛現役_沒有重複鍵(conn):
    service_inventory.upsert_services(conn, IP, "A-OLD", [_svc(22), _svc(80), _svc(9999)], "ssh_ss")

    ss = "".join(f'LISTEN 0 128 0.0.0.0:{p} 0.0.0.0:* users:(("d{p}",pid=1,fd=3))\n' for p in (22, 80, 443))
    r = service_inventory.collect_services(conn, runner=lambda host, cmd: "" if "systemctl" in cmd else ss)

    assert r["status"] == "ok"
    assert _rows(conn, "host_service", "port") == [
        (22, "Z-LIVE", 1), (80, "Z-LIVE", 1), (443, "Z-LIVE", 1), (9999, "A-OLD", 0)]
