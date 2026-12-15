"""5.3 VM 管理建議（2.089.0，使用者 2026-12-08：「Webit 可以增加對 VM 管理建議，但我們不做變更」）。

只讀已匯入的 RVTools 分頁（source_record source='vcenter_extra:<分頁>'），**不連 vCenter／ESXi、不改任何設定**
（VMware 天條）。每一筆只給建議＋依據，處理交 VMware 組。

項目（V1、V2 進「要你處理」；V3～V5 2.090.0 加，只列參考）：
  V1 VM 內部磁碟快滿（vPartition：VMware Tools 回報的客體作業系統分割區）
     · 門檻＝全站唯一一把尺 disk_level（使用率 ≥80 處理、≥90 高；一位小數比較）
     · 使用率＝Consumed ÷ Capacity；Capacity 缺或 0 才退回 100 − Free %；都沒有＝未收集（不列快滿，另計）
  V2 VMware Tools 異常（vTools）
     · 處理：toolsNotInstalled（沒裝）、toolsNotRunning（沒在跑）——影響備份靜止、正常關機、監控
     · 參考：toolsOld（版本舊）只計數與列出，不進「要你處理」（221 實測 1033 筆，全進會淹掉真問題）

  V3 光碟機還連著（vHealth CDROM）：擋 vMotion／DRS 搬移；用 vInfo 依 vCenter＋VM 名補資產與電源狀態（同名多台不對）
  V4 疑似孤兒磁碟檔（vHealth Zombie）：RVTools 自己標 Possibly，可能誤判，依儲存區分組，刪除前要 VMware 組確認
  V5 長期關機（vInfo）：關機、非範本、非 SRM 佔位，資料時間 − 最後異動 ≥ LONG_OFF_DAYS 天；佔用空間＝In Use MiB
  （舊快照已在 4-6 儲存容量頁，這裡不重做）

共同規則：
  · 只判「開機中、不是範本」的 VM；關機或範本的分割區／Tools 狀態是舊值或不適用，另計 skipped，不列建議。
  · 只用每座 vCenter「最近一次匯入」的列：RVTools 額外分頁是累加存（rvtools_import._stage_extra_sheet_records，
    舊匯入的列不會被刪）。2.090.1（U21）起匯入會記每個分頁、每座 vCenter 的批次時間（app_settings rvtools_last_batch），
    寫入時間 ≥ 批次時間才算這一批；沒有批次時間的舊匯入退回「最新 collected_at 往前 IMPORT_WINDOW_H 小時內」；
    更早的列（已刪的 VM、已卸載的分割區）不列，另計 old_rows（Antigravity 檢核 12-08 第 1 點）。
  · 同一台 VM（VM UUID；沒有 UUID 用 vCenter＋VM 名；都沒有用該列 source_key，不誤併）＋同一個分割區只算一次，取最新。
  · 固定滿的分割區不判：/snap/（squashfs 唯讀，恆 100%）、容量 ≤ 0；另計 fixed_excluded。
  · Tools 狀態不是已知四種（含空白）＝「狀態不明」，列參考、不算正常（不美化正常台數）。
  · 資料時間＝RVTools 匯入時間（collected_at），vPartition、vTools 各自算；超過 storage_stale_days（跟 5.2 同一個設定）標過期；
    某一頁完全沒匯入＝missing（畫面寫沒有資料，不是 0 件）。
  · 已知限制：跟 5.2 實體主機磁碟（SSH 收集）是不同來源，同一台若兩邊都有，數字可能不同；已知例外（不提醒）2.090.1 起接 capacity_exempt（kind=vmdisk）。
  · 加總＝下鑽：卡片數字＝rows 依 level／kind 過濾的筆數（verify_numbers 釘住）。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

import disk_level

TOOLS_ISSUE = {"toolsnotinstalled": ("toolsNotInstalled", "沒裝"), "toolsnotrunning": ("toolsNotRunning", "沒在跑")}
TOOLS_INFO = {"toolsold": ("toolsOld", "版本舊")}
TOOLS_OK = "toolsok"
IMPORT_WINDOW_H = 6
FIXED_PREFIXES = ("/snap/",)


def _extra(conn: sqlite3.Connection, sheet: str) -> list[tuple[dict, str | None, str]]:
    out = []
    for r in conn.execute("SELECT source_key, payload, collected_at FROM source_record WHERE source = ? "
                          "ORDER BY collected_at, id", (f"vcenter_extra:{sheet}",)):
        try:
            p = json.loads(r["payload"])
        except (json.JSONDecodeError, TypeError):  # 壞掉的列不算（raw 筆數仍回報，對得出差幾筆）
            continue
        if isinstance(p, dict):
            out.append((p, r["collected_at"], r["source_key"]))
    return out


def _ts(at) -> datetime | None:
    try:
        return datetime.fromisoformat(str(at)[:19])
    except (TypeError, ValueError):
        return None


_YMD = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:[ T]*(上午|下午|AM|PM)?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*(上午|下午|AM|PM)?)?\s*$", re.I)
_MDY = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?)?\s*$", re.I)


def parse_time(v) -> datetime | None:
    """RVTools 的時間欄（設定最後異動、建立日）：xlsx 讀成 ISO；CSV 或中文 Windows 匯出常是「2025/6/13 下午 03:10:31」
    「6/13/2025 3:10:31 PM」，也可能是 Excel 序號（45821.63）。認不得＝None（天數不明，不猜）。U24。"""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return datetime(1899, 12, 30) + timedelta(days=float(v)) if 20000 < v < 80000 else None
    s = str(v).strip()
    if not s:
        return None
    t = _ts(s)
    if t:
        return t
    m = _YMD.match(s)
    if m:
        y, mo, d, ap1, hh, mm, ss, ap2 = m.groups()
        mdy = None
    else:
        m = _MDY.match(s)
        if not m:
            try:
                f = float(s)
            except ValueError:
                return None
            return parse_time(f)
        mo, d, y, hh, mm, ss, ap2 = m.groups()
        ap1 = None
    try:
        h = int(hh or 0)
        ap = (ap1 or ap2 or "").upper()
        if ap in ("下午", "PM") and h < 12:
            h += 12
        elif ap in ("上午", "AM") and h == 12:
            h = 0
        return datetime(int(y), int(mo), int(d), h, int(mm or 0), int(ss or 0))
    except ValueError:
        return None


def batches(conn: sqlite3.Connection) -> dict[str, dict[str, datetime]]:
    """匯入時記的批次時間（rvtools_import._mark_batch）：{分頁: {vCenter: 時間}}；讀不到＝空（全部退回 6 小時窗）。"""
    import db

    try:
        raw = json.loads(db.get_setting(conn, "rvtools_last_batch") or "{}")
    except (TypeError, ValueError, sqlite3.Error):  # 沒有設定表或壞值：退回 6 小時窗（舊規則），不擋頁面
        return {}
    out: dict = {}
    for sheet, m in (raw.items() if isinstance(raw, dict) else []):
        for vc, at in (m.items() if isinstance(m, dict) else []):
            t = _ts(at)
            if t:
                out.setdefault(sheet, {})[str(vc).strip()] = t
    return out


def _current(raw: list[tuple[dict, str | None, str]],
             marks: dict[str, datetime] | None = None) -> tuple[list[tuple[dict, str | None, str]], int]:
    """每座 vCenter 只留最近一次匯入；回傳 (留下的, 舊匯入＋時間壞掉的筆數)。
    有批次時間（marks，U21 起匯入會記）的 vCenter：寫入時間 ≥ 批次時間才算這一批（精準，同日重匯不殘留）；
    沒有的（U21 之前的舊匯入）：退回「最新時間往前 IMPORT_WINDOW_H 小時內」。
    時間壞掉（無法解析）的列排除、算進不列筆數（裁判 12-08：排除並另計，比永久混進現行列合理）。"""
    latest: dict[str, datetime] = {}
    for rec, at, _ in raw:
        t = _ts(at)
        vc = str(rec.get("VI SDK Server") or "").strip()
        if t and (vc not in latest or t > latest[vc]):
            latest[vc] = t
    marks = marks or {}
    keep = []
    for item in raw:
        t = _ts(item[1])
        vc = str(item[0].get("VI SDK Server") or "").strip()
        lim = latest.get(vc)
        # 有批次時間就以它為準（這一批 0 列＝批次時間晚於所有舊列＝全部不列，不是退回 6 小時窗）
        cut = marks[vc] if vc in marks else (lim - timedelta(hours=IMPORT_WINDOW_H) if lim is not None else None)
        if t is not None and cut is not None and t >= cut:
            keep.append(item)
    return keep, len(raw) - len(keep)


def _f(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _truthy(v: Any) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes", "y")


def _active(rec: dict) -> bool:
    """開機中、不是範本才判。Powerstate 缺＝不判（當作未開機，保守不列）。"""
    return str(rec.get("Powerstate") or "").strip().lower() == "poweredon" and not _truthy(rec.get("Template"))


def _vm_id(rec: dict, skey: str = "") -> str:
    u = str(rec.get("VM UUID") or "").strip()
    if u:
        return u
    vc, vm = str(rec.get("VI SDK Server") or "").strip(), str(rec.get("VM") or "").strip()
    return f"vm:{vc}::{vm}" if vm else f"row:{skey}"   # RVTools 內 VM 身分（非主機去重，不用 machine_key）


def _latest(recs: list[tuple[dict, str | None, str]], key) -> list[tuple[dict, str | None, str]]:
    best: dict = {}
    for item in recs:          # 已依 collected_at, id 排序：同時間後面那筆勝出（確定性）
        k = key(item)
        if k not in best or str(item[1] or "") >= str(best[k][1] or ""):
            best[k] = item
    return list(best.values())


def _vm_links(conn: sqlite3.Connection) -> dict[str, dict]:
    """VM UUID → {asset_serial, apids}：沿用匯入時對到的資產（source='vcenter' 的 resolved_hardware_id）。
    對不到就沒有連結（畫面「資產」欄寫未對到），不猜。依匯入時間排序，新的蓋舊的。"""
    import storage_capacity

    apis = storage_capacity._vm_systems(conn)
    serial_by_id = {r["id"]: r["asset_serial"] for r in conn.execute("SELECT id, asset_serial FROM hardware")}
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT source_key, payload, resolved_hardware_id FROM source_record WHERE source = 'vcenter' "
                          "ORDER BY collected_at, id"):
        try:
            p = json.loads(r["payload"])
        except (json.JSONDecodeError, TypeError):  # 壞列：這台就沒有資產連結
            continue
        uuid = str((p.get("vm_uuid") if isinstance(p, dict) else None) or r["source_key"] or "").strip()
        serial = serial_by_id.get(r["resolved_hardware_id"])
        if uuid and (serial or uuid not in out):
            out[uuid] = {"asset_serial": serial, "apids": apis.get(uuid, [])}
    return out


def _base(rec: dict, at: str | None, links: dict, stale_days: int, now: datetime) -> dict:
    import storage_capacity

    link = links.get(str(rec.get("VM UUID") or "").strip(), {})
    return {"vm": rec.get("VM"), "vm_uuid": rec.get("VM UUID") or None, "vcenter": rec.get("VI SDK Server"),
            "cluster": rec.get("Cluster"), "host": rec.get("Host"),
            "os": rec.get("OS according to the VMware Tools") or rec.get("OS according to the configuration file"),
            "asset_serial": link.get("asset_serial"), "asset_text": link.get("asset_serial") or "未對到資產",
            "apids": link.get("apids", []),
            "collected_at": at, "stale": storage_capacity.is_stale(at, stale_days, now)}


def _sheet_at(recs, stale_days: int, now: datetime) -> dict:
    import storage_capacity

    at = max((str(a) for _, a, _ in recs if a), default=None)
    return {"data_at": at, "stale": storage_capacity.is_stale(at, stale_days, now), "missing": not recs}


def vm_disk_key(rec: dict) -> str | None:
    """已知例外的身分鍵（kind=vmdisk）：VM UUID＋正規化的分割區；用 :: 不用 |（| 保留給 machine_key 守門）。
    沒有 VM UUID 就不給鍵（不能設例外）：退回的 vCenter＋名稱或列序跨匯入不穩定，例外會靜默失效（檢核 12-08）。"""
    import capacity_exempt as ce

    u = str(rec.get("VM UUID") or "").strip()
    m = ce.norm_mount(str(rec.get("Disk") or "").strip())
    return f"{u}::{m}" if u and m else None


def is_api(rec: dict) -> bool:
    """這筆 vInfo 是跳板機 API（Aria／vROps）收集的，不是 RVTools 檔（U24）。"""
    return bool(rec.get("Aria Resource ID"))


def api_tools_status(rec: dict) -> str | None:
    """API（Aria）的 Tools 欄位 → RVTools vTools 的 Tools 值（U24）。兩欄都沒有＝None（不判）；認不得＝""（狀態不明）。
    vSphere：toolsVersionStatus2＝guestToolsNotInstalled／Current／NeedUpgrade／SupportedOld／TooOld…；
    toolsRunningStatus＝guestToolsRunning／guestToolsNotRunning／guestToolsExecutingScripts。"""
    v = re.sub(r"[\s_\-]", "", str(rec.get("Tools version status") or "")).lower()
    r = re.sub(r"[\s_\-]", "", str(rec.get("Tools status") or "")).lower()
    if not v and not r:
        return None
    if "notinstalled" in v:
        return "toolsNotInstalled"
    if "notrunning" in r:
        return "toolsNotRunning"
    if any(x in v for x in ("needupgrade", "supportedold", "tooold", "blacklisted")):
        return "toolsOld"
    if r in ("guesttoolsrunning", "running", "guesttoolsexecutingscripts", "executingscripts"):
        return "toolsOk"
    return ""


def vm_tools_key(rec: dict) -> str | None:
    """已知例外的身分鍵（kind=vmtools，U22）：VM UUID＋Tools 狀態（小寫）。狀態換了＝不同的鍵（新狀態照常提醒）。
    沒有 VM UUID 就不給鍵（同 vm_disk_key：退回的名稱跨匯入不穩定）。"""
    u = str(rec.get("VM UUID") or "").strip()
    st = str(rec.get("Tools") or "").strip().lower()
    return f"{u}::{st}" if u and st in TOOLS_ISSUE else None


def guest_disks(conn: sqlite3.Connection, links: dict | None = None, now: datetime | None = None,
                exempt_state=None, marks: dict | None = None, track_keys: set | None = None) -> dict[str, Any]:
    """V1：VM 內部分割區使用率（vPartition）。rows 只放「處理／高」；未收集、關機／範本、固定滿另計。
    已知例外（U20，capacity_exempt kind=vmdisk）：生效中的不列、另計 exempted；到期／失效的照常列並附 exempt_text。
    exempt_state=False＝不套例外（給 capacity_exempt.samples 取樣，避免互相呼叫）。
    track_keys：已設例外的鍵；這些分割區不管使用率多少都放進 tracked（例外取樣用，降到 80% 以下也看得到現值）。"""
    import storage_capacity

    import capacity_exempt as ce
    now = now or datetime.now()
    est = None if exempt_state is False else (exempt_state if exempt_state is not None else ce.load(conn, now))

    links = _vm_links(conn) if links is None else links
    sd = storage_capacity.stale_days(conn)
    raw = _extra(conn, "vPartition")
    cur, old = _current(raw, (batches(conn) if marks is None else marks).get("vPartition"))
    recs = _latest(cur, lambda it: (_vm_id(it[0], it[2]), str(it[0].get("Disk") or "").strip() or f"row:{it[2]}"))
    rows, tracked, skipped, uncollected, fixed, exempted = [], [], 0, 0, 0, 0
    # 同一台 VM 兩個原始分割區正規化成同一個鍵＝分不出來，不套例外（同 capacity_exempt.unique_keys）；
    # 只算真的會判斷的列（開機、非範本、非固定滿），關機或 /snap 列不該擋掉正常分割區的例外（檢核 12-08）
    judged_recs = [it for it in recs if _active(it[0]) and not str(it[0].get("Disk") or "").strip().startswith(FIXED_PREFIXES)]
    ok_keys = ce.unique_keys((str(it[0].get("Disk") or "").strip(), vm_disk_key(it[0])) for it in judged_recs)
    for rec, at, skey in recs:
        if not _active(rec):
            skipped += 1
            continue
        disk = str(rec.get("Disk") or "").strip()
        cap, used_mib, free_pct = _f(rec.get("Capacity MiB")), _f(rec.get("Consumed MiB")), _f(rec.get("Free %"))
        if disk.startswith(FIXED_PREFIXES) or (cap is not None and cap <= 0):
            fixed += 1
            continue
        if cap and used_mib is not None and used_mib >= 0:
            pct = disk_level.norm(used_mib * 100 / cap)
            how = "已用 ÷ 容量"
        else:
            pct = disk_level.used_from_free(free_pct) if free_pct is not None and 0 <= free_pct <= 100 else None
            how = "100 − 剩餘 %"
        lv = disk_level.level(pct)
        ek = vm_disk_key(rec)
        ek = ek if ek and ok_keys.get(ek) == disk else None
        if track_keys and ek in track_keys and pct is not None:
            tracked.append({"exempt_key": ek, "vm": rec.get("VM"), "disk": rec.get("Disk"), "used_pct": pct,
                            "free_mib": _f(rec.get("Free MiB")), "capacity_mib": cap, "collected_at": at})
        if lv == disk_level.UNCOLLECTED:
            uncollected += 1
            continue
        if lv is None:
            continue
        free_mib = _f(rec.get("Free MiB"))
        # 容量／剩餘跟取樣（capacity_exempt.vm_disk_samples）一樣取一位小數，否則基準比較會誤判「容量縮小」
        ex = (ce.check(est, ce.KIND_VMDISK, ek, pct, None if free_mib is None else round(free_mib / 1024, 1),
                       None if cap is None else round(cap / 1024, 1), "rvtools", at, disk)
              if est is not None and ek else None)
        if ex and ex["exempt"]:
            exempted += 1
            continue
        rows.append({**_base(rec, at, links, sd, now), "key": f"{_vm_id(rec, skey)}|{disk}", "vm_key": _vm_id(rec, skey),
                     "exempt_key": ek, "exempt_text": ex["text"] if ex else None,
                     "disk": rec.get("Disk"), "used_pct": pct,
                     "capacity_mib": cap, "used_mib": used_mib, "free_mib": free_mib,
                     "level": lv, "level_text": disk_level.LABEL[lv],
                     "why": f"使用率 {pct}%（{how}）≥ {disk_level.HIGH_PCT if lv == disk_level.HIGH else disk_level.HANDLE_PCT}%"})
    rows.sort(key=lambda r: (-(r["used_pct"] or 0), str(r["vm"] or ""), str(r["disk"] or "")))
    return {"rows": rows, "high": sum(1 for r in rows if r["level"] == disk_level.HIGH),
            "handle": sum(1 for r in rows if r["level"] == disk_level.HANDLE),
            "vms": len({r["vm_key"] for r in rows}),
            "skipped_inactive": skipped, "uncollected": uncollected, "fixed_excluded": fixed, "old_rows": old,
            "exempted": exempted, "exempt_error": est.error if est is not None else None, "tracked": tracked,
            "raw": len(raw), "judged": len(recs) - skipped - fixed, **_sheet_at(cur, sd, now),
            "rule": f"使用率 ≥ {disk_level.HANDLE_PCT}% 處理、≥ {disk_level.HIGH_PCT}% 高（跟主機磁碟同一把尺）"}


def tools(conn: sqlite3.Connection, links: dict | None = None, now: datetime | None = None,
          marks: dict | None = None, exempt_state=None, vinfo=None) -> dict[str, Any]:
    """V2：VMware Tools 狀態（vTools）。rows＝沒裝、沒在跑（issue）＋版本舊、狀態不明（參考）。
    已知例外（U22，capacity_exempt kind=vmtools）：生效中的不列、另計 exempted（分沒裝／沒在跑）；到期的照常列並附 exempt_text。
    exempt_state=False＝不套例外（給 capacity_exempt.samples 取樣，避免互相呼叫）。"""
    import storage_capacity

    import capacity_exempt as ce
    now = now or datetime.now()
    est = None if exempt_state is False else (exempt_state if exempt_state is not None else ce.load(conn, now))

    links = _vm_links(conn) if links is None else links
    sd = storage_capacity.stale_days(conn)
    marks = batches(conn) if marks is None else marks
    raw = _extra(conn, "vTools")
    cur, old = _current(raw, marks.get("vTools"))
    recs = _latest(cur, lambda it: _vm_id(it[0], it[2]))
    # U24：沒有 RVTools vTools 的 vCenter（跳板機用 API 收集），改用 API vInfo 的 Tools 欄位；同一台兩邊都有以 RVTools 為準
    if vinfo is None:
        vinfo = _vinfo(conn, marks)[0]
    rv_vcs = {str(r.get("VI SDK Server") or "").strip() for r, _, _ in recs} - {""}
    rv_ids = {_vm_id(r, k) for r, _, k in recs}
    api = []
    for rec, at, skey in vinfo:
        if not is_api(rec) or str(rec.get("VI SDK Server") or "").strip() in rv_vcs or _vm_id(rec, skey) in rv_ids:
            continue
        st_api = api_tools_status(rec)
        if st_api is not None:
            api.append(({**rec, "Tools": st_api, "_api": True}, at, skey))
    recs = recs + api
    rows, skipped, ok = [], 0, 0
    status: dict = {}                                    # VM UUID → 目前 Tools 狀態（小寫），給例外判斷「狀態變了就失效」
    exempted = {k: 0 for k, _ in TOOLS_ISSUE.values()}
    # recs 已依 VM UUID 取最新一列（_latest），一個 UUID 只會有一列，鍵不會撞
    for rec, at, skey in recs:
        if not _active(rec):
            skipped += 1
            continue
        st = str(rec.get("Tools") or "").strip()
        low = st.lower()
        _u = str(rec.get("VM UUID") or "").strip()
        if _u:
            status[_u] = low
        if low == TOOLS_OK:
            ok += 1
            continue
        if low in TOOLS_ISSUE:
            (kind, label), issue = TOOLS_ISSUE[low], True
        elif low in TOOLS_INFO:
            (kind, label), issue = TOOLS_INFO[low], False
        else:
            kind, label, issue = "unknown", "狀態不明", False
        ek = vm_tools_key(rec) if issue else None
        ex = ce.check(est, ce.KIND_VMTOOLS, ek) if est is not None and ek else None
        if ex and ex["exempt"]:
            exempted[kind] += 1
            continue
        rows.append({**_base(rec, at, links, sd, now), "key": _vm_id(rec, skey), "kind": kind, "kind_text": label, "issue": issue,
                     "exempt_key": ek, "exempt_text": ex["text"] if ex else None,
                     "tools_version": rec.get("Tools Version"), "required_version": rec.get("Required Version"),
                     "heartbeat": rec.get("Heartbeat status"),
                     "source": "API" if rec.get("_api") else "RVTools",
                     "why": (f"跳板機 API：Tools 執行狀態＝{rec.get('Tools status') or '—'}、版本狀態＝{rec.get('Tools version status') or '—'}（{label}）"
                             if rec.get("_api") else f"RVTools vTools 的 Tools 欄＝{st or '（空白）'}（{label}）")})
    rows.sort(key=lambda r: (not r["issue"], r["kind"], str(r["vm"] or "")))
    n = lambda k: sum(1 for r in rows if r["kind"] == k)  # noqa: E731
    return {"rows": rows, "not_installed": n("toolsNotInstalled"), "not_running": n("toolsNotRunning"),
            "old": n("toolsOld"), "unknown": n("unknown"),
            "ok": ok, "skipped_inactive": skipped, "old_rows": old, "raw": len(raw), "judged": len(recs) - skipped,
            "exempted": sum(exempted.values()), "exempted_by": exempted, "exempt_error": est.error if est is not None else None,
            "status_by_uuid": status, "api_rows": sum(1 for r, _, _ in api if _active(r)),
            **_sheet_at(cur + api, sd, now)}


LONG_OFF_DAYS = 90

# U24：跳板機 API（Aria）收集的 VM 沒有「設定最後異動」，長期關機改用「系統第一次看到它關機的時間」（每次匯入記一次，
# 開機就清掉）。只是下限：真正關機可能更早。
OFF_SQL = """CREATE TABLE IF NOT EXISTS vm_off_seen (
    vm_uuid TEXT PRIMARY KEY, first_off_at TEXT NOT NULL, last_at TEXT, seen_count INTEGER NOT NULL DEFAULT 1)"""


def ensure_off(conn: sqlite3.Connection) -> None:
    """建表（db.init_db 啟動時呼叫；不 commit）。第一次建表時用現有 vInfo 補起點：目前是關機的，起點＝那筆資料時間。"""
    new = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vm_off_seen'").fetchone() is None
    conn.execute(OFF_SQL)
    if not new:
        if "seen_count" not in {r[1] for r in conn.execute("PRAGMA table_info(vm_off_seen)")}:
            conn.execute("ALTER TABLE vm_off_seen ADD COLUMN seen_count INTEGER NOT NULL DEFAULT 1")
        return
    for raw, at, _ in _vinfo(conn)[0]:                    # 每座 vCenter 最新一批（舊批次曾關機、現在開機的不補）
        u = str(raw.get("VM UUID") or "").strip()
        if u and at and str(raw.get("Powerstate") or "").strip().lower() == "poweredoff":
            conn.execute("INSERT OR IGNORE INTO vm_off_seen (vm_uuid, first_off_at, last_at) VALUES (?,?,?)", (u, at, at))


def note_power(conn: sqlite3.Connection, records: list[dict], at: str) -> None:
    """匯入時呼叫（rvtools_import.import_records；RVTools 與 API 共用）：關機的記第一次看到的時間，開機的清掉。不 commit。"""
    for rec in records:
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        u = str(raw.get("VM UUID") or rec.get("vm_uuid") or "").strip()
        ps = str(raw.get("Powerstate") or rec.get("powerstate") or "").strip().lower()
        if not u:
            continue
        if ps == "poweredoff":
            conn.execute("INSERT INTO vm_off_seen (vm_uuid, first_off_at, last_at) VALUES (?,?,?) "
                         "ON CONFLICT(vm_uuid) DO UPDATE SET seen_count = seen_count + (CASE WHEN COALESCE(last_at, '') < excluded.last_at THEN 1 ELSE 0 END), "
                         "last_at = MAX(COALESCE(last_at, ''), excluded.last_at)", (u, at, at))
        elif ps:                                          # 開機、暫停（暫停前一定開過機）都清掉；狀態空白不動
            conn.execute("DELETE FROM vm_off_seen WHERE vm_uuid = ? AND COALESCE(last_at, '') <= ?", (u, at))


def off_seen(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT vm_uuid, first_off_at FROM vm_off_seen")}
    except sqlite3.Error:                              # 表還沒建（舊庫）＝沒有起點，照舊天數不明
        return {}


def _vinfo(conn: sqlite3.Connection, marks: dict | None = None) -> tuple[list[tuple[dict, str | None, str]], int, int]:
    """vInfo（source='vcenter'，payload.raw＝RVTools 原列）；只留每座 vCenter 最近一次匯入。回傳 (列, 原始筆數, 舊匯入筆數)。"""
    raw = []
    for r in conn.execute("SELECT source_key, payload, collected_at FROM source_record WHERE source = 'vcenter' "
                          "ORDER BY collected_at, id"):
        try:
            p = json.loads(r["payload"])
        except (json.JSONDecodeError, TypeError):  # 壞列不算（raw 筆數仍回報）
            continue
        rec = p.get("raw") if isinstance(p, dict) else None
        if isinstance(rec, dict):
            raw.append((rec, r["collected_at"], r["source_key"]))
    cur, old = _current(raw, (batches(conn) if marks is None else marks).get("vInfo"))
    return _latest(cur, lambda it: _vm_id(it[0], it[2])), len(raw), old


def _by_name(vinfo) -> dict[tuple[str, str], tuple[dict, str | None]]:
    """(vCenter, VM 名) → vInfo 列；同名多台（不同 UUID）就不對（值設 None），不猜。"""
    out: dict = {}
    for rec, at, _ in vinfo:
        k = (str(rec.get("VI SDK Server") or "").strip(), str(rec.get("VM") or "").strip())
        out[k] = None if k in out else (rec, at)
    return out


def _health_rows(conn: sqlite3.Connection, marks: dict | None = None):
    raw = _extra(conn, "vHealth")
    cur, old = _current(raw, (batches(conn) if marks is None else marks).get("vHealth"))
    return raw, cur, old


def _health(conn: sqlite3.Connection, mtype: str, hr=None):
    """vHealth 某一類。CDROM 每列一台 VM（VM 名不唯一，不去重）；Zombie 同一座 vCenter 同一個檔案只算一次。"""
    raw, cur, old = hr or _health_rows(conn)
    pick = [it for it in cur if str(it[0].get("Message type") or "").strip().lower() == mtype.lower()]
    if mtype.lower() == "zombie":
        pick = _latest(pick, lambda it: (str(it[0].get("VI SDK Server") or "").strip(), str(it[0].get("Name") or "").strip()))
    return raw, cur, old, pick


def cdrom(conn: sqlite3.Connection, links: dict | None = None, vinfo=None, now: datetime | None = None,
          hr=None) -> dict[str, Any]:
    """V3：光碟機還連著（vHealth「CDROM」）。會擋 vMotion／DRS 搬移、ISO 所在儲存區不能卸載。參考，不進要你處理。"""
    import storage_capacity

    now = now or datetime.now()
    links = _vm_links(conn) if links is None else links
    vinfo = _vinfo(conn)[0] if vinfo is None else vinfo
    names = _by_name(vinfo)
    sd = storage_capacity.stale_days(conn)
    raw, cur, old, recs = _health(conn, "CDROM", hr)
    rows = []
    for rec, at, skey in recs:
        vc, vm = str(rec.get("VI SDK Server") or "").strip(), str(rec.get("Name") or "").strip()
        k = (vc, vm)
        hit = names.get(k)
        base = _base(hit[0] if hit else {"VM": vm, "VI SDK Server": vc}, at, links, sd, now)
        power = str((hit[0] if hit else {}).get("Powerstate") or "").strip().lower() or None
        power_text = ({"poweredon": "開機", "poweredoff": "關機", "suspended": "暫停"}.get(power, power) if hit
                      else "同名多台（未對應）" if k in names else "查無 VM 資料")
        msg = str(rec.get("Message") or "")
        rows.append({**base, "key": f"cd:{vc}::{vm}::{skey}", "power": power, "power_text": power_text,
                     "device": msg.split("!", 1)[1].strip() or None if "!" in msg else None,
                     "why": f"RVTools 健康檢查：{rec.get('Message') or 'CDROM'}"})
    rows.sort(key=lambda r: (r["power"] != "poweredon", str(r["vcenter"] or ""), str(r["vm"] or "")))   # 開機的才擋 vMotion，排前面
    return {"rows": rows, "count": len(rows), "powered_on": sum(1 for r in rows if r["power"] == "poweredon"),
            "old_rows": old, "raw": len(raw), **_sheet_at(cur, sd, now)}


def zombies(conn: sqlite3.Connection, now: datetime | None = None, hr=None) -> dict[str, Any]:
    """V4：疑似孤兒磁碟檔（vHealth「Zombie」）：儲存區上有 vmdk 但沒有任何 VM 掛它。RVTools 自己標「Possibly」，
    複寫、備份工具、vSAN 物件可能誤判，所以只列參考＋依儲存區分組，刪除前要 VMware 組逐一確認。"""
    import storage_capacity

    now = now or datetime.now()
    sd = storage_capacity.stale_days(conn)
    raw, cur, old, recs = _health(conn, "Zombie", hr)
    rows, by_ds = [], {}
    for rec, at, skey in recs:
        name = str(rec.get("Name") or "").strip()
        ds, path = (name[1:].split("]", 1) + [""])[:2] if name.startswith("[") and "]" in name else ("", name)
        ds, path = ds.strip() or None, path.strip()
        folder = path.split("/")[0] if "/" in path else None
        vc = str(rec.get("VI SDK Server") or "").strip() or None
        rows.append({"key": f"zb:{skey}", "datastore": ds, "folder": folder, "file": path or name,
                     "vcenter": vc, "collected_at": at,
                     "stale": storage_capacity.is_stale(at, sd, now),
                     "why": f"RVTools 健康檢查：{rec.get('Message') or 'Zombie'}"})
        gk = (vc or "", ds or "（無法判讀）")           # 不同 vCenter 的同名儲存區分開算
        by_ds[gk] = by_ds.get(gk, 0) + 1
    rows.sort(key=lambda r: (str(r["datastore"] or ""), r["file"]))
    return {"rows": rows, "count": len(rows), "datastores": len(by_ds),
            "by_datastore": sorted(({"vcenter": k[0] or None, "datastore": k[1], "count": v} for k, v in by_ds.items()),
                                   key=lambda x: (-x["count"], x["datastore"])),
            "old_rows": old, "raw": len(raw), **_sheet_at(cur, sd, now)}


def powered_off(conn: sqlite3.Connection, links: dict | None = None, vinfo=None,
                now: datetime | None = None) -> dict[str, Any]:
    """V5：長期關機（vInfo）：關機、不是範本、不是 SRM 備援佔位，且「資料時間 − 最後異動（Change Version）」≥ LONG_OFF_DAYS 天。
    RVTools 沒有「關機多久」欄位，最後異動是最接近的依據（關機也算一次異動）；沒有最後異動＝天數不明，另計不列。
    rows 只放長期關機；佔用空間＝In Use MiB（關機也照樣佔儲存）。"""
    import storage_capacity

    now = now or datetime.now()
    links = _vm_links(conn) if links is None else links
    if vinfo is None:
        vinfo, nraw, old = _vinfo(conn)
    else:
        nraw, old = len(vinfo), 0
    sd = storage_capacity.stale_days(conn)
    rows, off, recent, unknown, srm, suspended = [], 0, 0, 0, 0, 0
    unknown_examples: list = []
    seen = off_seen(conn)
    try:
        seen_n = {r[0]: r[1] for r in conn.execute("SELECT vm_uuid, seen_count FROM vm_off_seen")}
    except sqlite3.Error:                              # 舊表沒有次數欄＝不顯示次數
        seen_n = {}
    watching = 0
    for rec, at, skey in vinfo:
        ps = str(rec.get("Powerstate") or "").strip().lower()
        if ps == "suspended" and not _truthy(rec.get("Template")):
            suspended += 1
            continue
        if ps != "poweredoff" or _truthy(rec.get("Template")):
            continue
        if _truthy(rec.get("SRM Placeholder")):
            srm += 1
            continue
        off += 1
        cv, base_t = parse_time(rec.get("Change Version")), _ts(at)
        by_seen = False
        if cv is None and rec.get("Change Version") in (None, "") and seen.get(str(rec.get("VM UUID") or "").strip()):
            cv, by_seen = _ts(seen[str(rec.get("VM UUID")).strip()]), True      # API 沒有最後異動：用第一次看到關機
        days = (base_t - cv).days if cv and base_t else None
        if days is None or days < 0:          # 沒有最後異動、資料時間壞、或時間倒置＝天數不明
            unknown += 1
            _v = rec.get("Change Version")
            _v = "（空白）" if _v in (None, "") else str(_v)[:40]
            if _v not in unknown_examples and len(unknown_examples) < 3:
                unknown_examples.append(_v)       # 診斷用：畫面在「天數不明」旁列出原始值，一眼看出是哪種格式
            continue
        if days < LONG_OFF_DAYS:
            if by_seen:
                watching += 1                     # 看到關機還不滿 90 天：還在觀察，不是「最近有異動」
            else:
                recent += 1
            continue
        used = _f(rec.get("In Use MiB"))
        rows.append({**_base(rec, at, links, sd, now), "key": f"off:{_vm_id(rec, skey)}", "vm_key": _vm_id(rec, skey),
                     "last_change": cv.strftime("%Y-%m-%d %H:%M:%S"), "days": days, "basis": "first_seen" if by_seen else "change",
                     "created": (lambda c: c.strftime("%Y-%m-%d %H:%M:%S") if c else (str(rec.get("Creation date") or "")[:19] or None))(parse_time(rec.get("Creation date"))),
                     "in_use_mib": used, "provisioned_mib": _f(rec.get("Provisioned MiB")),
                     "annotation": rec.get("Annotation"),
                     "why": (f"關機中；跳板機 API 沒有最後異動時間，系統自 {cv.strftime('%Y-%m-%d')} 起收到 {seen_n.get(str(rec.get('VM UUID') or '').strip(), 1)} 次資料都是關機（中間可能開過機），距今 {days} 天 ≥ {LONG_OFF_DAYS} 天"
                             if by_seen else None) or f"關機中，設定最後異動 {cv.strftime('%Y-%m-%d')}，距資料時間 {days} 天 ≥ {LONG_OFF_DAYS} 天（推測長期關機，不是精確關機日）"})
    rows.sort(key=lambda r: (-r["days"], str(r["vm"] or "")))
    return {"rows": rows, "count": len(rows), "off_total": off, "recent": recent, "unknown_days": unknown,
            "unknown_examples": unknown_examples, "watching": watching,
            "srm_excluded": srm, "suspended": suspended, "in_use_mib": sum(r["in_use_mib"] or 0 for r in rows),
            "old_rows": old, "raw": nraw, "threshold_days": LONG_OFF_DAYS, **_sheet_at(vinfo, sd, now)}


def overview(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, Any]:
    import storage_capacity

    now = now or datetime.now()
    links = _vm_links(conn)
    marks = batches(conn)                                # 一個請求只讀一次批次時間
    import capacity_exempt as ce
    est = ce.load(conn, now)                             # 已知例外只讀一次，磁碟與 Tools 共用
    vinfo, nraw, vold = _vinfo(conn, marks)
    d = guest_disks(conn, links, now, exempt_state=est, marks=marks)
    t = tools(conn, links, now, marks=marks, exempt_state=est, vinfo=vinfo)
    hr = _health_rows(conn, marks)                              # vHealth 只讀一次，兩個頁籤共用
    cd = cdrom(conn, links, vinfo, now, hr)
    zb = zombies(conn, now, hr)
    po = powered_off(conn, links, vinfo, now)
    po["raw"], po["old_rows"] = nraw, vold
    sheets = (("vPartition", d), ("vTools", t), ("vHealth", zb), ("vInfo", po))
    present = [x["data_at"] for _, x in sheets if x["data_at"]]
    data_at = min(present) if present else None          # 取比較舊的那一頁：任一頁過期就算過期
    sd = storage_capacity.stale_days(conn)
    # U24：跳板機用 API 收集的 vCenter 本來就沒有 vPartition／vHealth（只有 RVTools 有），不算「沒匯入」，改列出來
    api_vcs = sorted({str(r.get("VI SDK Server") or "").strip() or "（vCenter 不明）" for r, _, _ in vinfo if is_api(r)})
    def _vcs(items):
        return {str(r.get("VI SDK Server") or "").strip() or "（vCenter 不明）" for r, _, _ in items}
    no_part = sorted(set(api_vcs) - _vcs(_current(_extra(conn, "vPartition"), marks.get("vPartition"))[0]))
    no_health = sorted(set(api_vcs) - _vcs(hr[1]))
    api_only = {"vPartition": no_part, "vHealth": no_health}
    rv_only = {str(r.get("VI SDK Server") or "").strip() for r, _, _ in vinfo if not is_api(r)}
    # 缺頁只在「全部 vCenter 都是 API 收集」時不提醒；有 RVTools 的 vCenter 還是要提醒沒匯入
    missing = [n for n, x in sheets if x["missing"] and not (api_vcs and not rv_only and (n in api_only or n == "vTools"))]
    return {"disk": d, "tools": t, "cdrom": cd, "zombie": zb, "off": po, "data_at": data_at, "stale_days": sd,
            "stale": any(x["stale"] for _, x in sheets), "missing": missing, "api_vcs": api_vcs, "api_only": api_only,
            "todo": d["high"] + d["handle"] + t["not_installed"] + t["not_running"]}
