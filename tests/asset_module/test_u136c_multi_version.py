"""W-FIX-U136c（I）：appliance_suspect.multi_version fail-closed——「/」相連的數字一律算版本範圍
（遞減、前導 0、帶點版本、兩邊四位數都算），只有明確的日期形狀不算；「x86/64」（左邊接著英數字）例外保留。
字串清單＝工單必判字串＋第三次審查 revF/i_strings_out.txt 全部 39 筆（期望值照新規則）。純字串、不連線。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import appliance_suspect as aps  # noqa: E402

# 工單必判範圍
MUST_RANGE = ["Windows Server 2016/2019", "2012/2016", "Windows 2008/2012", "2019/2022", "Ubuntu 18.04/20.04",
              "RHEL 8/7", "CentOS 06/07", "AIX 7/1"]

# revF/i_strings_out.txt 全部字串 → 新規則期望值
I_STRINGS = [
    ("Windows Server 2016/2019", True), ("Microsoft Windows Server 2012/2016 (64-bit)", True), ("RHEL 7/8", True),
    ("Red Hat Enterprise Linux 7/8 (64-bit)", True), ("CentOS 4/5/6/7 (64-bit)", True),
    ("CentOS 4/5 or later (64-bit)", True), ("10/11", True), ("2012/2016", True), ("Windows 10/11", True),
    ("SUSE Linux 11/12", True), ("Oracle Linux 4/5/6/7 (64-bit)", True), ("Ubuntu 18.04/20.04", True),
    ("AIX 7.1/7.2", True), ("Solaris 10/11", True), ("RHEL 6/7/8", True), ("Windows 2008/2012", True),
    ("Windows Server 2008 R2/2012 R2", False),        # 「R2/2012」左邊接著英數字（同 x86/64 例外；主線、改前也是 False）
    ("CentOS 7/8 (64-bit)", True), ("RHEL 8/7", True), ("Debian 9/10", True), ("Debian 10/11", True),
    ("VMware Photon OS 3/4", True), ("Other 2.6.x/3.x Linux (64-bit)", False), ("Linux 3/4/5", True),
    ("RHEL 5/6 09/10", True), ("2023/05", False), ("2023/5/1", False), ("12/31/2023", False), ("x86/64", False),
    ("AIX 7/1", True), ("RHEL 7 / 8", False), ("RHEL 7／8", True), ("SLES 12/15", True), ("CentOS 06/07", True),
    ("Windows Server 2019/2022", True), ("Red Hat Enterprise Linux 9 (64-bit)", False), ("Windows 7/8/10", True),
    ("RHEL7/8", False),                                  # 左邊接著英數字（x86/64 例外；主線、改前也是 False）
]

# 日期形狀邊界
DATES = [
    ("2023/05", False), ("2023/5/1", False), ("12/31/2023", False), ("CentOS 7 (05/2023)", False),
    ("1999/12/31", False), ("31/12/2023", False),
    ("2023/13", True),            # 月份不合理＝不是日期
    ("2023/0", True), ("2023/05/40", True), ("12/31/23", True),   # 沒有四位數年份
    ("2023/2024", True),          # 兩段四位數
    ("2023.1/2", True),           # 帶點＝版本
    ("3000/05", True),            # 不是 19xx／20xx
]


@pytest.mark.parametrize("text", MUST_RANGE)
def test_must_be_range(text):
    assert aps.multi_version(text) is True


@pytest.mark.parametrize("text,hit", I_STRINGS)
def test_i_strings(text, hit):
    assert aps.multi_version(text) is hit


@pytest.mark.parametrize("text,hit", DATES)
def test_date_shapes(text, hit):
    assert aps.multi_version(text) is hit


def test_i_strings_complete():
    assert len(I_STRINGS) == 38 and len({t for t, _ in I_STRINGS}) == 38
