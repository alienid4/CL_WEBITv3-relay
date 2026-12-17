"""6.2 設備收集：「測連線」＋SAN／HMC 的「上次嘗試」＋同一台不重複收集（U121，2026-12-17）。⚠ 危險區 D2（會對設備發 TCP 連線）。

測連線（tcp_check／check_many）：
- 只對「該設備收集程式實際會連的埠」做一次 TCP 連線，**連上就關**：不登入、不送任何指令、不做 SSH 交握（不送 SSH 版本字串）。
  四種設備（SAN 交換器、FlashSystem、HMC、VIOS）的收集程式都走 onboard_engine 的 SSH（埠＝onboard_engine.SSH_PORT，22）；
  SAN 舊版 SSH 子行程也是同一個埠（san_collector.collect_legacy 傳 onboard_engine.SSH_PORT）。
- 結果只寫觀測到的事實：可連／目的埠沒回應／目的埠回拒絕／路由不通／名稱解析不到（沒測過＝尚未測）。
  **不寫「被防火牆擋」這種結論**——同一個「沒回應」也可能是設備關機、位址錯、回程路由；可能原因由畫面收進註。
- 人按下才跑（不排程）；盤中要本人輸入 Y（路由掛 quiet_deps manual_diag，跟「收集」同一個入口）。

存放：一張小表 device_reach（kind＋ip 一列），不加在 san_switch／hmc_console／flash_system／vios_host 上。理由：
  6.2 的清單是「資產庫登記的＋收過的」拼出來的，沒收過的設備在那四張表裡沒有列；為了存測連線結果去那四張表插列，
  會讓 san_index／san_fabric.rebuild／reconcile_hba_san／list_consoles 這些「有列就當收過」的讀取端多出幽靈設備（D3）。
  分開一張表＝那四張表的語意完全不動、舊版程式讀不到這張表也不受影響。

上次嘗試（SAN／HMC）：FlashSystem／VIOS 本來就有 last_attempt_at／last_kind／last_message（記在各自的表）；
  SAN／HMC 沒有，同上理由記在 device_reach 的 attempt_* 欄（成功也記，才看得出「最近一次是成功還是失敗」）。

同一台不重複收集（busy）：程序內的集合＋鎖。服務只有一個程序（deploy.sh 的 uvicorn 沒開 --workers），
  重啟後集合是空的＝**不會留下永遠鎖住的狀態**；不落庫是刻意的。
"""
from __future__ import annotations

import errno
import re
import socket
import threading
import time
from contextlib import contextmanager
from datetime import datetime

#: 6.2 設備收集「TCP 連上」的上限秒數（主管 2026-12-17 暫定 10；使用者還沒拍板）。測連線用同一個數字。
#: 只管 TCP 連上那一段；SSH 開場、認證、單一指令的上限照舊（40 秒）。納管與一般主機收集不用這個數字。
DEVICE_CONNECT_TIMEOUT_S = 10

#: 測連線同時開幾條（一批 35 台＝最多約 3 輪 × 10 秒）；一次最多幾台
REACH_WORKERS = 16
REACH_MAX_TARGETS = 300

KINDS: dict[str, str] = {"san": "SAN 交換器", "flash": "IBM FlashSystem", "hmc": "HMC", "vios": "VIOS"}

#: 畫面字樣（固定這幾種；other＝連線函式回了上面都不是的錯誤，原文放 detail）
STATUS_LABEL: dict[str, str] = {
    "ok": "可連", "timeout": "目的埠沒回應", "refused": "目的埠回拒絕", "unreach": "路由不通",
    "dns": "名稱解析不到", "other": "其他錯誤（見原文）",
}
NOT_TESTED_LABEL = "尚未測"

