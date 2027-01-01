#!/usr/bin/env python3
"""放一批「假的 WhatsUp 告警」到本機 WEBIT3 的中繼資料夾，讓收不到 WhatsUp 的機器也能測整條告警流程。

用途：公司有一台 WEBIT3 收得到 WhatsUp、另一台收不到；收不到的那台用這支放假批次，走的是跟真資料一模一樣的路
（中繼資料夾 → relay_import 驗證 → wug_alert 開事件 → 首頁「需要注意」→ Teams／Email）。

在 WEBIT3 主機上以 root 跑（只讀資料庫、只寫中繼資料夾，不改任何設定、不連任何主機）：

    python3 fake_wug_alert.py check              # 只看：中繼資料夾、告警開關、最後收到時間（不寫任何東西）
    python3 fake_wug_alert.py down               # 放 3 台假設備斷線（預設已斷 30 分，可直接進「需要注意」）
    python3 fake_wug_alert.py down --count 1 --minutes 3
    python3 fake_wug_alert.py down --ips 10.99.1.10,10.99.1.11    # 指定 IP（用真資產的 IP 才看得到業務系統與負責人）
    python3 fake_wug_alert.py heartbeat          # 放一份心跳（測「監控中斷／恢復」）
    python3 fake_wug_alert.py recover            # 讓假設備恢復（只結案假設備，真告警不動）

假設備一律：設備 id 以 TEST- 開頭、名稱以「【測試】」開頭、監控項目叫「測試假告警」，畫面與通知一眼分得出來。
down 送的是「不完整掃描」：只會開新告警，絕不會把真的告警當成恢復結案。
recover 送「只抓有問題設備」的完整掃描，並在 recovered_ids 只列假設備 → 只有假設備結案（一次最多 5 台，不觸發大量結案保護）。
資料庫位置：環境變數 ASSET_DB_PATH，沒設就用 /opt/webit3/data/asset.db；中繼資料夾讀系統設定（資料匯入 › 中繼資料夾），也可用 --dir 指定。
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_DB = "/opt/webit3/data/asset.db"
TPE = timezone(timedelta(hours=8))
MAX_COUNT = 5                      # wug_alert.SUSPECT_MIN_EVENTS：恢復一次超過 5 筆會被當成收集異常擱置
TEST_PREFIX = "TEST-"
MONITOR = "測試假告警"


def _db_path() -> str:
    return os.environ.get("ASSET_DB_PATH") or DEFAULT_DB


def _ro(path: str) -> sqlite3.Connection | None:
    if not Path(path).is_file():
        return None
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


def _setting(c: sqlite3.Connection | None, key: str) -> str:
    if c is None:
        return ""
    try:
        r = c.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return ""
    return (r["value"] if r else "") or ""


def status(c: sqlite3.Connection | None, db: str) -> dict:
    try:
        wug = json.loads(_setting(c, "wug_alert") or "{}")
    except ValueError:
        wug = {}
    teams = {}
    try:
        teams = json.loads(_setting(c, "teams_notify") or "{}")
    except ValueError:
        pass
    return {"db": db if c is not None else f"{db}（找不到）", "dir": _setting(c, "relay_import_dir"),
            "relay_enabled": _setting(c, "relay_import_enabled") == "1", "wug_enabled": bool(wug.get("enabled")),
            "teams_enabled": bool(teams.get("enabled")) if isinstance(teams, dict) else False,
            "last_recv": _setting(c, "wug_alert_last_recv"), "last_snap": _setting(c, "wug_alert_last_snap")}


def print_status(st: dict, folder: str) -> list[str]:
    """印狀態，回「會讓假批次進不來」的問題清單。"""
    probs = []
    print(f"資料庫　　　　：{st['db']}")
    print(f"中繼資料夾　　：{folder or '（沒設定）'}")
    if not folder:
        probs.append("沒設定中繼資料夾（⚙ 系統設定 › 資料 › 資料匯入 › 中繼資料夾），或用 --dir 指定")
    elif not Path(folder).is_dir():
        probs.append(f"中繼資料夾不存在：{folder}")
    print(f"中繼匯入開關　：{'開' if st['relay_enabled'] else '關'}（告警批次不受這個開關影響，每分鐘照讀）")
    print(f"WhatsUp 告警　：{'開' if st['wug_enabled'] else '關'}")
    if not st["wug_enabled"]:
        probs.append("WhatsUp 告警沒開（告警設定）→ 批次會被收下，但不會開事件、不會通知")
    print(f"Teams 通知　　：{'開（假告警會真的推一則；不給 --ips 才看得出是【測試】）' if st['teams_enabled'] else '關（只記錄、不推）'}")
    print(f"最後收到告警批次：{st['last_recv'] or '從沒收到過'}")
    print(f"最後套用的快照：{st['last_snap'] or '—'}")
    return probs


def fake_ips(n: int) -> list[str]:
    return [f"10.99.250.{i}" for i in range(1, n + 1)]


def parse_ips(text: str) -> list[str]:
    out = []
    for p in [x.strip() for x in text.split(",") if x.strip()]:
        try:
            out.append(str(ipaddress.ip_address(p)))
        except ValueError:
            sys.exit(f"IP 格式不對：{p}")
    return out


def devices_for(ips: list[str], minutes: int) -> list[dict]:
    return [{"id": f"{TEST_PREFIX}{i}", "name": f"【測試】假設備{i}", "host_name": f"fake-wug-{i}.test", "ip": ip,
             "worst_state": "Down", "monitors_ok": True,
             "monitors": [{"name": MONITOR, "type": "active", "status": f"Down at least {minutes} min", "enabled": "True"}]}
            for i, ip in enumerate(ips, 1)]


def build(kind: str, devices: list[dict], now: datetime, recovered: list[str] | None = None) -> dict:
    if kind == "heartbeat":
        return {"kind": "heartbeat", "group": {}, "scan": {}, "devices": []}
    if recovered is not None:
        # 「只抓有問題設備」的完整掃描：各狀態 0 台、這批 0 台 → 台數對得上；只有 recovered_ids 裡的（假設備）會結案
        return {"kind": "scan", "group": {"stateSummaries": [{"state": s, "deviceCount": 0} for s in ("Down", "Maintenance", "Unknown")],
                                          "lastStateChangeUtc": now.astimezone(timezone.utc).isoformat()},
                "scan": {"complete": True, "mode": "state filter", "pages_read": 1, "devices_seen": 0, "stopped_reason": "",
                         "recovered_ids": recovered},
                "devices": []}
    # 不完整掃描：只開新告警、不結案任何東西（真的告警不會被誤判恢復）
    return {"kind": "scan", "group": {"lastStateChangeUtc": now.astimezone(timezone.utc).isoformat()},
            "scan": {"complete": False, "pages_read": 1, "devices_seen": len(devices), "stopped_reason": "fake_wug_alert 測試批次（不完整掃描，不結案）"},
            "devices": devices}


def write_batch(folder: Path, snap: dict, now: datetime) -> Path:
    for n in range(100):                               # 同一秒放兩批：名稱加序號，不撞名
        name = f"wugalert_{now.strftime('%Y%m%dT%H%M%S')}_test{os.getpid() % 1000:03d}{n:02d}"
        d = folder / name
        try:
            d.mkdir()
            break
        except FileExistsError:
            continue
    else:
        sys.exit("同一秒內放太多批，請稍後再試")
    raw = json.dumps(snap, ensure_ascii=False).encode("utf-8")
    (d / "snapshot.json").write_bytes(raw)
    m = {"source": "whatsup_alert", "batch_id": name, "schema_version": "1", "collector_version": "fake_wug_alert 1（測試）",
         "collected_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "time_zone": "UTC",
         "range": {"from": now.strftime("%Y-%m-%d"), "to": now.strftime("%Y-%m-%d")},
         "count": 1, "files": [{"name": "snapshot.json", "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}]}
    tmp = d / "manifest.json.tmp"                      # 先寫 .tmp 再改名：看得到 manifest＝這批寫完了
    tmp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "manifest.json")
    if hasattr(os, "geteuid") and os.geteuid() == 0:   # root 跑：交給中繼資料夾的擁有者，之後保存期清理才刪得掉
        st = folder.stat()
        for p in (d, d / "snapshot.json", d / "manifest.json"):
            os.chown(p, st.st_uid, st.st_gid)
    return d


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="放假的 WhatsUp 告警批次到中繼資料夾（測試用）")
    ap.add_argument("action", choices=("check", "down", "heartbeat", "recover"))
    ap.add_argument("--count", type=int, default=3, help=f"假設備台數（1～{MAX_COUNT}，預設 3）")
    ap.add_argument("--minutes", type=int, default=30, help="已斷幾分鐘（預設 30，超過需要注意門檻）")
    ap.add_argument("--ips", default="", help="逗號分隔的 IP；沒給就用 10.99.250.x（對不到資產＝預設當 🔴）")
    ap.add_argument("--dir", default="", help="中繼資料夾；沒給就讀系統設定")
    ap.add_argument("--allow-teams", action="store_true", help="Teams 開著仍用 --ips 指定的真 IP（通知標題會是真主機名）")
    a = ap.parse_args(argv)

    db = _db_path()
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

    ips = parse_ips(a.ips) if a.ips else fake_ips(max(1, min(a.count, MAX_COUNT)))
    if not 1 <= len(ips) <= MAX_COUNT:
        sys.exit(f"一次 1～{MAX_COUNT} 台")
    if a.action == "down" and a.ips and st["teams_enabled"] and not a.allow_teams:
        # 對到真資產時，通知標題是真主機名（不是【測試】假設備名），收到的人分不出是測試 → Teams 開著就不放
        print("\n✗ Teams 通知開著，指定 IP 對到真資產時通知標題會是真主機名、看不出是測試；"
              "要測就不要給 --ips（用 10.99.250.x），或確定要推再加 --allow-teams")
        return 3
    now = datetime.now(TPE)
    if a.action == "down":
        snap = build("scan", devices_for(ips, max(0, a.minutes)), now)
    elif a.action == "heartbeat":
        snap = build("heartbeat", [], now)
    else:
        snap = build("scan", [], now, recovered=[f"{TEST_PREFIX}{i}" for i in range(1, MAX_COUNT + 1)])
    d = write_batch(Path(folder), snap, now)
    print(f"\n✓ 已放入：{d}")
    if a.action == "down":
        print(f"  假設備 {len(ips)} 台：" + "、".join(ips) + f"（已斷 {a.minutes} 分）")
    print("  約 30 秒靜置後由系統讀入（1～2 分鐘）；看：首頁「需要注意」、告警頁、資料匯入頁的匯入紀錄")
    if probs:
        print("  ⚠ 但上面有設定會擋住：\n" + "\n".join(f"    ✗ {p}" for p in probs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
