"""新機上線按 A 的工具包（第二批，2026-12-10）：選單腳本、主程式、設定檔（正式／測試）、選用 EDR／防毒安裝檔。

設計依據 AI/設計_新機上線按A_第二批_2026-12-10.md 第一、二節（Antigravity 檢核 12 點）：
  · 檔案存在資料庫外的檔案區（資料庫旁的 golive_toolkit/，資料夾 700、檔案 600）；資料庫只記路徑、檢查碼、誰、何時。
  · 設定檔（含 root 密碼、SNMP community、EDR 金鑰）與 EDR／防毒檔加密存放（跟收集憑證同一把金鑰，金鑰檔與資料庫分開）。
    加密分段（每段 1 MB 一個 Fernet token），大檔上傳與驗證都串流，不整包進記憶體。
  · 設定檔上傳時嚴格白名單：只允許 NAME="..."／NAME='...'／NAME=( 引號字串… )、註解、空行；
    其餘（$(、反引號、${、未加引號的值、分號、&&、||、任何指令）一律拒收並講第幾行——不回顯那一行的內容（可能是密碼）。
  · 雙人控管：上傳的人不能啟用。腳本與安裝檔啟用要親手輸入發布方 SHA256；設定檔啟用要看過差異（秘密欄位只標變了沒變）。
  · 每次按 A 送出前、執行器放檔前，再驗一次磁碟上的檢查碼，不符就不跑。
秘密值不進資料庫、不進紀錄、不回給畫面（畫面只看得到「有／變了／沒變」）。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import secrets as _secrets
import stat
from pathlib import Path

import credential_store
import db

KEY_PATH = credential_store.KEY_PATH_DEFAULT          # 測試會換成暫存路徑

MB = 1024 * 1024
CHUNK = 1 * MB                                         # 加密分段大小（也是串流讀寫的單位）
MAGIC = b"GLTK1\n"

# kind → 規格。remote＝放到主機 /root/golive/ 時的檔名（None＝沿用上傳檔名；選單會找同資料夾版號最大的主程式，所以腳本保留原名）
# 旗標：published＝檔名一定要在發布方規格表上、內容雜湊相符才准啟用；attach_tmp＝放到主機、跑完就刪（含秘密或大檔）；
# env＝分正式／測試兩槽，依主機環境挑（判不出用正式）；magic＝上傳時檢查檔頭。
_GZ, _RPM, _SH = b"\x1f\x8b", b"\xed\xab\xee\xdb", b"#!"
KINDS = {
    "menu": {"label": "選單腳本", "max": 4 * MB, "encrypt": False, "need_sha": True, "conf": False, "published": True,
             "name_re": re.compile(r"^LINUX_init_menu_v\d{1,3}(?:\.\d{1,4}){0,3}\.sh$"), "remote": None, "mode": "700",
             "magic": _SH},
    "main": {"label": "主程式腳本", "max": 8 * MB, "encrypt": False, "need_sha": True, "conf": False, "published": True,
             "name_re": re.compile(r"^golive_check_linux_v\d{1,3}(?:\.\d{1,4}){0,3}\.sh$"), "remote": None, "mode": "700",
             "magic": _SH},
    "conf_prod": {"label": "設定檔（正式）", "max": 256 * 1024, "encrypt": True, "need_sha": False, "conf": True,
                  "name_re": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"), "remote": "golive_site.conf", "mode": "600"},
    "conf_test": {"label": "設定檔（測試）", "max": 256 * 1024, "encrypt": True, "need_sha": False, "conf": True,
                  "name_re": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"), "remote": "golive_site.conf", "mode": "600"},
    "edr": {"label": "EDR 安裝檔", "max": 300 * MB, "encrypt": True, "need_sha": True, "conf": False,
            "name_re": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$"), "remote": "edr_install.sh", "mode": "600",
            "attach_tmp": True},
    # 防毒 rpm：EL8／EL9／EL10 各一支（NB 留言 BTUHY 第 2 節第 6 項：選單只挑跟本機 EL 版本相符的那支）。
    # 檔名只能有一個 elN 標記、必須是 x86_64 的 .rpm（檢核三輪 7），上傳時驗 RPM 檔頭。
    **{f"av_el{n}": {"label": f"防毒 rpm（EL{n}）", "max": 300 * MB, "encrypt": True, "need_sha": True, "conf": False,
                     "name_re": re.compile(rf"^Agent-PGPCore-(?:(?!el\d)[A-Za-z0-9._-]){{1,100}}\.el{n}\.x86_64\.rpm$"),
                     "remote": None, "mode": "600", "el": n, "attach_tmp": True, "magic": _RPM} for n in (8, 9, 10)},
    # 附加檔（NB 留言 BTUHY：v1.6.25 會自己從程式資料夾把 fcb*.tgz、register_satellite*.tgz 複製到 /opt；WEBIT 只放 /root/golive，
    # 跑完把這次新出現在 /opt、雜湊等於我們送的那幾個刪掉）。
    # 建 VG 腳本不含秘密、跟選單一樣留在主機（不加密、要在規格表上）；FCB／Satellite 一律加密、分正式／測試槽、跑完就刪。
    "vgcreate": {"label": "附加：選單附帶腳本（建 VG）", "max": 4 * MB, "encrypt": False, "need_sha": True, "conf": False,
                 "published": True, "name_re": re.compile(r"^LINUX_init_vgcreate_v\d{1,3}(?:\.\d{1,4}){0,3}\.sh$"),
                 "remote": None, "mode": "700", "attach": True, "magic": _SH},
    **{f"fcb_{e}": {"label": f"附加：FCB 套件（{lbl}）", "max": 100 * MB, "encrypt": True, "need_sha": True, "conf": False,
                    "name_re": re.compile(r"^fcb[A-Za-z0-9_-]{0,80}\.tgz$"), "remote": None, "mode": "600", "attach": True,
                    "attach_tmp": True, "env": e, "magic": _GZ, "opt_copy": "fcb*.tgz"}
       for e, lbl in (("prod", "正式"), ("test", "測試"))},
    **{f"satellite_{e}": {"label": f"附加：Satellite 註冊包（{lbl}）", "max": 100 * MB, "encrypt": True, "need_sha": True,
                          "conf": False, "name_re": re.compile(r"^register_satellite[A-Za-z0-9_-]{0,80}\.tgz$"), "remote": None,
                          "mode": "600", "attach": True, "attach_tmp": True, "env": e, "magic": _GZ,
                          "opt_copy": "register_satellite*.tgz"}
       for e, lbl in (("prod", "正式"), ("test", "測試"))},
}
AV_KINDS = tuple(k for k in KINDS if k.startswith("av_el"))
ATTACH_KINDS = tuple(k for k, v in KINDS.items() if v.get("attach"))
REQUIRED = ("menu", "main", "conf_prod", "conf_test")   # 正式執行器要這四樣都已啟用才能選


def kinds_for_env(test_env: bool) -> list[str]:
    """這台要用的附加檔槽：不分環境的全拿；分環境的只拿相符那一槽（測試機不會拿到正式的 Satellite 金鑰）。"""
    want = "test" if test_env else "prod"
    return [k for k in ATTACH_KINDS if KINDS[k].get("env") in (None, want)]


# 發布方規格表（NB 留言 BTUHY，2026-12-10 公開庫現查）。選單／主程式／建 VG 腳本：檔名一定要在表上、內容雜湊相符才准啟用
# （檢核三輪 1：不在表上一律拒，免得微調檔名繞過）。工具出新版 → 更新這張表，隨 WEBIT 版本發布。
PUBLISHED_SHA256 = {
    "golive_check_linux_v1.6.25.sh": "1ecb9529faaf0a6b843e873b223414dd5ec01e0a4a08574749531c4c246b4f99",
    "LINUX_init_menu_v1.4.9.sh": "fa0c0d4576298f0783a8c215daf597d7e31f0f47c1b3be7dde0e24258d2d436b",
    "LINUX_init_vgcreate_v1.1.sh": "b118fe2bbdcf3db9b975c5fd497c28767f86028e3db9a708e6bc4140409a5b9a",
}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class ToolkitDenied(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ConfError(ToolkitDenied):
    def __init__(self, line: int, why: str):
        super().__init__("conf_invalid", f"設定檔第 {line} 行：{why}" if line else f"設定檔：{why}")
        self.line = line


# ================================================================== 資料表與路徑
def ensure(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS golive_toolkit_file (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, filename TEXT NOT NULL,
        sha256 TEXT NOT NULL, size INTEGER NOT NULL, stored TEXT, encrypted INTEGER NOT NULL DEFAULT 0,
        fields_json TEXT, status TEXT NOT NULL,
        uploaded_by TEXT NOT NULL, uploaded_at TEXT NOT NULL,
        activated_by TEXT, activated_at TEXT, retired_at TEXT, discarded_by TEXT, discarded_at TEXT)""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_golive_toolkit_active ON golive_toolkit_file (kind) "
                 "WHERE status = 'active'")
    if conn.execute("SELECT 1 FROM golive_toolkit_file WHERE kind NOT IN (%s) LIMIT 1"
                    % ",".join("?" * len(KINDS)), tuple(KINDS)).fetchone():
        _migrate_kinds(conn)


def _migrate_kinds(conn) -> None:
    """舊種類遷移（檢核三輪 5）：2.098.1 以前的 'av' 依檔名 elN 改成 av_elN；認不出的、或已改名分槽的舊種類（fcb、satellite）
    一律標 retired（待啟用的標 discarded）、刪掉密文檔、留稽核——不猜它該是正式還是測試。"""
    rows = [dict(r) for r in conn.execute("SELECT * FROM golive_toolkit_file WHERE kind NOT IN (%s)"
                                          % ",".join("?" * len(KINDS)), tuple(KINDS))]
    n = _ts()
    drops = []
    for r in rows:
        m = re.findall(r"(?<![A-Za-z0-9])el(\d{1,2})(?![0-9])", r["filename"]) if r["kind"] == "av" else []
        new = f"av_el{m[0]}" if len(m) == 1 and f"av_el{m[0]}" in KINDS else None
        if new and not (r["status"] == "active" and _active_row(conn, new)):
            conn.execute("UPDATE golive_toolkit_file SET kind = ? WHERE id = ?", (new, r["id"]))
            _audit(conn, None, "toolkit_migrate", {"id": r["id"], "from": r["kind"], "to": new})
            continue
        st = "discarded" if r["status"] == "pending" else "retired"
        conn.execute("UPDATE golive_toolkit_file SET status = ?, stored = NULL, retired_at = COALESCE(retired_at, ?), "
                     "discarded_at = CASE WHEN ? = 'discarded' THEN ? ELSE discarded_at END WHERE id = ?",
                     (st, n, st, n, r["id"]))
        _audit(conn, None, "toolkit_migrate", {"id": r["id"], "from": r["kind"], "to": None, "status": st,
                                               "sha256_prefix": (r["sha256"] or "")[:12], "file_removed": bool(r.get("stored"))})
        if r.get("encrypted") or r["kind"] in ("fcb", "satellite", "av"):
            drops.append(_path_of(r.get("stored")))
    conn.commit()
    for p in drops:
        try:
            p.unlink() if p is not None else None
        except OSError:
            pass  # 已經不在：資料庫已不指向它


def toolkit_root() -> Path:
    return db.get_db_path().parent / "golive_toolkit"


def _ensure_dir() -> Path:
    root = toolkit_root()
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, stat.S_IRWXU)                     # 700（Windows 上沒有效果，正式機是 Linux）
    except OSError:
        pass  # 改不了權限只影響開發機；正式機服務帳號自己建的資料夾一定改得了
    return root


def _path_of(stored: str | None) -> Path | None:
    """資料庫只存檔名（不是路徑）；這裡組回實際位置，並擋掉任何想跳出檔案區的值。"""
    if not stored or not re.fullmatch(r"[0-9]{6}_[a-z0-9_]{2,16}\.bin", stored):
        return None
    return toolkit_root() / stored


def _ts(now: _dt.datetime | None = None) -> str:
    return (now or _dt.datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def _audit(conn, actor, action, detail, now=None) -> None:
    import golive_run
    golive_run.ensure(conn)
    golive_run.audit(conn, actor, None, action, detail, now)


# ================================================================== 設定檔白名單
_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_DQ = r'"[^"$`\\\x00-\x08\x0a-\x1f\x7f]*"'              # 雙引號：不可有 $、反引號、反斜線（擋 $(、${、$VAR、跳脫）
# 單引號：bash 本身不展開，但工具若把值再交給 eval／未加引號的指令就會變成指令（檢核 13）→ 照設計一樣擋 $(、${、反引號；
# 單獨的 $（密碼常見）放行。
_SQ = r"'(?:[^'$`\x00-\x08\x0a-\x1f\x7f]|\$(?![({]))*'"
_TAIL = r"(?:[ \t]+#[^\x00-\x08\x0a-\x1f\x7f]*)?[ \t]*"
_RE_SCALAR = re.compile(rf"^[ \t]*({_NAME})=({_DQ}|{_SQ}){_TAIL}$")
_RE_ARR_OPEN = re.compile(rf"^[ \t]*({_NAME})=\((.*)$")
_RE_COMMENT = re.compile(r"^[ \t]*(#.*)?$")
_RE_STR = re.compile(rf"{_DQ}|{_SQ}")
# 被 source 的設定檔改了這些變數，會改變工具後面跑的指令（PATH 換成別的資料夾＝執行別的程式）→ 一律不准
_DANGER_NAMES = {"PATH", "IFS", "ENV", "BASH_ENV", "CDPATH", "GLOBIGNORE", "PS1", "PS2", "PS3", "PS4", "PROMPT_COMMAND",
                 "SHELLOPTS", "BASHOPTS", "HOME", "SHELL", "TMPDIR", "PYTHONPATH", "PYTHONSTARTUP", "PERL5LIB",
                 "PERL5OPT", "PERLLIB", "RUBYOPT", "RUBYLIB", "NODE_OPTIONS", "EDITOR", "VISUAL", "PAGER", "UID", "EUID",
                 "OPTIND", "OPTARG", "HISTFILE", "MAIL", "MAILPATH", "TERM", "LANG", "LC_ALL", "SUDO_ASKPASS"}
_DANGER_PREFIX = ("LD_", "BASH_", "DYLD_", "BASH_FUNC")
_SECRET_WORDS = ("PASS", "PASSWORD", "PASSWD", "PWD", "COMMUNITY", "SECRET", "KEY", "TOKEN", "CRED")


def is_secret(name: str) -> bool:
    """名稱看起來是秘密的欄位（畫面一律遮罩）。寧可多遮：ROOT 開頭的密碼類、結尾 _PW 的也算。"""
    n = name.upper()
    if any(w in n for w in _SECRET_WORDS):
        return True
    return n.endswith("_PW") or "_PW_" in n or (n.startswith("ROOT") and "PW" in n)


def _unquote(tok: str) -> str:
    return tok[1:-1]


def _danger(name: str) -> bool:
    n = name.upper()
    return n in _DANGER_NAMES or n.startswith(_DANGER_PREFIX)


def parse_conf(data: bytes) -> list[dict]:
    """驗證並解析設定檔。回 [{name, value（字串或字串清單）, array, secret, line}]；不合規丟 ConfError（只講行號與原因）。"""
    if not data:
        raise ConfError(0, "是空的")
    if data.startswith(b"\xef\xbb\xbf"):
        raise ConfError(1, "開頭有 BOM（請存成不帶 BOM 的 UTF-8）")
    if b"\r" in data:
        line = data[:data.index(b"\r")].count(b"\n") + 1
        raise ConfError(line, "有 Windows 換行（CRLF），請轉成 LF 再上傳")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfError(data[:exc.start].count(b"\n") + 1, "不是 UTF-8 文字") from None
    fields: list[dict] = []
    seen: set[str] = set()
    lines = text.split("\n")
    i = 0

    def _add(name, value, array, ln):
        if _danger(name):
            raise ConfError(ln, f"不可以設定 {name}（會改變工具執行的指令環境）")
        if name in seen:
            raise ConfError(ln, f"{name} 重複出現")
        seen.add(name)
        fields.append({"name": name, "value": value, "array": array, "secret": is_secret(name), "line": ln})

    while i < len(lines):
        ln = i + 1
        line = lines[i]
        if any((ord(c) < 32 and c != "\t") or ord(c) == 0x7f for c in line):
            raise ConfError(ln, "有控制字元")
        if _RE_COMMENT.match(line):
            i += 1
            continue
        m = _RE_SCALAR.match(line)
        if m:
            _add(m.group(1), _unquote(m.group(2)), False, ln)
            i += 1
            continue
        m = _RE_ARR_OPEN.match(line)
        if not m:
            raise ConfError(ln, "只接受 NAME=\"值\"、NAME='值'、NAME=( \"值\" … ) 這三種寫法、註解或空行"
                                "（值一定要加引號；不可有指令、$(、反引號、${、分號、&&、||）")
        name, rest, start, items, closed = m.group(1), m.group(2), ln, [], False
        while True:
            pos = 0
            while pos < len(rest):
                ch = rest[pos]
                if ch in " \t":
                    pos += 1
                    continue
                if ch == "#" and (pos == 0 or rest[pos - 1] in " \t"):
                    break                                   # 這一行剩下的是註解
                if ch == ")":
                    tail = rest[pos + 1:]
                    if not re.fullmatch(_TAIL, tail):
                        raise ConfError(i + 1, f"{name} 的 ) 後面只能接註解")
                    closed = True
                    break
                sm = _RE_STR.match(rest, pos)
                if not sm:
                    raise ConfError(i + 1, f"{name}（陣列）裡每個值都要加引號，且不可有 $、反引號、反斜線")
                end = sm.end()
                if end < len(rest) and rest[end] not in " \t)":
                    raise ConfError(i + 1, f"{name}（陣列）的值之間要用空白隔開")
                items.append(_unquote(sm.group(0)))
                pos = end
            if closed:
                break
            i += 1
            if i >= len(lines):
                raise ConfError(start, f"{name}=( 沒有收尾的 )")
            rest = lines[i]
            if any((ord(c) < 32 and c != "\t") or ord(c) == 0x7f for c in rest):
                raise ConfError(i + 1, "有控制字元")
        _add(name, items, True, start)
        i += 1
    if not fields:
        raise ConfError(0, "沒有任何設定值")
    return fields


def _fields_meta(fields: list[dict]) -> list[dict]:
    """存進資料庫的只有名稱、是不是秘密、是不是陣列——值不進資料庫。"""
    return [{"name": f["name"], "secret": f["secret"], "array": f["array"]} for f in fields]


def secret_values(fields: list[dict]) -> list[str]:
    """執行時拿來遮罩輸出用（秘密欄位的值，長度 ≥ 3 才遮，免得把常見字元全遮掉）。"""
    out = []
    for f in fields:
        if not f["secret"]:
            continue
        for v in (f["value"] if f["array"] else [f["value"]]):
            if v and len(v) >= 3:
                out.append(v)
    return sorted(set(out), key=len, reverse=True)


# ================================================================== 加密存放（分段 Fernet）
def _fernet():
    return credential_store._fernet(KEY_PATH)  # noqa: SLF001 —— 同一把金鑰、同一份金鑰檔規則（600、不在資料庫）


def _limit_text(limit: int) -> str:
    return f"{limit // MB} MB" if limit >= MB else f"{limit // 1024} KB"


def iter_plain(path: Path, encrypted: bool):
    """逐段讀出明文（加密檔逐段解密）。檔案壞掉或被換過會丟例外（Fernet 每段都有驗證碼）。"""
    with open(path, "rb") as f:
        if not encrypted:
            while True:
                b = f.read(CHUNK)
                if not b:
                    return
                yield b
        if f.read(len(MAGIC)) != MAGIC:
            raise ValueError("加密檔格式不對")
        fer = _fernet()
        while True:
            head = f.read(4)
            if not head:
                return
            if len(head) != 4:
                raise ValueError("加密檔被截斷")
            n = int.from_bytes(head, "big")
            if n <= 0 or n > CHUNK * 2:
                raise ValueError("加密檔格式不對")
            tok = f.read(n)
            if len(tok) != n:
                raise ValueError("加密檔被截斷")
            yield fer.decrypt(tok)


def entry_ok(entry: dict) -> bool:
    """磁碟上的檔案現在的明文檢查碼跟登記的一樣嗎（讀不到、解不開、不一樣都回 False）。"""
    p = Path(entry["path"]) if entry.get("path") else None
    if p is None or not p.is_file():
        return False
    h = hashlib.sha256()
    n = 0
    try:
        for b in iter_plain(p, bool(entry.get("encrypted"))):
            h.update(b)
            n += len(b)
    except Exception:  # noqa: BLE001 —— 解不開、被截斷、讀不到＝不符（保守，不跑）
        return False
    return h.hexdigest() == entry.get("sha256") and n == int(entry.get("size") or -1)


def read_plain(entry: dict, limit: int = 256 * 1024) -> bytes:
    """小檔（設定檔）整份讀成明文並核對檢查碼；不符丟 ToolkitDenied。"""
    p = Path(entry["path"]) if entry.get("path") else None
    if p is None or not p.is_file():
        raise ToolkitDenied("checksum", "工具包檔案不見了")
    buf = bytearray()
    try:
        for b in iter_plain(p, bool(entry.get("encrypted"))):
            buf += b
            if len(buf) > limit:
                raise ToolkitDenied("checksum", "工具包檔案比登記的大")
    except ToolkitDenied:
        raise
    except Exception:  # noqa: BLE001
        raise ToolkitDenied("checksum", "工具包檔案解不開（被換過或金鑰不對）") from None
    if hashlib.sha256(bytes(buf)).hexdigest() != entry.get("sha256"):
        raise ToolkitDenied("checksum", "工具包檔案的檢查碼跟登記的不一樣")
    return bytes(buf)


# ================================================================== 上傳／啟用／作廢
def _row(conn, file_id: int) -> dict:
    r = conn.execute("SELECT * FROM golive_toolkit_file WHERE id = ?", (file_id,)).fetchone()
    if r is None:
        raise ToolkitDenied("not_found", "找不到這個檔案")
    return dict(r)


def _entry(row: dict) -> dict:
    p = _path_of(row.get("stored"))
    return {"id": row["id"], "kind": row["kind"], "filename": row["filename"], "sha256": row["sha256"],
            "size": row["size"], "encrypted": bool(row["encrypted"]), "path": str(p) if p else None}


def _check_name(kind: str, filename: str) -> tuple[dict, str]:
    spec = KINDS.get(kind)
    if spec is None:
        raise ToolkitDenied("bad_kind", "不認得的檔案種類")
    name = str(filename or "").replace("\\", "/").split("/")[-1].strip()
    if not spec["name_re"].match(name):
        hint = {"menu": "LINUX_init_menu_v<版號>.sh", "main": "golive_check_linux_v<版號>.sh",
                "vgcreate": "LINUX_init_vgcreate_v<版號>.sh", "fcb": "fcb….tgz", "satellite": "register_satellite….tgz",
                **{k: f"Agent-PGPCore-…el{KINDS[k]['el']}….rpm" for k in AV_KINDS}}.get(kind, "英數字、點、底線、減號")
        raise ToolkitDenied("bad_name", f"{spec['label']} 的檔名要像 {hint}")
    return spec, name


class UploadWriter:
    """串流上傳（檢核 14）：位元組一段一段餵進來就一段一段加密寫進檔案區的暫存檔（600），不經 multipart 的系統暫存檔，
    不整包進記憶體（設定檔例外：上限 256 KB，要整份驗白名單）。finish() 才登記進資料庫；任何失敗 abort() 刪暫存。"""

    def __init__(self, kind: str, filename: str, declared: int | None = None):
        self.spec, self.name = _check_name(kind, filename)
        self.kind = kind
        if declared is not None and declared > self.spec["max"]:
            raise ToolkitDenied("too_big", f"檔案太大（上限 {_limit_text(self.spec['max'])}）")
        root = _ensure_dir()
        self.root = root
        self.tmp = root / f".up_{_secrets.token_hex(8)}.part"
        fd = os.open(self.tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), stat.S_IRUSR | stat.S_IWUSR)
        self.out = os.fdopen(fd, "wb")                    # fd 交給檔案物件後只由它關
        self.h = hashlib.sha256()
        self.total = 0
        self.head = b""
        self.pending = bytearray()
        self.fer = _fernet() if self.spec["encrypt"] else None
        if self.fer is not None:
            self.out.write(MAGIC)
        self.done = False

    def _emit(self, chunk: bytes) -> None:
        if self.fer is not None:
            tok = self.fer.encrypt(bytes(chunk))
            self.out.write(len(tok).to_bytes(4, "big"))
            self.out.write(tok)
        else:
            self.out.write(chunk)

    def feed(self, data: bytes) -> None:
        if not data:
            return
        self.total += len(data)
        if self.total > self.spec["max"]:
            raise ToolkitDenied("too_big", f"檔案太大（上限 {_limit_text(self.spec['max'])}）")
        if len(self.head) < 4:
            self.head = (self.head + bytes(data[:4]))[:4]
        self.h.update(data)
        self.pending += data
        if not self.spec["conf"]:                        # 設定檔要整份驗完才寫；其他一滿一段就加密寫出
            while len(self.pending) >= CHUNK:
                self._emit(self.pending[:CHUNK])
                del self.pending[:CHUNK]

    def abort(self) -> None:
        try:
            self.out.close()
        except OSError:
            pass  # 已經關了
        try:
            self.tmp.unlink()
        except OSError:
            pass  # 已搬走或沒建成
        self.pending = bytearray()

    def finish(self, conn, actor: str, now: _dt.datetime | None = None) -> dict:
        ensure(conn)
        kind, spec, name = self.kind, self.spec, self.name
        fields_meta = None
        fid = None
        try:
            if self.total == 0:
                raise ToolkitDenied("empty", "檔案是空的")
            magic = spec.get("magic")
            if magic is not None and not self.head.startswith(magic):      # 檔頭檢查（檢核三輪 8：#!、gzip、RPM）
                what = {_SH: "shell 腳本（第一行要是 #!）", _GZ: "gzip 壓縮檔（.tgz）", _RPM: "RPM 套件"}[magic]
                raise ToolkitDenied("bad_magic" if magic != _SH else "bad_script", f"{spec['label']} 不是{what}")
            if spec["conf"]:
                fields_meta = _fields_meta(parse_conf(bytes(self.pending)))   # 不合規 → ConfError（只講行號）
            while self.pending:
                self._emit(self.pending[:CHUNK])
                del self.pending[:CHUNK]
            self.out.close()
            sha, size = self.h.hexdigest(), self.total
            cur = conn.execute("INSERT INTO golive_toolkit_file (kind, filename, sha256, size, encrypted, fields_json, status, "
                               "uploaded_by, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?)",
                               (kind, name, sha, size, 1 if spec["encrypt"] else 0,
                                json.dumps(fields_meta, ensure_ascii=False) if fields_meta is not None else None,
                                "pending", actor, _ts(now)))
            fid = cur.lastrowid
            stored = f"{fid:06d}_{kind}.bin"
            os.replace(self.tmp, self.root / stored)
            conn.execute("UPDATE golive_toolkit_file SET stored = ? WHERE id = ?", (stored, fid))
            _audit(conn, actor, "toolkit_upload", {"id": fid, "kind": kind, "filename": name, "sha256_prefix": sha[:8], "size": size,
                                                   "fields": len(fields_meta) if fields_meta is not None else None}, now)
            conn.commit()
            self.done = True
        except BaseException:
            conn.rollback()
            self.abort()
            if fid is not None:
                p = _path_of(f"{fid:06d}_{kind}.bin")
                try:
                    p.unlink() if p is not None else None
                except OSError:
                    pass  # 還沒搬過去
            raise
        return public(_row(conn, fid))


def upload(conn, kind: str, filename: str, fobj, actor: str, now: _dt.datetime | None = None) -> dict:
    """管理員上傳一份檔案 → 待啟用（同 UploadWriter，從檔案物件讀；測試與內部用）。"""
    ensure(conn)
    w = UploadWriter(kind, filename)
    try:
        while True:
            b = fobj.read(CHUNK)
            if not b:
                break
            w.feed(b)
    except BaseException:
        w.abort()
        raise
    return w.finish(conn, actor, now)


def _active_row(conn, kind: str) -> dict | None:
    r = conn.execute("SELECT * FROM golive_toolkit_file WHERE kind = ? AND status = 'active'", (kind,)).fetchone()
    return dict(r) if r else None


def _parse_row(row: dict) -> list[dict]:
    e = _entry(row)
    return parse_conf(read_plain(e, KINDS[row["kind"]]["max"]))


def _shown(v, array: bool) -> str:
    return ", ".join(v) if array else v


def conf_fields(conn, file_id: int) -> list[dict]:
    """唯讀列出設定檔每個欄位（秘密值一律遮罩，只回「有／空」）。"""
    ensure(conn)
    row = _row(conn, file_id)
    if not KINDS[row["kind"]]["conf"]:
        raise ToolkitDenied("not_conf", "這不是設定檔")
    out = []
    for f in _parse_row(row):
        has = bool(f["value"]) if not f["array"] else any(f["value"])
        out.append({"name": f["name"], "secret": f["secret"], "array": f["array"],
                    "value": ("有" if has else "空") if f["secret"] else _shown(f["value"], f["array"])})
    return out


def conf_diff(conn, file_id: int) -> dict:
    """待啟用的設定檔跟目前啟用中的同類設定檔逐欄比：非秘密列改前／改後；秘密只標「有／空」與變了沒變。"""
    ensure(conn)
    row = _row(conn, file_id)
    if not KINDS[row["kind"]]["conf"]:
        raise ToolkitDenied("not_conf", "這不是設定檔")
    act = _active_row(conn, row["kind"])
    new = {f["name"]: f for f in _parse_row(row)}
    old = {f["name"]: f for f in _parse_row(act)} if act else {}
    rows = []
    for name in sorted(set(new) | set(old)):
        a, b = old.get(name), new.get(name)
        secret = bool((a and a["secret"]) or (b and b["secret"]))
        if a is None:
            change = "新增"
        elif b is None:
            change = "移除"
        else:
            change = "沒變" if a["value"] == b["value"] else "改了"

        def show(f):
            if f is None:
                return "—"
            if secret:
                has = bool(f["value"]) if not f["array"] else any(f["value"])
                return "有" if has else "空"
            return _shown(f["value"], f["array"])
        rows.append({"name": name, "secret": secret, "change": change, "before": show(a), "after": show(b)})
    return {"file_id": file_id, "base_id": act["id"] if act else 0, "kind": row["kind"], "rows": rows,
            "changed": sum(1 for r in rows if r["change"] != "沒變")}


def activate(conn, file_id: int, actor: str, *, sha256: str | None = None, confirm: bool = False,
             base_id: int | None = None, now: _dt.datetime | None = None) -> dict:
    """啟用一份待啟用的檔案。上傳的人不能啟用；腳本與安裝檔要親手輸入發布方 SHA256；設定檔要看過差異（base_id＝看差異時的啟用中版本）。"""
    ensure(conn)
    row = _row(conn, file_id)
    spec = KINDS[row["kind"]]
    if row["status"] != "pending":
        raise ToolkitDenied("not_pending", "這個檔案不是待啟用")
    if row["uploaded_by"] == actor:
        _audit(conn, actor, "toolkit_activate_denied", {"id": file_id, "why": "same_person"}, now)
        conn.commit()
        raise ToolkitDenied("same_person", "上傳的人不能自己啟用（雙人控管，請另一位管理員啟用）")
    if not entry_ok(_entry(row)):
        _audit(conn, actor, "toolkit_activate_denied", {"id": file_id, "why": "checksum"}, now)
        conn.commit()
        raise ToolkitDenied("checksum", "磁碟上的檔案跟上傳時的檢查碼不一樣，不能啟用")
    if spec["need_sha"]:
        typed = re.sub(r"\s+", "", str(sha256 or "")).lower()
        if not _HEX64.match(typed):
            raise ToolkitDenied("need_sha", "請輸入發布方公布的 SHA256（64 碼）")
        if spec.get("published"):
            pub = PUBLISHED_SHA256.get(row["filename"])
            if pub is None:
                _audit(conn, actor, "toolkit_activate_denied", {"id": file_id, "why": "not_published"}, now)
                conn.commit()
                raise ToolkitDenied("not_published", f"{row['filename']} 不在發布方規格表上，不能啟用；"
                                                     "工具新版請先更新規格表（隨 WEBIT 版本發布）")
            if row["sha256"] != pub:
                _audit(conn, actor, "toolkit_activate_denied", {"id": file_id, "why": "published_mismatch"}, now)
                conn.commit()
                raise ToolkitDenied("published_mismatch", f"{row['filename']} 跟發布方規格表登記的 SHA256 不一樣（檔案可能被改過），不能啟用")
        if typed != row["sha256"]:
            _audit(conn, actor, "toolkit_activate_denied", {"id": file_id, "why": "sha_mismatch"}, now)
            conn.commit()
            raise ToolkitDenied("sha_mismatch", "你輸入的 SHA256 跟這個檔案不一樣，沒有啟用")
    if spec["conf"] and not confirm:
        raise ToolkitDenied("need_confirm", "設定檔要先看過差異再確認啟用")
    n = _ts(now)
    try:
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")                   # 拿寫入鎖之後才比基準，兩位管理員同時啟用不會互相蓋掉（檢核 10）
        old = _active_row(conn, row["kind"])
        if spec["conf"] and (base_id is None or int(base_id) != (old["id"] if old else 0)):
            raise ToolkitDenied("stale_diff", "你看的差異已經過時（剛有人啟用了別的版本），請重新看一次差異")
        drop = None
        if old:
            # 被取代的加密檔（設定檔含 root 密碼、EDR／防毒）：刪掉密文，只留檢查碼、欄位名稱、時間做稽核（檢核二輪 10）
            if old["encrypted"]:
                drop = _path_of(old.get("stored"))
                conn.execute("UPDATE golive_toolkit_file SET status = 'retired', retired_at = ?, stored = NULL WHERE id = ?",
                             (n, old["id"]))
            else:
                conn.execute("UPDATE golive_toolkit_file SET status = 'retired', retired_at = ? WHERE id = ?", (n, old["id"]))
        cur = conn.execute("UPDATE golive_toolkit_file SET status = 'active', activated_by = ?, activated_at = ? "
                           "WHERE id = ? AND status = 'pending'", (actor, n, file_id))
        if cur.rowcount != 1:
            raise ToolkitDenied("not_pending", "這個檔案剛被別人處理過")
        _audit(conn, actor, "toolkit_activate", {"id": file_id, "kind": row["kind"], "filename": row["filename"],
                                                 "sha256": row["sha256"], "uploaded_by": row["uploaded_by"],
                                                 "replaced": old["id"] if old else None,
                                                 "replaced_file_removed": bool(drop)}, now)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    if drop is not None:
        try:
            drop.unlink()
        except OSError:
            pass  # 已經不在：資料庫已不指向它（stored=NULL），不會再被拿來用
    return public(_row(conn, file_id))


def discard(conn, file_id: int, actor: str, now: _dt.datetime | None = None) -> dict:
    """作廢一份待啟用的檔案（例：傳錯了）。磁碟上的檔案一併移除（裡面可能有密碼，不留著）。"""
    ensure(conn)
    row = _row(conn, file_id)
    if row["status"] != "pending":
        raise ToolkitDenied("not_pending", "只有待啟用的檔案可以作廢")
    conn.execute("UPDATE golive_toolkit_file SET status = 'discarded', discarded_by = ?, discarded_at = ? WHERE id = ?",
                 (actor, _ts(now), file_id))
    _audit(conn, actor, "toolkit_discard", {"id": file_id, "kind": row["kind"], "filename": row["filename"]}, now)
    conn.commit()
    p = _path_of(row.get("stored"))
    if p is not None:
        try:
            p.unlink()
        except OSError:
            pass  # 已經不在：作廢照樣成立（資料庫已標作廢，不會再被拿來用）
    return public(_row(conn, file_id))


# ================================================================== 讀
def public(row: dict) -> dict:
    fields = json.loads(row.get("fields_json") or "null")
    # 待啟用的不回完整 SHA256（只給前 8 碼核對用）：啟用人要拿發布方公布的值親手輸入，不能照抄畫面（檢核二輪 5）
    pending = row["status"] == "pending"
    label = KINDS.get(row["kind"], {}).get("label") or f"舊種類（{row['kind']}）"      # 舊資料不可讓畫面壞掉（檢核三輪 5）
    return {"id": row["id"], "kind": row["kind"], "label": label, "filename": row["filename"],
            "sha256": None if pending else row["sha256"], "sha256_prefix": (row["sha256"] or "")[:8],
            "size": row["size"], "status": row["status"], "encrypted": bool(row["encrypted"]),
            "uploaded_by": row["uploaded_by"], "uploaded_at": row["uploaded_at"],
            "activated_by": row.get("activated_by"), "activated_at": row.get("activated_at"),
            "field_count": len(fields) if isinstance(fields, list) else None,
            "secret_count": sum(1 for f in fields if f.get("secret")) if isinstance(fields, list) else None}


def state(conn) -> dict:
    ensure(conn)
    kinds = []
    for k, spec in KINDS.items():
        act = _active_row(conn, k)
        pend = [public(dict(r)) for r in conn.execute(
            "SELECT * FROM golive_toolkit_file WHERE kind = ? AND status = 'pending' ORDER BY id DESC", (k,))]
        kinds.append({"kind": k, "label": spec["label"], "required": k in REQUIRED, "need_sha": spec["need_sha"],
                      "conf": spec["conf"], "max": spec["max"], "active": public(act) if act else None, "pending": pend})
    hist = [public(dict(r)) for r in conn.execute(
        "SELECT * FROM golive_toolkit_file WHERE status IN ('retired','discarded') ORDER BY id DESC LIMIT 200")]
    missing = [KINDS[k]["label"] for k in REQUIRED if _active_row(conn, k) is None]
    return {"kinds": kinds, "ready": not missing, "missing": missing, "history": hist}


def ready(conn) -> bool:
    ensure(conn)
    return all(_active_row(conn, k) is not None for k in REQUIRED)


def snapshot(conn) -> dict:
    """目前啟用中的每一樣（給執行器用）：kind → {id, filename, sha256, size, encrypted, path}。"""
    ensure(conn)
    out = {}
    for k in KINDS:
        r = _active_row(conn, k)
        if r:
            out[k] = _entry(r)
    return out


def verify_for_job(conn, test_env: bool, edr: bool) -> dict:
    """按 A 送出前：這一次會用到的每一樣都要已啟用、而且磁碟上的檢查碼對得上。回 snapshot；不行丟 ToolkitDenied。"""
    snap = snapshot(conn)
    need = ["menu", "main", "conf_test" if test_env else "conf_prod"]
    if edr:
        if "edr" not in snap:                           # 勾了要裝卻沒有安裝檔：照實拒絕，不偷偷改成不裝（檢核二輪 3）
            raise ToolkitDenied("no_edr", "勾了「安裝 EDR」，但工具包還沒有啟用的 EDR 安裝檔；請管理員先上傳啟用，或這次選「不裝」")
        need.append("edr")
    # 附加檔只驗這台環境那一槽；防毒要連上主機知道 EL 版本才知道用哪支，由執行器只驗那一支（檢核三輪 12：不連坐）
    need += [k for k in kinds_for_env(test_env) if k in snap]
    for k in need:
        if k not in snap:
            raise ToolkitDenied("toolkit_not_ready", f"工具包還沒有啟用的{KINDS[k]['label']}")
        if not entry_ok(snap[k]):
            raise ToolkitDenied("checksum", f"{KINDS[k]['label']}（{snap[k]['filename']}）磁碟上的檢查碼跟啟用時不一樣，這次不執行")
    return snap
