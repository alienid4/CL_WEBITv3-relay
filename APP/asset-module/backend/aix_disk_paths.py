"""AIX 每顆 hdisk 的路徑與對應的儲存 Volume，加網卡位置碼與 LACP 假冗餘檢查（G4 線 D，2026-12-10）。

使用者會怎麼用：AIX 主機按收集（或排程每週更新規格）後，主機履歷「硬體與位置」看得到
「磁碟路徑」：每顆 hdisk 幾條路徑、幾條活著、走哪張 fscsi、unique_id／Volume Serial；
「網卡位置」：每個 ent 的實體位置碼、屬於哪張實體卡；EtherChannel（LACP）兩埠在同一張卡上就標「假冗餘（同卡）」。
之後 G5 路徑卡用 `uid_key`（＝FlashSystem vdisk_UID 的正規化值）把 hdisk 接到儲存端 vdisk。

收集方式（危險區 D2，守 SOC 規則）：
- **一台一次 SSH**：整段唯讀 ksh 腳本以 `ksh -s` 從 stdin（here-doc，純文字）送進去，迴圈在目標機上跑，
  逐段印分隔標頭（@@DISK／@@ENT／@@SEC／@@RC）。不 base64、不用密碼自動輸入工具、不寫任何檔案、不改任何設定。
- 腳本由固定樣板產生，不帶任何外部輸入；送出前 `validate_script` 逐指令比對唯讀白名單 `READONLY_COMMANDS`，
  出現白名單以外的指令（chdev、rmdev、cfgmgr、sudo…）或寫檔轉向一律拒絕，不送出。
- `lsmpio`／`lsattr` 非 root 能不能跑【待實測】：某段失敗只標那一段「權限不足／指令不存在／未收到」，
  不讓整台失敗；整台狀態寫「只收到一半」並講缺哪一部分、影響哪幾項。

指令出處（ibm.com/docs，NB 查閱 2026-12-10，見 AI_note/ai_handoff/CL_WEBITv3/AIX架構圖_缺口需求紀錄表.md 第四節）：
- `lsdev -Cc disk -F name`、`lsdev -Cc adapter -F name`：ssw_aix_72/l_commands/lsdev.html（-F 格式化輸出）
- `lspath -l <hdisk> -F "name:parent:connection:path_status:status"`：ssw_aix_72/l_commands/lspath.html（官方寫一般使用者可跑）
- `lsmpio -ql <hdisk>`：ssw_aix_72/l_commands/lsmpio.html（Volume Serial；非 root 可否【待實測】）
- `lsattr -El <hdisk> -a unique_id`、`lsattr -El entN`：ssw_aix_72/l_commands/lsattr.html（ODM 查詢）
- `lscfg -vl entN`：ssw_aix_72/l_commands/lscfg.html（實體位置碼）
"""
from __future__ import annotations

import json
import re
import sqlite3
import wwpn as _wwpn

# ═══ 正規化規則（線 A／B／E 共用口徑）═══════════════════════════════

_HEX32 = re.compile(r"^[0-9a-f]{32}$")


def norm_wwpn(w) -> str | None:
    """WWPN 正規化：一律走全站一把尺 wwpn.norm_wwpn（U52③）。"""
    return _wwpn.norm_wwpn(w)


#: IBM（SVC／FlashSystem／Storwize）的 NAA 6 識別碼開頭：6＋IEEE OUI 005076
_IBM_NAA = re.compile(r"(6005076[0-9a-f]{25})", re.I)
#: AIX ODM unique_id 的 FC MPIO 格式「3321＋1 碼＋32 位 NAA＋04214503IBMfcp」
_UNIQUE_ID_NAA = re.compile(r"^3321[0-9a-f]([0-9a-f]{32})", re.I)


def uid_key_of_flash(vdisk_uid: str | None) -> str | None:
    """FlashSystem 的 vdisk_UID（flash_vdisk／flash_host_vdisk_map 存大寫、照 IBM 畫面）→ 跟 aix_hdisk.uid_key 同一把尺。

    U49（2026-12-10）：兩邊大小寫不同，G5 路徑卡接 hdisk↔vdisk 一律用這支，**不可直接比字串**
    （SQL 端用 `lower(vdisk_uid) = uid_key`）。不是 32 位十六進位就回 None（不猜）。
    """
    return uid_from_volume_serial(vdisk_uid)


def uid_from_volume_serial(raw: str | None) -> str | None:
    """`lsmpio -ql` 的 Volume Serial 第一個欄位，32 位十六進位就轉小寫回傳。"""
    if not raw:
        return None
    tok = str(raw).strip().split()[0].lower() if str(raw).strip() else ""
    return tok if _HEX32.match(tok) else None


def uid_from_unique_id(raw: str | None) -> str | None:
    """從 `lsattr -El hdiskN -a unique_id` 擷取 FlashSystem vdisk_UID【推論，待實測】。

    規則（依序）：
    1. 找 IBM NAA：`6005076` 開頭的 32 位十六進位（SVC／FlashSystem 的 vdisk_UID 都是這個開頭）。
    2. 沒有就看 AIX FC MPIO 的 unique_id 格式：`3321` ＋ 1 碼 ＋ 32 位十六進位 ＋ 其他尾碼，取那 32 位。
    3. 都對不上回 None（不猜）。結果一律小寫。
    """
    if not raw:
        return None
    s = str(raw).strip()
    m = _IBM_NAA.search(s)
    if m:
        return m.group(1).lower()
    m = _UNIQUE_ID_NAA.match(s)
    return m.group(1).lower() if m else None


# ═══ 唯讀腳本與白名單 ═════════════════════════════════════════════

