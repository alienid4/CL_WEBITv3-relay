"""VIOS（IBM PowerVM Virtual I/O Server）唯讀輸出 parser（G3 線 B，2026-12-10）。

線上收集（vios_collector.collect）與離線匯入（parse_offline）**共用這一份**：兩條路都先變成
{指令代號: 原始輸出} 的 dict，經 validate() 篩掉空白／被拒／認不得的段落，再交給 build() 組成同一份結構——不會兩套數字。

解析的指令（官方出處：ibm.com/docs/POWER9/p9hcg/p9hcg_lsmap.htm 等，查閱 2026-12-10）：
- ioslevel                     VIOS 版本（一行）
- lsmap -all -npiv -fmt :      每個 vfchost 一行，冒號分隔（無表頭）
- lsmap -all -fmt :            每個 vhost 一行，冒號分隔，後面重複「VTD 一組」（無表頭）
- lsnports                     實體 FC 埠支援 NPIV 的狀態（有表頭，空白分隔）
- lsdev -virtual               虛擬裝置清單（有表頭，空白分隔）

⚠️ 欄位順序依官方文件與常見輸出撰寫，**尚未用實機輸出驗過**【待實測】；認不得的列不收、缺欄位給 None（＝未取得），不猜值。
只解析文字、不連任何設備。

WWPN 正規化（跟線 A FlashSystem、線 C HMC 共用口徑）：小寫、去掉冒號／連字號／空白／點／0x 前綴，
必須剛好 16 個十六進位字元，否則 None（不硬塞一個長得像 WWPN 的東西）。

Antigravity 檢核（2026-12-10，3 高 6 中）後：
- 段落空白／被拒／找不到指令／有字但一筆都認不得 → 該段算「沒收到」（failed＋missing），**不覆寫舊資料**（見 validate）
- PuTTY 紀錄先去掉 ANSI 控制碼與退格；提示字元認 `$`、`#`，含 `user@host:/path$`、`[user@host ~]$`
- 同一條指令重複出現取最後一次；各段依裝置名去重
- 存回 raw 的只有通過驗證的行（sanitize），不把其他終端機內容帶進資料庫
"""
from __future__ import annotations

import re
import wwpn as _wwpn

#: 指令代號 → 指令本體（不含 ioscli 前綴）。順序＝線上收集與離線說明的順序。只有一份，兩邊共用。
COMMANDS: list[tuple[str, str]] = [
    ("ioslevel", "ioslevel"),
    ("lsmap_npiv", "lsmap -all -npiv -fmt :"),
    ("lsmap_vscsi", "lsmap -all -fmt :"),
    ("lsnports", "lsnports"),
    ("lsdev_virtual", "lsdev -virtual"),
]
#: 判讀對應關係至少要有其中一段（三段都沒有＝這次沒收到東西，不可蓋掉上次結果）
MAPPING_KEYS = ("lsmap_npiv", "lsmap_vscsi", "lsnports")
LABELS = {"ioslevel": "ioslevel", "lsmap_npiv": "NPIV 對應", "lsmap_vscsi": "vSCSI 對應", "lsnports": "FC 埠",
          "lsdev_virtual": "虛擬裝置"}

#: 權限拒絕／找不到指令的常見字樣（VIOS 實際訊息【待實測】）；線上與離線共用
DENIED = re.compile(r"permission denied|not authori[sz]ed|access denied|access to run command|"
                    r"not allowed|insufficient (privilege|authority)|restricted|is not valid for this user|"
                    r"cannot execute", re.I)
NOT_FOUND = re.compile(r"not found|no such file|is not recognized|unknown command|not a recognized command", re.I)

_STATUS_WORDS = {"available", "defined", "stopped", "unknown"}
_MIRROR_WORDS = {"true", "false", "n/a", "yes", "no"}
_LUN = re.compile(r"^0x[0-9a-fA-F]+$")
_NPIV_NAME = re.compile(r"^vfchost\d+$")
_VHOST_NAME = re.compile(r"^vhost\d+$")
_FCS_NAME = re.compile(r"^fcs\d+$")
_VERSION = re.compile(r"^\s*(\d+(?:\.\d+)+)\s*$")


def norm_wwpn(w) -> str | None:
    """WWPN 正規化：一律走全站一把尺 wwpn.norm_wwpn（U52③）。"""
    return _wwpn.norm_wwpn(w)


def _canon(cmd: str) -> str:
    """指令文字正規化：去引號、合併空白、去掉 ioscli 前綴。"""
    s = re.sub(r"[\"']", "", cmd or "").strip()
    s = re.sub(r"\s+", " ", s)
    if s.lower().startswith("ioscli "):
        s = s[7:].strip()
    return s


