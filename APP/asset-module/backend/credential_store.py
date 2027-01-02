"""收集用憑證庫：加密儲存 Windows 服務帳號等「排程收集必須反覆使用」的憑證。

## 為什麼需要（使用者 2026-07-19 同意）

Linux 走 SSH 金鑰——而 221 上本來就存著收集私鑰。Windows 走 WinRM 需要帳密，
每次排程收集都要用，不可能每次問人。**「存一組服務帳密」與「存一把私鑰」是同一類的事**，
業界 CMDB（ServiceNow／Lansweeper）都有憑證庫。

## 三條寫死的保護

1. **加密儲存**：密碼用 Fernet（AES128-CBC + HMAC）加密後才進 DB。
   金鑰檔獨立存放（0600、不在 DB 裡、不進版控），DB 被複製走也解不開。
2. **只解密給收集用**：`get_for_use()` 是唯一會回明文的入口，且明文只在記憶體。
   列表／API／診斷包一律只給「有沒有設定」與 metadata，**永不回傳密碼**。
3. **每次使用留稽核**（誰用了哪組、對哪台、成敗），但稽核不含密碼。

## 與「憑證不落地」的界線

一鍵納管（人當下輸入的帳密）＝**用完即丟，絕不進這裡**。
這個庫只放「使用者明確授權、要給排程反覆使用」的服務帳號——兩者不可混。
"""
from __future__ import annotations

import os
import stat

KEY_PATH_DEFAULT = "/opt/webit3/.credential_key"

#: 憑證類型白名單。winrm／ssh＝主機收集與納管；whatsup／vrops＝外部系統 API 串接；
#: storage＝儲存設備（SAN Brocade／HMC IBM Power）唯讀收集。2026-10-30 使用者：這些帳密都在「收集憑證」設定。
#: ldap＝AD 人員名單每日同步（LDAPS 636 唯讀查詢，ad_ldap_sync）。
KINDS = ("winrm", "ssh", "whatsup", "vrops", "storage", "ldap")
KIND_LABELS = {"winrm": "Windows 收集（WinRM）", "ssh": "Linux 自動納管（SSH）", "whatsup": "WhatsUp Gold API",
               "vrops": "Aria Operations（vROps）API", "storage": "儲存設備（SAN／HMC）",
               "ldap": "AD 網域（LDAPS 人員名單）"}


def valid_kind(kind: str) -> bool:
    return kind in KINDS


def _load_or_create_key(path: str = KEY_PATH_DEFAULT) -> bytes:
    """讀加密金鑰；不存在就產生一把（0600）。

    金鑰**刻意不放 DB**：DB 會被備份、被複製到別處，金鑰跟著走就等於沒加密。
    分開存才有意義——備份外流時密碼仍是密文。
    """
    from cryptography.fernet import Fernet

    if os.path.exists(path):
        with open(path, "rb") as f:
            return f.read().strip()
    key = Fernet.generate_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def _fernet(key_path: str = KEY_PATH_DEFAULT):
    from cryptography.fernet import Fernet

    return Fernet(_load_or_create_key(key_path))


def save(conn, name: str, kind: str, username: str, password: str,
         scope: str | None = None, note: str | None = None,
         key_path: str = KEY_PATH_DEFAULT) -> int:
    """存一組憑證。password 進 DB 前先加密。

    scope：這組憑證適用範圍（如網段 10.99.1.0/24 或網域名），用來決定哪台用哪組。
    存檔前先過 validate_scope（2.100.0 G15 #8）：寫錯的範圍不進資料庫，丟 ValueError。
    """
    scope = validate_scope(scope)
    token = _fernet(key_path).encrypt(password.encode()).decode()
    cur = conn.execute(
        "INSERT INTO collect_credential (name, kind, username, secret_enc, scope, note) "
        "VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(name) DO UPDATE SET kind=excluded.kind, username=excluded.username, "
        "secret_enc=excluded.secret_enc, scope=excluded.scope, note=excluded.note, "
        "updated_at=datetime('now','localtime')",
        (name, kind, username, token, scope, note),
    )
    conn.commit()
    return cur.lastrowid