#: 唯讀白名單：腳本裡每一個指令都必須在這裡。這幾支都是 ODM／裝置查詢，不改任何東西。
READONLY_COMMANDS = frozenset({"lsdev", "lspath", "lsmpio", "lsattr", "lscfg", "echo", "grep"})
#: ksh 語法關鍵字（不是指令）
_KSH_WORDS = frozenset({"for", "in", "do", "done", "if", "then", "else", "fi"})
#: 出現就拒絕的字樣（就算混在別的地方也一樣）
_FORBIDDEN = re.compile(r"\b(base64|sudo|su|chdev|rmdev|mkdev|cfgmgr|chpath|rmpath|mkpath|"
                        r"rm|mv|cp|tee|dd|chmod|chown|eval|exec|sh|bash|ksh|perl|python)\b")

_SCRIPT = r"""echo "@@BEGIN webit3-aix-paths 1"
echo "@@SEC lsdev_disk"
lsdev -Cc disk 2>&1
echo "@@RC $?"
for d in `lsdev -Cc disk -F name 2>/dev/null`; do
echo "@@DISK $d"
echo "@@SEC lspath"
lspath -l "$d" -F "name:parent:connection:path_status:status" 2>&1
echo "@@RC $?"
echo "@@SEC lsmpio"
lsmpio -ql "$d" 2>&1
echo "@@RC $?"
echo "@@SEC unique_id"
lsattr -El "$d" -a unique_id 2>&1
echo "@@RC $?"
done
echo "@@SEC lsdev_adapter"
lsdev -Cc adapter 2>&1
echo "@@RC $?"
for e in `lsdev -Cc adapter -F name 2>/dev/null | grep "^ent"`; do
echo "@@ENT $e"
echo "@@SEC lscfg"
lscfg -vl "$e" 2>&1
echo "@@RC $?"
echo "@@SEC lsattr"
lsattr -El "$e" 2>&1
echo "@@RC $?"
done
echo "@@END"
"""

#: 對外只讀的別名（測試、文件看腳本內容用）。**送出的永遠是 _SCRIPT 常數**：改這個名字不會改到送出的內容。
SCRIPT = _SCRIPT

_HEREDOC_TAG = "WEBIT3_AIX_PATHS_EOF"
#: 雙引號裡只准出現這三個變數（迴圈變數與上一條的離開碼）
_ALLOWED_VARS = ("$d", "$e", "$?")


def _strip_quoted(line: str) -> str:
    """把雙引號內的字拿掉（echo 的標頭字、lspath -F 的格式字不算指令）。單引號在 validate_script 已整個禁止。"""
    return re.sub(r'"[^"]*"', '""', line)


def script_commands(script: str) -> list[str]:
    """列出腳本裡每一個指令位置的字（含反引號裡的）。白名單檢查與測試共用。
    只有在 validate_script 的嚴格語法檢查通過後才有意義（那邊先擋掉 $( )、單 &、引號裡的子指令等繞法）。"""
    cmds: list[str] = []
    for line in script.splitlines():
        line = _strip_quoted(line.strip())
        if not line or line.startswith("#"):
            continue
        segs: list[str] = []
        # 反引號裡的子指令單獨拿出來檢查
        for inner in re.findall(r"`([^`]*)`", line):
            segs += re.split(r"\|\||&&|[|;]", inner)
        outer = re.sub(r"`[^`]*`", "", line)
        segs += re.split(r"\|\||&&|[|;]", outer)
        for seg in segs:
            words = seg.split()
            # 跳過語法關鍵字；for 的變數名（for x in …）也跳過
            while words and words[0] in _KSH_WORDS:
                kw = words.pop(0)
                if kw == "for" and words:
                    words.pop(0)
                    if words and words[0] == "in":
                        words = []
            if words:
                cmds.append(words[0])
    return cmds


def validate_script(script: str) -> None:
    """嚴格語法＋白名單檢查（Antigravity 檢核 D#1：原本先拿掉雙引號內容才檢查，`echo "$(chdev …)"` 之類可繞過）。

    任何一條不符合就拋 ValueError：
    - 不准：`$(`、單引號、反斜線、單一 `&`（只准 `2>&1` 與 `&&`）、here-doc 結尾標記、`<`
    - 雙引號裡不准有反引號；`$` 只准 `$d`／`$e`／`$?`
    - 雙引號外不准有 `$`（變數只能出現在引號裡）
    - 每個指令都在 READONLY_COMMANDS；不出現禁用字；轉向只准 `2>&1`、`2>/dev/null`
    """
    if "$(" in script:
        raise ValueError("AIX 路徑收集腳本不准 $( ) 子指令")
    for ch, why in (("'", "單引號"), ("\\", "反斜線"), ("<", "輸入轉向")):
        if ch in script:
            raise ValueError(f"AIX 路徑收集腳本不准{why}")
    if _HEREDOC_TAG in script:
        raise ValueError("AIX 路徑收集腳本不准含 here-doc 結尾標記")
    if script.count('"') % 2:
        raise ValueError("AIX 路徑收集腳本雙引號沒有成對")
    for q in re.findall(r'"([^"]*)"', script):
        if "`" in q:
            raise ValueError("AIX 路徑收集腳本雙引號裡不准反引號")
        rest = q
        for v in _ALLOWED_VARS:
            rest = rest.replace(v, "")
        if "$" in rest:
            raise ValueError("AIX 路徑收集腳本雙引號裡只准 $d／$e／$?")
    body = _strip_quoted(script)
    if "$" in body:
        raise ValueError("AIX 路徑收集腳本雙引號外不准出現 $")
    if "&" in body.replace("2>&1", "").replace("&&", ""):
        raise ValueError("AIX 路徑收集腳本不准單一 &（背景執行）")
    bad = sorted({c for c in script_commands(script) if c not in READONLY_COMMANDS})
    if bad:
        raise ValueError(f"AIX 路徑收集腳本含白名單以外的指令：{', '.join(bad)}")
    m = _FORBIDDEN.search(body)
    if m:
        raise ValueError(f"AIX 路徑收集腳本含禁用字樣：{m.group(1)}")
    # 只准 2>&1 與 2>/dev/null，其他 > 一律視為寫檔
    if ">" in body.replace("2>&1", "").replace("2>/dev/null", ""):
        raise ValueError("AIX 路徑收集腳本不准轉向寫檔")


