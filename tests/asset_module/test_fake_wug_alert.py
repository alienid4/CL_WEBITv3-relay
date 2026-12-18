"""fake_wug_alert.py（放假的 WhatsUp 告警批次，給收不到 WhatsUp 的機器測整條告警流程）。

釘住：假批次走真的匯入路徑會開事件；恢復只結案假設備、真的告警不動；check 不寫任何東西。
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "scripts"))

import credential_store  # noqa: E402
import db  # noqa: E402
import fake_wug_alert as fw  # noqa: E402
import quiet_window as qw  # noqa: E402
import relay_import as ri  # noqa: E402
import wug_alert as wa  # noqa: E402

from test_wug_alert import dev, snap_batch  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    dbp = tmp_path / "t.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(dbp))
    monkeypatch.setattr(credential_store, "KEY_PATH_DEFAULT", str(tmp_path / "k.key"))
    db.init_db()
    c = db.get_connection()
    drop = tmp_path / "drop"
    drop.mkdir()
    monkeypatch.setattr(ri, "STABLE_SECONDS", -5)
    db.set_setting(c, ri.DIR_KEY, str(drop))
    wa.ensure(c)
    wa.save_settings(c, {**wa.DEFAULTS, "enabled": True})
    c.commit()
    qw.set_clock(lambda: datetime.now())
    yield c, drop
    qw.set_clock(None)
    c.close()


def _events(c):
    return [dict(r) for r in c.execute("SELECT wug_device_id, monitor, ended_at, device_name FROM alert_event ORDER BY id")]


def test_check_只看不寫(env, capsys):
    c, drop = env
    assert fw.main(["check"]) == 0
    assert list(drop.iterdir()) == []
    out = capsys.readouterr().out
    assert "設定都對" in out and str(drop) in out


def test_check_告警沒開_列出會擋住的原因(env, capsys):
    c, drop = env
    wa.save_settings(c, {**wa.DEFAULTS, "enabled": False})
    c.commit()
    assert fw.main(["check"]) == 1
    assert "WhatsUp 告警沒開" in capsys.readouterr().out


def test_假告警走真的匯入路徑_開事件_恢復只結案假設備(env):
    c, drop = env
    # 先有一筆「真的」告警開著
    snap_batch(drop, datetime.now().replace(microsecond=0), [dev("900", "10.99.9.9")], complete=False, name="wugalert_real_001")
    wa.tick(c)
    assert [e["wug_device_id"] for e in _events(c)] == ["900"]

    assert fw.main(["down", "--count", "2", "--minutes", "30"]) == 0
    wa.tick(c)
    ev = _events(c)
    fakes = [e for e in ev if e["wug_device_id"].startswith("TEST-")]
    assert len(fakes) == 2 and all(e["monitor"] == fw.MONITOR and e["device_name"].startswith("【測試】") and e["ended_at"] is None for e in fakes)

    import time
    time.sleep(1.1)                       # 批次名稱與快照時間到秒，避免跟上一批同一秒
    assert fw.main(["recover"]) == 0
    wa.tick(c)
    ev = _events(c)
    assert all(e["ended_at"] for e in ev if e["wug_device_id"].startswith("TEST-"))
    real = [e for e in ev if e["wug_device_id"] == "900"]
    assert real and real[0]["ended_at"] is None          # 真的告警不能被假恢復結案


def test_Teams開著_指定真IP不放_除非明講allow_teams(env, monkeypatch):
    c, drop = env
    monkeypatch.setattr(fw, "status", lambda conn, db_path: {**_st(), "dir": str(drop), "teams_enabled": True})
    assert fw.main(["down", "--ips", "10.99.1.1"]) == 3
    assert list(drop.iterdir()) == []
    assert fw.main(["down"]) == 0                                   # 不給 --ips（10.99.250.x、名稱【測試】）照放
    assert fw.main(["down", "--ips", "10.99.1.1", "--allow-teams"]) == 0
    assert len(list(drop.iterdir())) == 2


def _st():
    return {"db": "x", "dir": "", "relay_enabled": False, "wug_enabled": True, "teams_enabled": False, "last_recv": "", "last_snap": ""}


def test_一次最多五台_IP格式錯就停(env):
    with pytest.raises(SystemExit):
        fw.main(["down", "--ips", "10.99.1.1,10.99.1.2,10.99.1.3,10.99.1.4,10.99.1.5,10.99.1.6"])
    with pytest.raises(SystemExit):
        fw.main(["down", "--ips", "not-an-ip"])