#: 收集失敗的分類（跟 onboard_engine._ssh_error_text 的字樣一一對應；前端 utils/deviceReach.ts 用同一份規則，
#: 兩邊都用 frontend/tests/fixtures/ssh_fail_kinds.json 釘住）
FAIL_LABEL: dict[str, str] = {
    "ok": "成功", "timeout": "連不到（逾時）", "refused": "回拒絕", "unreach": "路由不通", "dns": "名稱解析不到",
    "auth": "帳號或密碼不對", "hostkey": "主機金鑰不符", "cipher": "加密方式不相容", "cmd_timeout": "指令逾時",
    "other": "其他（見原文）",
}
_FAIL_RULES: tuple[tuple[str, re.Pattern], ...] = (
    # 順序有意義：「主機金鑰類型談不攏」要排在「Host key verification failed」前面（兩件事，見 _ssh_error_text）
    ("cipher", re.compile(r"主機金鑰類型談不攏|金鑰交換/加密演算法不相容", re.I)),
    ("hostkey", re.compile(r"Host key verification failed|主機金鑰", re.I)),
    ("cmd_timeout", re.compile(r"秒沒有完成，已強制中止|收集逾時", re.I)),
    ("other", re.compile(r"SSH 連線中斷")),          # 登入後執行中斷線：不是「連不到」，不可被下面的 timed out 吃掉
    ("timeout",re.compile(r"Connection timed out|timed out", re.I)),
    ("refused", re.compile(r"Connection refused", re.I)),
    ("unreach", re.compile(r"No route to host|Network is unreachable", re.I)),
    ("dns", re.compile(r"Could not resolve hostname", re.I)),
    ("auth", re.compile(r"Permission denied|No supported authentication methods|Authentication failed|認證失敗|帳號或密碼", re.I)),
)

_UNREACH = {errno.EHOSTUNREACH, errno.ENETUNREACH, getattr(errno, "ENETDOWN", -1), 10051, 10065}

DDL = """
CREATE TABLE IF NOT EXISTS device_reach (
    kind            TEXT NOT NULL,      -- san／flash／hmc／vios
    ip              TEXT NOT NULL,
    reach_status    TEXT,               -- ok／timeout／refused／unreach／dns／other（NULL＝沒測過）
    reach_port      INTEGER,
    reach_elapsed_s REAL,
    reach_detail    TEXT,               -- 原文（例外類別與訊息）
    reach_at        TEXT,
    reach_by        TEXT,
    attempt_at      TEXT,               -- SAN／HMC 手動收集的上次嘗試（成功也記）
    attempt_kind    TEXT,               -- FAIL_LABEL 的鍵
    attempt_message TEXT,
    attempt_by      TEXT,
    PRIMARY KEY (kind, ip)
)
"""


def ensure(conn) -> None:
    conn.execute(DDL)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def port_for(kind: str) -> int:
    """該設備收集程式實際連的埠。四種都走 onboard_engine 的 SSH（見模組說明）；之後哪種改走 REST 要在這裡改。"""
    if kind not in KINDS:
        raise ValueError(f"不認得的設備種類：{kind}")
    import onboard_engine

    return int(onboard_engine.SSH_PORT)


def fail_kind(message: str | None) -> str:
    """收集失敗訊息 → FAIL_LABEL 的鍵（看 _ssh_error_text 翻出來的固定字樣）。"""
    m = message or ""
    for k, rx in _FAIL_RULES:
        if rx.search(m):
            return k
    return "other"


def tcp_check(host: str, port: int, timeout: float = DEVICE_CONNECT_TIMEOUT_S) -> dict:
    """對 host:port 做一次 TCP 連線，連上馬上關。回 {status, elapsed_s, detail}。不送任何資料。"""
    t0 = time.monotonic()
    status, detail = "ok", ""
    sock = None
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return {"status": "dns", "elapsed_s": round(time.monotonic() - t0, 1), "detail": f"{type(exc).__name__}: {exc}"}
    try:
        fam, stype, proto, _c, addr = infos[0]
        sock = socket.socket(fam, stype, proto)
        sock.settimeout(timeout)
        sock.connect(addr)
    except ConnectionRefusedError as exc:
        status, detail = "refused", f"{type(exc).__name__}: {exc}"
    except (socket.timeout, TimeoutError) as exc:
        status, detail = "timeout", f"{type(exc).__name__}: {exc or 'timed out'}"
    except OSError as exc:
        status = "unreach" if getattr(exc, "errno", None) in _UNREACH else "other"
        detail = f"{type(exc).__name__}: {exc}"
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:  # noqa: S110 - 關閉失敗不影響結果（只是把剛連上的關掉）
                pass
    return {"status": status, "elapsed_s": round(time.monotonic() - t0, 1), "detail": detail[:300]}