def build_command() -> str:
    """一次 SSH 的遠端指令：`LC_ALL=C LANG=C ksh -s` 從 stdin（here-doc 純文字）讀**固定常數** _SCRIPT。

    - 不接受任何外部傳入的腳本（Antigravity 檢核 D#1）；送出前仍過一次 validate_script（常數被改壞就擋下）。
    - LC_ALL=C LANG=C（D#3）：解析器認的是英文字樣（Available／Enabled／Volume Serial），中文語系主機會整段讀不到。
    """
    validate_script(_SCRIPT)
    return f"LC_ALL=C LANG=C ksh -s <<'{_HEREDOC_TAG}'\n{_SCRIPT.rstrip()}\n{_HEREDOC_TAG}"


# ═══ 解析 ════════════════════════════════════════════════════════

#: 輸出裡出現這些字樣＝權限不足（AIX：0514-／3004- 系列、Permission denied、not authorized、must be root）
_DENIED = re.compile(r"permission denied|not authorized|must be root|not owner|"
                     r"privilege|0514-031|3004-\d+.*(?:authoriz|permission)", re.I)
_NOTFOUND = re.compile(r"not found|no such file|cannot execute", re.I)


def _sec_state(text: str, rc: int | None) -> str:
    """一段指令的狀態：ok／empty／denied／missing（指令不存在）／failed／none（沒收到這段）／truncated（截斷）。

    rc 是 None＝沒看到這段的 @@RC：有輸出也只能算「截斷」，**不可以判 ok**（Antigravity 檢核 D#2）。"""
    if rc is None:
        return "truncated" if (text or "").strip() else "none"
    if _DENIED.search(text or ""):
        return "denied"
    if rc not in (0, None):
        return "missing" if _NOTFOUND.search(text or "") else "failed"
    return "ok" if (text or "").strip() else "empty"


def split_output(out: str) -> dict:
    """把腳本輸出切成 {'global': {sec: (text, rc)}, 'disks': {hdisk: {sec: (text, rc)}}, 'ents': {...}, 'end': bool}。"""
    res: dict = {"global": {}, "disks": {}, "ents": {}, "begin": False, "end": False}
    bucket = res["global"]
    sec: str | None = None
    buf: list[str] = []

    def flush(rc: int | None) -> None:
        nonlocal sec, buf
        if sec is not None:
            bucket[sec] = ("\n".join(buf).strip("\n"), rc)
        sec, buf = None, []

    for ln in (out or "").splitlines():
        s = ln.rstrip("\r")
        if s.startswith("@@BEGIN"):
            res["begin"] = True
            continue
        if s.startswith("@@END"):
            flush(None)
            res["end"] = True
            continue
        if s.startswith("@@DISK "):
            flush(None)
            bucket = res["disks"].setdefault(s[7:].strip(), {})
            continue
        if s.startswith("@@ENT "):
            flush(None)
            bucket = res["ents"].setdefault(s[6:].strip(), {})
            continue
        if s.startswith("@@SEC "):
            flush(None)
            name = s[6:].strip()
            if name in ("lsdev_adapter",):
                bucket = res["global"]
            sec = name
            continue
        if s.startswith("@@RC "):
            try:
                rc = int(s[5:].strip())
            except ValueError:
                rc = None
            flush(rc)
            continue
        if sec is not None:
            buf.append(s)
    flush(None)
    return res


def parse_lsdev(text: str) -> dict[str, dict]:
    """`lsdev -Cc disk|adapter` → {名稱: {state, location, description}}。"""
    out: dict[str, dict] = {}
    for ln in (text or "").splitlines():
        p = ln.split()
        if len(p) < 2 or p[1] not in ("Available", "Defined", "Stopped"):
            continue
        name, state = p[0], p[1]
        rest = p[2:]
        loc = None
        if rest and re.match(r"^\d\d(-[0-9A-Za-z]{1,2})*$", rest[0]):
            loc = rest.pop(0)
        out[name] = {"state": state, "location": loc, "description": " ".join(rest) or None}
    return out


def parse_lspath(text: str) -> list[dict]:
    """`lspath -F "name:parent:connection:path_status:status"` → 每條路徑一列。

    connection（FC）＝「目標 WWPN,LUN ID」；target_wwpn 依 norm_wwpn 正規化。
    alive＝status 是 Enabled 且 path_status 是 Available（或沒給）【依官方欄位定義推論】。
    """
    rows: list[dict] = []
    seen: set = set()
    for ln in (text or "").splitlines():
        p = ln.strip().split(":")
        if len(p) < 5 or not p[0].startswith("hdisk"):
            continue
        name, parent, conn_, pst, st = p[0], p[1], ":".join(p[2:-2]), p[-2], p[-1]
        if (name, parent, conn_) in seen:      # 同一條路徑重複印＝算一條（落庫的自然鍵也是這三個）
            continue
        seen.add((name, parent, conn_))
        wwpn = lun = None
        if "," in conn_:
            a, b = conn_.split(",", 1)
            wwpn, lun = norm_wwpn(a), (b.strip() or None)
        alive = st.strip().lower() == "enabled" and pst.strip().lower() in ("available", "")
        rows.append({"hdisk": name, "parent": parent or None, "connection": conn_ or None,
                     "target_wwpn": wwpn, "lun_id": lun if wwpn else None,
                     "path_status": pst or None, "status": st or None, "alive": 1 if alive else 0})
    return rows


def parse_lsmpio(text: str) -> dict:
    """`lsmpio -ql hdiskN` → {volume_serial, volume_name, vendor, product, capacity}。"""
    out: dict = {}
    keys = {"volume serial": "volume_serial", "volume name": "volume_name", "vendor id": "vendor",
            "product id": "product", "capacity": "capacity"}
    for ln in (text or "").splitlines():
        if ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        k = k.strip().lower()
        if k in keys and v.strip():
            out[keys[k]] = v.strip()
    return out


