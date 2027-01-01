"""W-U136（2026-12-18）：疑似設備・待確認——作業系統只寫虛擬平台的泛稱客體類型的位址，任何入口都不登入、不納管。

使用者在 6.1 SSH 待納管看到作業系統「Other 4.x or later Linux (64-bit)（CIA 預估）」、業務系統 Fortinet EMS 的列掛著
「執行納管」：「這看起來不像 LINUX 主機」。那是 VMware 建虛擬機時選的客體類型（選不到廠牌才選 Other），不是實測，
通常是廠商封裝的設備。測試機資料複本這類 41 筆沒有一筆收集成功過。主管定（v2）：

  · 判定：同一個位址任一筆**現役**登記（不是停用／報廢／閒置）的 os 或 os_cia 命中泛稱字樣（appliance_os_rules.json），
    而且那筆沒有已納管證據（沿用 U131 的 onboard_eligibility.IdentityExemptIndex，不另寫第二套；同位址另一筆現役登記
    已納管也算——連帶）→ 疑似設備。
  · 效果：所有登入入口擋（onboard_eligibility.login_targets、platform_refusal、vmware_connect_refusal、
    manage_state.collect_login_allowed、6.1 收集分派），不發起任何登入或探測；沒有放行（沒有全域開關、沒有單台放行，
    6.1 的「搬移分類」也解不開）。
  · VMware 優先：各入口都先判 VMware、再判這支（兩者都命中＝VMware）。
  · 判定只在讀取時算，不改寫任何登記的任何欄位。
  · 判斷出錯＝當作疑似設備（fail-closed，不登入）；設定檔壞掉＝只用程式內最低限度照擋，verify_numbers 出 ❌。

比對全部是字串操作（startswith／in／==），不用正規式（U131 FIX3 的教訓：回溯式正規式會爆炸）。
"""
from __future__ import annotations

import contextvars as _contextvars
import json as _json
import logging as _logging
import unicodedata as _ud
from pathlib import Path as _Path

KIND = "suspect"
LABEL = "疑似設備・待確認"
#: 判斷出錯（fail-closed）回的句子＝資格判定出錯同一句（各入口、畫面、測試已認得它是「判不出來」，不寫成設備）
ERROR_WHY = "無法確認資格（資格判定失敗），不登入"
NOTE = "作業系統只有虛擬平台填的泛稱類型、沒有實測——先確認是不是設備"

_PATH = _Path(__file__).with_name("appliance_os_rules.json")
_FIELD_LABELS = {"os": "作業系統", "os_cia": "作業系統（CIA）"}
_MATCHES = ("other_linux", "exact", "contains", "bare_word")
#: 程式內的最低限度（設定檔讀不到也照這份擋；設定檔只能在上面加）。跟 appliance_os_rules.json 一致（測試釘住）。
_BUILTIN = {
    "fields": ("os", "os_cia"),
    "rules": (
        {"match": "other_linux", "prefix": "other", "contains": "linux"},
        {"match": "exact", "words": ("other", "other (64-bit)", "other (32-bit)")},
        {"match": "contains", "words": ("other unix", "freebsd", "openbsd", "netbsd", "linux (other)",
                                        "generic linux", "客製", "custom", "appliance")},
        {"match": "bare_word", "words": ("linux",)},
    ),
}
#: bare_word 後面可以接的位元標示（拿掉之後只剩數字／空白／點才算）
_BITNESS = ("(64-bit)", "(32-bit)", "(64 bit)", "(32 bit)", "64-bit", "32-bit", "x86_64", "x64", "x86")

_RULES: dict | None = None
_ERROR: str | None = None
_ERR_LOGGED = False


def norm(v) -> str:
    return " ".join(_ud.normalize("NFKC", str(v)).split()).lower()


def _validate(cfg) -> tuple[list, list]:
    if not isinstance(cfg, dict):
        raise ValueError("最外層要是物件")
    fields = cfg.get("fields", [])
    if not isinstance(fields, list) or not all(isinstance(f, str) and f in _FIELD_LABELS for f in fields):
        raise ValueError(f"fields 只能列 {sorted(_FIELD_LABELS)}")
    rules = cfg.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("rules 要是非空清單")
    out = []
    for i, r in enumerate(rules):
        if not isinstance(r, dict) or r.get("match") not in _MATCHES:
            raise ValueError(f"rules[{i}] 的 match 要是 {list(_MATCHES)} 之一")
        if r["match"] == "other_linux":
            p, c = r.get("prefix"), r.get("contains")
            if not (isinstance(p, str) and norm(p) and isinstance(c, str) and norm(c)):
                raise ValueError(f"rules[{i}] 要有非空的 prefix 與 contains")
            out.append({"match": "other_linux", "prefix": p, "contains": c})
        else:
            ws = r.get("words")
            if not isinstance(ws, list) or not ws or not all(isinstance(w, str) and norm(w) for w in ws):
                raise ValueError(f"rules[{i}] 的 words 要是非空字串清單")
            out.append({"match": r["match"], "words": tuple(ws)})
    return fields, out


