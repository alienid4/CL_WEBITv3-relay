"""軟體盤點採集：一台主機裝了哪些套件、各是什麼版本。

使用者 2026-09-11：「我想要看 SSH 是什麼版本、OpenSSH 是什麼版本、OpenSSL 是什麼版本，
還有裝過 7-Zip 啊、裝過 Office 365 啊」、「我只要 rpm -qa」、「Windows 也要，只是現在還沒測到」。

## 收什麼、不收什麼

| 平台 | 來源 | 需要 root？ | 驗證狀態 |
|---|---|---|---|
| Linux（RHEL 家族） | `rpm -qa` | ✗（rpm 資料庫一般帳號可讀） | 家中 Rocky／RHEL 實測 |
| Linux（Debian／Ubuntu） | `dpkg-query -W`（只收 ii／hi；沒有安裝時間） | ✗（dpkg 資料庫一般帳號可讀） | **未在真機驗證** |
| Windows | 登錄檔 Uninstall 機碼（＝「程式和功能」清單） | ✗（HKLM 一般帳號可讀） | **未在真機驗證** |

**看不到的**（畫面上要講，不能讓人以為「沒有」）：
- Linux：手動解壓到 /opt 的、pip／npm 裝的、容器裡的。
- Windows：只裝給單一使用者的（HKCU）、免安裝版（例如綠色版 7-Zip）。
- 既沒有 rpm 也沒有 dpkg-query 的 Linux（SRC=none）→ 標「不支援」，**不當成沒裝軟體**。
- Debian／Ubuntu 的 dpkg 查不到安裝時間，那一欄一律留空。

## 為什麼兩個平台輸出同一種格式

`PKG<TAB>名稱<TAB>版本<TAB>架構<TAB>安裝時間<TAB>廠商`，一行一個套件。
兩邊共用同一支解析器，才不會 Linux 修了 bug、Windows 那條還留著舊行為
（服務盤點 SERVICES_PS 對齊 ss 輸出也是同一個理由）。

## 為什麼第一行一定印 SRC=

「rpm 不存在」「rpm 在但什麼都沒吐」「收到 800 個套件」三種情況對寫入層的意義完全不同：
第一種是不支援、第二種是收集失敗（rpm／dpkg 機器不可能零套件）、第三種才是資料。
沒有 SRC= 行的輸出一律當失敗——那代表指令根本沒跑起來（SSH 斷掉、shell 異常）。
"""
from __future__ import annotations

from datetime import datetime

# LC_ALL=C：安裝時間我們自己用 epoch 轉，不靠 rpm 的在地化日期字串。
# gpg-pubkey 不是軟體，是 rpm 匯入的簽章金鑰，排除掉免得混進清單。
#
# 來源選擇（U133，2026-12-18）：
#   1. rpm 在、而且真的吐得出套件 → SRC=rpm（輸出跟舊版逐位元組相同）
#   2. 否則 dpkg-query 在 → SRC=dpkg（Debian／Ubuntu）
#   3. 否則 rpm 在（但零套件）→ SRC=rpm、零筆，寫入層當收集失敗（維持舊行為）
#   4. 兩個都沒有 → SRC=none（寫入層標不支援）
# rpm 的輸出先放進變數（$(...)，不寫暫存檔）才能判斷「真的有套件」再決定印哪個 SRC=；
# printf '%s\n' 補回被 $(...) 吃掉的結尾換行。純唯讀、不用 sudo；bash／dash 都能跑。
#
# dpkg 這一條：
#   · ${db:Status-Abbrev} 前兩碼 ii（已安裝）才收；hi（保留版本但已安裝）也是裝著的，一併收。
#     rc（移除但留設定檔）、un、pn 等不算。
#   · dpkg 查不到安裝時間 → 安裝時間欄留空（解析器存成不知道，不猜日期）。
#   · 廠商欄＝Maintainer 去掉 <電子郵件>（個資不進庫）。
#   · 版本原樣保留（含 epoch「1:」、「~」、「+」）；同名多架構各一筆（key 含架構）。
#   · awk 的 -F 與 grep 樣式裡的是真的 TAB 字元；dpkg-query／awk printf 的 \t 是跳脫序列。
_RPM_PIPE = (
    "LC_ALL=C rpm -qa --qf 'PKG\\t%{NAME}\\t%{VERSION}-%{RELEASE}\\t%{ARCH}\\t%{INSTALLTIME}\\t%{VENDOR}\\n' "
    "2>/dev/null | grep -v '^PKG\tgpg-pubkey\t'"
)
_DPKG_PIPE = (
    "LC_ALL=C dpkg-query -W -f '${db:Status-Abbrev}\\t${Package}\\t${Version}\\t${Architecture}\\t${Maintainer}\\n' "
    "2>/dev/null | awk -F'\t' '{s = substr($1, 1, 2); if (s != \"ii\" && s != \"hi\") next; "
    "m = $5; gsub(/[ ]*<[^>]*>/, \"\", m); "
    "printf \"PKG\\t%s\\t%s\\t%s\\t\\t%s\\n\", $2, $3, $4, m}'"
)
LINUX_CMD = (
    "rpm_out=''; "
    "if command -v rpm >/dev/null 2>&1; then rpm_out=$(" + _RPM_PIPE + "); fi; "
    "if [ -n \"$rpm_out\" ]; then echo 'SRC=rpm'; printf '%s\\n' \"$rpm_out\"; "
    "elif command -v dpkg-query >/dev/null 2>&1; then echo 'SRC=dpkg'; " + _DPKG_PIPE + "; "
    "elif command -v rpm >/dev/null 2>&1; then echo 'SRC=rpm'; "
    "else echo 'SRC=none'; fi"
)