_BY_CANON = {_canon(c): k for k, c in COMMANDS}


#: 實體 FC 卡 VPD（U49／G5，2026-12-11）：`lsdev -dev fcsN -vpd`，卡名只收 fcs＋1～3 位數字（擋指令注入）。
#: 語法依 IBM 官方 VIOS lsdev 頁（`lsdev { -dev DeviceName ...} [ ... | -vpd | ...]`，
#: https://www.ibm.com/docs/en/power10/9080-HEX?topic=commands-lsdev-command，2026-12-11 查閱）。
FCS_VPD = re.compile(r"^lsdev -dev (fcs\d{1,3}) -vpd$")
FCS_VPD_PREFIX = "fcs_vpd:"
#: 一台 VIOS 最多收幾張卡的 VPD（防呆：lsnports 異常時不會連送幾百條）
MAX_FCS_VPD = 32


def fcs_vpd_cmd(name: str) -> str:
    """卡名 → 指令本體（不含 ioscli）；卡名不合格丟 ValueError（不送出）。"""
    cmd = f"lsdev -dev {name} -vpd"
    if not FCS_VPD.fullmatch(cmd):
        raise ValueError(f"FC 卡名稱不合格：{name!r}")
    return cmd


def key_of(cmd: str) -> str | None:
    """指令文字 → 指令代號（認得 ioscli 前綴有無兩種寫法）；不在清單回 None。
    實體卡 VPD 的代號是 `fcs_vpd:<卡名>`。"""
    c = _canon(cmd)
    m = FCS_VPD.fullmatch(c)
    if m:
        return FCS_VPD_PREFIX + m.group(1)
    return _BY_CANON.get(c)


#: 【推論】VIOS `lsdev -dev fcsN -vpd` 的輸出跟 AIX `lscfg -vpl fcsN` 同格式（IBM 官方頁沒附 fcs 範例，2026-12-11）：
#:   Network Address.............C05076000A1B0002   ← 實體卡 WWPN
#:   Hardware Location Code......U78D3.001.WZS0ABC-P1-C2-T1
#: 真機（168.13 收的 VIOS）實測前，認不出就當沒收到，不猜。
_VPD_NETADDR = re.compile(r"^\s*Network Address\.*\s*([0-9A-Fa-f:]{16,23})\s*$", re.M)
_VPD_LOC = re.compile(r"^\s*Hardware Location Code\.*\s*(\S+)\s*$", re.M)


def parse_fcs_vpd(text: str) -> dict:
    """`lsdev -dev fcsN -vpd` → {wwpn, physloc}；認不出的欄位是 None。"""
    t = text or ""
    m = _VPD_NETADDR.search(t)
    loc = _VPD_LOC.search(t)
    return {"wwpn": norm_wwpn(m.group(1)) if m else None, "physloc": loc.group(1) if loc else None}


def check_fcs_vpd(text: str) -> str | None:
    """實體卡 VPD 這段能不能用：認得出 WWPN 才算收到。"""
    t = (text or "").strip()
    if not t:
        return "段落是空的"
    if parse_fcs_vpd(t)["wwpn"]:
        return None
    first = t.splitlines()[0].strip()[:160]
    if DENIED.search(t):
        return "權限不足：" + first
    if NOT_FOUND.search(t):
        return "找不到指令或裝置：" + first
    return "輸出裡找不到 Network Address（WWPN）：" + first


def _int(v) -> int | None:
    s = str(v if v is not None else "").strip()
    if s == "":
        return None
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s)
    except ValueError:
        return None


def _blank(v: str | None) -> str | None:
    s = (v or "").strip()
    return s or None


# ---------------------------------------------------------------- 各指令的「這行算不算資料列」（parse 與 sanitize 共用）
def _npiv_fields(ln: str) -> list[str] | None:
    f = ln.strip().split(":")
    return f if len(f) >= 3 and _NPIV_NAME.match(f[0]) else None


def _vscsi_fields(ln: str) -> list[str] | None:
    f = ln.strip().split(":")
    return f if len(f) >= 3 and _VHOST_NAME.match(f[0]) else None


def _lsnports_fields(ln: str) -> list[str] | None:
    t = ln.split()
    return t if len(t) >= 7 and _FCS_NAME.match(t[0]) else None


def _lsdev_fields(ln: str) -> list[str] | None:
    t = ln.split(None, 2)
    if len(t) < 2 or t[0].lower() == "name" or t[1].strip().lower() not in _STATUS_WORDS:
        return None
    return t