def update(conn, name: str, username: str, scope: str | None, note: str | None,
           password: str | None = None, key_path: str = KEY_PATH_DEFAULT) -> bool:
    """改一組已存在的憑證（2026-10-28：憑證要能編輯）。名稱與類型不改（改名＝新增一組再刪舊的，避免各處指定的名稱斷掉）。
    password 留空＝沿用原本的密碼（不用重打）；有給才重新加密。回 False＝查無這組。"""
    row = conn.execute("SELECT id FROM collect_credential WHERE name = ?", (name,)).fetchone()
    if row is None:
        return False
    scope = validate_scope(scope)          # 寫錯的範圍不進資料庫（2.100.0 G15 #8），丟 ValueError
    if password:
        token = _fernet(key_path).encrypt(password.encode()).decode()
        conn.execute("UPDATE collect_credential SET username=?, scope=?, note=?, secret_enc=?, "
                     "updated_at=datetime('now','localtime') WHERE name=?", (username, scope, note, token, name))
    else:
        conn.execute("UPDATE collect_credential SET username=?, scope=?, note=?, "
                     "updated_at=datetime('now','localtime') WHERE name=?", (username, scope, note, name))
    conn.commit()
    return True


def list_public(conn) -> list[dict]:
    """列出憑證——**永不含密碼**，連密文都不給。

    畫面只需要知道「有哪幾組、給誰用、什麼時候更新的」。把密文丟到前端沒有任何用途，
    只是多一個外洩面。
    """
    return [
        {"id": r["id"], "name": r["name"], "kind": r["kind"], "username": r["username"],
         "scope": r["scope"], "note": r["note"], "updated_at": r["updated_at"],
         "has_secret": bool(r["secret_enc"]),
         # 獨立審查 #4：舊值不合規＝比對時不命中，畫面標「需修正」
         "scope_problem": scope_problem(r["scope"])}
        for r in conn.execute(
            "SELECT id, name, kind, username, secret_enc, scope, note, updated_at "
            "FROM collect_credential ORDER BY name")
    ]


def encrypt_text(plain: str, key_path: str = KEY_PATH_DEFAULT) -> str:
    """同一把金鑰加密一段機密文字（OCP 叢集權杖等「不是帳密、但要反覆用」的東西，2.113.0）。回密文字串。空字串不收。"""
    if not isinstance(plain, str) or not plain:
        raise ValueError("要加密的內容不可空白")
    return _fernet(key_path).encrypt(plain.encode()).decode()


def decrypt_text(enc: str | None, key_path: str = KEY_PATH_DEFAULT) -> str | None:
    """encrypt_text 的反向。解不開（金鑰檔換過、內容壞掉、金鑰檔讀不到）回 None，不丟例外；明文只能拿去連線，不可寫進任何地方。
    呼叫端必須同時寫 audit_use（OCP 一律經 ocp_api._with_token，那是唯一呼叫點）。"""
    from cryptography.fernet import InvalidToken

    if not enc:
        return None
    try:
        return _fernet(key_path).decrypt(enc.encode()).decode()
    except (InvalidToken, ValueError, OSError):
        return None


def get_for_use(conn, name: str, key_path: str = KEY_PATH_DEFAULT) -> tuple[str, str] | None:
    """取出可用的 (username, password)。**這是唯一會回明文的入口。**

    呼叫端拿到後只能拿去連線，不可寫入任何地方（DB／log／回傳給前端）。
    解不開時回 None 而不是丟例外——換過金鑰檔是可預期的情況，
    要讓呼叫端能好好報「這組憑證解不開，請重設」。
    """
    from cryptography.fernet import InvalidToken

    row = conn.execute(
        "SELECT username, secret_enc FROM collect_credential WHERE name = ?", (name,)
    ).fetchone()
    if row is None or not row["secret_enc"]:
        return None
    try:
        pw = _fernet(key_path).decrypt(row["secret_enc"].encode()).decode()
    except (InvalidToken, ValueError):
        return None
    return row["username"], pw


AUTO = "__auto__"      # 納管時選「改回依網段自動」＝清掉這台指定的憑證


