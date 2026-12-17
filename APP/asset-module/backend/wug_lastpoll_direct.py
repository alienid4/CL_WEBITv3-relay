"""WhatsUp「上次輪循」群組快照：168.13 自己直連 WhatsUp 抓（2.112.0，N24「走第 1 條」）。

為什麼：1.5 每日檢查的 CPU／記憶體／SWAP／磁碟／輪詢未回報列，原本只吃 9.26 的 wug_lastpoll_collect.ps1 經中繼送來的 wuglp_ 批次；
9.26 那支排程只送到舊機 .14，168.13 永遠收不到 → 那幾列全部「無資料」。168.13 已經能直連 WhatsUp（告警輪詢在用），
所以這裡把收集腳本（v8）的邏輯搬成 Python，做出**同形狀**的 snap＋counts，走**同一條** wug_lastpoll.parse → apply，1.5 頁面不用改。

## 天條
只對 WhatsUp 做 GET（外加登入取權杖）。不連任何受監控主機。網址、CA、帳密全部沿用「外部整合 › WhatsUp Gold」已設的（whatsup_service._open_client）。

## 什麼時候跑
跟著 _integrations_tick 每分鐘被叫；WhatsUp 模組＋「WhatsUp 告警輪詢」開關都開才跑（跟告警輪詢同一組開關，不另設一套）。
每 INTERVAL_MIN（30）分鐘一次；上一次失敗就 RETRY_MIN（10）分鐘後再試。24 小時，盤中照跑（quiet_window C 類 whatsup_poll_tick，使用者 2026-12-14 決定）。
9.26 的中繼批次如果還在送（最近 RELAY_FRESH_MIN 分鐘內有非直連的完整批次）→ 這次讓給它，不重複抓。

## 不卡排程器
收集最長 TIME_BOX_S 秒，所以丟背景執行緒：主執行緒先取自己的鎖，worker 用自己的資料庫連線，結束才還鎖（同 aria_dailycheck_direct._spawn）。

## 呼叫上限
整次 MAX_CALLS 次、TIME_BOX_S 秒；每份報表依成員數算頁數上限；CPU 報表 WhatsUp 一次最多回 CPU_CAP_DEVICES 台 → 拆成自己的設備＋各子群組，
葉子群組還是頂到上限就逐台補（最多 CPU_FILL_MAX 台，每台間隔 FILL_PAUSE_S）。讀到一半停下來的指標照收、標 partial（parse 會標「只讀到部分」）。

## 紀錄
app_settings `wug_lp_direct_last`：最近一次（開始、結束、狀態、訊息、批次、呼叫數）。帳密使用寫 credential_store.audit_use。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import integration_http as ih
import wug_lastpoll as lp
from db import get_connection, get_setting, set_setting

LOG = logging.getLogger("wug_lastpoll_direct")

COLLECTOR_VERSION = "direct-1"
BATCH_PREFIX = lp.BATCH_PREFIX + "direct_"          # wuglp_direct_<時間>
LAST_KEY = "wug_lp_direct_last"

INTERVAL_MIN = 30
RETRY_MIN = 10
RETRY_MAX_MIN = 120
RELAY_FRESH_MIN = 35
TIME_BOX_S = 1500
MAX_CALLS = 3000
MAX_PAGES_PER_REPORT = 400
MEMBER_PAGE_SIZE = 200
CPU_CAP_DEVICES = 100
CPU_FILL_MAX = 2000
FILL_PAUSE_S = 0.1
ROWS_PER_PAGE = 50
SEP = " > "
RUN_IN_BACKGROUND = True            # 測試設 False：同一條執行緒跑完

REPORTS = (
    {"key": "cpu", "path": "cpu-utilization", "extra": {"rollupByDevice": "true"}, "item": "cpu", "per": 1, "split": True},
    {"key": "mem", "path": "memory-utilization", "extra": {}, "item": "memory", "per": 2, "split": False},
    {"key": "disk", "path": "disk-utilization", "extra": {}, "item": "disk", "per": 6, "split": False},
)

_mutex = threading.Lock()
_run_lock = threading.Lock()
_state = {"running": False, "last_try": None}


class Stop(Exception):
    """呼叫上限／時間盒到了：整次停下（已讀的照收）。"""


# ---------------------------------------------------------------- 小工具
def _norm(s: str) -> str:
    """群組名比對鍵：跟收集腳本 Norm、wug_lastpoll.norm_name 同一套（全形轉半形、去空白、小寫）。"""
    return "".join(unicodedata.normalize("NFKC", s or "").split()).lower()


def _short(s, n: int = 300) -> str:
    s = str(s or "")
    return s[:n]


def wanted_groups(cfg: dict) -> list[str]:
    """1.5 設定用到的群組（CPU／記憶體、SWAP、磁碟、輪詢），去重、保持順序。"""
    out: list[str] = []
    for k in ("dc_group_cpu_mem", "dc_group_swap", "dc_group_disk"):
        p = str((cfg.get(k) or {}).get("path") or "").strip()
        if p and _norm(p) not in {_norm(x) for x in out}:
            out.append(p)
    for g in cfg.get("dc_group_poll") or []:
        p = str((g or {}).get("path") or "").strip()
        if p and _norm(p) not in {_norm(x) for x in out}:
            out.append(p)
    return out[:lp.MAX_GROUPS]


class _Run:
    """一次收集：呼叫計數、時間盒、翻頁。"""

    def __init__(self, client, now=time.monotonic, sleep=time.sleep):
        self.c = client
        self.calls = 0
        self._now, self._sleep = now, sleep
        self.t0 = now()

    def safe(self, exc: Exception) -> str:
        """錯誤訊息遮掉密碼／權杖再寫進批次與狀態（設定頁一般登入看得到）。"""
        return ih.scrub(_short(exc), [getattr(self.c, "_pw", ""), getattr(self.c, "_token", "") or ""])

    def get(self, path: str, params: dict) -> dict:
        if self.calls >= MAX_CALLS:
            raise Stop(f"整次呼叫上限 {MAX_CALLS} 次到了")
        if self._now() - self.t0 > TIME_BOX_S:
            raise Stop(f"時間盒 {TIME_BOX_S} 秒到了")
        self.calls += 1
        res = self.c._get(path, params)
        if res.status != 200 or not isinstance(res.body, dict):
            raise ih.TransportError(f"HTTP {res.status}")
        return res.body

    def pages(self, path: str, params: dict, inner: str, max_pages: int, stop_on_repeat: bool = False) -> dict:
        """翻頁到沒有下一頁，最多 max_pages 頁。不丟例外（Stop 除外）：回已讀的列。complete＝每頁都讀到。"""
        res = {"rows": [], "pages": 0, "complete": False, "error": "", "code": 0, "note": ""}
        seen_pg, seen_row, dry, pg = set(), set(), 0, ""
        while True:
            if res["pages"] >= max_pages:
                res["error"] = f"頁數上限 {max_pages} 到了，還有下一頁"
                break
            q = dict(params)
            if pg:
                q["pageId"] = pg
            try:
                body = self.get(path, q)
            except Stop as exc:
                res["error"] = str(exc)
                break
            except Exception as exc:  # noqa: BLE001 - 單一份清單讀不到：記原因，交給呼叫端決定（退路／partial）
                res["error"] = self.safe(exc)
                res["code"] = _code(exc)
                break
            res["pages"] += 1
            data = body.get("data")
            if inner:
                if not isinstance(data, dict) or inner not in data:
                    res["error"] = f"回應沒有 data.{inner}"
                    break
                lst = data.get(inner) or []
            else:
                lst = data if isinstance(data, list) else ([] if data is None else None)
                if lst is None:
                    res["error"] = "回應的 data 不是清單"
                    break
            fresh = 0
            for r in lst:
                if not isinstance(r, dict):
                    continue
                if stop_on_repeat:
                    k = json.dumps(r, sort_keys=True, ensure_ascii=False, default=str)
                    if k in seen_row:
                        continue
                    seen_row.add(k)
                fresh += 1
                res["rows"].append(r)
            nx = str(((body.get("paging") or {}) if isinstance(body.get("paging"), dict) else {}).get("nextPageId") or "")
            if not nx:
                res["complete"] = True
                break
            # 收集腳本 v8：WhatsUp 會一直給新的 pageId、內容卻只重複讀過的列；連兩頁沒新列＝到底了
            dry = dry + 1 if (stop_on_repeat and fresh == 0 and res["pages"] > 1) else 0
            if dry >= 2:
                res["complete"] = True
                res["note"] = f"第 {res['pages'] - 2} 頁之後內容重複"
                break
            if nx in seen_pg:
                res["error"] = f"下一頁代號重複：{_short(nx, 40)}"
                break
            seen_pg.add(nx)
            pg = nx
        return res


def _code(exc) -> int:
    s = str(exc)
    if s.startswith("HTTP "):
        try:
            return int(s[5:8])
        except ValueError:
            return 0
    return 0


def _row(r: dict, item_prop: str) -> dict:
    """跟收集腳本 Row 同欄位（parse 吃的形狀）。"""
    o = {"id": str(r.get("id") or ""), "name": str(r.get("deviceName") or ""), "item": str(r.get(item_prop) or ""),
         "poll": str(r.get("pollTimeUtc") or ""), "age": r.get("timeFromLastPollSeconds"), "avg": r.get("avgPercent"),
         "max": r.get("maxPercent")}
    if r.get("deviceId") not in (None, ""):
        o["device_id"] = str(r["deviceId"])
    if "avgUsed" in r:
        o["used"] = r.get("avgUsed")
    if "size" in r:
        o["size"] = r.get("size")
    return o


def _row_key(r: dict, item_prop: str) -> str:
    # 只有完全重複（同設備、同項目、同輪循時間、同值：從父群組與子群組各看到一次）才去掉
    return "|".join(str(r.get(k) or "") for k in ("id", item_prop, item_prop + "Id", "pollTimeUtc", "avgPercent"))


def _page_cap(members: int, per: int) -> int:
    if members <= 0:
        return MAX_PAGES_PER_REPORT
    return min(MAX_PAGES_PER_REPORT, -(-members * per // ROWS_PER_PAGE) + 5)


# ---------------------------------------------------------------- 收集
def collect(client, groups: list[str], sleep=time.sleep, clock=time.monotonic) -> tuple[dict, list[dict], int]:
    """回 (snap, counts, calls)。snap／counts 跟 9.26 收集腳本的 snap.json／manifest.counts 同形狀。登入失敗丟例外。"""
    run = _Run(client, now=clock, sleep=sleep)
    client.acquire_token()
    by_id, kids, gerr = {}, {}, ""
    gl = run.pages("/api/v1/device-groups/-", {"limit": 0}, "groups", MAX_PAGES_PER_REPORT)
    if not gl["complete"]:
        # 群組清單都讀不到＝WhatsUp 本身有狀況：整次算失敗（不寫一批全空的批次、走失敗重試）
        raise ih.TransportError("讀 WhatsUp 群組清單失敗：" + (gl["error"] or "讀不完整"))
    else:
        for g in gl["rows"]:
            gid = str(g.get("id") or "")
            if not gid:
                continue
            par = str(g.get("parentGroupId") or "")
            by_id[gid] = {"name": str(g.get("name") or ""), "parent": par}
            kids.setdefault(par, []).append(gid)
        if not by_id:
            gerr = "群組清單是空的"

    def path_of(gid):
        parts, cur, guard = [], gid, 0
        while cur and cur in by_id and guard < 50:
            parts.insert(0, by_id[cur]["name"])
            cur = by_id[cur]["parent"]
            guard += 1
        return SEP.join(parts)

    def tree_of(gid):
        ids, todo = [], [gid]
        while todo and len(ids) < 5000:
            c = todo.pop(0)
            if c in ids:
                continue
            ids.append(c)
            todo.extend(kids.get(c, []))
        return ids

    paths = {k: path_of(k) for k in by_id}
    out, counts = [], []
    for gi, want in enumerate(groups, 1):
        grp = {"query": want, "path": want, "id": None, "ok": False, "error": "", "members": [],
               "metrics": {k: {"ok": False, "partial": False, "pages": 0, "error": "沒讀", "rows": []} for k in ("cpu", "mem", "disk")}}
        cnt = {"path": want, "members": 0, "cpu": 0, "mem": 0, "disk": 0}
        try:
            _one_group(run, grp, cnt, want, by_id, kids, paths, tree_of, gerr, sleep)
        except Stop as exc:
            if not grp["error"] and not grp["ok"]:
                grp["error"] = str(exc)
            for k, m in grp["metrics"].items():
                if m["error"] == "沒讀":
                    m["error"] = f"沒讀：{exc}"
        out.append(grp)
        counts.append(cnt)
    return {"groups": out}, counts, run.calls


def _one_group(run, grp, cnt, want, by_id, kids, paths, tree_of, gerr, sleep) -> None:
    if gerr:
        grp["error"] = "群組清單讀取失敗：" + gerr
        return
    nw = _norm(want)
    if SEP.strip() in want:
        hits = [k for k, p in paths.items() if p == want] or [k for k, p in paths.items() if _norm(p) == nw]
    else:
        hits = [k for k, v in by_id.items() if v["name"] == want] or [k for k, v in by_id.items() if _norm(v["name"]) == nw]
    if not hits:
        key = nw.split("(")[0] if nw.find("(") > 2 else nw
        near = sorted({v["name"] for v in by_id.values() if key and key in _norm(v["name"])})[:8]
        grp["error"] = "WhatsUp 找不到這個群組" + (f"（相近的名稱：{_short(' | '.join(near))}）" if near else "")
        return
    if len(hits) > 1:
        grp["error"] = f"名稱對到 {len(hits)} 個群組，請在 1.5 設定改成完整路徑：" + _short(" | ".join(sorted(paths[h] for h in hits)))
        return
    gid = hits[0]
    grp["id"], grp["path"] = gid, paths[gid]
    cnt["path"] = grp["path"]
    # 成員：一次拿；失敗改分頁；再失敗逐個子群組（不含子層）各拿再以 deviceId 合併
    acc: dict[str, dict] = {}
    base = f"/api/v1/device-groups/{gid}/devices"
    mr = run.pages(base, {"returnHierarchy": "true", "view": "overview", "limit": 0}, "devices", MAX_PAGES_PER_REPORT)
    if not mr["complete"]:
        mr = run.pages(base, {"returnHierarchy": "true", "view": "overview", "limit": MEMBER_PAGE_SIZE}, "devices", MAX_PAGES_PER_REPORT)
    if mr["complete"]:
        _add_members(acc, mr["rows"])
    else:
        for sg in tree_of(gid):
            sr = run.pages(f"/api/v1/device-groups/{sg}/devices", {"returnHierarchy": "false", "view": "overview", "limit": MEMBER_PAGE_SIZE},
                           "devices", MAX_PAGES_PER_REPORT)
            if not sr["complete"]:
                grp["error"] = "成員：子群組 " + _short(paths.get(sg, sg)) + "：" + sr["error"]
                for m in grp["metrics"].values():
                    m["error"] = "沒讀：成員讀取失敗"
                return
            _add_members(acc, sr["rows"])
    grp["members"] = list(acc.values())
    grp["ok"] = True
    cnt["members"] = len(acc)
    for rp in REPORTS:
        m = grp["metrics"][rp["key"]]
        racc: dict[str, dict] = {}
        st = {"pages": 0, "capped": [], "error": "", "code": 0, "broken": False}
        cap = MAX_PAGES_PER_REPORT if rp["split"] else _page_cap(len(acc), rp["per"])
        try:
            _read_split(run, gid, rp, cap, racc, st, 0, kids, paths)
            if rp["split"] and st["capped"] and not st["broken"]:
                _fill_cpu(run, rp, acc, racc, st, m, sleep)
        except Stop as exc:
            st["broken"] = True
            st["error"] = st["error"] or str(exc)
        rows = [_row(r, rp["item"]) for r in racc.values()]
        m["pages"], m["rows"] = st["pages"], rows
        cnt[rp["key"]] = len(rows)
        devs = len({r["id"] for r in rows})
        if not st["broken"] and not st["capped"]:
            m["ok"], m["error"] = True, ""
            if acc and devs < len(acc) * 0.5:
                m["note"] = f"涵蓋率低：{devs} 台／成員 {len(acc)} 台（沒有下一頁）"
        elif rows:
            m["ok"], m["partial"] = False, True
            if st["error"]:
                m["error"] = "部分：" + st["error"]
            else:
                m["error"] = f"部分：WhatsUp 報表上限（每次 {CPU_CAP_DEVICES} 台）：" + _short(" | ".join(sorted(st["capped"])))
        else:
            m["ok"] = False
            m["error"] = (f"HTTP {st['code']}：" if st["code"] else "") + (st["error"] or "沒有任何資料")


def _add_members(acc: dict, rows: list[dict]) -> None:
    for d in rows:
        did = str(d.get("id") or "")
        if not did or did in acc:
            continue
        acc[did] = {"id": did, "name": str(d.get("name") or ""), "ip": str(d.get("networkAddress") or "")}


def _add_rows(acc: dict, rows: list[dict], item_prop: str) -> None:
    for r in rows:
        k = _row_key(r, item_prop)
        if k not in acc:
            acc[k] = r


def _read_split(run, gid, rp, cap, racc, st, depth, kids, paths) -> None:
    base = f"/api/v1/device-groups/{gid}/devices/reports/{rp['path']}"
    q = {"range": "lastPolled", "returnHierarchy": "true", **rp["extra"], "limit": 0}
    r = run.pages(base, q, "", cap, stop_on_repeat=rp["split"])
    st["pages"] += r["pages"]
    _add_rows(racc, r["rows"], rp["item"])
    if not r["complete"]:
        st["broken"] = True
        st["error"] = st["error"] or r["error"]
        st["code"] = st["code"] or r["code"]
        return
    if not rp["split"] or len({str(x.get("id")) for x in r["rows"]}) < CPU_CAP_DEVICES:
        return
    ch = kids.get(gid, [])
    if not ch or depth >= 12:
        st["capped"].append(paths.get(gid, gid))
        return
    d = run.pages(base, {**q, "returnHierarchy": "false"}, "", cap, stop_on_repeat=True)
    st["pages"] += d["pages"]
    _add_rows(racc, d["rows"], rp["item"])
    if not d["complete"]:
        st["broken"] = True
        st["error"] = st["error"] or d["error"]
    elif len({str(x.get("id")) for x in d["rows"]}) >= CPU_CAP_DEVICES:
        st["capped"].append(paths.get(gid, gid) + "（自己的設備）")
    for c in ch:
        _read_split(run, c, rp, cap, racc, st, depth + 1, kids, paths)


def _fill_cpu(run, rp, members, racc, st, m, sleep) -> None:
    """葉子群組頂到 CPU 報表上限：群組報表沒回的成員逐台問。全部答到才拿掉上限標記；任何一台失敗＝維持 partial。"""
    have = {str(r.get("id")) for r in racc.values()}
    miss = [d for d in members if d not in have]
    if len(miss) > CPU_FILL_MAX:
        st["error"] = f"報表上限：要逐台補 {len(miss)} 台，超過 {CPU_FILL_MAX}"
        return
    filled = 0
    for did in miss:
        if FILL_PAUSE_S > 0:
            sleep(FILL_PAUSE_S)
        path = f"/api/v1/devices/{did}/reports/cpu-utilization"
        q = {"range": "lastPolled", "rollupByDevice": "true", "limit": 0}
        try:
            body = run.get(path, q)
        except Stop:
            raise
        except Exception as exc:  # noqa: BLE001 - 5xx／沒有回應：等 2 秒重試一次；其他錯誤直接停
            code = _code(exc)
            if code and code < 500:
                st["error"] = f"逐台 CPU：HTTP {code}（補了 {filled}／{len(miss)} 台）"
                m["filled_one_by_one"] = filled
                return
            sleep(2)
            try:
                body = run.get(path, q)
            except Stop:
                raise
            except Exception as exc2:  # noqa: BLE001
                st["error"] = f"逐台 CPU（重試後）：{run.safe(exc2)}（補了 {filled}／{len(miss)} 台）"
                m["filled_one_by_one"] = filled
                return
        st["pages"] += 1
        lst = body.get("data") if isinstance(body.get("data"), list) else []
        got = matched = 0
        for r in lst:
            if not isinstance(r, dict):
                continue
            got += 1
            if not r.get("id"):
                r = {**r, "id": did}
            if str(r.get("id")) != did:
                continue
            matched += 1
            _add_rows(racc, [r], rp["item"])
        if got and not matched:
            st["error"] = f"逐台 CPU：回來的列不是設備 {did}（補了 {filled}／{len(miss)} 台）"
            m["filled_one_by_one"] = filled
            return
        filled += 1
    st["capped"].clear()
    st["error"] = ""
    m["filled_one_by_one"] = filled


# ---------------------------------------------------------------- 排程
def last_status(conn) -> dict | None:
    raw = get_setting(conn, LAST_KEY, "")
    if not raw:
        return None
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def _save_last(conn, d: dict) -> None:
    try:
        set_setting(conn, LAST_KEY, json.dumps(d, ensure_ascii=False))
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - 狀態寫不進去只記日誌，不影響已寫入的批次
        LOG.error("上次輪循直連：狀態寫入失敗：%s", type(exc).__name__)
        if conn.in_transaction:
            conn.rollback()


def _relay_fresh(conn, now_utc: datetime) -> bool:
    """9.26 的中繼批次還在送（最近 RELAY_FRESH_MIN 分鐘內有非直連的完整批次）→ 讓給它。"""
    if not lp._has(conn, "wug_lp_batch"):
        return False
    r = conn.execute("SELECT collected_at FROM wug_lp_batch WHERE complete = 1 AND batch_id NOT LIKE ? "
                     "ORDER BY collected_at DESC LIMIT 1", (BATCH_PREFIX + "%",)).fetchone()
    if not r:
        return False
    try:
        at = datetime.strptime(r[0], lp.FMT).replace(tzinfo=timezone(timedelta(hours=8)))
    except ValueError:
        return False
    return now_utc - at <= timedelta(minutes=RELAY_FRESH_MIN)


def _due(conn, now_utc: datetime) -> bool:
    last = last_status(conn) or {}
    try:
        at = datetime.fromisoformat(str(last.get("finished_at") or last.get("started_at") or ""))
    except ValueError:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return now_utc - at >= timedelta(minutes=_gap_min(last))


def _gap_min(last: dict) -> int:
    """成功／不完整：30 分；失敗：10、20、40…最多 120 分（帳密錯不要每 10 分鐘狂試，免得 AD 帳號被鎖）。從「結束時間」算。"""
    if last.get("status") in ("ok", "incomplete", "running"):
        return INTERVAL_MIN
    n = max(1, int(last.get("fails") or 1))
    return min(RETRY_MAX_MIN, RETRY_MIN * 2 ** (n - 1))


def run_once(conn, trigger: str = "schedule") -> dict:
    """抓一次、寫一批。呼叫端要先拿到 _run_lock（tick 會）；測試可直接叫。"""
    prev = last_status(conn) or {}
    box: dict = {}
    try:
        rec = _run_once(conn, trigger, box)
    finally:
        t = getattr(box.get("client"), "_t", None)
        if t is not None and hasattr(t, "close"):
            try:
                t.close()               # 放掉 HTTP 連線池（每 30 分鐘一次，不要累積）
            except Exception:  # noqa: BLE001
                pass
    rec["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec["fails"] = 0 if rec.get("status") in ("ok", "incomplete") else int(prev.get("fails") or 0) + 1
    _save_last(conn, rec)
    return rec


def _run_once(conn, trigger: str, box: dict) -> dict:
    import daily_check as dc
    import credential_store
    import whatsup_service as wu
    from whatsup_client import WhatsupError

    started = datetime.now(timezone.utc)
    t0 = time.monotonic()
    rec = {"started_at": started.isoformat(timespec="seconds"), "trigger": trigger, "status": "running", "message": "抓取中"}
    _save_last(conn, rec)
    groups = wanted_groups(dc.settings(conn))
    if not groups:
        rec.update(status="failed", message="1.5 每日檢查沒有設定任何 WhatsUp 群組")
        _save_last(conn, rec)
        return rec
    client = None
    try:
        client, host = wu._open_client(conn)
        box["client"] = client
    except ih.ConfigError as exc:
        rec.update(status="failed", message=str(exc))
        _save_last(conn, rec)
        return rec
    cred = wu.credential_name(conn) or wu.CRED_NAME
    try:
        snap, counts, calls = collect(client, groups)
    except (WhatsupError, ih.TransportError) as exc:
        msg = wu._safe(exc, client)
        credential_store.audit_use(conn, cred, host, False, "上次輪循直連失敗：" + msg)
        rec.update(status="failed", message=msg[:300], secs=round(time.monotonic() - t0))
        _save_last(conn, rec)
        return rec
    credential_store.audit_use(conn, cred, host, True, f"上次輪循直連（{trigger}）")
    try:
        parsed = lp.parse(snap, {"counts": counts})
    except ValueError as exc:
        rec.update(status="failed", message=f"資料格式不對：{exc}"[:300], calls=calls, secs=round(time.monotonic() - t0))
        _save_last(conn, rec)
        return rec
    bid = BATCH_PREFIX + dc.now_local().strftime("%Y%m%dT%H%M%S")
    now_text = dc.now_local().strftime(lp.FMT)
    try:
        res = lp.apply(conn, bid, started.isoformat(), COLLECTOR_VERSION, parsed, now_text)
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    rec.update(status="ok" if parsed["complete"] else "incomplete", batch_id=bid, calls=calls, secs=round(time.monotonic() - t0),
               message=res["note"], problems=parsed["problems"][:5])
    _save_last(conn, rec)
    return rec


def _spawn(conn, trigger: str) -> dict:
    with _mutex:
        if _state["running"]:
            return {"status": "busy"}
        if not _run_lock.acquire(blocking=False):
            return {"status": "busy"}
        _state["running"] = True
    box: dict = {}
    path = None
    try:
        if RUN_IN_BACKGROUND:
            import quiet_window as qw
            path = qw._path_of(conn)

        def work():
            c = conn if not RUN_IN_BACKGROUND else None
            try:
                if c is None:
                    c = get_connection(__import__("pathlib").Path(path)) if path else get_connection()
                box["out"] = run_once(c, trigger)
            except Exception as exc:  # noqa: BLE001 - 執行緒最外層：記狀態與日誌，不讓例外跑掉
                LOG.error("上次輪循直連中斷：%s", type(exc).__name__)
                box["out"] = {"status": "failed", "message": f"執行中斷（{type(exc).__name__}）"}
                if c is not None:
                    _save_last(c, {"started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "trigger": trigger,
                                   **box["out"]})
            finally:
                if c is not None and c is not conn:
                    try:
                        c.close()
                    except Exception:  # noqa: BLE001
                        pass
                with _mutex:
                    _state["running"] = False
                try:
                    _run_lock.release()
                except RuntimeError:
                    pass

        if not RUN_IN_BACKGROUND:
            work()
            return box.get("out") or {"status": "failed"}
        threading.Thread(target=work, name="wug-lastpoll-direct", daemon=True).start()
        return {"status": "started"}
    except Exception as exc:  # noqa: BLE001 - 執行緒建立失敗：復原狀態、還鎖
        with _mutex:
            _state["running"] = False
        try:
            _run_lock.release()
        except RuntimeError:
            pass
        LOG.error("上次輪循直連：背景執行緒建立失敗：%s", type(exc).__name__)
        return {"status": "failed", "message": f"背景執行緒建立失敗（{type(exc).__name__}）"}


def tick(conn, now_utc: datetime | None = None) -> dict:
    """排程器每分鐘叫一次（_integrations_tick）：開關都開、時間到了、9.26 沒在送，才在背景抓一次。立刻返回。"""
    import whatsup_service as wu
    with _mutex:
        if _state["running"]:
            return {"status": "busy"}
    last = last_status(conn) or {}
    if last.get("status") == "running":
        # 程式重啟留下的孤兒 running（執行緒已不在）：標中斷，照「失敗」間隔重試。開關關著也要清，不然畫面永遠停在「抓取中」
        last.update(status="interrupted", message="上次執行沒有結束（服務重啟？）", fails=int(last.get("fails") or 0) + 1)
        _save_last(conn, last)
    if not wu.module_enabled(conn) or get_setting(conn, wu.K_ENABLED, "0") != "1":
        return {"status": "disabled"}
    now_utc = now_utc or datetime.now(timezone.utc)
    if not _due(conn, now_utc):
        return {"status": "not_due"}
    if _relay_fresh(conn, now_utc):
        return {"status": "relay_active"}
    return _spawn(conn, "schedule")
