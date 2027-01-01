"""SI-5（2026-12-07）：每座 vCenter 的應有 ESXi vs vROps vs RVTools 對照（名稱同 1.5 的 norm_host；RVTools 伺服器用重疊最多配對）。"""
import json
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))
import aria_dailycheck as ad  # noqa: E402
import daily_check as dc  # noqa: E402
import db  # noqa: E402


@pytest.fixture()
def conn(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        yield c
        c.close()


def test_兩來源對照(conn, monkeypatch):
    monkeypatch.setattr(dc, "settings", lambda c: {"vm_vcenters": [{"name": "板橋", "vcid": "VC1", "adapter_id": "", "expected": ["esx01", "esx02", "esx09"]}]})
    conn.execute("CREATE TABLE aria_dc_batch (batch_id TEXT)")
    conn.execute("CREATE TABLE aria_dc_host (batch_id TEXT, res_id TEXT, name TEXT, vcid TEXT, conn TEXT, maint TEXT, collected_at TEXT)")
    for i, n in enumerate(["esx01.test", "esx02.test", "esx03.test"]):
        conn.execute("INSERT INTO aria_dc_host VALUES ('B1', ?, ?, 'VC1', 'connected', '', '')", (f"r{i}", n))
    monkeypatch.setattr(ad, "latest_complete", lambda c: {"batch_id": "B1", "collected_at": "2026-12-07 06:00:00"})
    for i, (h, srv) in enumerate([("esx01", "vc-bq.test"), ("esx04", "vc-bq.test"), ("other1", "vc-xx.test")]):
        conn.execute("INSERT INTO source_record (source, source_key, payload, resolved_status) VALUES ('vcenter_extra:vHost', ?, ?, 'extra')",
                     (f"{h}#{i}", json.dumps({"Host": h, "VI SDK Server": srv})))
    conn.commit()
    r = dc.vc_reconcile(conn)["vcenters"][0]
    assert r["rv_server"] == "vc-bq.test" and r["rv_overlap"] == 1
    assert r["both"] == ["esx01"] and r["only_vrops"] == ["esx02", "esx03"] and r["only_rvtools"] == ["esx04"]
    assert r["expected_not_seen"] == ["esx09"] and r["seen_not_expected"] == ["esx03", "esx04"]


def test_沒有資料_不炸_不配對(conn, monkeypatch):
    monkeypatch.setattr(dc, "settings", lambda c: {"vm_vcenters": [{"name": "X", "vcid": "VCX", "adapter_id": "", "expected": []}]})
    r = dc.vc_reconcile(conn)["vcenters"][0]
    assert r["rv_server"] is None and r["both"] == [] and r["vrops"] == 0
