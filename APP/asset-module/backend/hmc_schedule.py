"""HMC 排程收集（2026-12-10，AIX 架構圖缺口 G2 追加／J13）。比照 san_schedule 同一套，共用它的判斷函式，不另寫一套規則。

## 範圍

- 用「收集憑證」裡 kind=storage 的一筆（HMC 唯讀 hmcviewer 帳號；加密存放、適用範圍要涵蓋 HMC IP），對設定的幾台 HMC 每天收一次，
  跑的是 hmc_collector.READONLY_TEMPLATES 唯讀白名單。
- 設定全部在系統設定頁（app_settings `hmc_collect_schedule`）：開關、每日時間、憑證、哪幾台。**預設關閉**、預設 18:00（收盤後，跟 SAN 17:30 錯開）。
- 盤中靜默窗（quiet_window，平日 08:30–15:00）內一律不連線、記延後；存檔時就擋開始時間落在「盤中開始前緩衝（依台數估）～盤中結束」；
  執行時帶「盤中截止時間」給收集，每個指令前檢查，到了就停。
- 每台每天只試一次（失敗當天不重試），結果記 hmc_schedule_run（每台每天一列）＋收集紀錄 collect_log（kind=hmc_collect，actor=排程）。
- **認證失敗熔斷**：任一台被拒，同一組憑證今天其餘 HMC 全部停跑（各寫一列 code=breaker），直到管理員在設定頁按「重新啟動排程」。
- 入庫失敗也寫一列失敗；連 run 紀錄都寫不進去時記憶體冷卻。tick_in_background 背景執行緒跑（同時只一條）。
- VMware 天條：沿用 onboard_eligibility.login_target_refusal（VMware／判不出來不登入）。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

import quiet_window as qw
import san_schedule as ss          # 共用：熔斷判斷、盤中截止、設定 JSON 讀寫、IPv4 驗證、密碼遮蔽

ENTRY = "hmc_schedule_tick"
SETTING = "hmc_collect_schedule"
BREAKER_SETTING = "hmc_schedule_breaker"
DEFAULTS = {"enabled": False, "time": "18:00", "credential": "", "ips": []}
RUN_SQL = ("CREATE TABLE IF NOT EXISTS hmc_schedule_run (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, ip TEXT NOT NULL, "
           "trigger TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL, ok INTEGER NOT NULL, message TEXT, "
           "lpar_count INTEGER, code TEXT)")
KEEP_DAYS = 60
FRESH_HOURS = 30
#: 每台 HMC 估最長幾分鐘（每個系統 12 條指令、每條一次 SSH），用來算「盤中開始前」的存檔緩衝
EST_MIN_PER_DEVICE = 10
MIN_BUFFER_MIN = 30
EXC_COOLDOWN_MIN = 60

ConfigError = ss.ConfigError
is_auth_failure = ss.is_auth_failure
stop_at_for = ss.stop_at_for

_TICK_LOCK = threading.Lock()
_BG_LOCK = threading.Lock()
_EXC_UNTIL: dict[str, datetime] = {}


def _ensure(conn) -> None:
    conn.execute(RUN_SQL)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_hmc_schedule_run_day ON hmc_schedule_run(day, ip)")


def buffer_minutes(n_devices: int) -> int:
    return max(MIN_BUFFER_MIN, n_devices * EST_MIN_PER_DEVICE)


# ---------------------------------------------------------------- 設定
def get_config(conn) -> dict:
    cur = ss._get_json(conn, SETTING)
    cfg = {**json.loads(json.dumps(DEFAULTS)), **{k: v for k, v in (cur if isinstance(cur, dict) else {}).items() if k in DEFAULTS}}
    cfg["enabled"] = bool(cfg["enabled"])
    cfg["ips"] = [str(x) for x in (cfg["ips"] or []) if str(x).strip()]
    return cfg


def validate(conn, body: dict) -> dict:
    import credential_store

    enabled = bool(body.get("enabled"))
    t = qw.parse_hhmm(body.get("time") or "")
    if t is None:
        raise ConfigError("時間格式要是 HH:MM（例 18:00）")
    ips = ss._ipv4_list(body.get("ips"), "HMC")
    qcfg = qw.get_config(conn)
    buf = buffer_minutes(len(ips))
    start_dt = datetime.combine(datetime(2000, 1, 3).date(), qcfg["start"])
    eb_dt = start_dt - timedelta(minutes=buf)
    earliest_bad = eb_dt.time()
    wraps = eb_dt.date() < start_dt.date()
    if (earliest_bad <= t or t < qcfg["end"]) if wraps else (earliest_bad <= t < qcfg["end"]):
        raise ConfigError(f"{t.strftime('%H:%M')} 太接近或落在盤中靜默時段（{qcfg['start'].strftime('%H:%M')}–{qcfg['end'].strftime('%H:%M')}）："
                          f"{len(ips)} 台約要 {buf} 分鐘，{earliest_bad.strftime('%H:%M')} 起就可能跑進盤中；請改成收盤後")
    cred = str(body.get("credential") or "").strip()
    if cred:
        row = conn.execute("SELECT kind, scope FROM collect_credential WHERE name = ?", (cred,)).fetchone()
        if row is None or row["kind"] != "storage":
            raise ConfigError(f"「{cred}」不是已設定的 storage 類型憑證")
        bad = [ip for ip in ips if not credential_store.scope_allows(row["scope"], ip) or not (row["scope"] or "").strip()]
        if bad:
            raise ConfigError(f"憑證「{cred}」的適用範圍（{row['scope'] or '未設定'}）不含：{'、'.join(bad)}")
    if enabled and not cred:
        raise ConfigError("要開排程，先選一筆 storage 憑證")
    if enabled and not ips:
        raise ConfigError("要開排程，至少選一台 HMC")
    return {"enabled": enabled, "time": t.strftime("%H:%M"), "credential": cred, "ips": ips}


def save_config(conn, body: dict, by: str | None) -> dict:
    cfg = validate(conn, body)
    old = get_config(conn)
    ss._put_json(conn, SETTING, cfg)
    conn.commit()
    try:
        import activity
        changes = [k for k in DEFAULTS if old.get(k) != cfg.get(k)]
        msg = ("HMC 排程收集設定：" + ("、".join(changes) if changes else "沒有變更")
               + f"（{'開' if cfg['enabled'] else '關'}，{cfg['time']}，{len(cfg['ips'])} 台，憑證 {cfg['credential'] or '未選'}）")
        activity.log(conn, username=by or "（登入停用）", ip=None, method="PUT", path="/api/hmc/schedule", status=200, duration_ms=0, action=msg)
    except Exception as exc:  # noqa: BLE001 - 稽核寫不進去不擋設定，但要留痕
        print(f"[hmc_schedule] activity log failed: {exc}")
    return cfg


# ---------------------------------------------------------------- 熔斷
def get_breaker(conn) -> dict | None:
    b = ss._get_json(conn, BREAKER_SETTING)
    return b if isinstance(b, dict) and b.get("credential") else None


def resume(conn, by: str | None) -> bool:
    b = get_breaker(conn)
    if b is None:
        return False
    conn.execute("DELETE FROM app_settings WHERE key = ?", (BREAKER_SETTING,))
    _ensure(conn)
    # 熔斷停跑的列＋觸發熔斷的那台（code=auth）都放行：改好密碼重啟後，首台當天也會補收
    conn.execute("UPDATE hmc_schedule_run SET trigger = 'breaker' WHERE code IN ('breaker', 'auth') AND trigger = 'auto'")
    conn.commit()
    try:
        import activity
        activity.log(conn, username=by or "（登入停用）", ip=None, method="POST", path="/api/hmc/schedule/resume", status=200, duration_ms=0,
                     action=f"HMC 排程收集熔斷解除（憑證 {b.get('credential')}，{b.get('at')} 在 {b.get('ip')} 認證失敗）")
    except Exception as exc:  # noqa: BLE001
        print(f"[hmc_schedule] activity log failed: {exc}")
    return True


# ---------------------------------------------------------------- 執行一台
def _record(conn, day: str, ip: str, trigger: str, started: str, ok: bool, message: str, lpars: int | None = None,
            now: datetime | None = None, code: str | None = None) -> None:
    _ensure(conn)
    fin = qw._naive(now) if now is not None else qw.local_now()
    conn.execute("INSERT INTO hmc_schedule_run (day, ip, trigger, started_at, finished_at, ok, message, lpar_count, code) VALUES (?,?,?,?,?,?,?,?,?)",
                 (day, ip, trigger, started, fin.strftime("%Y-%m-%d %H:%M:%S"), 1 if ok else 0, (message or "")[:500], lpars,
                  code or ("ok" if ok else "failed")))
    cut = (fin - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    conn.execute("DELETE FROM hmc_schedule_run WHERE day < ?", (cut,))
    conn.commit()


def run_one(conn, ip: str, cfg: dict, now: datetime | None = None, trigger: str = "auto") -> dict:
    """排程收一台 HMC。回 {ok, paused?, auth_failed?, message}。"""
    import collect_log
    import credential_store
    import hmc_collector
    import onboard_eligibility

    t = qw._naive(now)
    started, day = t.strftime("%Y-%m-%d %H:%M:%S"), t.strftime("%Y-%m-%d")
    actor = "排程"
    pw = None
    cred = cfg.get("credential") or ""
    login_ip = ip

    def fail(msg: str, exc: BaseException | None = None, audit: bool = False, check_auth: bool = False) -> dict:
        safe = ss._scrub(msg, pw)
        # 只有 SSH 收集階段的失敗才判認證失敗（熔斷）；拒登、憑證拒用、入庫失敗字眼剛好命中也不可熔斷整批。
        # 用原文判斷（只比對關鍵字，不外流）；遮蔽後的訊息認不出是認證失敗
        auth = check_auth and is_auth_failure(msg)
        if audit:
            credential_store.audit_use(conn, cred, login_ip, False, "HMC 排程收集失敗：" + safe[:200])
        collect_log.record(conn, "hmc_collect", ip, False, "排程收集失敗：" + safe, actor=actor,
                           exc=RuntimeError(safe) if exc is not None else None, extra={"trigger": trigger})
        _record(conn, day, ip, trigger, started, False, safe, now=now, code="auth" if auth else "failed")
        return {"ok": False, "message": safe, "auth_failed": auth}

    login_ip, refused = onboard_eligibility.login_target_refusal(conn, ip, device_ok=True)   # W-U136：設備專用唯讀收集
    if refused:
        login_ip = ip
        return fail(refused)
    if not cred:
        return fail("排程沒有選 storage 憑證（到 ⚙ 系統設定 › 收集身分 › HMC 排程收集 選一筆）")
    try:
        user, pw = credential_store.resolve_storage(conn, cred, login_ip)
    except credential_store.CredentialRefused as exc:
        credential_store.audit_use(conn, cred, login_ip, False, "HMC 排程收集拒用：" + str(exc))
        return fail(str(exc))
    try:
        with qw.use(qw.Run(ENTRY, human=False, db_path=qw._path_of(conn))):
            inv = hmc_collector.collect(login_ip, user, pw, gate=qw.network_gate, stop_at=stop_at_for(conn, t))
    except qw.QuietWindowBlocked:
        credential_store.audit_use(conn, cred, login_ip, False, "HMC 排程收集未完成：進入盤中靜默，已中止")
        return {"ok": False, "paused": True, "message": "執行中進入盤中靜默窗，已中止；不算失敗，窗外下一個 tick 補"}
    except RuntimeError as exc:
        return fail(str(exc), exc, audit=True, check_auth=True)
    except Exception as exc:  # noqa: BLE001 - 未預期的也要留紀錄，不讓排程器整個停
        return fail(f"{type(exc).__name__}: {exc}", exc, audit=True, check_auth=True)
    finally:
        user = ""
    credential_store.audit_use(conn, cred, login_ip, True, "HMC 排程收集登入並收集成功")
    try:
        result = hmc_collector.store(conn, login_ip, inv, actor)
    except Exception as exc:  # noqa: BLE001 - 入庫失敗也要寫一列失敗，保證同一台當天不再重連
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return fail(f"收到了，但入庫失敗（{type(exc).__name__}: {exc}）；今天不再重連，明天排程會再收")
    msg = f"排程收集成功：{result.get('system_count')} 系統／{result.get('lpar_count')} 分區、虛擬 FC WWPN {result.get('vfc_count')} 筆"
    if result.get("partial"):
        msg += "；只收到一半，缺：" + "；".join(result["partial"])[:300]
    collect_log.record(conn, "hmc_collect", login_ip, True, msg, actor=actor, extra={"trigger": trigger})
    _record(conn, day, ip, trigger, started, True, msg, result.get("lpar_count"), now=now,
            code="partial" if result.get("partial") else "ok")
    return {"ok": True, "message": msg}


def _trip_breaker(conn, cfg: dict, ip: str, message: str, t: datetime, now: datetime | None) -> None:
    import collect_log

    ss._put_json(conn, BREAKER_SETTING, {"credential": cfg["credential"], "ip": ip, "at": t.strftime("%Y-%m-%d %H:%M:%S"),
                                         "message": message[:300]})
    conn.commit()
    rest = due_ips(conn, cfg, t, ignore_breaker=True)
    started, day = t.strftime("%Y-%m-%d %H:%M:%S"), t.strftime("%Y-%m-%d")
    why = f"熔斷：憑證「{cfg['credential']}」在 {ip} 認證失敗，今天其餘 HMC 停跑；改好密碼後到設定頁按「重新啟動排程」"
    for other in rest:
        _record(conn, day, other, "auto", started, False, why, now=now, code="breaker")
    collect_log.record(conn, "hmc_collect", None, False, why + (f"（停跑 {len(rest)} 台：{'、'.join(rest)}）" if rest else ""),
                       actor="排程")


# ---------------------------------------------------------------- 排程
def due_ips(conn, cfg: dict, t: datetime, ignore_breaker: bool = False) -> list[str]:
    if not cfg["enabled"] or not cfg["ips"] or not cfg["credential"]:
        return []
    if not ignore_breaker:
        b = get_breaker(conn)
        if b and b.get("credential") == cfg["credential"]:
            return []
    at = qw.parse_hhmm(cfg["time"])
    if at is None or t.time() < at:
        return []
    _ensure(conn)
    done = {r[0] for r in conn.execute("SELECT DISTINCT ip FROM hmc_schedule_run WHERE day = ? AND trigger = 'auto'",
                                       (t.strftime("%Y-%m-%d"),))}
    return [ip for ip in cfg["ips"] if ip not in done and _EXC_UNTIL.get(ip, datetime.min) <= t]


def tick(conn, now: datetime | None = None) -> int:
    """排程入口。沒開、沒到點、今天都試過、熔斷中：什麼都不做。有到期的：盤中靜默窗內不連線並記延後；窗外一次處理一台。"""
    if not _TICK_LOCK.acquire(blocking=False):
        return 0
    try:
        cfg = get_config(conn)
        t = qw._naive(now)
        todo = due_ips(conn, cfg, t)
        if not todo:
            return 0
        if qw.defer_if_quiet(conn, "hmc_schedule_tick", t if now is not None else None):
            return 0
        ip = todo[0]
        try:
            r = run_one(conn, ip, cfg, now=now, trigger="auto")
        except Exception as exc:  # noqa: BLE001 - 連 run 紀錄都寫不進去：記憶體冷卻，不每分鐘重連同一台
            import logging

            logging.getLogger("hmc_schedule").error("HMC 排程收集例外（%s）：%s", ip, type(exc).__name__)
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            _EXC_UNTIL[ip] = t + timedelta(minutes=EXC_COOLDOWN_MIN)
            return 0
        if r.get("auth_failed"):
            _trip_breaker(conn, cfg, ip, r.get("message") or "", t, now)
        return 0 if r.get("paused") else 1
    finally:
        _TICK_LOCK.release()


def tick_in_background(conn) -> bool:
    """排程主迴圈呼叫：有到期 HMC 才開一條背景執行緒跑 tick（同時只一條），主迴圈立刻返回。"""
    try:
        if not due_ips(conn, get_config(conn), qw.local_now()):
            return False
    except Exception:  # noqa: BLE001 - 判斷不出來就交給背景 tick 自己判斷
        pass
    if not _BG_LOCK.acquire(blocking=False):
        return False
    db_path = qw._path_of(conn)

    def worker():
        c = None
        try:
            from pathlib import Path

            from db import get_connection
            c = get_connection(Path(db_path) if db_path else None)
            tick(c)
        except Exception as exc:  # noqa: BLE001 - 寫系統日誌，下一輪再判斷
            import logging

            logging.getLogger("hmc_schedule").error("HMC 排程收集背景執行緒失敗：%s", type(exc).__name__)
        finally:
            if c is not None:
                c.close()
            _BG_LOCK.release()
    try:
        threading.Thread(target=worker, daemon=True, name="hmc-schedule").start()
    except Exception:  # noqa: BLE001 - 開不了執行緒：放鎖，下一輪再試
        _BG_LOCK.release()
        return False
    return True


# ---------------------------------------------------------------- 讀取（設定頁、HMC 收集頁、每日檢查）
def latest_by_ip(conn, ips: list[str]) -> dict[str, dict]:
    _ensure(conn)
    out: dict[str, dict] = {}
    for ip in ips:
        r = conn.execute("SELECT * FROM hmc_schedule_run WHERE ip = ? ORDER BY id DESC LIMIT 1", (ip,)).fetchone()
        if r:
            out[ip] = dict(r)
    return out


def status(conn, now: datetime | None = None) -> dict:
    cfg = get_config(conn)
    t = qw._naive(now)
    last = latest_by_ip(conn, cfg["ips"])
    rows = []
    for n, ip in enumerate(cfg["ips"], 1):
        r = last.get(ip)
        rows.append({"__no": n, "ip": ip, "last_at": r["finished_at"] if r else None, "ok": (bool(r["ok"]) if r else None),
                     "code": r["code"] if r else None, "message": r["message"] if r else None,
                     "lpar_count": r["lpar_count"] if r else None})
    return {"config": cfg, "rows": rows, "due_today": due_ips(conn, cfg, t), "breaker": get_breaker(conn),
            "buffer_min": buffer_minutes(len(cfg["ips"])),
            "failed": sum(1 for x in rows if x["ok"] is False), "never": sum(1 for x in rows if x["ok"] is None)}


def daily_check_rows(conn, it: dict, now: datetime) -> list[dict]:
    """1.5 每日檢查的「HMC 排程收集」一列（排程沒開＝不出這一列）。成功→正常（只收到一半照寫缺哪部分）；失敗→異常；太久沒結果→無資料。"""
    cfg = get_config(conn)
    if not cfg["enabled"] or not cfg["ips"]:
        return []
    import daily_check as dc

    last = latest_by_ip(conn, cfg["ips"])
    detail, n_ok, n_bad, n_none, n_part = [], 0, 0, 0, 0
    newest = None
    for ip in cfg["ips"]:
        r = last.get(ip)
        at = dc._parse(r["finished_at"]) if r else None
        w = dc._who(conn, ip)
        if r is None or at is None or now - at > timedelta(hours=FRESH_HOURS):
            n_none += 1
            what = "最近 30 小時沒有排程收集紀錄" if r else "排程還沒收過"
        elif r["ok"]:
            n_ok += 1
            n_part += 1 if r["code"] == "partial" else 0
            what = r["message"] or "收集成功"
        else:
            n_bad += 1
            what = "失敗：" + (r["message"] or "原因不明")
        if at is not None and (newest is None or at > newest):
            newest = at
        detail.append({**w, "what": what, "since": r["finished_at"] if r else None})
    b = get_breaker(conn)
    value = (f"{len(cfg['ips'])} 台：成功 {n_ok}" + (f"（只收到一半 {n_part}）" if n_part else "")
             + (f"、失敗 {n_bad}" if n_bad else "") + (f"、沒有新資料 {n_none}" if n_none else ""))
    if b and b.get("credential") == cfg["credential"]:
        verdict, reason = "bad", (f"熔斷中：憑證「{b['credential']}」{b.get('at')} 在 {b.get('ip')} 認證失敗，排程已停；"
                                  "改好密碼後到 ⚙ 系統設定 › 收集身分 › HMC 排程收集 按「重新啟動排程」")
        value += "（熔斷中）"
    elif n_bad:
        verdict, reason = "bad", f"{n_bad} 台排程收集失敗（原因見明細，收集紀錄另有完整紀錄）"
    elif n_none:
        verdict, reason = "nodata", f"{n_none} 台最近沒有排程收集結果"
    elif n_part:
        # 只收到一半不亮紅：有的機型本來就不支援某指令（例 procpool 只有多共用池的機型有），亮紅會天天紅；缺哪部分照寫在原因與明細
        verdict, reason = "ok", f"{n_part} 台只收到一半（缺哪一部分見明細）"
    else:
        verdict, reason = "ok", None
    base = {"code": it["code"], "section": it["section"], "name": it["name"], "kind": "auto", "rule": "hmc_schedule", "extra": it.get("extra")}
    return [{**base, **dc._row(verdict, value, reason, detail=detail, data_at=newest.strftime(dc.FMT) if newest else None,
                               source="HMC 排程收集", fresh=n_none == 0)}]