def parse_unique_id(text: str) -> str | None:
    """`lsattr -El hdiskN -a unique_id` → 第二欄的值。

    值是空的時候 lsattr 第二欄會變成說明第一個字（Unique…），所以要像識別碼才收：開頭至少 16 位十六進位（D#11）。"""
    for ln in (text or "").splitlines():
        p = ln.split()
        if len(p) >= 2 and p[0] == "unique_id":
            return p[1] if re.match(r"^[0-9A-Fa-f]{16}", p[1]) else None
    return None


def parse_lscfg_location(text: str, name: str) -> tuple[str | None, str | None]:
    """`lscfg -vl entN` 第一行：`entN  U....-P1-C2-T1  說明` → (位置碼, 說明)。虛擬／EtherChannel 可能沒有位置碼。"""
    for ln in (text or "").splitlines():
        p = ln.split()
        if p and p[0] == name:
            if len(p) >= 2 and p[1].startswith("U"):
                return p[1], " ".join(p[2:]) or None
            return None, " ".join(p[1:]) or None
    return None, None


def card_of(location: str | None) -> str | None:
    """實體卡＝位置碼去掉最後的 -Tn 埠號，SR-IOV 邏輯埠再多的 -Sn／-Ln 也一起去掉（D#6）：
    `U78D8.ND0.ABC1234-P0-C1-T2` → `…-P0-C1`；`…-P1-C2-T1-S1` → `…-P1-C2`。沒有 -Tn 就整段當卡。"""
    if not location:
        return None
    return re.sub(r"-T\d+(?:-[SL]\d+)*$", "", location.strip())


def parse_lsattr(text: str) -> dict[str, str]:
    """`lsattr -El X` → {屬性: 值}。"""
    out: dict[str, str] = {}
    for ln in (text or "").splitlines():
        p = ln.split()
        if len(p) >= 2 and re.match(r"^[A-Za-z_][\w]*$", p[0]):
            out[p[0]] = p[1]
    return out


def judge_etherchannel(members: list[str], locs: dict[str, str | None]) -> str:
    """EtherChannel 冗餘判定（【推論】：同一張實體卡＝卡壞全斷，所以兩埠同卡不算冗餘）。"""
    if len(members) < 2:
        return "單埠（無冗餘）"
    cards = [card_of(locs.get(m)) for m in members]
    if any(c is None for c in cards):
        return "無法判定（缺位置碼）"
    if any(re.search(r"-V\d+-", locs.get(m) or "") for m in members):
        return "虛擬網卡（冗餘看 VIOS）"
    return "假冗餘（同卡）" if len(set(cards)) == 1 else "跨卡"


# ═══ 組合結果 ═════════════════════════════════════════════════════

_STATE_TEXT = {"denied": "權限不足", "missing": "指令不存在", "failed": "執行失敗",
               "none": "未收到", "empty": "沒有輸出", "truncated": "輸出被截斷"}
#: lsattr 的 EtherChannel 屬性要像真的值才收（值空白時第二欄會吃到說明欄，D#11）
_ENT_RE = re.compile(r"^ent\d+$")
_EC_MODES = frozenset({"standard", "round_robin", "netif_backup", "8023ad"})