def _pref_table_exists(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='host_credential_pref'").fetchone() is not None


def get_pref(conn, ip: str, kind: str) -> str | None:
    """這台指定要用的憑證名稱（納管時人選的）；憑證已被刪、或類型不對就當沒指定。
    只讀（不建表）：收集端有些連線是唯讀的。"""
    if not _pref_table_exists(conn):
        return None
    row = conn.execute("SELECT name FROM host_credential_pref WHERE ip = ? AND kind = ?", (ip, kind)).fetchone()
    if row is None:
        return None
    ok = conn.execute("SELECT 1 FROM collect_credential WHERE name = ? AND kind = ?", (row["name"], kind)).fetchone()
    return row["name"] if ok else None


def set_pref(conn, ip: str, kind: str, name: str, by: str | None) -> None:
    """記下「這台用哪一組憑證」（納管時從已設定的憑證裡挑的）。之後這台所有收集都走同一組，不會納管用甲、收集又用乙。"""
    conn.execute("CREATE TABLE IF NOT EXISTS host_credential_pref ("
                 " ip TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, set_by TEXT,"
                 " set_at TEXT NOT NULL DEFAULT (datetime('now','localtime')), PRIMARY KEY (ip, kind))")
    conn.execute("INSERT INTO host_credential_pref (ip, kind, name, set_by) VALUES (?,?,?,?) "
                 "ON CONFLICT(ip, kind) DO UPDATE SET name = excluded.name, set_by = excluded.set_by, "
                 "set_at = datetime('now','localtime')", (ip, kind, name, by))


def clear_pref(conn, ip: str, kind: str) -> None:
    if _pref_table_exists(conn):
        conn.execute("DELETE FROM host_credential_pref WHERE ip = ? AND kind = ?", (ip, kind))


def valid_choice(conn, name: str, kind: str) -> bool:
    """人從畫面挑的憑證名稱：必須是已設定的、而且類型對（Windows 納管只能挑 winrm）。"""
    return conn.execute("SELECT 1 FROM collect_credential WHERE name = ? AND kind = ?", (name, kind)).fetchone() is not None


#: 人工指定的憑證不在它自己的適用範圍內時，畫面與稽核一律用這句（2.100.0 G15 #4）
OUT_OF_SCOPE_MANUAL = "超出憑證範圍（人工指定）"


def pick_detail(conn, ip: str, kind: str | None = None, use_pref: bool = True) -> dict:
    """這台該用哪組憑證，連同「為什麼是它」。回 {"name", "source", "scope", "in_scope"}：

    - source="pref"：納管時人指定的（host_credential_pref）。**刻意可以超出 scope**（test_win_onboard 定案：
      人看過這台、親手挑的優先），但 in_scope=False 時呼叫端要標「超出憑證範圍（人工指定）」並留稽核。
    - source="scope"：自動依適用範圍挑。多組都命中時**最精確的優先**（2.100.0 G15 #7）：
      完整 IP＞較長前綴＞較小的 CIDR＞寬網段；一樣精確才照名稱排。原本是「照名稱第一個命中」，
      一組寬網段的憑證（例 10.99.）會遮掉專給單台的那組。
    - source="generic"：沒有任何一組範圍命中，退回「留空＝通用」那組（照名稱第一組）。
    - 都沒有：name=None、source=None。

    kind：限定憑證類型（'winrm'／'ssh'…）。Windows 收集要 winrm、Linux 自動納管 bootstrap
    要 ssh——同一台不能拿錯類型的憑證去登。留 None 代表不限類型（維持舊行為）。
    """
    if use_pref and kind is not None:
        pref = get_pref(conn, ip, kind)       # 納管時人指定的優先（之後所有收集都走同一組）
        if pref:
            # 懸空綁定（憑證已刪、或類型不對）不算數，直接走下面的範圍挑選（2.100.0 檢核 #9）
            row = conn.execute("SELECT scope FROM collect_credential WHERE name = ? AND kind = ?",
                               (pref, kind)).fetchone()
            if row is not None:
                sc = (row["scope"] or "").strip() or None
                return {"name": pref, "source": "pref", "scope": sc, "in_scope": scope_allows(sc, ip)}
    rows = conn.execute(
        "SELECT name, scope, kind FROM collect_credential ORDER BY name").fetchall()
    generic = None
    best: tuple[int, str, str] | None = None      # (精確度, 名稱, scope)
    for r in rows:
        if kind is not None and r["kind"] != kind:
            continue
        scope = (r["scope"] or "").strip()
        if not scope:
            generic = generic or r["name"]
            continue
        rank = scope_rank(scope, ip)
        if rank is None:
            continue
        # 精確度高的優先；一樣高照名稱（rows 已照名稱排，先到的保留）
        if best is None or rank > best[0]:
            best = (rank, r["name"], scope)
    if best is not None:
        return {"name": best[1], "source": "scope", "scope": best[2], "in_scope": True}
    if generic:
        return {"name": generic, "source": "generic", "scope": None, "in_scope": True}
    return {"name": None, "source": None, "scope": None, "in_scope": False}


def pick_for_host(conn, ip: str, kind: str | None = None, use_pref: bool = True) -> str | None:
    """依 scope 決定這台該用哪組憑證。回憑證名稱（規則與理由見 pick_detail）。"""
    return pick_detail(conn, ip, kind=kind, use_pref=use_pref)["name"]


def scope_rank(pattern: str | None, ip: str | None) -> int | None:
    """這個範圍寫法「命中這個 IP 的精確度」：不命中回 None；命中回一個數字，越大越精確（2.100.0 G15 #7）。

    以「等同幾位元的遮罩」計：完整四段 IPv4（含「$」結尾、CIDR /32）＝33（比任何網段都精確）；
    「192.0.2」三段＝24；CIDR /28＝28；「192.0.2.1*」這種明寫字串前綴＝完整段數×8＋（還有半段數字就 +4）；
    主機名／FQDN／IPv6 的字面前綴＝字數（不封頂，2.100.0 檢核 #10）；主機名加「$」精確＝字數＋1。
    數字一律只認 ASCII 0-9（檢核 #6）。同分時呼叫端照名稱排，結果固定。"""
    import ipaddress

    if not ip_pattern_match(pattern, ip):
        return None
    p = (pattern or "").strip()
    exact = p.endswith("$")
    body = p[:-1].strip() if exact else p
    if "*" in body and exact:          # 存檔已擋；舊資料若有，不給分（檢核 #3）
        return None
    stem = body.rstrip("*")
    numeric = _ascii_ipv4_chars(stem)
    if "/" in body:
        try:
            n = ipaddress.ip_network(body, strict=False).prefixlen
        except ValueError:
            return None
        return 33 if n == 32 else n
    if not numeric:
        return len(stem) + (1 if exact else 0)
    if body.endswith("*"):
        parts = stem.split(".")
        full = len([x for x in parts[:-1] if x])
        return full * 8 + (4 if parts[-1] else 0)
    octs = stem.rstrip(".").split(".")
    if len(octs) == 4 and not stem.endswith("."):
        return 33
    return len(octs) * 8 if not exact else None


def canonical_ipv4_scope(scope: str | None) -> str | None:
    """IPv4 範圍寫法換成「等於哪一段網路」（例 10.99.1.／10.99.1／10.99.1.0/24 都＝10.99.1.0/24；
    完整 IP 與 「$」＝/32）。「*」字串前綴與主機名不對應整段網路，回 None。用來擋同一段存兩筆（2.100.0 檢核 #4）。"""
    import ipaddress

    s = dot_star_to_prefix(scope) or ""
    if not s or "*" in s:
        return None
    body = s[:-1] if s.endswith("$") else s
    if "/" in body:
        try:
            return str(ipaddress.IPv4Network(body, strict=False))
        except ValueError:
            return None
    if not _ascii_ipv4_chars(body):
        return None
    octs = body.rstrip(".").split(".")
    if not all(octs) or len(octs) > 4 or any(int(o) > 255 for o in octs):
        return None
    if s.endswith("$") and len(octs) != 4:
        return None
    full = octs + ["0"] * (4 - len(octs))
    try:
        return str(ipaddress.IPv4Network(".".join(full) + f"/{len(octs) * 8}", strict=False))
    except ValueError:
        return None


def dot_star_to_prefix(scope: str | None) -> str | None:
    """「點加 *」結尾（例 10.99.1.*）跟分段前綴「10.99.1.」比對結果完全一樣（ip_pattern_match：* 是字串前綴，
    stem 已以點結尾＝分段邊界），改寫成後者（獨立審查 #6）。其他寫法原樣（去前後空白）回傳。
    注意「10.99.1*」（* 前沒有點）會連 10.99.10～19 一起命中，語意不同，不改寫。"""
    s = (scope or "").strip()
    if s.endswith(".*") and _ascii_ipv4_chars(s[:-1]):
        return s[:-1]
    return s or None


def _ascii_ipv4_chars(s: str) -> bool:
    """只含 ASCII 數字與點（全形、上標等 Unicode 數字不算；2.100.0 檢核 #6）。"""
    import re as _re
    return bool(s) and _re.fullmatch(r"[0-9.]+", s) is not None


def validate_scope(scope: str | None, *, allow_hostname: bool = True, required: bool = False) -> str | None:
    """存檔前檢查一個範圍寫法（憑證適用範圍、自動納管授權網段；2.100.0 G15 #8）。合法回去空白後的字串
    （空的回 None），不合法丟 ValueError（訊息直接給人看）。

    擋下：不合法的 IP（某段 >255、段數 >4、中間空段、前導 0、非 ASCII 數字）、比 /16 寬的 CIDR 或只寫一段的前綴
    （等於 /8）、主機位元不是 0 的 CIDR、遮罩不是 /16～/32 整數、「*」與「$」同時出現、逗號分隔的多個範圍、
    只有冒號／::ffff: 對映／太寬的 IPv6 前綴、不到 3 個字的主機名前綴、看不懂的字。
    allow_hostname=False（授權網段）時主機名／IPv6 寫法也擋——授權網段只比 IPv4。

    回傳正規化後的值（2.100.0 檢核 #2／#4）：CIDR 回 str(network)（例 10.99.1.0/24），主機名／IPv6 轉小寫。"""
    import ipaddress
    import re as _re

    s = (scope or "").strip()
    if not s:
        if required:
            raise ValueError("範圍不能空白")
        return None
    if any(ch in s for ch in ",;，、 \t"):
        raise ValueError(f"「{s}」看起來是多個範圍：一筆只能填一個（例 10.99.1.、10.99.1.0/24、10.99.1.5）")
    if "*" in s and "$" in s:
        raise ValueError(f"「{s}」：「*」（前綴）和「$」（只這一台）不能同時用")
    if s.count("$") > 1 or ("$" in s and not s.endswith("$")):
        raise ValueError(f"「{s}」：$ 只能放在最後（例 10.99.1.5$）")
    if s.count("*") > 1 or ("*" in s and not s.endswith("*")):
        raise ValueError(f"「{s}」：* 只能放在最後（例 10.99.1*）")
    body = s[:-1] if s.endswith("$") else s
    stem = body.rstrip("*")
    if not stem:
        raise ValueError(f"「{s}」不是範圍寫法")
    if "/" in body:
        if body.endswith("*") or s.endswith("$"):
            raise ValueError(f"「{s}」：CIDR 後面不能再加 * 或 $")
        addr, _, mask = body.partition("/")
        if not _ascii_ipv4_chars(addr) or _re.fullmatch(r"[0-9]{1,2}", mask) is None:
            raise ValueError(f"「{s}」不是合法的 CIDR：只接受 IPv4／整數遮罩（例 10.99.1.0/24）")
        if not 16 <= int(mask) <= 32:
            raise ValueError(f"「{s}」：遮罩只能 /16～/32（少打一碼會變成整個 /8 都授權）")
        try:
            net = ipaddress.IPv4Network(body, strict=True)
        except ValueError:
            try:
                fixed = ipaddress.IPv4Network(body, strict=False)
            except ValueError:
                raise ValueError(f"「{s}」不是合法的 CIDR（例 10.99.1.0/24）") from None
            raise ValueError(f"「{s}」：主機位元不是 0——是要整段就寫 {fixed}，只要這一台就寫 {addr}") from None
        return str(net)
    if _ascii_ipv4_chars(stem):
        octs = stem.split(".")
        trailing_dot = stem.endswith(".")
        if trailing_dot:
            octs = octs[:-1]
        if not octs or any(not o for o in octs):
            raise ValueError(f"「{s}」不是合法的 IP 寫法（有空的一段）")
        if len(octs) > 4 or (len(octs) == 4 and trailing_dot):
            raise ValueError(f"「{s}」超過四段，不是合法的 IP")
        if any(int(o) > 255 for o in octs):
            raise ValueError(f"「{s}」有一段超過 255，不是合法的 IP")
        if any(len(o) > 1 and o.startswith("0") for o in octs):
            raise ValueError(f"「{s}」有一段前面多了 0（例 010），請照標準寫法（10）")
        if body.endswith("*"):
            full = len(octs) - (0 if trailing_dot else 1)
            if full < 2:
                raise ValueError(f"「{s}」太寬：至少要寫到前兩段（等同 /16）")
            return s
        if len(octs) < 2:
            raise ValueError(f"「{s}」太寬：至少要寫到前兩段（例 10.99.），只寫一段等於整個 /8")
        if s.endswith("$") and len(octs) != 4:
            raise ValueError(f"「{s}」：$ 只能接完整的 IP（例 10.99.1.5$）")
        return s
    if not allow_hostname:
        raise ValueError(f"「{s}」不是 IPv4 範圍：授權網段只接受 IP 前綴、完整 IP 或 CIDR（例 10.99.1.、10.99.1.5、10.99.1.0/24）")
    low = s.lower()
    stem_l = stem.lower()
    if ":" in stem_l:
        # IPv6 字面前綴（2.100.0 檢核 #2）：只能 16 進位與冒號；不收只有冒號、::ffff:（IPv4 對映＝等於所有 IPv4）、
        # 「::」開頭（太寬）；至少寫滿前 3 組（/48 起）才不會變成大片授權
        if _re.fullmatch(r"[0-9a-f:]+", stem_l) is None:
            raise ValueError(f"「{s}」看不懂：IPv6 只能寫 16 進位數字與冒號")
        if not stem_l.strip(":"):
            raise ValueError(f"「{s}」只有冒號，不是範圍")
        if "::ffff" in stem_l or stem_l.startswith("::") or stem_l.startswith("ffff:"):
            raise ValueError(f"「{s}」太寬：IPv6 不接受 :: 開頭或 ::ffff:（IPv4 對映）")
        if s.endswith("$"):
            try:
                ipaddress.IPv6Address(stem_l)
            except ValueError:
                raise ValueError(f"「{s}」：$ 只能接完整的位址") from None
            return low
        groups = stem_l.split("::")[0].split(":")
        if len([g for g in groups if g]) < 3 or any(len(g) > 4 for g in groups):
            raise ValueError(f"「{s}」太寬：IPv6 至少要寫滿前 3 組（例 2001:db8:10:）")
        return low
    if not _re.fullmatch(r"[a-z0-9._\-]+", stem_l):
        raise ValueError(f"「{s}」看不懂：只接受 IP 前綴、完整 IP、CIDR，或主機名稱前綴（英數、點、減號）")
    if len(stem_l.strip(".-")) < 3:
        raise ValueError(f"「{s}」太寬：主機名稱前綴至少 3 個字")
    return low


def resolve_for_kind(conn, kind: str, chosen: str | None = None, legacy: str | None = None) -> str | None:
    """整合服務（WhatsUp／vROps）取用哪一筆憑證。優先序：
    1. 設定裡人挑的名稱（必須存在且類型對）
    2. 舊版固定名稱（legacy，例 integration:whatsup）——舊資料已在憑證庫，不搬也能用
    3. 同類型只有唯一一筆就用它；多筆又沒挑＝None（不猜，避免拿錯組）
    """
    def _ok(n):
        return bool(n) and conn.execute("SELECT 1 FROM collect_credential WHERE name = ? AND kind = ?", (n, kind)).fetchone() is not None
    if _ok(chosen):
        return chosen
    if _ok(legacy):
        return legacy
    rows = conn.execute("SELECT name FROM collect_credential WHERE kind = ? ORDER BY name", (kind,)).fetchall()
    return rows[0]["name"] if len(rows) == 1 else None


def resolve_storage(conn, name: str, ip: str, key_path: str | None = None) -> tuple[str, str]:
    """SAN／HMC 收集挑了一筆已設定的 storage 憑證：回 (username, password)，只在伺服器記憶體裡。
    只能挑 kind='storage'，且目標 IP 要在適用範圍內，否則 CredentialRefused。"""
    row = conn.execute("SELECT kind, scope FROM collect_credential WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise CredentialRefused(f"查無憑證「{name}」")
    if row["kind"] != "storage":
        raise CredentialRefused(f"憑證「{name}」不是儲存設備類型，不能用在 SAN／HMC 收集")
    if not (row["scope"] or "").strip():
        raise CredentialRefused(f"儲存設備憑證「{name}」沒有設定適用範圍（留空＝通用），為避免誤送到別台，不使用；請先填適用的 IP 或網段")
    if not scope_allows(row["scope"], ip):
        raise CredentialRefused(f"憑證「{name}」的適用範圍（{row['scope']}）不含 {ip}，不使用")
    got = get_for_use(conn, name, key_path=key_path or KEY_PATH_DEFAULT)
    if got is None:
        raise CredentialRefused(f"憑證「{name}」解不開（加密金鑰可能已更換），請到系統設定重新輸入密碼")
    return got


class CredentialRefused(Exception):
    """憑證不能用在這台（類型不對／不在適用範圍／解不開）。訊息可直接給使用者看，不含密碼。"""


def ip_pattern_match(pattern: str | None, ip: str | None) -> bool:
    """一個 IP 範圍寫法含不含這個 IP。憑證 scope 與自動納管授權網段共用這一份（2.099.0 G15）。

    - 「192.0.2.16$」或完整四段「192.0.2.16」＝只這一台（精確）。
      2.099.0 前完整四段是字串前綴，192.0.2.16 會連 192.0.2.160～169 一起命中——拿高權限帳號去試登別部門主機。
    - 含「/」＝CIDR。
    - 結尾「*」＝明寫的字串前綴（舊寫法，照字面，不加分段邊界）。
    - 其他不完整寫法（「192.0.2」「192.0.2.」）＝照 IP 分段的前綴：192.0.2 不會命中 192.0.20.x。
    空字串或看不懂的寫法一律不命中（呼叫端自己決定「留空＝通用」）。"""
    import ipaddress

    p = (pattern or "").strip()
    ip = (ip or "").strip()
    if not p or not ip:
        return False
    if scope_problem(p) is not None:
        # 獨立審查 #4：DB 裡既有的不合規舊值（"10."＝整個 /8、"10*"、主機位元不是 0 的 CIDR…）存檔驗證管不到，
        # 比對時一律不命中——不可以拿它去挑憑證、判授權網段。畫面標「需修正」。
        return False
    if p.endswith("$"):
        return ip.lower() == p[:-1].strip().lower()
    stem = p.rstrip("*")
    if not stem:
        return False
    numeric = _ascii_ipv4_chars(stem)           # 只認 ASCII 0-9（2.100.0 檢核 #6）
    if not numeric and "/" not in p:
        # 主機名／FQDN／IPv6 的舊寫法（AD 同步、Dell Unity 用得到）：維持 2.099.0 前的字面前綴，不讓既有設定停擺
        # （Antigravity G15 檢核 #1）。IP 數字寫法才套下面的精確／分段規則。
        return ip.lower().startswith(stem.lower())
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        # 數字範圍只比合法 IPv4：「192.0.2.16.evil.example」這種主機名不能鑽前綴（檢核 #3）
        return False
    if "/" in p:
        try:
            net = ipaddress.ip_network(p, strict=False)
        except ValueError:
            return False
        # 遮罩太寬（少打一碼變 /2、/0）不當授權：最寬 /16（檢核 #2）
        return net.version == 4 and net.prefixlen >= 16 and addr in net
    if p.endswith("*"):
        return ip.startswith(stem)
    octs = stem.rstrip(".").split(".")
    if not all(octs) or len(octs) > 4:
        return False
    if len(octs) == 4:
        return ip == ".".join(octs)
    return ip.startswith(".".join(octs) + ".")


def scope_problem(scope: str | None, *, allow_hostname: bool = True) -> str | None:
    """已存的範圍寫法現在還合不合規（獨立審查 #4）：合規／空白回 None，不合規回原因（validate_scope 的訊息）。
    2.100.0 前存進 DB 的 IPv4 舊值（例 "10."、"10*"、"10.99.1.5/24"）存檔驗證管不到——比對時一律當「不命中」，
    畫面（授權網段、憑證清單）標「需修正」。
    allow_hostname=True（憑證範圍）：主機名／IPv6 舊寫法維持字面前綴、不算不合規（G15 檢核 #1）；
    allow_hostname=False（授權網段）：只收 IPv4，其他寫法都算不合規。"""
    if not (scope or "").strip():
        return None
    return _scope_problem_cached(str(scope), bool(allow_hostname))


@__import__("functools").lru_cache(maxsize=4096)
def _scope_problem_cached(scope: str, allow_hostname: bool) -> str | None:
    """純函式（只看字串）：快取起來，ip_pattern_match 在全機隊迴圈裡每次都要判，不要每次重跑 validate_scope。"""
    if allow_hostname:
        p = scope.strip()
        body = p[:-1] if p.endswith("$") else p
        if "/" not in body and not _ascii_ipv4_chars(body.rstrip("*")):
            # 主機名／FQDN／IPv6 的舊寫法：維持字面前綴（Antigravity G15 檢核 #1，AD 同步、Dell Unity 用得到），
            # 不在這裡判不合規——只收緊 IPv4 數字寫法（"10."、"10*"、主機位元不是 0 的 CIDR…）
            return None
    try:
        validate_scope(scope, allow_hostname=allow_hostname)
    except ValueError as exc:
        return str(exc)
    return None


#: 畫面標示用（授權網段、憑證清單）
SCOPE_NEEDS_FIX = "需修正"


def scope_allows(scope: str | None, ip: str) -> bool:
    """這組憑證的適用範圍含不含這個 IP。留空＝通用；其餘照 ip_pattern_match（完整 IP＝精確）。"""
    sc = (scope or "").strip()
    if not sc:
        return True
    return ip_pattern_match(sc, ip)


def resolve_ssh_for_onboard(conn, name: str, ip: str, key_path: str | None = None) -> tuple[str, str]:
    """手動／批次納管挑了一組已設定的 SSH 憑證：回 (username, password)，只在伺服器記憶體裡。

    只能挑 kind='ssh'，而且目標 IP 要在這組的適用範圍內，否則 CredentialRefused。
    這只是 bootstrap 登入用；人當下打的密碼仍然用完即丟，不會進這裡。
    """
    row = conn.execute("SELECT kind, scope FROM collect_credential WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise CredentialRefused(f"查無憑證「{name}」")
    if row["kind"] != "ssh":
        raise CredentialRefused(f"憑證「{name}」不是 SSH 類型，不能用在 Linux／AIX 納管")
    if not scope_allows(row["scope"], ip):
        raise CredentialRefused(f"憑證「{name}」的適用範圍（{row['scope']}）不含 {ip}，不使用")
    got = get_for_use(conn, name, key_path=key_path or KEY_PATH_DEFAULT)
    if got is None:
        raise CredentialRefused(f"憑證「{name}」解不開（加密金鑰可能已更換），請到系統設定重新輸入密碼")
    return got


def delete(conn, name: str) -> int:
    cur = conn.execute("DELETE FROM collect_credential WHERE name = ?", (name,))
    if _pref_table_exists(conn):          # 指定過這組的台也一併清掉，避免日後同名新憑證悄悄復活舊綁定
        conn.execute("DELETE FROM host_credential_pref WHERE name = ?", (name,))
    conn.commit()
    return cur.rowcount


def audit_use(conn, name: str, target_ip: str, ok: bool, message: str = "") -> None:
    """記錄一次使用。稽核**不含密碼**——只記用了哪組、對哪台、成不成功。

    這組的適用範圍不含這台（人工指定、刻意超出範圍）時，訊息前面一律標「【超出憑證範圍（人工指定）…】」
    （2.100.0 檢核 #12）。查不到範圍不擋寫入。

    誰會呼叫（獨立審查 #5 改成實話）：這支**不會自動被呼叫**——get_for_use 只解密、不記錄，要留使用紀錄的路徑
    必須自己在登入後呼叫這裡；沒呼叫的路徑就沒有這張表的紀錄。2.100.0 起有呼叫的：Windows 各收集器
    （規格、服務、軟體、排程、帳號、組態檢核、重建收集、collect_dispatch）、Windows 納管（經 collect_dispatch）、
    整合服務（WhatsUp、Aria、AD、儲存設備、SAN／HMC 排程）、檔案傳送、憑證測試、單台 SSH 納管挑憑證（含拒用）、
    即時健檢與週基準的 WinRM 登入（health_baseline.audit_winrm_uses）、主機即時診斷的 WinRM 登入。
    已知沒有：排程自動納管（auto_onboard）只寫 onboard_audit（含登入帳號），不寫這張表。"""
    try:
        r = conn.execute("SELECT scope FROM collect_credential WHERE name = ?", (name,)).fetchone()
        sc = ((r["scope"] if r is not None else None) or "").strip()
        if sc and target_ip and not scope_allows(sc, str(target_ip)) and OUT_OF_SCOPE_MANUAL not in (message or ""):
            message = f"【{OUT_OF_SCOPE_MANUAL}，範圍 {sc}】" + (message or "")
    except Exception as exc:  # noqa: BLE001 - 範圍標記失敗不可以讓使用紀錄寫不進去；印出來留痕
        print(f"[credential_store] audit scope tag failed: {exc}")
    conn.execute(
        "INSERT INTO credential_use_audit (credential_name, target_ip, ok, message) "
        "VALUES (?,?,?,?)",
        (name, target_ip, 1 if ok else 0, message[:300]),
    )
    conn.commit()


# ---- 診斷外掛：只給 metadata，永不給密碼或密文 ----
try:
    import diagnostics

    @diagnostics.register("credentials")
    def _diag(conn) -> dict:
        try:
            creds = list_public(conn)
            recent = [dict(r) for r in conn.execute(
                "SELECT credential_name, target_ip, ok, message, created_at "
                "FROM credential_use_audit ORDER BY id DESC LIMIT 30")]
        except Exception:  # noqa: BLE001
            creds, recent = [], []
        return {"credentials": creds, "recent_use": recent,
                "key_file_present": os.path.exists(KEY_PATH_DEFAULT)}
except ImportError:
    pass
