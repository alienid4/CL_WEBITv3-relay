"""完整包（make_install_pack）與 patch（make_patch）共用的「scripts/ 不外送」清單——只有這一份。

為什麼（U98-R1，2026-12-16 主管定）：scripts/ 底下混著開發／測試工具——假的 API 伺服器
（fake_*.py）與壓測工具（bench_*.py），正式機不該有。backend 執行時不讀、不執行這幾支
（config_audit／win_fcb 只找 fcb_*V*，script_downloads 只列 shell 腳本）。
machine_key_trial.py 保留：它是給公司機獨立跑的工具。

兩支出包程式都 import 這裡，不准各寫一份（這個 repo 被「兩份規則表漂移」咬過，見 desensitize_rules.py）。
"""
from __future__ import annotations

import fnmatch

#: 比對 scripts/ 底下的「檔名」（不含目錄），fnmatch 樣式、區分大小寫。
SCRIPTS_SHIP_EXCLUDE_GLOBS: tuple[str, ...] = ("fake_*.py", "bench_*.py")


def is_excluded_script(name: str) -> bool:
    """name＝檔名或含目錄的路徑（只看最後一段）。"""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(base, pat) for pat in SCRIPTS_SHIP_EXCLUDE_GLOBS)