def check_many(kind: str, ips: list[str], timeout: float = DEVICE_CONNECT_TIMEOUT_S, checker=None, stop=None) -> list[dict]:
    """平行測一批（最多 REACH_WORKERS 條同時在連），回測完的結果列（照 ips 順序）。checker 給測試換掉。
    埠一律 port_for(kind)（收集程式實際連的那個），呼叫端不能指定。
    stop()：每測完一台呼叫一次，回 True＝不再派新的（已送出的那幾條照樣等它回來）；
    回傳筆數 < len(ips) 就是中途停了（例如進了盤中，R1 小 2）。"""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    port = port_for(kind)
    fn = checker or tcp_check
    if not ips:
        return []
    done_res: dict[int, dict] = {}
    todo = iter(enumerate(ips))
    pending: set = set()
    halted = False
    with ThreadPoolExecutor(max_workers=max(1, min(REACH_WORKERS, len(ips)))) as ex:
        def submit_next() -> bool:
            nxt = next(todo, None)
            if nxt is None:
                return False
            i, ip = nxt
            pending.add(ex.submit(lambda i=i, ip=ip: (i, fn(ip, port, timeout))))
            return True

        for _ in range(max(1, min(REACH_WORKERS, len(ips)))):
            if not submit_next():
                break
        while pending:
            finished, _rest = wait(pending, return_when=FIRST_COMPLETED)
            for f in finished:
                pending.discard(f)
                i, r = f.result()
                done_res[i] = r
                if not halted and stop is not None and stop():
                    halted = True
                if not halted:
                    submit_next()
    at = _now()
    return [{"ip": ips[i], "port": port, "at": at, **done_res[i], "label": STATUS_LABEL.get(done_res[i]["status"], done_res[i]["status"])}
            for i in sorted(done_res)]


def norm_ip(raw) -> str:
    """位址的比對寫法：跟登入前關卡同一把尺（onboard_ipv4：去空白、`::ffff:` 折回 IPv4）；不是合格 IPv4 就原樣去空白。"""
    import onboard_eligibility

    s = str(raw or "").strip()
    return onboard_eligibility.onboard_ipv4(s) or s


def _list_items(conn, kind: str) -> list[dict]:
    if kind == "san":
        import san_collector
        return san_collector.list_switches(conn)
    if kind == "hmc":
        import hmc_collector
        return hmc_collector.list_consoles(conn)
    if kind == "flash":
        import flash_collector
        return flash_collector.list_systems(conn)
    import vios_collector
    return vios_collector.list_hosts(conn)


def allowed_targets(conn, kind: str) -> set[str]:
    """測連線可以測的位址（R1 M1）：該種設備清單會列的位址（含別名）＋該種設備曾經嘗試收集過的位址。
    其他一律不測——測連線不可以變成能對任意位址掃 22 埠的工具。"""
    out: set[str] = set()
    for d in _list_items(conn, kind):
        for k in [d.get("ip"), *(d.get("aliases") or [])]:
            if k:
                out.add(norm_ip(k))
    for ip, g in _rows(conn, kind).items():
        if g.get("attempt_at"):
            out.add(norm_ip(ip))
    return out


def clear_attempt(conn, kind: str, ip: str) -> bool:
    """只清掉這一筆的「上次嘗試」（R1 M2：移除 HMC 補出來的未登記列）；測連線結果與任何設備表都不動。回有沒有清到。"""
    ensure(conn)
    cur = conn.execute(
        "UPDATE device_reach SET attempt_at=NULL, attempt_kind=NULL, attempt_message=NULL, attempt_by=NULL "
        "WHERE kind = ? AND ip = ? AND attempt_at IS NOT NULL", (kind, ip))
    return cur.rowcount > 0


def save_results(conn, kind: str, rows: list[dict], by: str | None) -> None:
    ensure(conn)
    for r in rows:
        conn.execute(
            "INSERT INTO device_reach (kind, ip, reach_status, reach_port, reach_elapsed_s, reach_detail, reach_at, reach_by) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(kind, ip) DO UPDATE SET reach_status=excluded.reach_status, "
            "reach_port=excluded.reach_port, reach_elapsed_s=excluded.reach_elapsed_s, reach_detail=excluded.reach_detail, "
            "reach_at=excluded.reach_at, reach_by=excluded.reach_by",
            (kind, r["ip"], r["status"], r["port"], r["elapsed_s"], r.get("detail") or "", r["at"], by))
    conn.commit()