def rules() -> dict:
    """生效的字樣規則（第一次用到時讀一次）。**不丟例外**：設定檔讀不到或格式錯＝只用最低限度（照擋）、記一次日誌。"""
    global _RULES, _ERROR, _ERR_LOGGED
    if _RULES is not None:
        return _RULES
    fields = list(_BUILTIN["fields"])
    rs = [dict(r) for r in _BUILTIN["rules"]]
    err = None
    try:
        c_fields, c_rules = _validate(_json.loads(_PATH.read_text(encoding="utf-8")))
        fields += [f for f in c_fields if f not in fields]       # 只能加
        rs += c_rules                                             # 只能加
    except Exception as exc:  # noqa: BLE001 - 設定檔壞掉＝只用最低限度繼續判（照樣擋），不往外丟；原因進日誌與 verify_numbers
        err = f"{type(exc).__name__}: {exc}"
        if not _ERR_LOGGED:
            _ERR_LOGGED = True
            _logging.getLogger("appliance_suspect").error(
                "appliance_os_rules.json 讀不到或格式錯，改用程式內最低限度規則繼續判（照樣擋）：%s", err)
    compiled = []
    for r in rs:
        if r["match"] == "other_linux":
            compiled.append({"match": "other_linux", "prefix": norm(r["prefix"]), "contains": norm(r["contains"])})
        else:
            compiled.append({"match": r["match"], "words": tuple(dict.fromkeys(norm(w) for w in r["words"]))})
    _RULES = {"fields": tuple(fields), "rules": tuple(compiled)}
    _ERROR = err
    return _RULES


def rules_error() -> str | None:
    """設定檔讀不到／格式錯的原因（verify_numbers 用）；正常回 None。"""
    rules()
    return _ERROR


def _reset_for_test() -> None:
    global _RULES, _ERROR, _ERR_LOGGED
    _RULES, _ERROR, _ERR_LOGGED = None, None, False


def _bare_word(t: str, w: str) -> bool:
    if not t.startswith(w):
        return False
    rest = t[len(w):]
    for b in _BITNESS:
        rest = rest.replace(b, " ")
    return all(ch.isdecimal() or ch in " ." for ch in rest)


def text_hit(text) -> str | None:
    """這一格（作業系統文字）命中哪個泛稱字樣；沒中回 None。"""
    if text in (None, ""):
        return None
    t = norm(text)
    if not t:
        return None
    for r in rules()["rules"]:
        m = r["match"]
        if m == "other_linux":
            if t.startswith(r["prefix"]) and r["contains"] in t:
                return f"{r['prefix']}…{r['contains']}"
        elif m == "exact":
            if t in r["words"]:
                return t
        elif m == "contains":
            w = next((w for w in r["words"] if w in t), None)
            if w:
                return w
        elif m == "bare_word":
            w = next((w for w in r["words"] if _bare_word(t, w)), None)
            if w:
                return w
    return None


def _get(row, k):
    try:
        return row[k]
    except (KeyError, IndexError, TypeError):
        return None


def row_hit(row) -> tuple[str, str, str] | None:
    """這筆登記的作業系統欄（os、os_cia）有沒有泛稱字樣：(欄位名稱, 字樣, 原值) 或 None。只看字樣，不管有沒有納管。"""
    for f in rules()["fields"]:
        raw = _get(row, f)
        w = text_hit(raw)
        if w:
            return _FIELD_LABELS.get(f, f), w, str(raw).strip()
    return None


def _retired() -> frozenset:
    import lifecycle
    return frozenset(lifecycle.RETIRED_STATUS)


def _is_live(row, retired) -> bool:
    return str(_get(row, "asset_status") or "").strip() not in retired


def reason_text(row, hit) -> str:
    label, word, raw = hit
    sn = _get(row, "asset_serial") or "—"
    return (f"{LABEL}：資產登記 {sn} 的「{label}」寫「{raw}」（泛稱「{word}」）——{NOTE}；"
            "不登入、不建帳號、不納管")