def _is_header(key: str, ln: str) -> bool:
    s = ln.strip()
    if not s or set(s) <= {"-", " "}:
        return True
    return key in ("lsnports", "lsdev_virtual") and s.split()[0].lower() == "name"


_ROW_TEST = {"lsmap_npiv": _npiv_fields, "lsmap_vscsi": _vscsi_fields, "lsnports": _lsnports_fields,
             "lsdev_virtual": _lsdev_fields, "ioslevel": lambda ln: [ln] if _VERSION.match(ln) else None}


def parse_ioslevel(text: str) -> str | None:
    for ln in (text or "").splitlines():
        m = _VERSION.match(ln)
        if m:
            return m.group(1)
    return None


def parse_npiv(text: str) -> list[dict]:
    """`lsmap -all -npiv -fmt :` → 每個 vfchost 一筆（同名取最後一次）。
    欄位順序：name:physloc:clntid:clntname:clntos:status:fc:fcphysloc:ports:flags:vfcclient:vfcclientdrc"""
    out: dict[str, dict] = {}
    for ln in (text or "").splitlines():
        f = _npiv_fields(ln)
        if f is None:
            continue
        f += [""] * (12 - len(f))
        out[f[0]] = {
            "vfchost": f[0],
            "vfchost_physloc": _blank(f[1]),
            "client_id": _int(f[2]),
            "client_name": _blank(f[3]),
            "client_os": _blank(f[4]),
            "status": _blank(f[5]),
            "fc_name": _blank(f[6]),            # 實體 FC 埠（fcsN）
            "fc_physloc": _blank(f[7]),
            "ports_logged_in": _int(f[8]),
            "flags": _blank(f[9]),
            "vfc_client_name": _blank(f[10]),   # client 分區裡的 fcsN
            "vfc_client_drc": _blank(f[11]),
        }
    return list(out.values())


def _lun_from_physloc(physloc: str | None) -> tuple[str | None, str | None]:
    """FC LUN 的位置碼長這樣：U78xx.001.XXXX-P1-C2-T1-W5005076801401A2B-L1000000000000 → (target WWPN, LUN ID)。"""
    m = re.search(r"-W([0-9A-Fa-f]{16})-L([0-9A-Fa-f]+)", physloc or "")
    if not m:
        return None, None
    return norm_wwpn(m.group(1)), m.group(2).lower()


def _vtd_start(rest: list[str], i: int) -> bool:
    """這一格是不是一組 VTD 的開頭：名稱非空，且第 3 格是 LUN（0x…）或第 2 格是已知狀態字。
    不只認四個狀態字（檢核第 6 點）：LUN 欄固定是 0x 開頭，比狀態字可靠。"""
    if not rest[i].strip() or i + 1 >= len(rest):
        return False
    if i + 2 < len(rest) and _LUN.match(rest[i + 2].strip()):
        return True
    return rest[i + 1].strip().lower() in _STATUS_WORDS


def parse_vscsi(text: str) -> list[dict]:
    """`lsmap -all -fmt :` → 每個「vhost × VTD」一筆；沒有 VTD 的 vhost 留一筆佔位（vtd=None，不算對應）。
    每行：svsa:physloc:clientid(hex) 之後重複「vtd:status:lun:backing:bdphysloc[:mirrored]」。
    同一個 (vhost, vtd) 只留最後一次；vhost 重複出現時以最後一行為準。"""
    by_vhost: dict[str, list[dict]] = {}
    for ln in (text or "").splitlines():
        f = _vscsi_fields(ln)
        if f is None:
            continue
        base = {"vhost": f[0], "vhost_physloc": _blank(f[1]), "client_id": _int(f[2])}
        rest = f[3:]
        groups: dict[str, dict] = {}
        i = 0
        while i < len(rest):
            if _vtd_start(rest, i):
                g = rest[i:i + 5] + [""] * max(0, 5 - len(rest[i:i + 5]))
                mirrored = None
                step = 5
                if i + 5 < len(rest) and rest[i + 5].strip().lower() in _MIRROR_WORDS:
                    mirrored, step = rest[i + 5].strip(), 6
                tw, lun_id = _lun_from_physloc(g[4])
                vtd = g[0].strip()
                groups[vtd] = {**base, "vtd": vtd, "status": _blank(g[1]), "lun": _blank(g[2]),
                               "backing_device": _blank(g[3]), "backing_physloc": _blank(g[4]),
                               "mirrored": mirrored, "target_wwpn": tw, "lun_id": lun_id}
                i += step
            else:
                i += 1
        by_vhost[f[0]] = list(groups.values()) or [
            {**base, "vtd": None, "status": None, "lun": None, "backing_device": None,
             "backing_physloc": None, "mirrored": None, "target_wwpn": None, "lun_id": None}]
    return [r for rows in by_vhost.values() for r in rows]