def record_attempt(conn, kind: str, ip: str, ok: bool, message: str, by: str | None) -> None:
    """SAN／HMC 手動收集的上次嘗試（成功也記）。只動 attempt_* 欄；測連線結果不動。"""
    ensure(conn)
    k = "ok" if ok else fail_kind(message)
    try:
        conn.execute(
            "INSERT INTO device_reach (kind, ip, attempt_at, attempt_kind, attempt_message, attempt_by) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(kind, ip) DO UPDATE SET attempt_at=excluded.attempt_at, attempt_kind=excluded.attempt_kind, "
            "attempt_message=excluded.attempt_message, attempt_by=excluded.attempt_by",
            (kind, ip, _now(), k, (message or "")[:2000], by))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _rows(conn, kind: str) -> dict[str, dict]:
    try:
        return {r["ip"]: dict(r) for r in conn.execute("SELECT * FROM device_reach WHERE kind = ?", (kind,))}
    except Exception as exc:  # noqa: BLE001 - 讀取路徑不跑 DDL：舊庫還沒建表＝都沒測過（只有「沒有這張表」才吞）
        if "no such table" in str(exc):
            return {}
        raise


def attach(conn, kind: str, items: list[dict], *, with_attempt: bool = False, add_unlisted: bool = False) -> list[dict]:
    """把測連線結果（與 SAN／HMC 的上次嘗試）掛到清單列上。一台登記多個 IP（aliases）任一個測過都算。
    add_unlisted：有嘗試紀錄、但清單沒有的 IP（HMC 手動輸入 IP 收失敗）補一列，標 unlisted=True（「未登記」）；
    只測過連線、沒嘗試收集過的不補。補出來的列不算台數（由呼叫端排除）、可以移除（clear_attempt）。"""
    got = {norm_ip(k): v for k, v in _rows(conn, kind).items()}      # 存的跟清單上的都用同一把尺比（R1 小 1）
    seen: set[str] = set()
    for d in items:
        keys = list(dict.fromkeys(norm_ip(k) for k in [d.get("ip"), *(d.get("aliases") or [])] if k))
        seen.update(k for k in keys if k)
        reach = next((got[k] for k in keys if k in got and got[k].get("reach_status")), None)
        d["reach_status"] = reach["reach_status"] if reach else None
        d["reach_label"] = STATUS_LABEL.get(reach["reach_status"], reach["reach_status"]) if reach else NOT_TESTED_LABEL
        for f in ("reach_port", "reach_elapsed_s", "reach_detail", "reach_at"):
            d[f] = reach.get(f) if reach else None
        if with_attempt:
            att = next((got[k] for k in keys if k in got and got[k].get("attempt_at")), None)
            d["last_attempt_at"] = att["attempt_at"] if att else None
            d["last_kind"] = att["attempt_kind"] if att else None
            d["last_kind_label"] = FAIL_LABEL.get(att["attempt_kind"], "") if att else ""
            d["last_message"] = att["attempt_message"] if att else None
            d["last_failed"] = bool(att and att["attempt_kind"] != "ok"
                                    and (not d.get("collected_at") or att["attempt_at"] >= d["collected_at"]))
    if add_unlisted:
        for ip, g in got.items():
            if ip in seen or not g.get("attempt_at"):
                continue
            row = {"ip": ip, "aliases": [ip], "hostname": "", "collected": False, "collected_at": None, "unlisted": True}
            items.append(row)
            attach(conn, kind, [row], with_attempt=with_attempt)
    return items


# ---- 同一台同時只跑一個收集 ----
_BUSY: set[tuple[str, str]] = set()
_BUSY_LOCK = threading.Lock()


class DeviceBusy(RuntimeError):
    """這台正在收集中。"""


@contextmanager
def busy(kind: str, ip: str):
    """進入時登記、離開時（含例外）一定移除。已經在跑就丟 DeviceBusy（路由轉 409）。"""
    key = (kind, ip)
    with _BUSY_LOCK:
        if key in _BUSY:
            raise DeviceBusy(f"{ip} 正在收集中，等這一次跑完再按（同一台同時只收一次）")
        _BUSY.add(key)
    try:
        yield
    finally:
        with _BUSY_LOCK:
            _BUSY.discard(key)


def is_busy(kind: str, ip: str) -> bool:
    with _BUSY_LOCK:
        return (kind, ip) in _BUSY