_COLS = ("asset_serial", "hostname", "ip", "os", "os_cia", "asset_status", "created_at", "collect_ok", "collect_error")


def _cols(conn) -> str:
    """這個資料庫 hardware 表實際有的欄位（舊結構庫少了 os_cia 等欄位＝那欄當空白，不當判斷出錯）。"""
    have = {r[1] for r in conn.execute("PRAGMA table_info(hardware)")}
    return ", ".join(c for c in _COLS if c in have) or "rowid"


class SuspectIndex:
    """疑似設備索引。ips／serials 都沒給＝整表（整批用）；給了＝只查這些位址上的登記與這些序號（單台用）。
    hits_by_ip／hits_by_serial 只收「現役而且字樣命中」的登記；已納管與否在 suspect() 時才問（字樣沒中的不必問）。"""

    def __init__(self, conn, ips=None, serials=None):
        import onboard_eligibility as oe

        self.conn = conn
        self.full = ips is None and serials is None
        cols = _cols(conn)
        if self.full:
            rows = [dict(r) for r in conn.execute(f"SELECT {cols} FROM hardware")]
        else:
            ips = [i for i in dict.fromkeys(ips or ()) if i]
            serials = [s for s in dict.fromkeys(serials or ()) if s]
            rows = [dict(r) for r in oe._hw_rows_by_ips(conn, ips)] if ips else []
            if serials:
                rows += [dict(r) for r in conn.execute(
                    f"SELECT {cols} FROM hardware WHERE asset_serial IN ({','.join('?' * len(serials))})", serials)]
        retired = _retired()
        self.hits_by_ip: dict[str, list] = {}
        self.hits_by_serial: dict[str, list] = {}
        seen = set()
        for r in rows:
            key = (r.get("asset_serial"), r.get("ip"))
            if key in seen:
                continue
            seen.add(key)
            if not _is_live(r, retired):
                continue
            hit = row_hit(r)
            if not hit:
                continue
            for ip in set(oe._cell_ips(r.get("ip"))) | {str(r.get("ip") or "").strip()}:
                if ip:
                    self.hits_by_ip.setdefault(ip, []).append((r, hit))
            if r.get("asset_serial"):
                self.hits_by_serial.setdefault(r["asset_serial"], []).append((r, hit))
        self._idx = None

    def _exempt_index(self, cand):
        import onboard_eligibility as oe

        if self._idx is not None:
            return self._idx
        sc = oe._ID_EXEMPT_SCOPE.get()
        if sc is not None and sc.conn is self.conn:
            return sc.get()
        if self.full:
            self._idx = oe.IdentityExemptIndex(self.conn)
            return self._idx
        ips = sorted({i for r, _h in cand for i in oe._cell_ips(r.get("ip"))})
        return oe.IdentityExemptIndex(self.conn, ips=ips, serials=[r.get("asset_serial") for r, _h in cand])

    def suspect(self, ips=(), serials=()) -> tuple[dict, tuple] | None:
        """這些位址／序號上第一筆「現役、字樣命中、沒有已納管證据」的登記：(登記, 命中) 或 None。"""
        import onboard_eligibility as oe

        cand = []
        for ip in dict.fromkeys(i for x in ips for i in ([str(x).strip()] + oe._cell_ips(x)) if i):
            cand += self.hits_by_ip.get(ip, [])
            c = oe.canon_ip(ip)
            if c and c != ip:
                cand += self.hits_by_ip.get(c, [])
        for s in serials:
            if s:
                cand += self.hits_by_serial.get(s, [])
        if not cand:
            return None
        idx = self._exempt_index(cand)
        for r, hit in cand:
            if not idx.exempt(r):
                return r, hit
        return None


_SCOPE: _contextvars.ContextVar = _contextvars.ContextVar("appliance_suspect_scope", default=None)


class _Scope:
    def __init__(self, conn):
        self.conn = conn
        self.idx = None


class use_scope:
    """with appliance_suspect.use_scope(conn): 這段裡的判定共用一份整表索引（第一次用到才建），不逐台查。
    巢狀時沿用外層同一條連線的那份。"""

    def __init__(self, conn):
        self._conn = conn
        self._tok = None

    def __enter__(self):
        cur = _SCOPE.get()
        self._tok = _SCOPE.set(cur if cur is not None and cur.conn is self._conn else _Scope(self._conn))
        return self

    def __exit__(self, *exc):
        _SCOPE.reset(self._tok)
        return False