def build_result(out: str, no_begin_reason: str | None = None) -> dict:
    """把一次 SSH 的輸出變成 {hdisks, paths, nics, missing, state}。

    state：正常／只收到一半／沒收到。missing：{部分: 原因}，只收到一半時講缺哪一部分、影響哪幾項。
    no_begin_reason：呼叫端知道為什麼一行都沒收到（逾時、連不上）就照實帶進來，不可以一律寫成「腳本沒有開始執行」。
    """
    sp = split_output(out)
    missing: dict[str, str] = {}
    if not sp["begin"]:
        return {"hdisks": [], "paths": [], "nics": [], "disk_ok": False, "nic_ok": False,
                "state": "沒收到", "missing": {"全部": no_begin_reason or "腳本沒有開始執行（連線或 ksh 問題）"}}
    truncated = not sp["end"]
    if truncated:
        missing["完整性"] = "輸出沒有 @@END（中途斷線或逾時截斷）；本次不覆寫，明細維持上一次收到的"
    g = sp["global"]
    dtext, drc = g.get("lsdev_disk", ("", None))
    dstate = _sec_state(dtext, drc)
    disks_ls = parse_lsdev(dtext)
    disk_ok = dstate == "ok" and bool(disks_ls or sp["disks"])
    if not disk_ok:
        missing["磁碟清單"] = f"lsdev -Cc disk {_STATE_TEXT.get(dstate, dstate)}；影響：磁碟路徑整段"

    hdisks: list[dict] = []
    paths: list[dict] = []
    part_fail: dict[str, list[str]] = {"lspath": [], "lsmpio": [], "unique_id": []}
    part_why: dict[str, str] = {}
    for name in sorted(set(disks_ls) | set(sp["disks"]), key=_natkey):
        secs = sp["disks"].get(name, {})
        info = disks_ls.get(name, {})
        rec = {"hdisk": name, "state": info.get("state"), "description": info.get("description"),
               "unique_id": None, "volume_serial": None, "volume_name": None, "uid_key": None,
               "uid_source": None, "path_total": None, "path_alive": None, "missing": [],
               # 這顆這次每一段有沒有真的收到（store 逐段合併用：沒收到的段沿用那顆上次的值）
               "got": {"lspath": False, "lsmpio": False, "unique_id": False}}
        # lspath
        t, rc = secs.get("lspath", ("", None))
        st = _sec_state(t, rc)
        lspath_ok = st in ("ok", "empty")
        prow = parse_lspath(t) if lspath_ok else []
        rec["got"]["lspath"] = lspath_ok
        if lspath_ok:
            rec["path_total"] = len(prow)
            rec["path_alive"] = sum(p["alive"] for p in prow)
            paths += prow
        else:
            part_fail["lspath"].append(name)
            part_why.setdefault("lspath", _STATE_TEXT.get(st, st))
            rec["missing"].append(f"路徑（lspath {_STATE_TEXT.get(st, st)}）")
        # lsmpio
        t, rc = secs.get("lsmpio", ("", None))
        st = _sec_state(t, rc)
        rec["got"]["lsmpio"] = st == "ok"
        if st == "ok":
            mp = parse_lsmpio(t)
            rec["volume_serial"] = mp.get("volume_serial")
            rec["volume_name"] = mp.get("volume_name")
        elif not _is_local_disk(info, prow, lspath_ok):
            part_fail["lsmpio"].append(name)
            part_why.setdefault("lsmpio", _STATE_TEXT.get(st, st))
            rec["missing"].append(f"Volume Serial（lsmpio {_STATE_TEXT.get(st, st)}）")
        # unique_id
        t, rc = secs.get("unique_id", ("", None))
        st = _sec_state(t, rc)
        rec["got"]["unique_id"] = st == "ok"
        if st == "ok":
            rec["unique_id"] = parse_unique_id(t)
        elif not _is_local_disk(info, prow, lspath_ok):
            part_fail["unique_id"].append(name)
            part_why.setdefault("unique_id", _STATE_TEXT.get(st, st))
            rec["missing"].append(f"unique_id（lsattr {_STATE_TEXT.get(st, st)}）")
        k1 = uid_from_volume_serial(rec["volume_serial"])
        k2 = uid_from_unique_id(rec["unique_id"])
        rec["uid_key"] = k1 or k2
        rec["uid_source"] = "lsmpio Volume Serial" if k1 else ("unique_id" if k2 else None)
        if k1 and k2 and k1 != k2:
            rec["missing"].append(f"Volume Serial 與 unique_id 擷取值不一致（{k1}／{k2}）")
        rec["is_san"] = 0 if _is_local_disk(info, prow, lspath_ok) else 1
        rec["verdict"] = _disk_verdict(rec)
        hdisks.append(rec)
    impact = {"lspath": "路徑數／活著的路徑", "lsmpio": "Volume Serial（hdisk 對 LUN 的主要依據）",
              "unique_id": "unique_id（對應鍵的備援來源）"}
    for k, names in part_fail.items():
        if names:
            missing[k] = (f"{part_why[k]}：{len(names)} 顆（{', '.join(names[:5])}"
                          f"{'…' if len(names) > 5 else ''}）；影響：{impact[k]}")

    # 網卡
    atext, arc = g.get("lsdev_adapter", ("", None))
    astate = _sec_state(atext, arc)
    adapters = parse_lsdev(atext)
    ent_names = sorted({n for n in adapters if n.startswith("ent")} | set(sp["ents"]), key=_natkey)
    nic_ok = astate == "ok" and bool(ent_names)
    if not nic_ok:
        missing["網卡清單"] = f"lsdev -Cc adapter {_STATE_TEXT.get(astate, astate)}；影響：網卡位置整段"
    locs: dict[str, str | None] = {}
    descs: dict[str, str | None] = {}
    attrs: dict[str, dict] = {}
    nic_fail: list[str] = []
    attr_fail: list[str] = []
    attr_why: str | None = None
    for e in ent_names:
        secs = sp["ents"].get(e, {})
        # 先看 lsattr：認得出 EtherChannel 偽裝置，它的 lscfg 空輸出才不會被算成缺（D#10）
        t, rc = secs.get("lsattr", ("", None))
        ast = _sec_state(t, rc)
        attrs[e] = parse_lsattr(t) if ast == "ok" else {}
        if ast != "ok":
            attr_fail.append(e)
            attr_why = attr_why or _STATE_TEXT.get(ast, ast)
        is_ec = "adapter_names" in attrs[e] or "ETHERCHANNEL" in (adapters.get(e, {}).get("description") or "").upper()
        t, rc = secs.get("lscfg", ("", None))
        st = _sec_state(t, rc)
        loc, desc = parse_lscfg_location(t, e) if st == "ok" else (None, None)
        if st != "ok" and not (is_ec and st == "empty"):
            nic_fail.append(e)
        locs[e] = loc
        descs[e] = desc or adapters.get(e, {}).get("description")
    if nic_fail:
        missing["網卡位置碼"] = (f"lscfg 沒收到 {len(nic_fail)} 個（{', '.join(nic_fail[:5])}）；"
                            "影響：實體卡、假冗餘判定")
    if attr_fail:
        # lsattr 沒收到＝不知道誰是 EtherChannel；不可以默默變成「0 組假冗餘」（D#4）
        missing["網卡屬性"] = (f"lsattr {attr_why}：{len(attr_fail)} 個（{', '.join(attr_fail[:5])}"
                           f"{'…' if len(attr_fail) > 5 else ''}）；影響：EtherChannel 成員、假冗餘判定")
    # EtherChannel：lsattr 有 adapter_names 的就是 EtherChannel 偽裝置
    member_of: dict[str, str] = {}
    ec_info: dict[str, dict] = {}
    for e, a in attrs.items():
        if "adapter_names" not in a:
            continue
        mem = [m for m in a.get("adapter_names", "").split(",") if _ENT_RE.match(m)]
        bk = a.get("backup_adapter") or ""
        if _ENT_RE.match(bk):          # 空值時會吃到說明欄（Adapter…），不是 entN 就不算成員
            mem.append(bk)
        for m in mem:
            member_of[m] = e
        mode = a.get("mode") if a.get("mode") in _EC_MODES else None
        ec_info[e] = {"members": mem, "mode": mode, "verdict": judge_etherchannel(mem, locs)}
    nics: list[dict] = []
    for e in ent_names:
        ec = ec_info.get(e)
        loc = locs.get(e)
        kind = ("EtherChannel" if ec else
                "虛擬" if (loc and re.search(r"-V\d+-", loc)) or re.search(r"virtual", descs.get(e) or "", re.I)
                else "實體" if loc else None)
        own_ec = member_of.get(e)
        nics.append({"ent": e, "kind": kind, "description": descs.get(e), "location": loc,
                     "card": card_of(loc) if kind != "EtherChannel" else None,
                     "etherchannel": own_ec, "ec_mode": ec["mode"] if ec else (ec_info.get(own_ec, {}).get("mode") if own_ec else None),
                     "members": ",".join(ec["members"]) if ec else None,
                     "redundancy": ec["verdict"] if ec else (ec_info.get(own_ec, {}).get("verdict") if own_ec else None)})

    if truncated:
        # 截斷：殘缺清單不可以拿去覆寫舊資料，也不可以標正常（D#2）
        disk_ok = nic_ok = False
        state = "只收到一半"
    elif not disk_ok and not nic_ok:
        state = "沒收到"
    elif missing:
        state = "只收到一半"
    else:
        state = "正常"
    return {"hdisks": hdisks, "paths": paths, "nics": nics, "disk_ok": disk_ok, "nic_ok": nic_ok,
            "state": state, "missing": missing, "ended": sp["end"]}