def parse_lsnports(text: str) -> list[dict]:
    """`lsnports` → 每個實體 FC 埠一筆：name physloc fabric tports aports swwpns awwpns（同名取最後一次）。"""
    out: dict[str, dict] = {}
    for ln in (text or "").splitlines():
        t = _lsnports_fields(ln)
        if t is None:
            continue
        out[t[0]] = {"port_name": t[0], "physloc": t[1], "fabric": _int(t[2]), "tports": _int(t[3]),
                     "aports": _int(t[4]), "swwpns": _int(t[5]), "awwpns": _int(t[6])}
    return list(out.values())


def parse_lsdev_virtual(text: str) -> list[dict]:
    """`lsdev -virtual` → name／status／description（略過表頭與分隔線；同名取最後一次）。"""
    out: dict[str, dict] = {}
    for ln in (text or "").splitlines():
        t = _lsdev_fields(ln)
        if t is None:
            continue
        out[t[0]] = {"name": t[0], "status": t[1], "description": (t[2].strip() if len(t) > 2 else None)}
    return list(out.values())


# ---------------------------------------------------------------- 驗證與清理（線上、離線共用）
def check_section(key: str, text: str, offline: bool) -> str | None:
    """回 None＝這段可以用；否則回「為什麼不能用」（這段當沒收到，不覆寫舊資料）。
    - 離線段落是空的 → 不能用（線上 rc=0 的空輸出＝真的 0 筆，可以用）
    - 一筆資料列都認不得，且有字 → 被拒／找不到指令／格式不對（例：lsmap 沒加 -fmt :）"""
    t = text or ""
    if not t.strip():
        return "段落是空的" if offline else None
    test = _ROW_TEST[key]
    lines = [ln for ln in t.splitlines() if ln.strip()]
    rows = sum(1 for ln in lines if test(ln) is not None)
    if rows:
        return None
    junk = [ln for ln in lines if not _is_header(key, ln)]
    if not junk:
        return None if key in ("lsnports", "lsdev_virtual") else "段落是空的"   # 只有表頭＝0 筆
    blob = "\n".join(junk)
    if DENIED.search(blob):
        return "權限不足：" + junk[0].strip()[:160]
    if NOT_FOUND.search(blob):
        return "找不到指令：" + junk[0].strip()[:160]
    hint = "（lsmap 要加 -fmt :）" if key.startswith("lsmap") else ""
    return f"格式認不得{hint}：" + junk[0].strip()[:120]


def sanitize(key: str, text: str) -> str:
    """只留通過驗證的行（資料列與表頭），其他終端機內容不存。"""
    test = _ROW_TEST[key]
    keep = [ln.rstrip() for ln in (text or "").splitlines()
            if test(ln) is not None or (key in ("lsnports", "lsdev_virtual") and ln.strip().lower().startswith("name "))]
    return "\n".join(keep)


def validate(outputs: dict[str, str], offline: bool) -> tuple[dict[str, str], dict[str, str]]:
    """{代號: 輸出} → (可用的段落（已清理）, {代號: 不能用的原因})。"""
    good: dict[str, str] = {}
    failed: dict[str, str] = {}
    for k, v in (outputs or {}).items():
        if k.startswith(FCS_VPD_PREFIX):
            why = check_fcs_vpd(v)
            if why:
                failed[k] = why
            else:            # 只存認得的兩行，其他終端機內容不存
                good[k] = "\n".join(ln.rstrip() for ln in (v or "").splitlines()
                                    if _VPD_NETADDR.match(ln) or _VPD_LOC.match(ln))
            continue
        if k not in _ROW_TEST:
            continue
        why = check_section(k, v, offline)
        if why:
            failed[k] = why
        else:
            good[k] = sanitize(k, v)
    return good, failed