# AIX 的軟體有兩套並存，**只收一套就會少一半**：
#   · 原生 fileset（`lslpp`）——bos.*、openssh.base 這些，AIX 自己的安裝單位
#   · AIX Toolbox 的 rpm（`rpm -qa`）——openssl、python 之類，不是每台都有
# 兩套都吐同一種 PKG 行格式，共用 Linux 那支解析器。
#
# ksh88 注意：沒有 `command -v`，要用 `whence`；`lslpp` 一定存在（OS 內建），
# 所以 SRC= 直接寫 lslpp，rpm 只是加分。
#
# `lslpp -Lc` 是冒號分隔：欄1=Package Name、欄2=Fileset、欄3=Level、欄5=State。
# 取 Fileset 當名稱（那才是實際安裝單位），Package Name 放進「廠商／產品」欄
# 讓人看得出它屬於哪個產品。第一行以 # 開頭是表頭，跳掉。
AIX_CMD = (
    "echo 'SRC=lslpp'; "
    "lslpp -Lc 2>/dev/null | awk -F: '"
    "/^#/ {next} "
    "NF >= 3 && $2 != \"\" {printf \"PKG\\t%s\\t%s\\t%s\\t%s\\t%s\\n\", $2, $3, \"\", \"\", $1}'; "
    "if whence rpm >/dev/null 2>&1; then "
    "LC_ALL=C rpm -qa --qf 'PKG\\t%{NAME}\\t%{VERSION}-%{RELEASE}\\t%{ARCH}\\t%{INSTALLTIME}\\t%{VENDOR}\\n' "
    "2>/dev/null | grep -v '^PKG\tgpg-pubkey\t'; fi"
)

PLATFORM_CMD = {"linux": LINUX_CMD, "aix": AIX_CMD}


# 「程式和功能」清單的來源：64 位元與 32 位元（WOW6432Node）兩個 Uninstall 機碼都要讀，
# 只讀一個會漏掉一半——7-Zip 常見 32 位元版就在 WOW6432Node 底下。
# 過濾掉 SystemComponent（系統元件）與 ParentKeyName（更新套件掛在主程式底下），
# 那是「控制台 → 程式和功能」本身也不顯示的東西，列出來只會讓清單長三倍。
# 刻意不用 Win32_Product：查詢它會觸發 MSI 對每個已安裝程式做一致性檢查（可能自動修復），
# 那是會改動目標機的副作用，不是唯讀查詢。
# 2026-10-20 協調決策再確認：**只讀登錄檔，不用 Win32_Product**（公司機實測它在每台留
# MsiInstaller 事件 1035）。只裝給單一使用者的（HKU\<SID>\…\Uninstall）刻意不讀：
# 要逐一載入每個使用者的登錄檔分支，非管理員也讀不到別人的。
# 每個機碼各自 try：讀不到印 ERR（權限不足 → 畫面寫「權限不足（需 X）」），不靜默變 0 筆。
# 非管理員可讀（HKLM\SOFTWARE 預設 Users 可讀）。未在真機驗證（家中沒有可收集的 Windows）。
import winrm_collector as _wc  # noqa: E402 - 共用 ERR 印法（W3Err），只取字串常數

