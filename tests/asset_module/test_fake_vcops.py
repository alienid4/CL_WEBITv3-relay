"""fake_vcops.py（放假的 VCOPS／vROps 每日檢查快照，給沒有 vROps 的機器測 1.5 VC 列）。

釘住：假批次通過真的驗證（完整＝complete 1）、警示照等級進表、每日檢查採用窗挑得到；check 不寫任何東西。
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "scripts"))

import aria_dailycheck as ad  # noqa: E402
import credential_store  # noqa: E402
import db  # noqa: E402
import fake_vcops as fv  # noqa: E402
import relay_import as ri  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(credential_store, "KEY_PATH_DEFAULT", str(tmp_path / "k.key"))
    db.init_db()
    c = db.get_connection()
    drop = tmp_path / "drop"
    drop.mkdir()
    monkeypatch.setattr(ri, "STABLE_SECONDS", -5)
    db.set_setting(c, ri.DIR_KEY, str(drop))
    db.set_setting(c, ri.ENABLED_KEY, "1")
    c.commit()
    yield c, drop
    c.close()


def test_check_只看不寫_列出沒設測試vCenter(env, capsys):
    c, drop = env
    assert fv.main(["check"]) == 1
    assert list(drop.iterdir()) == []
    assert "TEST-VC" in capsys.readouterr().out


@pytest.mark.parametrize("kind, n_alerts", [("alert", 3), ("normal", 0)])
def test_假批次走真的匯入_完整_警示進表(env, kind, n_alerts):
    c, drop = env
    now = datetime.now(fv.TPE).replace(second=0, microsecond=0)
    assert fv.main([kind, "--at", now.strftime("%H:%M")]) == 0
    ad.tick(c, now.replace(tzinfo=None))
    b = ad.latest_any(c)
    assert b and b["complete"] and not b["problems"], b
    al = ad.alerts(c, b["batch_id"], fv.VCID)
    assert len(al) == n_alerts and all(a["name"].startswith("【測試】") for a in al)
    hs = {h["name"]: h for h in ad.hosts(c, b["batch_id"], fv.VCID)}
    assert set(hs) == set(fv.HOSTS)
    if kind == "alert":
        assert hs["esx-test-02"]["conn"] == "NotResponding" and hs["esx-test-03"]["maint"] == "inMaintenance"
    lo = now.strftime("%Y-%m-%d %H:%M:00")
    assert ad.complete_between(c, lo, lo)["batch_id"] == b["batch_id"]       # 每日檢查採用窗挑得到這一批


def test_批次時間_過了採用窗標成窗尾前30分_不可比現在晚():
    now = datetime(2026, 12, 13, 9, 15, tzinfo=fv.TPE)
    assert fv.pick_at(now, "", ("06:00", "08:00")).strftime("%H:%M") == "07:30"
    assert fv.pick_at(now.replace(hour=7, minute=10), "", ("06:00", "08:00")).strftime("%H:%M") == "07:10"
    with pytest.raises(SystemExit):
        fv.pick_at(now, "10:00", ("06:00", "08:00"))