def build(outputs: dict[str, str]) -> dict:
    """{指令代號: 已驗證的輸出} → 盤點結構。線上與離線共用；沒有的段落列在 missing（缺≠0 筆）。"""
    outputs = outputs or {}
    ports = parse_lsnports(outputs.get("lsnports", ""))
    fabric_of = {p["port_name"]: p["fabric"] for p in ports}
    npiv = parse_npiv(outputs.get("lsmap_npiv", ""))
    for r in npiv:
        # 實體埠接不接 fabric（lsnports 的 fabric＝1 才支援 NPIV 且已登入交換器）；查不到＝None
        r["fabric"] = fabric_of.get(r["fc_name"]) if r["fc_name"] and "lsnports" in outputs else None
        r["client_wwpns"] = None        # VIOS 的 lsmap 不輸出 client WWPN；由 HMC（線 C）補
    vscsi = parse_vscsi(outputs.get("lsmap_vscsi", ""))
    for p in ports:
        # lsnports 不輸出 WWPN；實體卡 WWPN 來自 `lsdev -dev fcsN -vpd`（沒收到＝None＝不知道，不是沒有）
        vpd = outputs.get(FCS_VPD_PREFIX + (p.get("port_name") or ""))
        p["wwpn"] = parse_fcs_vpd(vpd)["wwpn"] if vpd else None
    return {
        "ioslevel": parse_ioslevel(outputs.get("ioslevel", "")),
        "npiv": npiv,
        "vscsi": vscsi,
        "ports": ports,
        "virtual_devices": parse_lsdev_virtual(outputs.get("lsdev_virtual", "")),
        "missing": [k for k, _ in COMMANDS if k not in outputs],
    }


# ---------------------------------------------------------------- 離線匯入
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]|\x1b[@-_]")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HDR = re.compile(r"^\s*###\s*(.+?)\s*$")
#: 提示字元行：`$ cmd`、`# cmd`、`vios1$ cmd`、`padmin@vios1:/home/padmin$ cmd`、`[padmin@vios1 ~]$ cmd`。
#: 提示字元後面一定要接空白或行尾——lsmap 的 flags 欄 `a<LOGGED_IN,…>` 之類內文不會被誤當提示字元。
_PROMPT = re.compile(r"^\s*(?:\[[^\]\n]{1,80}\]|[\w.@\-]{1,64}(?::[^\s$#]{0,120})?)?\s?[$#](?:\s+(.*?))?\s*$")


def clean_text(text: str) -> str:
    """PuTTY「All session output」會夾 ANSI 控制碼與退格：先去掉再切段。"""
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = _ANSI.sub("", t)
    out = []
    for ln in t.split("\n"):
        buf: list[str] = []
        for ch in ln:
            if ch == "\b":
                if buf:
                    buf.pop()
            else:
                buf.append(ch)
        out.append(_CTRL.sub("", "".join(buf)))
    return "\n".join(out)


def split_sections(text: str) -> tuple[dict[str, str], list[str]]:
    """離線檔 → ({指令代號: 該段輸出}, 認不得的段落標頭)。

    認兩種分段：①固定格式 `### <指令>`；②PuTTY 紀錄檔的提示字元行 `$ <指令>`／`# <指令>`。
    指令可帶或不帶 `ioscli`。提示字元後面不是白名單指令（例 `$ exit`）或只有提示字元＝前一段結束、後面不收。
    同一條指令出現兩次以上：取最後一次（不串接，避免筆數灌水）。
    """
    sections: dict[str, list[str]] = {}
    unknown: list[str] = []
    cur: str | None = None
    for raw in clean_text(text).split("\n"):
        m = _HDR.match(raw)
        is_hdr = bool(m)
        cmd = m.group(1) if m else None
        if not is_hdr:
            p = _PROMPT.match(raw)
            if p:
                is_hdr = True
                cmd = (p.group(1) or "").strip()
        if is_hdr:
            k = key_of(cmd) if cmd else None
            if k:
                cur = k
                sections[k] = []          # 重複出現取最後一次
            else:
                cur = None
                if cmd:
                    unknown.append(cmd[:80])
            continue
        if cur is not None:
            sections[cur].append(raw)
    return {k: "\n".join(v).strip("\n") for k, v in sections.items()}, unknown


def parse_offline(text: str) -> dict:
    """離線檔 → build() 的結構，另附 failed、unknown_sections、_raw（只含通過驗證的行）。"""
    outputs, unknown = split_sections(text)
    good, failed = validate(outputs, offline=True)
    inv = build(good)
    inv["failed"] = failed
    inv["unknown_sections"] = unknown
    inv["_raw"] = good
    return inv


def offline_script(prefix: str = "ioscli ") -> str:
    """給 VIOS 管理者照抄的固定格式範例（每段前一行 `### <指令>`）。"""
    # G5：實體 FC 卡 WWPN——lsnports 列出的每張 fcsN 各跑一次（範例列兩張，實際依 lsnports 的卡名）
    return "\n".join([f"### {prefix}{c}" for _, c in COMMANDS] +
                     [f"### {prefix}{fcs_vpd_cmd(n)}" for n in ("fcs0", "fcs1")])
