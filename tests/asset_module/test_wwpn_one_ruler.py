"""U52③（2026-12-11）：WWPN 正規化全站只有一把尺 wwpn.norm_wwpn。

G5 SAN 路徑卡要把 SAN／SAN Fabric／FlashSystem／HMC／VIOS／AIX 六邊的 WWPN 接起來；
各寫一份、規則差一個字元（「-」「.」、有沒有驗 16 位）就接不上。這裡釘兩件事：
1. 六支的 norm_wwpn 對同一批輸入答案完全一樣（空字串＝None）。
2. 後端除了 wwpn.py，沒有人再自己寫 16 位十六進位的 WWPN 正規化。
"""
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import aix_disk_paths  # noqa: E402
import flash_parse  # noqa: E402
import hmc_parse  # noqa: E402
import san_collector  # noqa: E402
import san_fabric  # noqa: E402
import vios_parse  # noqa: E402
import wwpn  # noqa: E402

CASES = [
    ("50:05:07:68:12:15:8E:21", "5005076812158e21"),
    ("0x5005076812158E21", "5005076812158e21"),
    ("  c0507600abcd0001 ", "c0507600abcd0001"),
    ("c0-50-76-00-ab-cd-00-01", "c0507600abcd0001"),
    ("C050.7600.ABCD.0001", "c0507600abcd0001"),
    ("", None), (None, None), ("none", None), ("null", None),
    ("iqn.1994-05.com.redhat:abc", None),
    ("5005076812158e2", None),          # 15 位
    ("5005076812158e2100", None),       # 18 位
    ("500507681215xe21", None),
]
FUNCS = {
    "wwpn": wwpn.norm_wwpn, "aix": aix_disk_paths.norm_wwpn, "flash": flash_parse.norm_wwpn,
    "hmc": hmc_parse.norm_wwpn, "vios": vios_parse.norm_wwpn,
    "san_fabric": lambda w: san_fabric.norm_wwpn(w) or None,
    "san_collector": lambda w: san_collector._norm_wwpn(w) or None,
}


@pytest.mark.parametrize("raw,want", CASES)
def test_六支答案一樣(raw, want):
    got = {k: f(raw) for k, f in FUNCS.items()}
    assert set(got.values()) == {want}, got


def test_split_wwpns_去重保序():
    assert hmc_parse.split_wwpns("c050760000000001,C0:50:76:00:00:00:00:01 c050760000000002 none") == \
        ["c050760000000001", "c050760000000002"]


def test_沒有人再自己寫一份():
    pat = re.compile(r"\[0-9a-f\]\{16\}")
    bad = []
    for p in BACKEND.rglob("*.py"):
        if p.name == "wwpn.py" or "__pycache__" in p.parts:
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(txt.splitlines(), 1):
            if pat.search(line) and "wwpn" in txt.lower():
                bad.append(f"{p.relative_to(BACKEND)}:{i}: {line.strip()[:100]}")
    # 白名單：不是 WWPN 正規化（net_collector 的 _fmt_wwn 是把 WWN 排成冒號格式給人看）
    allow = ("net_collector.py",)
    bad = [b for b in bad if not b.startswith(allow)]
    assert not bad, "WWPN 正規化請改呼叫 wwpn.norm_wwpn：\n" + "\n".join(bad)
