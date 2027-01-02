"""哪些系統可以走這套納管（2027-01-01 使用者：「我標準的 Linux 指的就是 Red Hat、CentOS、Debian 這一種而已」；
2027-01-02：「Rocky 有被擋下。不能被檔」→ 加 Rocky Linux）。

兩道判斷，任一道擋下就不納管：
  1. 登入前：資產／實測的作業系統字樣（本檔）。認得出是別種系統 → 不連線。
  2. 登入後：/etc/os-release 的 ID 白名單（onboard_platform_rules.json，onboard_engine.platform_refusal）。
作業系統欄空白或只寫「Linux」＝判不出來：**不歸任何一邊**，畫面另外標出台數，登入後由第 2 道判。

另外：Windows（WinRM）這一版只分類、不嘗試登入。
"""
from __future__ import annotations

import os
import re
import sqlite3

STANDARD = "standard"   # RHEL／CentOS／Rocky／Debian
SPECIAL = "special"     # 不適用納管（特殊系統）
UNKNOWN = "unknown"     # 判不出來
WINDOWS = "windows"
AIX = "aix"             # AIX 不是 Linux，照舊走 ksh 腳本

SPECIAL_PREFIX = "不適用納管（特殊系統）"

GROUP_LINUX = "非標準 Linux／設備系統"
GROUP_VMWARE = "VMware（ESXi／vCenter）"
GROUP_OCP = "OCP 節點（RHCOS）"

_STANDARD_RE = re.compile(r"red\s*hat|rhel|centos|rocky|debian", re.I)
#: 明確認得出是別種系統的字樣（認不出的不列在這裡，走「判不出來」）
_OTHER_RE = re.compile(
    r"alma|oracle\s*(enterprise\s*)?linux|ubuntu|suse|sles|fedora|amazon\s*linux|photon|kylin|"
    r"freebsd|openbsd|solaris|sunos|hp-?ux|z/?os|os/?400|ibm\s*i\b|vmware|esxi|vcenter|coreos|rhcos|flatcar|talos|"
    r"bottlerocket|proxmox|nutanix|fortios|pan-?os|junos|cisco|big-?ip|客製|appliance", re.I)

WINDOWS_SETTING = "windows_onboard_enabled"
WINDOWS_BLOCKED_TEXT = ("這一版不嘗試登入 Windows（只分類）：沒有確認過的 Windows 密碼，猜錯會把帳號鎖住。"
                        "Windows 主機照列在「WinRM 收集」，之後開放再納管")


def os_scope(os_text: str | None) -> str:
    """作業系統字樣 → STANDARD／SPECIAL／UNKNOWN／WINDOWS／AIX。"""
    import onboard_eligibility as oe

    raw = (os_text or "").strip()
    if not raw:
        return UNKNOWN
    kind, _why = oe.eligibility_os(raw)
    if kind in ("immutable", "esxi") or oe.VENDOR_PLATFORM_OS.search(raw):
        return SPECIAL
    if kind == "windows":
        return WINDOWS
    if kind == "aix":
        return AIX
    if _OTHER_RE.search(raw):
        return SPECIAL
    if _STANDARD_RE.search(raw):
        return STANDARD
    if kind == "storage":
        return SPECIAL
    return UNKNOWN


def special_why(os_text: str | None) -> str:
    return f"{SPECIAL_PREFIX}：作業系統是「{(os_text or '').strip()}」，只納管 Red Hat／CentOS／Rocky／Debian，沒有連線"


def asset_text(asset: dict | None) -> str:
    """這筆登記拿哪個作業系統字樣來判：OS 欄判得出就用它；空白、N/A、-、只寫 Linux 等判不出來 → 看 CIA 欄。"""
    os_ = ((asset or {}).get("os") or "").strip()
    if os_scope(os_) != UNKNOWN:
        return os_
    cia = ((asset or {}).get("os_cia") or "").strip()
    return cia if os_scope(cia) != UNKNOWN else os_


def asset_refusal(asset: dict | None) -> str | None:
    """登入前：這筆登記的作業系統明確是特殊系統 → 原因（不連線）。判不出來回 None（交給登入後的白名單）。"""
    if not asset:
        return None
    text = asset_text(asset)
    return special_why(text) if os_scope(text) == SPECIAL else None


def windows_blocked(conn: sqlite3.Connection) -> str | None:
    """Windows 納管是否關閉（回原因）。開放方式：系統設定 windows_onboard_enabled=1。"""
    if os.environ.get("WEBIT3_WINDOWS_ONBOARD") == "1":
        return None
    from db import get_setting

    return None if get_setting(conn, WINDOWS_SETTING, "0") == "1" else WINDOWS_BLOCKED_TEXT