def _natkey(name: str):
    m = re.match(r"^(\D*)(\d+)$", name or "")
    return (m.group(1), int(m.group(2))) if m else (name or "", -1)


def _is_local_disk(info: dict, prow: list[dict], lspath_ok: bool = True) -> bool:
    """本機碟（NVMe／SAS／SCSI 非 MPIO）：lspath 有收到、沒有任何 FC 或 vSCSI 路徑、說明裡也沒有 FC／MPIO／Virtual SCSI。

    - lspath 沒收到時不可以拿空路徑推斷成本機碟（D#7）——那會把缺漏壓掉。
    - VIOS 給的 vSCSI 碟（parent 是 vscsiN、說明 Virtual SCSI Disk Drive）也是要看路徑數的儲存碟（D#7）。"""
    if not lspath_ok:
        return False
    if any(p.get("target_wwpn") or (p.get("parent") or "").startswith("vscsi") for p in prow):
        return False
    d = (info.get("description") or "").upper()
    return not ("FC" in d or "MPIO" in d or "2145" in d or "FIBRE" in d or "VIRTUAL SCSI" in d)


def _disk_verdict(rec: dict) -> str:
    """畫面判定（路徑不足＝SAN 碟活著的路徑 < 2）。"""
    if rec["path_total"] is None:
        return "未收到"
    if not rec["is_san"]:
        return "本機碟"
    if (rec["path_alive"] or 0) == 0:
        return "全部路徑斷"
    if rec["path_alive"] < 2:
        return "路徑不足"
    return "正常"


# ═══ 收集＋落庫 ═══════════════════════════════════════════════════

SQL = [
    """CREATE TABLE IF NOT EXISTS aix_hdisk (
        id            INTEGER PRIMARY KEY,
        asset_serial  TEXT NOT NULL,
        hdisk         TEXT NOT NULL,
        state         TEXT,
        description   TEXT,
        is_san        INTEGER,
        unique_id     TEXT,
        volume_serial TEXT,
        volume_name   TEXT,
        uid_key       TEXT,
        uid_source    TEXT,
        path_total    INTEGER,
        path_alive    INTEGER,
        verdict       TEXT,
        missing       TEXT,
        collected_at  TEXT,
        UNIQUE(asset_serial, hdisk))""",
    "CREATE INDEX IF NOT EXISTS ix_aix_hdisk_uid ON aix_hdisk(uid_key)",
    """CREATE TABLE IF NOT EXISTS aix_hdisk_path (
        id            INTEGER PRIMARY KEY,
        asset_serial  TEXT NOT NULL,
        hdisk         TEXT NOT NULL,
        parent        TEXT,
        connection    TEXT,
        target_wwpn   TEXT,
        lun_id        TEXT,
        path_status   TEXT,
        status        TEXT,
        alive         INTEGER,
        collected_at  TEXT,
        UNIQUE(asset_serial, hdisk, parent, connection))""",
    "CREATE INDEX IF NOT EXISTS ix_aix_hdisk_path_wwpn ON aix_hdisk_path(target_wwpn)",
    """CREATE TABLE IF NOT EXISTS aix_nic_port (
        id            INTEGER PRIMARY KEY,
        asset_serial  TEXT NOT NULL,
        ent           TEXT NOT NULL,
        kind          TEXT,
        description   TEXT,
        location      TEXT,
        card          TEXT,
        etherchannel  TEXT,
        ec_mode       TEXT,
        members       TEXT,
        redundancy    TEXT,
        collected_at  TEXT,
        UNIQUE(asset_serial, ent))""",
    """CREATE TABLE IF NOT EXISTS aix_path_collect (
        asset_serial  TEXT PRIMARY KEY,
        state         TEXT,
        missing_json  TEXT,
        raw_text      TEXT,
        collected_at  TEXT)""",
]
TABLES = ("aix_hdisk", "aix_hdisk_path", "aix_nic_port", "aix_path_collect")
RAW_MAX = 200_000


def ensure_tables(conn: sqlite3.Connection) -> None:
    """只在 db.init_db 與寫入入口呼叫；讀取路徑不建表（表不在＝沒收過）。可重跑。"""
    for s in SQL:
        conn.execute(s)


#: 整台 hdisk／ent 迴圈是一次 SSH，hdisk 多的機器跑一兩分鐘很正常；共用 runner 預設總時限只有 timeout+10（約 20 秒）
#: 會被切掉（2026-12-11 審查第 4 點）。**只在這一次呼叫**把 runner.run_timeout 調長，呼叫完還原，不動其他收集的時限。
AIX_PATHS_RUN_TIMEOUT = 180
_NO_ATTR = object()


