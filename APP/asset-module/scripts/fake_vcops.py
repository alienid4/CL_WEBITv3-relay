#!/usr/bin/env python3
"""放一批「假的 VCOPS（Aria Operations／vROps）每日檢查快照」到本機 WEBIT3 的中繼資料夾，讓沒有 vROps 的機器也能測 1.5 每日檢查的 VC 列。

走的是跟跳板機 aria_daily_snap.ps1 一模一樣的路：中繼資料夾 ariadc_<時間>/snap.json＋manifest.json → aria_dailycheck 匯入 →
1.5 每日檢查 VC 列（ESXi 連線／維護、資料存放區剩餘、未解警示）。

在 WEBIT3 主機上以 root 跑（只讀資料庫、只寫中繼資料夾，不改任何設定、不連 vROps／vCenter／ESXi）：

    python3 fake_vcops.py check          # 只看：中繼資料夾、中繼匯入開關、測試 vCenter 有沒有設、最近一批（不寫任何東西）
    python3 fake_vcops.py alert          # 有問題的一批：1 台 ESXi 不回應、1 台維護、1 個資料存放區快滿、3 筆警示（嚴重／立即／警告）
    python3 fake_vcops.py normal         # 全部正常的一批（ESXi 都連線、存放區夠、沒有要列的警示）

假資料一律：vCenter 識別 TEST-VC、ESXi 叫 esx-test-0N、存放區叫 ds-test-0N、警示名稱以「【測試】」開頭。
要在 1.5 看到 VC 列：系統設定的每日檢查 vCenter 要有一座 vcid＝TEST-VC（check 會講缺什麼）。
每日檢查只採「今天 06:00～08:00」收到的最晚一批（vm_window）：現在已過 08:00 就把批次時間標成今天 07:30（--at 可改，不可比現在晚）。
資料庫位置：環境變數 ASSET_DB_PATH，沒設就用 /opt/webit3/data/asset.db；中繼資料夾讀系統設定，也可用 --dir 指定。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_DB = "/opt/webit3/data/asset.db"
TPE = timezone(timedelta(hours=8))
VCID = "TEST-VC"
HOSTS = ("esx-test-01", "esx-test-02", "esx-test-03")


def _ro(path: str) -> sqlite3.Connection | None:
    if not Path(path).is_file():
        return None
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


def _setting(c, key: str) -> str:
    if c is None:
        return ""
    try:
        r = c.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return ""
    return (r["value"] if r else "") or ""


def status(c, db: str) -> dict:
    try:
        cfg = json.loads(_setting(c, "daily_check_settings") or "{}")
    except ValueError:
        cfg = {}
    vcs = cfg.get("vm_vcenters") or [] if isinstance(cfg, dict) else []
    last = None
    if c is not None:
        try:
            r = c.execute("SELECT batch_id, collected_at, complete FROM aria_dc_batch ORDER BY collected_at DESC LIMIT 1").fetchone()
            last = dict(r) if r else None
        except sqlite3.Error:
            last = None
    return {"db": db if c is not None else f"{db}（找不到）", "dir": _setting(c, "relay_import_dir"),
            "relay_enabled": _setting(c, "relay_import_enabled") == "1",
            "test_vc": next((v for v in vcs if isinstance(v, dict) and v.get("vcid") == VCID), None),
            "window": (cfg.get("vm_batch_from") or "06:00", cfg.get("vm_batch_cutoff") or "08:00") if isinstance(cfg, dict) else ("06:00", "08:00"),
            "last": last}


def print_status(st: dict, folder: str) -> list[str]:
    probs = []
    print(f"資料庫　　　　：{st['db']}")
    print(f"中繼資料夾　　：{folder or '（沒設定）'}")
    if not folder:
        probs.append("沒設定中繼資料夾（⚙ 系統設定 › 資料 › 資料匯入 › 中繼資料夾），或用 --dir 指定")
    elif not Path(folder).is_dir():
        probs.append(f"中繼資料夾不存在：{folder}")
    print(f"中繼匯入開關　：{'開' if st['relay_enabled'] else '關'}")
    if not st["relay_enabled"]:
        probs.append("中繼匯入沒開 → VCOPS 批次不會被讀（VCOPS 每分鐘的快速通道也看這個開關）")
    tv = st["test_vc"]
    print(f"測試 vCenter　：{('有（' + tv.get('name', '') + '，應有 ESXi ' + str(len(tv.get('expected') or [])) + ' 台）') if tv else '沒有'}")
    if not tv:
        probs.append(f"每日檢查設定沒有 vcid＝{VCID} 的 vCenter → 1.5 不會有測試 VC 列（假資料會列在「無法歸屬 vCenter」）")
    print(f"每日檢查採用窗：今天 {st['window'][0]}～{st['window'][1]}")
    lb = st["last"]
    print(f"最近一批 VCOPS：{(lb['collected_at'] + ('（完整）' if lb['complete'] else '（不完整）')) if lb else '從沒收到過'}")
    return probs


def pick_at(now: datetime, at: str, window: tuple[str, str]) -> datetime:
    if at:
        if not re.fullmatch(r"\d{2}:\d{2}", at):
            sys.exit("--at 要寫 HH:MM")
        t = now.replace(hour=int(at[:2]), minute=int(at[3:]), second=0, microsecond=0)
    else:
        lo = now.replace(hour=int(window[0][:2]), minute=int(window[0][3:]), second=0, microsecond=0)
        hi = now.replace(hour=int(window[1][:2]), minute=int(window[1][3:]), second=0, microsecond=0)
        t = now.replace(microsecond=0) if lo <= now <= hi else (hi - timedelta(minutes=30) if now > hi else now.replace(microsecond=0))
    if t > now + timedelta(minutes=5):
        sys.exit("批次時間不可以比現在晚")
    return t


def build(kind: str, at: datetime) -> dict:
    ms = int(at.timestamp() * 1000)
    bad = kind == "alert"
    hosts = [{"id": f"{VCID}-h1", "name": HOSTS[0], "vcid": VCID, "conn": "Connected", "maint": "notInMaintenance", "at": ms},
             {"id": f"{VCID}-h2", "name": HOSTS[1], "vcid": VCID, "conn": "NotResponding" if bad else "Connected", "maint": "notInMaintenance", "at": ms},
             {"id": f"{VCID}-h3", "name": HOSTS[2], "vcid": VCID, "conn": "Connected", "maint": "inMaintenance" if bad else "notInMaintenance", "at": ms}]
    dss = [{"id": f"{VCID}-d1", "name": "ds-test-01", "vcid": VCID, "type": "VMFS", "cap_gb": 2048, "free_gb": 61.4 if bad else 900, "hosts": 3, "local": False, "at": ms},
           {"id": f"{VCID}-d2", "name": "ds-test-02", "vcid": VCID, "type": "VMFS", "cap_gb": 4096, "free_gb": 2100, "hosts": 3, "local": False, "at": ms}]
    alerts = []
    if bad:
        for i, (lv, nm, rk, rn) in enumerate((("CRITICAL", "【測試】Host has lost connection to vCenter", "HostSystem", HOSTS[1]),
                                              ("IMMEDIATE", "【測試】Datastore is running out of disk space", "Datastore", "ds-test-01"),
                                              ("WARNING", "【測試】Virtual machine CPU usage is high", "VirtualMachine", "vm-test-01")), 1):
            alerts.append({"id": f"{VCID}-a{i}", "res_id": f"{VCID}-r{i}", "res_kind": rk, "res_name": rn, "vcid": VCID, "name": nm,
                           "level": lv, "status": "ACTIVE", "control": "OPEN", "owner": "", "start": ms - 25 * 60_000, "updated": ms})
    total = len(alerts) + 2                       # vROps 全部 active（含等級篩掉的 INFO）：不可是 0，0＝不完整
    return {"aria": {"ok": True, "error": ""},
            "adapters": {"ok": True, "error": "", "total": 1,
                         "rows": [{"id": f"{VCID}-adp", "name": "【測試】vCenter 收集器", "vcid": VCID, "last_collected": ms, "last_heartbeat": ms, "message": ""}]},
            "hosts": {"ok": True, "error": "", "total": len(hosts), "rows": hosts},
            "datastores": {"ok": True, "error": "", "total": len(dss), "rows": dss},
            "alerts": {"ok": True, "error": "", "total": total, "fetched": total, "rows": alerts}}


def write_batch(folder: Path, snap: dict, at: datetime) -> Path:
    for n in range(100):                               # 同一個批次時間放兩批：名稱加序號，不撞名
        name = f"ariadc_{at.strftime('%Y%m%dT%H%M%S')}_test{os.getpid() % 1000:03d}{n:02d}"
        d = folder / name
        try:
            d.mkdir()
            break
        except FileExistsError:
            continue
    else:
        sys.exit("同一個批次時間放太多批，請改 --at")
    raw = json.dumps(snap, ensure_ascii=False).encode("utf-8")
    (d / "snap.json").write_bytes(raw)
    m = {"source": "aria_dailycheck", "batch_id": name, "schema_version": "1", "collector_version": "aria_daily_snap fake_vcops 1（測試）",
         "collected_at": at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "time_zone": "UTC",
         "range": {"from": at.strftime("%Y-%m-%d"), "to": at.strftime("%Y-%m-%d")},
         "counts": {k: len(snap[k]["rows"]) for k in ("adapters", "hosts", "datastores", "alerts")},
         "count": 1, "files": [{"name": "snap.json", "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}]}
    tmp = d / "manifest.json.tmp"
    tmp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "manifest.json")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        st = folder.stat()
        for p in (d, d / "snap.json", d / "manifest.json"):
            os.chown(p, st.st_uid, st.st_gid)
    return d


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="放假的 VCOPS（vROps）每日檢查快照到中繼資料夾（測試用）")
    ap.add_argument("action", choices=("check", "alert", "normal"))
    ap.add_argument("--at", default="", help="批次時間 HH:MM（今天）；沒給：在採用窗內用現在，過了窗用窗尾前 30 分")
    ap.add_argument("--dir", default="", help="中繼資料夾；沒給就讀系統設定")
    a = ap.parse_args(argv)
    db = os.environ.get("ASSET_DB_PATH") or DEFAULT_DB
    c = _ro(db)
    try:
        st = status(c, db)
    finally:
        if c is not None:
            c.close()
    folder = a.dir or st["dir"]
    probs = print_status(st, folder)
    if a.action == "check":
        print("\n" + ("會擋住的地方：\n" + "\n".join(f"  ✗ {p}" for p in probs) if probs else "✓ 設定都對，假批次放進去 1～2 分鐘內會被讀到"))
        return 1 if probs else 0
    if not folder or not Path(folder).is_dir():
        print("\n✗ " + probs[0])
        return 2
    now = datetime.now(TPE)
    at = pick_at(now, a.at, st["window"])
    d = write_batch(Path(folder), build(a.action, at), at)
    print(f"\n✓ 已放入：{d}（批次時間 {at.strftime('%Y-%m-%d %H:%M')}）")
    print("  約 30 秒靜置後由系統讀入（1～2 分鐘）；看：1.5 每日檢查的 VC 列（今天已有人確認過的要按「重新產生」）")
    if probs:
        print("  ⚠ 但上面有設定會擋住：\n" + "\n".join(f"    ✗ {p}" for p in probs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
