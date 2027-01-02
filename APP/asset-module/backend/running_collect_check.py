#!/usr/bin/env python3
"""U227：更版重啟服務前，看有沒有收集正在跑。deploy.sh／install.sh／setup.sh／patch.sh 共用這一支。

只讀資料庫（mode=ro），只用標準函式庫、不 import 本系統其他模組——更新包套用前就要能跑，舊版資料庫缺表缺欄就略過。

「執行中」紀錄什麼時候算殘留（不擋）：
  1. webit3-api 服務沒在跑：收集是服務行程裡的執行緒，行程不在就不可能有在跑的。
  2. 開始時間早於服務這次啟動：執行緒活不過重啟。
  3. 該類別程式裡本來就有的逾時／心跳判斷（分派收集看心跳、AD 同步 30 分、主機診斷 300 秒）。
沒有另外發明天數門檻。

離開碼：0＝可以更新（沒有在跑，或已用環境變數放行）；10＝有收集在跑；11＝查不到狀態。
放行：WEBIT_ALLOW_INTERRUPT_COLLECT=1
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ALLOW_ENV = "WEBIT_ALLOW_INTERRUPT_COLLECT"
SERVICE = "webit3-api"
TPE = timezone(timedelta(hours=8))
FMT = "%Y-%m-%d %H:%M:%S"
RC_OK, RC_RUNNING, RC_UNKNOWN = 0, 10, 11

# (資料表, 給人看的名稱, 算「在跑」的狀態, 開始時間欄（依序取第一個有值的）, 既有的逾時秒數)
TABLES = (
    ("collect_dispatch_run", "分派收集（含每週收集）", ("running",), ("started_at",), None),
    ("batch_onboard_run", "批次納管", ("running",), ("started_at",), None),
    ("scan_runs", "網段掃描", ("running",), ("started_at",), None),
    ("service_collect_runs", "服務盤點收集", ("running",), ("started_at",), None),
    ("software_collect_runs", "軟體盤點收集", ("running",), ("started_at",), None),
    ("account_collect_runs", "帳號盤點收集", ("running",), ("started_at",), None),
    ("aria_dc_direct_runs", "VMware 每日快照（系統直抓）", ("running",), ("started_at",), None),
    ("vrops_runs", "VMware 容量匯入（Aria）", ("running",), ("started_at",), None),
    ("ocp_api_runs", "OCP 叢集收集", ("running",), ("started_at",), None),
    ("ad_ldap_runs", "AD 人員名單同步", ("running",), ("started_at",), 30 * 60),      # ad_ldap_sync.STALE_RUNNING_MIN
    ("golive_run_job", "組態／上線檢核執行", ("queued", "running"), ("started_at", "queued_at"), None),
    ("hk_scan", "目錄清理掃描", ("queued", "running"), ("started_at", "queued_at"), None),
    ("host_diag_run", "主機診斷", ("running",), ("started_at",), 300),               # host_diag.RUNNING_STALE_SEC
    ("ft_job", "檔案傳送", ("running",), ("started_at", "created_at"), None),
)
WUG_LP_KEY = "wug_lp_direct_last"        # wug_lastpoll_direct.LAST_KEY：狀態是 app_settings 裡的一段 JSON
HEARTBEAT_DEFAULT_MIN = 5                # collect_dispatch.DEFAULT_HEARTBEAT_STALE_MINUTES（範圍 3～120）
POST_QUEUE_KEY = "post_onboard_queue_snapshot"      # post_onboard.SNAPSHOT_KEY：納管後收集佇列（正在收＋排隊的序號）
#: 這幾張表的寫入端用「主機本地時間」（SQLite localtime／datetime.now()）；其他表寫台北時間。比較時各用各的基準。
HOST_TIME_TABLES = ("collect_dispatch_run", "golive_run_job", "host_diag_run")
HOST_TZ = None                           # None＝用這台主機的時區（測試才會指定）


def now_tpe() -> datetime:
    return datetime.now(TPE).replace(tzinfo=None)


def _aware(t: datetime, table: str = "") -> datetime:
    """沒帶時區的時間補上寫入端的時區，之後一律比「同一個瞬間」。"""
    if t.tzinfo:
        return t
    if table in HOST_TIME_TABLES:
        return t.replace(tzinfo=HOST_TZ) if HOST_TZ else t.astimezone()
    return t.replace(tzinfo=TPE)


def _parse(s, table: str = "") -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).strip())
    except ValueError:
        return None      # 讀不懂的時間不往外丟：這一列當「開始時間讀不到」，照樣算在跑（往停的方向）
    return _aware(t, table)


def service_state(now: datetime) -> tuple[str, datetime | None]:
    """(active／inactive／unknown, 這次啟動的時間)。查不到一律 unknown（不拿來放行任何紀錄）。"""
    try:
        word = subprocess.run(["systemctl", "is-active", SERVICE], capture_output=True, text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown", None      # 不往外丟：unknown 只會更嚴（不拿服務狀態放行任何紀錄）
    # activating＝服務起不來、正在反覆重啟的等待中：沒有行程在跑，也就沒有收集會被打斷
    if word in ("inactive", "failed", "activating"):
        return "inactive", None
    if word != "active":
        return "unknown", None
    try:
        out = subprocess.run(["systemctl", "show", SERVICE, "-p", "ActiveEnterTimestampMonotonic"],
                             capture_output=True, text=True, timeout=15).stdout.strip()
        usec = int(out.split("=", 1)[1])
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return "active", None       # 不往外丟：沒有啟動時間就不做「早於啟動」的殘留判斷（往停的方向）
    if usec <= 0:
        return "active", None
    return "active", now - timedelta(seconds=max(0.0, uptime - usec / 1_000_000))


def _columns(conn, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _heartbeat_minutes(conn) -> int:
    n = HEARTBEAT_DEFAULT_MIN
    if _columns(conn, "app_settings"):
        r = conn.execute("SELECT value FROM app_settings WHERE key='dispatch_heartbeat_stale_minutes'").fetchone()
        try:
            n = int(str(r[0]).strip()) if r else n
        except ValueError:
            pass      # 設定值壞掉就用預設（跟 collect_dispatch 的讀法一致）
    return min(120, max(3, n))


def find_running(conn, now: datetime, since: datetime | None) -> tuple[list[dict], list[dict]]:
    """回 (在跑的, 判成殘留的)。since＝服務這次啟動的時間（不知道就 None）。"""
    live: list[dict] = []
    residue: list[dict] = []

    def put(label, started, why=None):
        if why is None and since is not None and started is not None and started < since - timedelta(seconds=2):
            why = "開始時間早於服務這次啟動"
        (residue if why else live).append({"label": label, "started": started, "why": why})

    for table, label, states, time_cols, stale_sec in TABLES:
        cols = _columns(conn, table)
        if "status" not in cols:
            continue
        marks = ",".join("?" for _ in states)
        conn_rows = conn.execute(f"SELECT * FROM {table} WHERE status IN ({marks})", states)
        names = [d[0] for d in conn_rows.description]
        for raw in conn_rows.fetchall():
            row = dict(zip(names, raw))
            started = next((t for t in (_parse(row.get(c), table) for c in time_cols) if t), None)
            why = None
            if table == "collect_dispatch_run" and "heartbeat_at" in cols:
                minutes = _heartbeat_minutes(conn)
                beats = [t + timedelta(minutes=minutes) for t in
                         (_parse(row.get("heartbeat_at") or row.get("started_at"), table), _parse(row.get("next_batch_at"), table)) if t]
                if beats and now > max(beats):
                    why = f"心跳超過 {minutes} 分鐘沒更新"
            elif stale_sec and started is not None and (now - started).total_seconds() > stale_sec:
                why = f"超過程式既有的逾時 {stale_sec} 秒"
            put(label, started, why)
    if _columns(conn, "app_settings"):
        def setting(key):
            r = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
            try:
                return json.loads(r[0]) if r and r[0] else None
            except ValueError:
                return None      # 不往外丟：內容壞掉時系統自己也當成沒有這個狀態（wug 直抓、佇列收尾皆如此）

        last = setting(WUG_LP_KEY)
        if isinstance(last, dict) and last.get("status") == "running":
            put("WhatsUp 每日檢查直抓", _parse(last.get("started_at")))
        queue = setting(POST_QUEUE_KEY)
        if isinstance(queue, list) and queue:      # 啟動時會清空，所以非空＝這一次啟動後排的、還沒收完
            put(f"納管後收集佇列（{len(queue)} 台）", None)
    return live, residue


def _fmt_item(it: dict, now: datetime) -> str:
    if it["started"] is None:
        return f"{it['label']}：開始時間沒有紀錄"
    mins = max(0, int((now - it["started"]).total_seconds() // 60))
    span = f"{mins // 60} 小時 {mins % 60} 分" if mins >= 60 else f"{mins} 分鐘"
    return f"{it['label']}：{it['started'].astimezone(TPE).strftime(FMT)} 開始，已經跑 {span}"


def main(argv=None, *, env=None, now: datetime | None = None, state=None, out=None) -> int:
    ap = argparse.ArgumentParser(description="更版前檢查有沒有收集正在跑")
    ap.add_argument("--db", required=True)
    ap.add_argument("--rerun", default="", help="印在訊息裡的重跑指令")
    ap.add_argument("--rerun-env", default="", help="重跑指令要一起帶的環境變數（例 API_HOST=…）")
    a = ap.parse_args(argv)
    env = os.environ if env is None else env
    out = out or sys.stdout
    now = _aware(now) if now else datetime.now(timezone.utc)
    allow = env.get(ALLOW_ENV) == "1"
    say = lambda s: print(s, file=out)    # noqa: E731
    how = " ".join(x for x in ("sudo", f"{ALLOW_ENV}=1", a.rerun_env.strip(), "bash", a.rerun or "<原本的指令>") if x)

    if not Path(a.db).is_file():
        say(f"  收集狀態檢查：還沒有資料庫（{a.db}），略過")
        return RC_OK
    svc, since = state if state is not None else service_state(now)
    since = _aware(since) if since else None
    if svc == "inactive":
        say(f"  收集狀態檢查：{SERVICE} 沒在跑，不會有收集被打斷")
        return RC_OK
    try:
        conn = sqlite3.connect(Path(a.db).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            live, residue = find_running(conn, now, since)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        say(f"!! 查不到收集狀態（{type(exc).__name__}: {exc}）——不知道有沒有收集在跑。")
        if allow:
            say(f"  ⚠ {ALLOW_ENV}=1：照樣更新。")
            return RC_OK
        say(f"!!   停在這裡，服務、資料庫、已安裝的程式都還沒動。排除原因後重跑；確定要照樣更新： {how}")
        return RC_UNKNOWN

    for it in residue:
        say(f"  （殘留的執行中紀錄，不擋：{_fmt_item(it, now)}；{it['why']}）")
    if not live:
        say("  收集狀態檢查：沒有收集在跑")
        return RC_OK
    say(f"!! 有 {len(live)} 件收集正在跑，重啟服務會打斷：")
    for it in live:
        say(f"!!   · {_fmt_item(it, now)}")
    if allow:
        say(f"  ⚠ {ALLOW_ENV}=1：照樣更新，上面這些會被打斷。")
        return RC_OK
    say("!!   停在這裡，服務、資料庫、已安裝的程式都還沒動（程式檔若已先更新，例如 git 合併：磁碟上是新版、服務仍在跑舊版）。兩條路：")
    say("!!     1. 等它跑完再更新（服務重啟過之後，舊的執行中紀錄就不會再擋）")
    say(f"!!     2. 照樣更新（會打斷）： {how}")
    say(f"!!        變數要放在 sudo 之後；這台 sudo 不允許帶環境變數就用 sudo env {ALLOW_ENV}=1 bash …")
    return RC_RUNNING


if __name__ == "__main__":
    sys.exit(main())