def _index_for(conn, ips, serials) -> SuspectIndex:
    sc = _SCOPE.get()
    if sc is not None and sc.conn is conn:
        if sc.idx is None:
            sc.idx = SuspectIndex(conn)
        return sc.idx
    return SuspectIndex(conn, ips=list(ips), serials=list(serials))


def suspect_reason(conn, ips=(), serials=()) -> str | None:
    """**所有入口共用**：這些位址（含一格多位址）或序號是不是疑似設備。回拒絕原因或 None。
    判斷出錯＝回 ERROR_WHY（fail-closed：不連線）；例外細節只進日誌。"""
    ips = [str(i).strip() for i in (ips or ()) if i is not None and str(i).strip()]
    serials = [s for s in (serials or ()) if s]
    if not ips and not serials:
        return None
    try:
        got = _index_for(conn, ips, serials).suspect(ips, serials)
    except Exception as exc:  # noqa: BLE001 - 判不出來＝不連線（fail-closed），細節只進日誌
        _logging.getLogger("appliance_suspect").warning(
            "疑似設備判斷出錯，不連線：位址=%s 序號=%s 例外=%s: %s", ",".join(ips) or "-", ",".join(serials) or "-",
            type(exc).__name__, exc)
        return ERROR_WHY
    return reason_text(*got) if got else None


def suspect_map(conn, ips) -> dict[str, str]:
    """整批：{位址: 拒絕原因}（只列疑似設備）。整表索引建一次。"""
    out = {}
    with use_scope(conn):
        for ip in dict.fromkeys(i for i in ips if i):
            why = suspect_reason(conn, [ip])
            if why:
                out[ip] = why
    return out


# ===== E2（主管補充 12-18）：作業系統分組「Linux（版本不明）」與「未登記」不自動納管 =====
AUTO_OS_SKIP_WHY = "作業系統版本不明／未登記，不自動納管"


def multi_version(text) -> bool:
    """W-FIX-U136（5）：作業系統字樣不是單一明確版本——「or later」「or higher」，或斜線兩邊都是數字（「4/5」「6/7」）。
    例：CentOS 4/5 or later (64-bit)、Red Hat Enterprise Linux 6 or later (64-bit)（VMware 建 VM 時選的客體類型）。字串操作，不用正規式。"""
    t = norm(text) if text not in (None, "") else ""
    if not t:
        return False
    if "or later" in t or "or higher" in t:
        return True
    i = 0
    while i < len(t):
        if not t[i].isdecimal():
            i += 1
            continue
        # 一整串「版本/版本/…」一起看；一段＝數字（可帶「.數字」：18.04、7.1）
        start, groups, k = i, [], i
        while True:
            e = _version_token_end(t, k)
            groups.append(t[k:e])
            if e + 1 < len(t) and t[e] == "/" and t[e + 1].isdecimal():
                k = e + 1
                continue
            break
        i = e
        if len(groups) < 2:
            continue
        j = start - 1
        if j >= 0 and (t[j].isalnum() or t[j] == "_"):        # 「x86/64」左邊是型號的一部分，不算
            continue
        # W-FIX-U136c（I，fail-closed）：「/」相連的數字一律當版本範圍（遞減「8/7」、前導 0「06/07」、帶點「18.04/20.04」、
        # 兩邊四位數「2016/2019」都算）；只有明確的日期形狀不算（2023/05、2023/5/1、12/31/2023）
        if not _date_shape(groups):
            return True
    return False


def _version_token_end(t: str, k: int) -> int:
    """從 t[k]（數字）起的一段版本：數字，後面可接「.數字」若干次。回結束位置（不含）。"""
    e = k
    while e < len(t) and t[e].isdecimal():
        e += 1
    while e + 1 < len(t) and t[e] == "." and t[e + 1].isdecimal():
        e += 1
        while e < len(t) and t[e].isdecimal():
            e += 1
    return e


def _date_shape(groups: list[str]) -> bool:
    """W-FIX-U136c（I）：明確的日期形狀——2～3 段、全是純數字、恰一段四位數年份（19xx／20xx），其餘 1～2 位：
    兩段時另一段是月（1～12）；三段時另兩段排得成「月（1～12）＋日（1～31）」。其餘一律不算日期（當版本範圍，寧可多擋）。"""
    if len(groups) not in (2, 3) or not all(g.isdecimal() for g in groups):
        return False
    years = [g for g in groups if len(g) == 4 and g[:2] in ("19", "20")]
    rest = [int(g) for g in groups if not (len(g) == 4 and g[:2] in ("19", "20"))]
    if len(years) != 1 or len(rest) != len(groups) - 1 or any(len(g) not in (1, 2, 4) for g in groups):
        return False
    if len(rest) == 1:
        return 1 <= rest[0] <= 12
    a, b = rest
    return (1 <= a <= 12 and 1 <= b <= 31) or (1 <= b <= 12 and 1 <= a <= 31)


