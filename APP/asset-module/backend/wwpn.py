"""WWPN／WWNN 正規化：全站唯一一把尺（U52③，2026-12-11）。

起因：SAN、SAN Fabric、FlashSystem、HMC、VIOS、AIX 六支各寫一份，規則不完全一樣
（有的不去「-」、有的不去「.」、SAN 反查那份連「是不是 16 位十六進位」都沒檢查），
G5 SAN 路徑卡要把六邊的 WWPN 接起來，一邊多一個「-」就接不上、畫面會說「沒資料」。

規則：去前後空白、小寫、去 `:`／`-`／`.`／空白、去開頭 `0x`；剩下必須剛好 16 位十六進位，否則回 None（不猜）。
例：`50:05:07:68:12:15:8E:21`、`0x5005076812158E21`、`c0-50-76-0a-bc-de-00-01` → 16 位小寫。

各收集程式的 norm_wwpn 一律呼叫這支；`test_wwpn_one_ruler.py` 釘住，再自己寫一份就紅。
"""
from __future__ import annotations

import re

_HEX16 = re.compile(r"[0-9a-f]{16}")
_SEP = re.compile(r"[\s:\-.]")


def norm_wwpn(w) -> str | None:
    """WWPN／WWNN → 16 位小寫十六進位；不是 WWPN（空值、none、iSCSI 名稱、長度不對）回 None。"""
    if w is None:
        return None
    s = str(w).strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    s = _SEP.sub("", s)
    return s if _HEX16.fullmatch(s) else None


def split_wwpns(v) -> list[str]:
    """逗號／空白分隔的多個 WWPN → 正規化、去重、保留順序；不是 WWPN 的丟掉。"""
    out: list[str] = []
    for x in re.split(r"[,\s]+", str(v or "")):
        w = norm_wwpn(x)
        if w and w not in out:
            out.append(w)
    return out