WINDOWS_PS = r"""
$ErrorActionPreference='SilentlyContinue'
""" + _wc._PS_ERR_FN + r"""
"SRC=registry"
$roots = @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
           'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall')
foreach ($r in $roots) {
  if (-not (Test-Path -Path $r)) { continue }
  try {
    Get-ChildItem -Path $r -ErrorAction Stop | ForEach-Object { Get-ItemProperty -LiteralPath $_.PSPath } | Where-Object {
      $_.DisplayName -and -not $_.SystemComponent -and -not $_.ParentKeyName
    } | ForEach-Object {
      $arch = if ($_.PSPath -match 'WOW6432Node') { 'x86' } else { 'x64' }
      $n = ("" + $_.DisplayName) -replace '[\t\r\n]+', ' '
      $pb = ("" + $_.Publisher) -replace '[\t\r\n]+', ' '
      "PKG`t$n`t$($_.DisplayVersion)`t$arch`t$($_.InstallDate)`t$pb"
    }
  } catch { W3Err 'software' $_ }
}
"""


def _install_time(raw: str) -> str | None:
    """安裝時間正規化成本地時間字串。

    rpm 給 epoch 秒數；Windows 登錄檔給 yyyymmdd（常常是空的）。
    認不得的格式留 None——「不知道哪天裝的」不能被寫成某個猜出來的日期。
    """
    s = (raw or "").strip()
    if not s.isdigit():
        return None
    if len(s) == 8:                       # Windows：20240115
        try:
            return datetime.strptime(s, "%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            return None
    if len(s) >= 9:                       # rpm：epoch 秒
        try:
            return datetime.fromtimestamp(int(s)).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _clean(v: str) -> str | None:
    v = (v or "").strip()
    return None if v in ("", "(none)") else v


def parse_packages(text: str) -> tuple[str | None, list[dict]]:
    """採集輸出 → (來源, 套件清單)。來源 None ＝ 指令沒跑起來（見檔頭）。

    同一個 (名稱, 架構, 版本) 只留一筆：Windows 的 64／32 位元機碼偶爾會重複登記同一個程式。
    """
    source: str | None = None
    out: list[dict] = []
    seen: set[tuple] = set()
    for raw in (text or "").splitlines():
        line = raw.rstrip("\r\n")
        if line.startswith("SRC="):
            source = line[4:].strip() or None
            continue
        if not line.startswith("PKG\t"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        parts += [""] * (6 - len(parts))
        name = _clean(parts[1])
        if not name:
            continue
        pkg = {
            "name": name,
            "version": _clean(parts[2]) or "",
            "arch": _clean(parts[3]) or "",
            "installed_at": _install_time(parts[4]),
            "vendor": _clean(parts[5]),
        }
        key = (pkg["name"], pkg["arch"], pkg["version"])
        if key in seen:
            continue
        seen.add(key)
        out.append(pkg)
    return source, out


def collect(runner, host: str, platform: str = "linux") -> dict:
    """用 SSH runner 收套件清單。回傳 {source, packages}；判定交給寫入層。

    ⚠️ 2026-09-22 B-24：以前這支沒有 platform 參數，**一律跑 Linux 那條**。
    AIX 上 `command -v` 不是 ksh88 的內建指令，整條命令直接報錯，
    於是 `SRC=none` -> 寫入層當成「這台沒有 rpm，不支援」。
    使用者看到的是「軟體 0」，而真相是 AIX 有 `lslpp`，我們從來沒問過它。
    """
    cmd = PLATFORM_CMD.get(platform)
    if cmd is None:
        # 認不得的平台就講認不得，不要拿 Linux 的指令去碰運氣
        return {"source": None, "packages": [],
                "error": f"沒有 {platform} 的軟體盤點指令"}
    source, packages = parse_packages(runner(host, cmd))
    return {"source": source, "packages": packages}
