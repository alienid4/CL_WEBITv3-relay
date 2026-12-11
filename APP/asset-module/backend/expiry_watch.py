"""到期預警（戰情室「預防中心」第 4 線，2026-12-04）：EOS／憑證／保固合約三種到期合成一份清單。

## 這個模組是什麼、不是什麼
* 只**讀**、只**彙整**：每一種到期都重用既有模組的計算，不另算一套——
  - EOS（作業系統／硬體）＝ eos_notify.eos_candidates（8.3 生命週期、EOS 通知、EOS 追蹤同一份；只含「已確認」的官方日期）
  - 憑證 ＝ certs.all_rows（7.5 憑證盤點同一份；只算啟用中的憑證）
  - 保固與維護合約 ＝ daily_risk.resolve_all＋contract_scope（1.3 設備風險「合約」頁籤同一份：帳內現役實體機；
    合約迄日來自「合約匯入」或「⚙ 系統設定 › 聯絡資訊」手動填）
* 不寫任何資料表、不寄任何通知（新通知預設關閉＝本模組根本沒有寄送功能）。唯一寫入是門檻設定（save_settings）。
* 加總＝下鑽：overview() 回的 tiles 全部由同一份 rows／missing 算出（verify_numbers.check_expiry_watch 核對）。

## 燈號（門檻存 app_settings.expiry_watch，可在 ⚙ 系統設定 › 通知設定 › 到期預警 調整）
* 剩餘天數 < 0 ＝ expired（已過期）
* EOS、保固合約：≤ red 天 ＝ red；≤ yellow 天 ＝ yellow；超過 yellow 不列入清單。
* 憑證：≤ red 天 ＝ red；≤ 任一提醒天數（預設 60、30）＝ yellow（階段寫「60 天提醒」「30 天提醒」）；超過最大提醒天數不列入。
* 沒有到期日的（合約沒填迄日、憑證沒有到期資料）不放主清單，放 missing（「缺到期日」頁籤），不猜。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from urllib.parse import quote

SETTING_KEY = "expiry_watch"
DEFAULTS = {
    "eos": {"yellow": 180, "red": 90},
    "cert": {"remind": [60, 30], "red": 14},
    "contract": {"yellow": 180, "red": 90},
}
KINDS = ("eos", "cert", "contract")
KIND_LABEL = {"eos": "停止支援（EOS）", "cert": "憑證到期", "contract": "保固／維護合約"}
LIGHTS = ("expired", "red", "yellow")
LIGHT_LABEL = {"expired": "已過期", "red": "紅燈", "yellow": "黃燈"}
MAX_DAYS = 3650


# ------------------------------------------------------------------ 設定
def _merge(raw) -> dict:
    out = json.loads(json.dumps(DEFAULTS))
    if isinstance(raw, dict):
        for k in KINDS:
            if isinstance(raw.get(k), dict):
                out[k].update({kk: vv for kk, vv in raw[k].items() if kk in out[k]})
    return out


def load_settings(conn: sqlite3.Connection) -> dict:
    """讀門檻；壞掉或沒設＝預設值（壞掉的不擋畫面，validate 過才存得進去）。"""
    try:
        r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (SETTING_KEY,)).fetchone()
    except sqlite3.Error:          # 沒有設定表（測試用空庫）＝預設值
        return _merge(None)
    if not r or not r[0]:
        return _merge(None)
    try:
        cfg = _merge(json.loads(r[0]))
        return validate_settings(cfg)
    except (ValueError, TypeError):   # 設定內容壞掉：回預設值顯示，存檔時才會被驗證擋下
        return _merge(None)


def _days(v, what: str) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} 要填整數天數")
    if isinstance(v, bool) or n < 1 or n > MAX_DAYS:
        raise ValueError(f"{what} 要在 1～{MAX_DAYS} 天之間")
    return n


def validate_settings(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("設定格式不對")
    cfg = _merge(raw)
    out = {}
    for k in ("eos", "contract"):
        y = _days(cfg[k]["yellow"], f"{KIND_LABEL[k]} 黃燈")
        r = _days(cfg[k]["red"], f"{KIND_LABEL[k]} 紅燈")
        if r >= y:
            raise ValueError(f"{KIND_LABEL[k]}：紅燈天數要小於黃燈天數")
        out[k] = {"yellow": y, "red": r}
    rem = cfg["cert"]["remind"]
    if not isinstance(rem, list) or not 1 <= len(rem) <= 5:
        raise ValueError("憑證提醒天數要 1～5 個")
    rem = sorted({_days(x, "憑證提醒") for x in rem}, reverse=True)
    red = _days(cfg["cert"]["red"], "憑證紅燈")
    if red >= min(rem):
        raise ValueError("憑證：紅燈天數要小於每一個提醒天數")
    out["cert"] = {"remind": rem, "red": red}
    return out


def save_settings(conn: sqlite3.Connection, raw, audit_hook=None) -> dict:
    """驗證後存檔；audit_hook(conn, before, after) 在同一個交易裡寫操作紀錄（寫失敗整筆回滾）。"""
    cfg = validate_settings(raw)
    before = load_settings(conn)
    conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)",
                 (SETTING_KEY, json.dumps(cfg, ensure_ascii=False)))
    if audit_hook:
        audit_hook(conn, before, cfg)
    conn.commit()
    return cfg


# ------------------------------------------------------------------ 燈號
def light_of(kind: str, days_left: int | None, cfg: dict) -> tuple[str | None, str]:
    """回 (燈號, 階段文字)；None＝還很遠，不列入。"""
    if days_left is None:
        return None, ""
    if days_left < 0:
        return "expired", f"已過期 {-days_left} 天"
    c = cfg[kind]
    if days_left <= c["red"]:
        return "red", f"{c['red']} 天內"
    if kind == "cert":
        hit = [d for d in c["remind"] if days_left <= d]
        if hit:
            return "yellow", f"{min(hit)} 天提醒"
        return None, ""
    if days_left <= c["yellow"]:
        return "yellow", f"{c['yellow']} 天內"
    return None, ""


# ------------------------------------------------------------------ 三種來源
def _eos_rows(conn, today: date, cfg: dict, warnings: list[str]) -> list[dict]:
    import eos_notify as en
    try:
        cands, _stats = en.eos_candidates(conn, today)
    except sqlite3.Error as exc:       # 缺表（空庫）：這一類先不列，畫面寫原因
        warnings.append(f"EOS 讀不到：{exc}")
        return []
    out = []
    for c in cands:
        lt, stage = light_of("eos", c["days_left"], cfg)
        if lt is None:
            continue
        owners = c.get("owners") or []
        if c.get("assign_text"):
            osrc = f"指定收件規則：{c['assign_text']}"
        elif c["track"] == en.TRACK_OS:
            osrc = ("業務系統 AP 負責人" if c.get("ap_source") == "業務系統" else
                    "軟體登記擁有者" if c.get("ap_source") == "軟體登記" else
                    "查不到 AP，改列硬體擁有者（代收）" if c.get("ap_fallback") else "")
        else:
            osrc = "硬體擁有者（SP）"
        track_label = en.TRACK_LABEL.get(c["track"], c["track"])
        prec = "月精度，以該月第一天計" if c.get("date_precision") == "month" else "日精度"
        out.append({
            "key": f"eos|{c['track']}|{c['mk']}|{c['item']}", "kind": "eos", "sub": track_label,
            "item": c["item"], "target": c.get("hostname") or c.get("ip") or c.get("asset_serial"),
            "ip": c.get("ip"), "serial": c.get("asset_serial"), "systems": "、".join(c.get("systems") or []) or None,
            "due": c["eos_date"], "days_left": c["days_left"], "light": lt, "stage": stage,
            "owner": "、".join(owners) or None, "owner_source": osrc if owners else (c.get("owner_why") or "未登記負責人"),
            "basis": f"官方 EOS 公告日 {c.get('eos_date_text') or c['eos_date']}（{prec}，已確認）",
            "link": f"/v2/asset/{quote(str(c['asset_serial']), safe='')}" if c.get("asset_serial") else None,
            "basis_link": "/v2/eos?tab=evidence",
        })
    return out


def _cert_owner_cols(conn) -> dict[str, dict]:
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(cert_item)")}
    except sqlite3.Error:  # 只是「負責人」欄的補充資料：讀不到時那欄顯示「未登記」，到期日與燈號照常（_cert_rows 已另外回報主表讀取失敗）
        return {}
    want = [c for c in ("infra_owner", "ap_contact", "req_unit") if c in cols]
    if not want:
        return {}
    return {r["id"]: dict(r) for r in conn.execute(f"SELECT id, {', '.join(want)} FROM cert_item")}


def _cert_rows(conn, now: datetime, today: date, cfg: dict, see_people: bool, warnings: list[str]) -> tuple[list[dict], list[dict]]:
    import certs
    try:
        rows = [r for r in certs.all_rows(conn, now) if r["active"]]
    except sqlite3.Error as exc:       # 缺表／缺欄：這一類先不列
        warnings.append(f"憑證讀不到：{exc}")
        return [], []
    people = _cert_owner_cols(conn)
    out, missing = [], []
    for r in rows:
        p = people.get(r["id"], {})
        names = [x for x in ((p.get("infra_owner") or "").strip(), (p.get("ap_contact") or "").strip()) if x]
        owner = "、".join(names) if see_people else "、".join(certs.mask_person(x) for x in names)
        target = r.get("endpoint") or r.get("sni") or r.get("name")
        base = {"kind": "cert", "sub": r.get("environment") or "", "item": r.get("name"), "target": target,
                "ip": r.get("host_ips") or None, "serial": None, "systems": r.get("req_unit") or None,
                "owner": owner or None, "owner_source": "憑證盤點：執行人／AP 窗口" if names else "未登記執行人",
                "link": f"/v2/certs/{quote(str(r['id']), safe='')}"}
        loc = (r.get("not_after_local") or "")[:10]
        if not loc:
            missing.append({**base, "key": f"cert|{r['id']}", "why": r.get("status_label") or "沒有到期資料"})
            continue
        d = date.fromisoformat(loc)
        left = (d - today).days
        lt, stage = light_of("cert", left, cfg)
        if lt is None:
            continue
        src = "人工登錄／匯入" if r.get("obs_source") != "probe" else "探測"
        out.append({**base, "key": f"cert|{r['id']}", "due": loc, "days_left": left, "light": lt, "stage": stage,
                    "basis": f"憑證到期日 {r.get('not_after_local')}（{src}；簽發者 {r.get('issuer_dn') or '未填'}）"
                             + (f"；探測比對：{r['probe_diff_label']}" if r.get("probe_diff") else "")})
    return out, missing


def _contract_rows(conn, today: date, cfg: dict, warnings: list[str]) -> tuple[list[dict], list[dict]]:
    import daily_risk as dr
    try:
        ms = dr.machines(conn)
        names = dr._system_names(conn)
        resolved = dr.resolve_all(conn, ms)
        nm = dr.notify_map(conn, ms)
    except sqlite3.Error as exc:       # 缺表（空庫）：這一類先不列
        warnings.append(f"保固合約讀不到：{exc}")
        return [], []
    out, missing = [], []
    for m in ms:
        if not dr.contract_scope(m):
            continue
        res = resolved[m["key"]]
        b = dr._brief(m, names)
        base = {"kind": "contract", "sub": res["vendor"]["value"] or "", "item": " ".join(
                    x for x in (res["vendor"]["value"], res["contract_no"]["value"]) if x) or (m["model"] or "（未填廠商）"),
                "target": m["hostname"] or m["ip"] or m["serial"], "ip": m["ip"], "serial": m["serial"],
                "systems": b["systems"], "owner": nm.get(m["key"]) or None,
                "owner_source": "保管／使用者＋業務系統 AP 窗口" if nm.get(m["key"]) else "未登記",
                "link": f"/v2/asset/{quote(str(m['serial']), safe='')}"}
        raw = res["contract_end"]["value"]
        end = dr.parse_date(raw) if raw else None
        if not end:
            missing.append({**base, "key": f"contract|{m['key']}",
                            "why": "合約迄日格式看不懂：" + raw if raw else "沒有合約迄日"})
            continue
        left = (date.fromisoformat(end) - today).days
        lt, stage = light_of("contract", left, cfg)
        if lt is None:
            continue
        out.append({**base, "key": f"contract|{m['key']}", "due": end, "days_left": left, "light": lt, "stage": stage,
                    "basis": f"合約迄日 {end}（來源：{res['contract_end']['source']}）"
                             + (f"；維護電話 {res['phone']['value']}" if res["phone"]["value"] else "")})
    return out, missing


# ------------------------------------------------------------------ 總覽
_NO_OWNER_TEXT = {"", "—", "-", "未登記"}


def has_owner(r: dict) -> bool:
    """「有負責人」的唯一判定（卡片、下鑽、verify_numbers 共用）：空白、「—」、「未登記」都算沒有。"""
    return str(r.get("owner") or "").strip() not in _NO_OWNER_TEXT


def overview(conn: sqlite3.Connection, today: date | None = None, now: datetime | None = None, see_people: bool = False) -> dict:
    """主清單（依剩餘天數由少到多）＋缺到期日清單＋數字卡。**只讀。**
    see_people＝看得到憑證人名（管理員）；否則憑證執行人遮罩（同 7.5 憑證盤點）。"""
    import eos_notify as en
    today = today or en.today_tpe()
    import certs
    now = now or certs._now()
    if now.tzinfo is None:                          # 沒帶時區＝台北時間（同 certs 的口徑）
        now = now.replace(tzinfo=certs.TZ8)
    cfg = load_settings(conn)
    warnings: list[str] = []
    rows = _eos_rows(conn, today, cfg, warnings)
    c_rows, c_miss = _cert_rows(conn, now, today, cfg, see_people, warnings)
    k_rows, k_miss = _contract_rows(conn, today, cfg, warnings)
    rows += c_rows + k_rows
    for r in rows + c_miss + k_miss:               # 沒有負責人一律存 None（畫面篩選、卡片、核數同一個 has_owner 判定）
        if not has_owner(r):
            r["owner"] = None
    rows.sort(key=lambda r: (r["days_left"], KINDS.index(r["kind"]), str(r.get("target") or ""), r["key"]))
    for i, r in enumerate(rows, 1):
        r["__no"] = i                               # 項次：以預設排序（剩餘天數）為準，重排後同一筆仍同一號
        r["kind_label"] = KIND_LABEL[r["kind"]]
        r["light_label"] = LIGHT_LABEL[r["light"]]
    missing = c_miss + k_miss
    missing.sort(key=lambda r: (KINDS.index(r["kind"]), str(r.get("target") or ""), r["key"]))
    for i, r in enumerate(missing, 1):
        r["__no"] = i
        r["kind_label"] = KIND_LABEL[r["kind"]]
    tiles = {
        "total": len(rows),
        "by_light": {lt: sum(1 for r in rows if r["light"] == lt) for lt in LIGHTS},
        "by_kind": {k: sum(1 for r in rows if r["kind"] == k) for k in KINDS},
        "missing": len(missing),
        "missing_by_kind": {k: sum(1 for r in missing if r["kind"] == k) for k in KINDS},
        "no_owner": sum(1 for r in rows if not has_owner(r)),
    }
    return {"today": today.isoformat(), "settings": cfg, "tiles": tiles, "rows": rows, "missing": missing,
            "kind_labels": KIND_LABEL, "light_labels": LIGHT_LABEL, "warnings": warnings}