def _range_text(pick) -> str | None:
    """這一列（v2_onboard._os_picks 的一筆）用來判版本的字樣是不是版本範圍：回那個字樣或 None。
    有實測（strong、不是 RVTools）就以實測為準（實測是單一版本）；否則看 DYN（RVTools）與 CIA 登記。"""
    if not pick:
        return None
    _reg, m, cia, _badge, _code = pick
    if m and m.get("source") != "rvtools" and m.get("strong") is True:
        return None
    for t in ([m.get("os")] if m else []) + [cia]:
        if multi_version(t):
            return str(t).strip()
    return None


def auto_os_skip(conn, items, *, os_picks=None) -> dict[str, str]:
    """排程自動納管、批次自動納管用：items＝[{ip, asset_serial?}]；回 {位址: 原因}（只列要跳過的）。
    分組＝6.1 待納管 OS 欄同一支（v2_onboard.os_marks：實測＞DYN＞CIA；沒有任何 OS＝未登記；Linux 分不出版本＝
    Linux（版本不明））。只讀。判斷出錯＝整批都跳過（不自動登入），原因寫明。人工單台納管不經過這支。
    os_picks（W-FIX-U136c 速度）：呼叫端同一個請求已算好的 v2_onboard._os_picks 結果（涵蓋 items 每個位址；同一位址只出現一列）
    ——傳進來就不再整表重算；沒給＝這裡算一次，os_marks 與版本範圍共用這一份（改前算兩次）。"""
    rows = [{"ip": str(i.get("ip") or "").strip(), "asset_serial": i.get("asset_serial")} for i in items if i.get("ip")]
    if not rows:
        return {}
    try:
        import v2_onboard
        _osp = os_picks if os_picks is not None else v2_onboard._os_picks(conn, rows)
        marks = v2_onboard.os_marks(conn, rows, picks=_osp)
        skip_groups = (v2_onboard.OS_GROUP_LINUX_UNKNOWN, v2_onboard.OS_GROUP_NONE)
        _m, picks = _osp      # W-FIX-U136（5）：同一份「這一列的 OS 從哪來」
    except Exception as exc:  # noqa: BLE001 - 分組判不出來＝不自動納管（fail-closed），細節進日誌
        _logging.getLogger("appliance_suspect").warning("自動納管 OS 分組判斷出錯，整批不自動納管：%s: %s",
                                                        type(exc).__name__, exc)
        return {r["ip"]: f"{AUTO_OS_SKIP_WHY}（作業系統分組判斷出錯）" for r in rows}
    out = {}
    for r in rows:
        g = (marks.get(r["ip"]) or {}).get("os_group") or v2_onboard.OS_GROUP_NONE
        if g in skip_groups:
            out[r["ip"]] = f"{AUTO_OS_SKIP_WHY}（作業系統分組：{g}）"
            continue
        rng = _range_text(picks.get(r["ip"]))
        if rng:
            out[r["ip"]] = f"{AUTO_OS_SKIP_WHY}（作業系統只寫版本範圍：{rng}）"
    if out:
        # 已納管不受影響（同疑似設備：沿用 U131 已納管證據 IdentityExemptIndex）——這個位址上任一筆現役登記算已納管就不跳過。
        # 證據判斷出錯＝照樣跳過（不自動登入）。
        try:
            import onboard_eligibility as oe
            rows = [dict(x) for x in oe._hw_rows_by_ips(conn, list(out))]
            retired = _retired()
            live = [x for x in rows if _is_live(x, retired)]
            if live:
                idx = oe.IdentityExemptIndex(conn, ips=list(out), serials=[x.get("asset_serial") for x in live])
                for x in live:
                    if idx.exempt(x):
                        for ip in set(oe._cell_ips(x.get("ip"))) | {str(x.get("ip") or "").strip()}:
                            out.pop(ip, None)
        except Exception as exc:  # noqa: BLE001 - 已納管證據判不出來＝照樣跳過（fail-closed），細節進日誌
            _logging.getLogger("appliance_suspect").warning("自動納管已納管證據判斷出錯，照樣跳過：%s: %s",
                                                            type(exc).__name__, exc)
    return out