def _runner_failure(runner) -> str | None:
    """runner 最近一次呼叫的失敗原因（manage_state.SSHRunner.last：rc／err）。逾時、連不上照實講；沒有資訊回 None。"""
    last = getattr(runner, "last", None)
    if not isinstance(last, dict):
        return None
    rc, err = last.get("rc"), (last.get("err") or "").strip()
    if rc == 0:
        return None
    if err.startswith("逾時"):
        return f"逾時：{err}；本次不覆寫，明細維持上一次收到的"
    if rc in (255, None):
        return f"連不上：{err[:200] or f'ssh 離開碼 {rc}'}；本次不覆寫，明細維持上一次收到的"
    return f"腳本沒有開始執行（離開碼 {rc}{('：' + err[:200]) if err else ''}）"


def collect(runner, host: str) -> dict:
    """**一次** runner 呼叫（一次 SSH）收完整台。runner(host, cmd) -> str。

    runner 有 run_timeout 屬性（manage_state.SSHRunner）就暫時調成 AIX_PATHS_RUN_TIMEOUT，finally 還原。
    一行都沒收到時，原因看 runner.last（逾時／連不上照實講）；逾時或連不上算「失敗」，不算「沒收到」。"""
    old = getattr(runner, "run_timeout", _NO_ATTR)
    if old is not _NO_ATTR:
        runner.run_timeout = max(old or 0, AIX_PATHS_RUN_TIMEOUT)
    try:
        out = runner(host, build_command())
    finally:
        if old is not _NO_ATTR:
            runner.run_timeout = old
    why = _runner_failure(runner) if not (out or "").strip() else None
    res = build_result(out or "", no_begin_reason=why)
    if why and not split_output(out or "")["begin"] and not why.startswith("腳本沒有開始執行"):
        res["state"] = "失敗"
    res["raw"] = (out or "")[:RAW_MAX]
    return res


def _merge_old(conn: sqlite3.Connection, asset_serial: str, hdisks: list[dict]) -> set[str]:
    """逐顆逐段合併（2026-12-11 審查第 5 點）：某顆這次 lspath／lsmpio／unique_id 沒收到（權限不足、失敗、被截），
    就沿用**那顆**上次的值（路徑數與路徑明細、Volume Serial、unique_id），不洗掉 G5 對接鍵；從沒收過維持 None（不知道）。
    回傳「路徑沿用上次」的 hdisk 名單（這幾顆的 aix_hdisk_path 舊列保留不刪）。"""
    old = {r["hdisk"]: dict(r) for r in conn.execute("SELECT * FROM aix_hdisk WHERE asset_serial = ?", (asset_serial,))}
    keep_paths: set[str] = set()
    for h in hdisks:
        o = old.get(h["hdisk"])
        got = h.get("got") or {"lspath": True, "lsmpio": True, "unique_id": True}
        if not o:
            continue
        carried = []
        if not got.get("lspath") and o.get("path_total") is not None:
            h["path_total"], h["path_alive"] = o["path_total"], o["path_alive"]
            h["is_san"] = o.get("is_san") if o.get("is_san") is not None else h.get("is_san")
            keep_paths.add(h["hdisk"])
            carried.append("路徑")
        if not got.get("lsmpio") and (o.get("volume_serial") or o.get("volume_name")):
            h["volume_serial"], h["volume_name"] = o.get("volume_serial"), o.get("volume_name")
            carried.append("Volume Serial")
        if not got.get("unique_id") and o.get("unique_id"):
            h["unique_id"] = o["unique_id"]
            carried.append("unique_id")
        if carried:
            k1 = uid_from_volume_serial(h.get("volume_serial"))
            k2 = uid_from_unique_id(h.get("unique_id"))
            h["uid_key"] = k1 or k2
            h["uid_source"] = "lsmpio Volume Serial" if k1 else ("unique_id" if k2 else None)
            h["verdict"] = _disk_verdict(h)
            h["missing"] = list(h.get("missing") or []) + [f"{'、'.join(carried)}沿用上次（{o.get('collected_at') or '時間不明'}）"]
    return keep_paths


def store(conn: sqlite3.Connection, asset_serial: str, res: dict) -> dict:
    """落庫。收到的部分整份替換（這台舊的那部分先清掉再寫，避免拔掉的 hdisk 留著）；
    沒收到的部分（disk_ok／nic_ok 為假）保留上一次的，不清掉。收集時間每筆都帶。
    磁碟清單有收到、但某顆某段（lspath／lsmpio／unique_id）沒收到：那顆那段沿用上次（_merge_old），
    lspath 沒收到的那幾顆 aix_hdisk_path 舊列不刪——lspath 全部被拒也不會把路徑整台洗掉。"""
    ensure_tables(conn)
    now = conn.execute("SELECT datetime('now','localtime')").fetchone()[0]
    n_d = n_p = n_n = 0
    with conn:
        if res.get("disk_ok"):
            keep_paths = _merge_old(conn, asset_serial, res.get("hdisks", []))
            if keep_paths:
                conn.execute(f"DELETE FROM aix_hdisk_path WHERE asset_serial = ? AND hdisk NOT IN "
                             f"({','.join('?' * len(keep_paths))})", (asset_serial, *sorted(keep_paths)))
            else:
                conn.execute("DELETE FROM aix_hdisk_path WHERE asset_serial = ?", (asset_serial,))
            conn.execute("DELETE FROM aix_hdisk WHERE asset_serial = ?", (asset_serial,))
            for h in res.get("hdisks", []):
                conn.execute(
                    "INSERT INTO aix_hdisk (asset_serial, hdisk, state, description, is_san, unique_id, volume_serial, "
                    "volume_name, uid_key, uid_source, path_total, path_alive, verdict, missing, collected_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (asset_serial, h["hdisk"], h.get("state"), h.get("description"), h.get("is_san"),
                     h.get("unique_id"), h.get("volume_serial"), h.get("volume_name"), h.get("uid_key"),
                     h.get("uid_source"), h.get("path_total"), h.get("path_alive"), h.get("verdict"),
                     "；".join(h.get("missing") or []) or None, now))
                n_d += 1
            for p in res.get("paths", []):
                if p["hdisk"] in keep_paths:
                    continue                       # 這顆 lspath 沒收到：舊路徑留著（build_result 也不會給它路徑）
                conn.execute(
                    "INSERT OR REPLACE INTO aix_hdisk_path (asset_serial, hdisk, parent, connection, target_wwpn, lun_id, "
                    "path_status, status, alive, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (asset_serial, p["hdisk"], p.get("parent"), p.get("connection"), p.get("target_wwpn"),
                     p.get("lun_id"), p.get("path_status"), p.get("status"), p.get("alive"), now))
                n_p += 1
        if res.get("nic_ok"):
            conn.execute("DELETE FROM aix_nic_port WHERE asset_serial = ?", (asset_serial,))
            for n in res.get("nics", []):
                conn.execute(
                    "INSERT INTO aix_nic_port (asset_serial, ent, kind, description, location, card, etherchannel, "
                    "ec_mode, members, redundancy, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (asset_serial, n["ent"], n.get("kind"), n.get("description"), n.get("location"), n.get("card"),
                     n.get("etherchannel"), n.get("ec_mode"), n.get("members"), n.get("redundancy"), now))
                n_n += 1
        conn.execute(
            "INSERT INTO aix_path_collect (asset_serial, state, missing_json, raw_text, collected_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(asset_serial) DO UPDATE SET state=excluded.state, missing_json=excluded.missing_json, "
            "raw_text=excluded.raw_text, collected_at=excluded.collected_at",
            (asset_serial, res.get("state"), json.dumps(res.get("missing") or {}, ensure_ascii=False),
             res.get("raw"), now))
    return {"hdisks": n_d, "paths": n_p, "nics": n_n, "state": res.get("state")}


