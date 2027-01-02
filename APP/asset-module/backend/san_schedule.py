"""SAN 交換器排程收集（2026-12-10，NB 留言 D3；同日 Antigravity 檢核 14 點後修訂）。

## 範圍

- 用「收集憑證」裡 kind=storage 的一筆（加密存放、適用範圍要涵蓋設備 IP），對設定的幾台 SAN switch 每天收一次，
  跑的是 san_collector.READONLY_COMMANDS 唯讀白名單。只給 ssh-dss 的舊設備，**管理員逐台勾了「允許舊版 SSH」**才改走舊版。
- 設定全部在系統設定頁（app_settings `san_collect_schedule`、`san_legacy_ssh_allow`）：開關、每日時間、憑證、哪幾台、
  哪幾台允許舊版 SSH。**預設關閉**。
- 預設 17:30（收盤後）。盤中靜默窗（quiet_window，平日 08:30–15:00）內一律不連線、記延後，窗外第一個 tick 補；
  存檔時就擋：開始時間不可落在「盤中開始前緩衝（依台數估）～盤中結束」；執行時再帶「盤中截止時間」給收集，到了就停。
- 每台每天只試一次（失敗不在同一天重試），結果記：
  ① 本模組 san_schedule_run（每台每天一列，code 標原因類別；畫面與每日檢查讀這張）
  ② 收集紀錄 collect_log（kind=san_collect，actor=排程）——跟人為收集同一份紀錄
- **認證失敗熔斷**：任一台被拒（帳密錯／被鎖／只給非密碼提示），同一組憑證今天其餘設備全部停跑（各寫一列 code=breaker），
  熔斷狀態一直留著，直到管理員改好密碼後在設定頁按「重新啟動排程」——避免拿錯密碼打遍整批交換器、鎖帳號、觸發 SOC。
- 收完後的入庫（store／reconcile／archive）任何失敗也寫一列失敗，保證同一台當天不再重連；連 run 紀錄都寫不進去時，
  記憶體冷卻 EXC_COOLDOWN_MIN 分鐘。
- 不在排程主迴圈同步跑：tick_in_background 開一條背景執行緒（同時只一條），主迴圈立刻返回。
- 憑證稽核在實際結果出來後才記成功／失敗。
- VMware 天條：沿用 onboard_eligibility.login_target_refusal（VMware／判不出來不登入）。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta

import quiet_window as qw

ENTRY = "san_schedule_tick"
SETTING = "san_collect_schedule"
BREAKER_SETTING = "san_schedule_breaker"
DEFAULTS = {"enabled": False, "time": "17:30", "credential": "", "ips": []}
RUN_SQL = ("CREATE TABLE IF NOT EXISTS san_schedule_run (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, ip TEXT NOT NULL, "
           "trigger TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT NOT NULL, ok INTEGER NOT NULL, message TEXT, wwpn_count INTEGER, "
           "code TEXT)")
KEEP_DAYS = 60
#: 每日檢查看「最近一次」要多新：每日一次，容忍 6 小時延遲
FRESH_HOURS = 30
#: 每台估最長幾分鐘（新版 14 指令＋可能改走舊版 300 秒），用來算「盤中開始前」的存檔緩衝
EST_MIN_PER_DEVICE = 6
MIN_BUFFER_MIN = 30
#: 盤中截止時間再提早幾秒（子行程每個指令前檢查）
STOP_MARGIN_S = 60
EXC_COOLDOWN_MIN = 60
SECRET_HIDDEN = "（訊息含密碼，已隱藏）"

_TICK_LOCK = threading.Lock()
_BG_LOCK = threading.Lock()
_EXC_UNTIL: dict[str, datetime] = {}


def _ensure(conn) -> None:
    conn.execute(RUN_SQL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(san_schedule_run)")}
    if "code" not in cols:
        conn.execute("ALTER TABLE san_schedule_run ADD COLUMN code TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_san_schedule_run_day ON san_schedule_run(day, ip)")


def _get_json(conn, key: str):
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    if not row or not row[0]:
        return None
    try:
        return json.loads(row[0])
    except ValueError:
        return None


def _put_json(conn, key: str, value) -> None:
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))


# ---------------------------------------------------------------- 設定
def get_config(conn) -> dict:
    cur = _get_json(conn, SETTING)            # 壞掉的設定：照預設（＝關閉），設定頁看得到、存一次就修好
    cfg = {**json.loads(json.dumps(DEFAULTS)), **{k: v for k, v in (cur if isinstance(cur, dict) else {}).items() if k in DEFAULTS}}
    cfg["enabled"] = bool(cfg["enabled"])
    cfg["ips"] = [str(x) for x in (cfg["ips"] or []) if str(x).strip()]
    import san_collector
    cfg["legacy_ips"] = san_collector.legacy_allowed_ips(conn)
    return cfg


class ConfigError(ValueError):
    """設定不合法。訊息可直接給使用者看。"""


def buffer_minutes(n_devices: int) -> int:
    return max(MIN_BUFFER_MIN, n_devices * EST_MIN_PER_DEVICE)


def _ipv4_list(raw, label: str) -> list[str]:
    import ipaddress

    out: list[str] = []
    for x in raw or []:
        try:
            ip = str(ipaddress.IPv4Address(str(x).strip()))
        except ValueError:
            raise ConfigError(f"{label}「{x}」不是 IPv4 位址") from None
        if ip not in out:
            out.append(ip)
    return out


def validate(conn, body: dict) -> dict:
    import credential_store

    enabled = bool(body.get("enabled"))
    t = qw.parse_hhmm(body.get("time") or "")
    if t is None:
        raise ConfigError("時間格式要是 HH:MM（例 17:30）")
    ips = _ipv4_list(body.get("ips"), "設備")
    legacy = _ipv4_list(body.get("legacy_ips"), "允許舊版 SSH 的設備")
    qcfg = qw.get_config(conn)
    buf = buffer_minutes(len(ips))
    start_dt = datetime.combine(datetime(2000, 1, 3).date(), qcfg["start"])
    eb_dt = start_dt - timedelta(minutes=buf)
    earliest_bad = eb_dt.time()
    wraps = eb_dt.date() < start_dt.date()            # 台數多到緩衝跨過午夜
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
        raise ConfigError("要開排程，至少選一台 SAN switch")
    return {"enabled": enabled, "time": t.strftime("%H:%M"), "credential": cred, "ips": ips, "legacy_ips": legacy}


def save_config(conn, body: dict, by: str | None) -> dict:
    import san_collector

    cfg = validate(conn, body)
    old = get_config(conn)
    legacy = cfg.pop("legacy_ips")
    _put_json(conn, SETTING, cfg)
    _put_json(conn, san_collector.LEGACY_ALLOW_SETTING, legacy)
    conn.commit()
    added = [ip for ip in legacy if ip not in old["legacy_ips"]]
    removed = [ip for ip in old["legacy_ips"] if ip not in legacy]
    try:
        import activity
        changes = [k for k in DEFAULTS if old.get(k) != cfg.get(k)]
        msg = ("SAN 排程收集設定：" + ("、".join(changes) if changes else "排程沒有變更")
               + f"（{'開' if cfg['enabled'] else '關'}，{cfg['time']}，{len(cfg['ips'])} 台，憑證 {cfg['credential'] or '未選'}）")
        if added or removed:
            msg += "；允許舊版 SSH" + (f" 新增 {'、'.join(added)}" if added else "") + (f" 移除 {'、'.join(removed)}" if removed else "")
        activity.log(conn, username=by or "（登入停用）", ip=None, method="PUT", path="/api/san/schedule", status=200, duration_ms=0, action=msg)
    except Exception as exc:  # noqa: BLE001 - 稽核寫不進去不擋設定，但要留痕
        print(f"[san_schedule] activity log failed: {exc}")
    return {**cfg, "legacy_ips": legacy}


# ---------------------------------------------------------------- 熔斷
def get_breaker(conn) -> dict | None:
    b = _get_json(conn, BREAKER_SETTING)
    return b if isinstance(b, dict) and b.get("credential") else None


def resume(conn, by: str | None) -> bool:
    """管理員改好密碼後手動重啟排程（清掉熔斷）。今天已寫的熔斷列不刪（那是紀錄）；今天還沒試過的設備下一個 tick 會接著跑。"""
    b = get_breaker(conn)
    if b is None:
        return False
    conn.execute("DELETE FROM app_settings WHERE key = ?", (BREAKER_SETTING,))
    _ensure(conn)
    # 今天被熔斷停跑的列要拿掉「今天已試過」的效果，否則重啟後今天也不會再跑
    conn.execute("UPDATE san_schedule_run SET trigger = 'breaker' WHERE code = 'breaker' AND trigger = 'auto'")
    conn.commit()
    try:
        import activity
        activity.log(conn, username=by or "（登入停用）", ip=None, method="POST", path="/api/san/schedule/resume", status=200, duration_ms=0,
                     action=f"SAN 排程收集熔斷解除（憑證 {b.get('credential')}，{b.get('at')} 在 {b.get('ip')} 認證失敗）")
    except Exception as exc:  # noqa: BLE001
        print(f"[san_schedule] activity log failed: {exc}")
    return True


def is_auth_failure(msg: str) -> bool:
    low = (msg or "").lower()
    if "收集端 known_hosts" in (msg or ""):
        return False                       # 收集端檔案權限的 Permission denied 不是帳密問題
    return any(k in low for k in ("permission denied", "no supported authentication", "authentication failed",
                                  "authenticationexception", "不是密碼的提示", "帳號或密碼"))


# ---------------------------------------------------------------- 執行一台
def _scrub(msg: str, pw: str | None) -> str:
    return SECRET_HIDDEN if pw and pw in (msg or "") else (msg or "")


def _record(conn, day: str, ip: str, trigger: str, started: str, ok: bool, message: str, wwpn: int | None = None,
            now: datetime | None = None, code: str | None = None) -> None:
    """now：呼叫端注入的時間（測試／補跑）；沒給用台北時鐘。完成時間跟 day／started 用同一個時間基準。"""
    _ensure(conn)
    fin = qw._naive(now) if now is not None else qw.local_now()
    conn.execute("INSERT INTO san_schedule_run (day, ip, trigger, started_at, finished_at, ok, message, wwpn_count, code) VALUES (?,?,?,?,?,?,?,?,?)",
                 (day, ip, trigger, started, fin.strftime("%Y-%m-%d %H:%M:%S"), 1 if ok else 0, (message or "")[:500], wwpn,
                  code or ("ok" if ok else "failed")))
    cut = (fin - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    conn.execute("DELETE FROM san_schedule_run WHERE day < ?", (cut,))
    conn.commit()


def stop_at_for(conn, t: datetime) -> float | None:
    """今天盤中開始前 STOP_MARGIN_S 秒的 epoch；今天沒有盤中（週末／休市／已過開始）回 None。"""
    try:
        cfg = qw.get_config(conn)
    except Exception:  # noqa: BLE001
        return time.time()                 # 讀不到設定：視同立刻要停（fail-closed）
    if cfg["broken"]:
        return time.time()
    if not cfg["enabled"] or t.weekday() >= 5 or t.date().isoformat() in cfg["holidays"]:
        return None
    start = datetime.combine(t.date(), cfg["start"])
    if t >= start:
        return None
    return time.time() + (start - t).total_seconds() - STOP_MARGIN_S


def run_one(conn, ip: str, cfg: dict, now: datetime | None = None, trigger: str = "auto") -> dict:
    """排程收一台。回 {ok, paused?, auth_failed?, message}。失敗寫 san_schedule_run＋collect_log；進盤中被擋＝paused、不寫失敗。"""
    import collect_log
    import credential_store
    import onboard_eligibility
    import onboard_engine
    import san_collector

    t = qw._naive(now)
    started, day = t.strftime("%Y-%m-%d %H:%M:%S"), t.strftime("%Y-%m-%d")
    actor = "排程"
    pw = None
    cred = cfg.get("credential") or ""
    login_ip = ip

    def fail(msg: str, exc: BaseException | None = None, audit: bool = False) -> dict:
        safe = _scrub(msg, pw)
        auth = is_auth_failure(safe)
        if audit:
            credential_store.audit_use(conn, cred, login_ip, False, "SAN 排程收集失敗：" + safe[:200])
        extra = {"trigger": trigger}
        if exc is not None:
            extra["connect_traceback"] = _scrub(onboard_engine.last_connect_trace(login_ip) or "", pw)
        collect_log.record(conn, "san_collect", ip, False, "排程收集失敗：" + safe, actor=actor,
                           exc=RuntimeError(safe) if exc is not None else None, extra=extra)
        _record(conn, day, ip, trigger, started, False, safe, now=now, code="auth" if auth else "failed")
        return {"ok": False, "message": safe, "auth_failed": auth}

    login_ip, refused = onboard_eligibility.login_target_refusal(conn, ip, device_ok=True)   # W-U136：設備專用唯讀收集
    if refused:
        login_ip = ip
        return fail(refused)
    if not cred:
        return fail("排程沒有選 storage 憑證（到 ⚙ 系統設定 › 收集 › 收集身分 › SAN 排程收集 選一筆）")
    try:
        user, pw = credential_store.resolve_storage(conn, cred, login_ip)
    except credential_store.CredentialRefused as exc:
        credential_store.audit_use(conn, cred, login_ip, False, "SAN 排程收集拒用：" + str(exc))
        return fail(str(exc))
    try:
        with qw.use(qw.Run(ENTRY, human=False, db_path=qw._path_of(conn))):
            inv = san_collector.collect(login_ip, user, pw, gate=qw.network_gate,
                                        allow_legacy=login_ip in san_collector.legacy_allowed_ips(conn),
                                        stop_at=stop_at_for(conn, t))
    except qw.QuietWindowBlocked:
        credential_store.audit_use(conn, cred, login_ip, False, "SAN 排程收集未完成：進入盤中靜默，已中止")
        return {"ok": False, "paused": True, "message": "執行中進入盤中靜默窗，已中止；不算失敗，窗外下一個 tick 補"}
    except RuntimeError as exc:
        return fail(str(exc), exc, audit=True)
    except Exception as exc:  # noqa: BLE001 - 未預期的也要留紀錄，不讓排程器整個停
        return fail(f"{type(exc).__name__}: {exc}", exc, audit=True)
    finally:
        user = ""
    credential_store.audit_use(conn, cred, login_ip, True, "SAN 排程收集登入並收集成功")
    try:
        result = san_collector.store(conn, login_ip, inv, actor)
        san_collector.reconcile_hba_san(conn)
        raw = inv.get("_raw") or {}
        san_collector.archive(conn, login_ip, "online_collect", "\n".join(f"### {k}\n{v}" for k, v in raw.items()), True,
                              recognized=raw.keys(), note="排程收集", by=actor)
    except Exception as exc:  # noqa: BLE001 - 入庫失敗也要寫一列失敗，保證同一台當天不再重連
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return fail(f"收到了，但入庫失敗（{type(exc).__name__}: {exc}）；今天不再重連，明天排程會再收")
    msg = f"排程收集成功：WWPN {result.get('wwpn_count')} 筆" + (f"（{inv['ssh_lib']}）" if inv.get("ssh_lib") else "")
    collect_log.record(conn, "san_collect", login_ip, True, msg, actor=actor, extra={"trigger": trigger})
    _record(conn, day, ip, trigger, started, True, msg, result.get("wwpn_count"), now=now)
    return {"ok": True, "message": msg}


def _trip_breaker(conn, cfg: dict, ip: str, message: str, t: datetime, now: datetime | None) -> None:
    """認證失敗：記熔斷、今天其餘設備各寫一列 code=breaker（每日檢查與收集紀錄都看得到），不再連線。"""
    import collect_log

    _put_json(conn, BREAKER_SETTING, {"credential": cfg["credential"], "ip": ip, "at": t.strftime("%Y-%m-%d %H:%M:%S"),
                                      "message": message[:300]})
    conn.commit()
    rest = due_ips(conn, cfg, t, ignore_breaker=True)
    started, day = t.strftime("%Y-%m-%d %H:%M:%S"), t.strftime("%Y-%m-%d")
    why = f"熔斷：憑證「{cfg['credential']}」在 {ip} 認證失敗，今天其餘設備停跑；改好密碼後到設定頁按「重新啟動排程」"
    for other in rest:
        _record(conn, day, other, "auto", started, False, why, now=now, code="breaker")
    collect_log.record(conn, "san_collect", None, False, why + (f"（停跑 {len(rest)} 台：{'、'.join(rest)}）" if rest else ""),
                       actor="排程")


# ---------------------------------------------------------------- 排程
def due_ips(conn, cfg: dict, t: datetime, ignore_breaker: bool = False) -> list[str]:
    """今天到點、而且今天還沒試過的設備（照設定順序）。熔斷中（同一組憑證）回空。純讀。"""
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
    done = {r[0] for r in conn.execute("SELECT DISTINCT ip FROM san_schedule_run WHERE day = ? AND trigger = 'auto'",
                                       (t.strftime("%Y-%m-%d"),))}
    return [ip for ip in cfg["ips"] if ip not in done and _EXC_UNTIL.get(ip, datetime.min) <= t]


def tick(conn, now: datetime | None = None) -> int:
    """排程入口（同步；tick_in_background 在背景執行緒呼叫它）。沒開、沒到點、今天都試過、熔斷中：什麼都不做（也不記延後）。
    有到期的：盤中靜默窗內不連線並記延後；窗外一次處理一台。回處理台數。"""
    if not _TICK_LOCK.acquire(blocking=False):
        return 0
    try:
        cfg = get_config(conn)
        t = qw._naive(now)
        todo = due_ips(conn, cfg, t)
        if not todo:
            return 0
        if qw.defer_if_quiet(conn, "san_schedule_tick", t if now is not None else None):
            return 0
        ip = todo[0]
        try:
            r = run_one(conn, ip, cfg, now=now, trigger="auto")
        except Exception as exc:  # noqa: BLE001 - 連 run 紀錄都寫不進去（資料庫鎖住等）：記憶體冷卻，不每分鐘重連同一台
            import logging

            logging.getLogger("san_schedule").error("SAN 排程收集例外（%s）：%s", ip, type(exc).__name__)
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
    """排程主迴圈呼叫：沒事做就直接返回；有到期設備才開一條背景執行緒跑 tick（同時只一條），主迴圈立刻返回，
    不讓一台沒回應的 SAN 卡住 Teams 告警／每日檢查等後面的 tick。回有沒有開執行緒。"""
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

            logging.getLogger("san_schedule").error("SAN 排程收集背景執行緒失敗：%s", type(exc).__name__)
        finally:
            if c is not None:
                c.close()
            _BG_LOCK.release()
    try:
        threading.Thread(target=worker, daemon=True, name="san-schedule").start()
    except Exception:  # noqa: BLE001 - 開不了執行緒：放鎖，下一輪再試
        _BG_LOCK.release()
        return False
    return True


# ---------------------------------------------------------------- 讀取（設定頁、SAN 收集頁、每日檢查）
def latest_by_ip(conn, ips: list[str]) -> dict[str, dict]:
    _ensure(conn)
    out: dict[str, dict] = {}
    for ip in ips:
        r = conn.execute("SELECT * FROM san_schedule_run WHERE ip = ? ORDER BY id DESC LIMIT 1", (ip,)).fetchone()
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
                     "wwpn_count": r["wwpn_count"] if r else None, "legacy_allowed": ip in cfg["legacy_ips"]})
    return {"config": cfg, "rows": rows, "due_today": due_ips(conn, cfg, t), "breaker": get_breaker(conn),
            "buffer_min": buffer_minutes(len(cfg["ips"])),
            "failed": sum(1 for x in rows if x["ok"] is False), "never": sum(1 for x in rows if x["ok"] is None)}


def daily_check_rows(conn, it: dict, now: datetime) -> list[dict]:
    """1.5 每日檢查的「SAN 排程收集」一列（排程沒開＝不出這一列）。
    每台看最近一次：成功→正常；失敗→異常；超過 FRESH_HOURS 或從沒跑過→無資料。熔斷中一律異常。明細逐台、原因照實。"""
    cfg = get_config(conn)
    if not cfg["enabled"] or not cfg["ips"]:
        return []
    import daily_check as dc

    last = latest_by_ip(conn, cfg["ips"])
    detail, n_ok, n_bad, n_none = [], 0, 0, 0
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
            what = r["message"] or "收集成功"
        else:
            n_bad += 1
            what = "失敗：" + (r["message"] or "原因不明")
        if at is not None and (newest is None or at > newest):
            newest = at
        detail.append({**w, "what": what, "since": r["finished_at"] if r else None})
    b = get_breaker(conn)
    value = f"{len(cfg['ips'])} 台：成功 {n_ok}" + (f"、失敗 {n_bad}" if n_bad else "") + (f"、沒有新資料 {n_none}" if n_none else "")
    if b and b.get("credential") == cfg["credential"]:
        verdict, reason = "bad", (f"熔斷中：憑證「{b['credential']}」{b.get('at')} 在 {b.get('ip')} 認證失敗，排程已停；"
                                  "改好密碼後到 ⚙ 系統設定 › 收集身分 › SAN 排程收集 按「重新啟動排程」")
        value += "（熔斷中）"
    elif n_bad:
        verdict, reason = "bad", f"{n_bad} 台排程收集失敗（原因見明細，收集紀錄另有完整紀錄）"
    elif n_none:
        verdict, reason = "nodata", f"{n_none} 台最近沒有排程收集結果"
    else:
        verdict, reason = "ok", None
    base = {"code": it["code"], "section": it["section"], "name": it["name"], "kind": "auto", "rule": "san_schedule", "extra": it.get("extra")}
    return [{**base, **dc._row(verdict, value, reason, detail=detail, data_at=newest.strftime(dc.FMT) if newest else None,
                               source="SAN 排程收集", fresh=n_none == 0)}]