def record_failure(conn: sqlite3.Connection, asset_serial: str, reason: str) -> None:
    """這次收集整個失敗（例外、斷線）：狀態寫「失敗」＋原因進庫，明細保留上一次的（D#9：不寫庫的話重整頁面就看不到失敗）。"""
    ensure_tables(conn)
    with conn:
        conn.execute(
            "INSERT INTO aix_path_collect (asset_serial, state, missing_json, collected_at) "
            "VALUES (?, '失敗', ?, datetime('now','localtime')) "
            "ON CONFLICT(asset_serial) DO UPDATE SET state=excluded.state, missing_json=excluded.missing_json, "
            "collected_at=excluded.collected_at",
            (asset_serial, json.dumps({"全部": reason[:300]}, ensure_ascii=False)))


def collect_and_store(conn: sqlite3.Connection, runner, host: str, asset_serial: str) -> dict:
    res = collect(runner, host)
    out = store(conn, asset_serial, res)
    out["missing"] = res.get("missing") or {}
    return out


# ═══ 讀取（主機履歷用；表不在＝沒收過，不建表）══════════════════════

def read(conn: sqlite3.Connection, serials: list[str]) -> dict | None:
    """回 {state, missing, collected_at, hdisks, paths, nics}；從沒收過回 None。"""
    if not serials:
        return None
    q = ",".join("?" * len(serials))
    try:
        st = conn.execute(f"SELECT * FROM aix_path_collect WHERE asset_serial IN ({q}) "
                          "ORDER BY collected_at DESC LIMIT 1", serials).fetchone()
        if st is None:
            return None
        serial = st["asset_serial"]
        hd = [dict(r) for r in conn.execute("SELECT * FROM aix_hdisk WHERE asset_serial = ?", (serial,))]
        pa = [dict(r) for r in conn.execute("SELECT * FROM aix_hdisk_path WHERE asset_serial = ?", (serial,))]
        ni = [dict(r) for r in conn.execute("SELECT * FROM aix_nic_port WHERE asset_serial = ?", (serial,))]
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise          # 鎖住、欄位缺、資料庫壞：照實拋出，不可以誤報成「尚未收集」（D#12）
        return None    # 表不在＝從沒收過（讀取路徑不建表）；畫面顯示「尚未收集」
    try:
        missing = json.loads(st["missing_json"] or "{}")
    except (TypeError, ValueError):
        missing = {}
    hd.sort(key=lambda r: _natkey(r["hdisk"]))
    ni.sort(key=lambda r: _natkey(r["ent"]))
    return {"state": st["state"], "missing": missing, "collected_at": st["collected_at"],
            "hdisks": hd, "paths": pa, "nics": ni}


def path_count_mismatches(conn: sqlite3.Connection) -> list[str]:
    """不變式（verify_numbers 用）：每顆 hdisk 的 path_total／path_alive ＝ aix_hdisk_path 逐列重算（加總＝下鑽），
    且 alive ≤ total。表不在回空清單。"""
    try:
        rows = conn.execute(
            "SELECT h.asset_serial, h.hdisk, h.path_total, h.path_alive, "
            "(SELECT count(*) FROM aix_hdisk_path p WHERE p.asset_serial=h.asset_serial AND p.hdisk=h.hdisk) AS n, "
            "(SELECT count(*) FROM aix_hdisk_path p WHERE p.asset_serial=h.asset_serial AND p.hdisk=h.hdisk "
            " AND p.alive=1) AS a FROM aix_hdisk h WHERE h.path_total IS NOT NULL").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise          # 其他資料庫錯誤照實拋出，不可以讓核對誤判通過（D#12）
        return []      # 表不在＝從沒收過，0 顆沒有不一致可言（建表只在啟動／寫入時做）
    bad = []
    for r in rows:
        if r["path_total"] != r["n"] or r["path_alive"] != r["a"] or r["path_alive"] > r["path_total"]:
            bad.append(f"{r['asset_serial']}/{r['hdisk']} 表上 {r['path_alive']}/{r['path_total']}，逐列 {r['a']}/{r['n']}")
    return bad
