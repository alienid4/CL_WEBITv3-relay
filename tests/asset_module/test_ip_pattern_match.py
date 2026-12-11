"""G15（2.099.0）：憑證 scope 與自動納管授權網段的 IP 比對。

起因：填完整 IP「192.0.2.16」以前是字串前綴，會連 192.0.2.160～169 一起命中，
自動納管就會拿高權限帳號去試登別部門的 11 台主機。完整 IP 必須只命中那一台。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "APP", "asset-module", "backend"))

import auto_onboard  # noqa: E402
import credential_store as cs  # noqa: E402

M = cs.ip_pattern_match


def test_完整IP只命中那一台_不連帶160到169():
    assert M("192.0.2.16", "192.0.2.16")
    for n in range(160, 170):
        assert not M("192.0.2.16", f"192.0.2.{n}")
    assert not M("192.0.2.1", "192.0.2.16")


def test_錢字號結尾也是精確():
    assert M("192.0.2.16$", "192.0.2.16")
    assert not M("192.0.2.16$", "192.0.2.160")


def test_不完整寫法照分段前綴_不跨段():
    assert M("192.0.2", "192.0.2.16")
    assert M("192.0.2.", "192.0.2.200")
    assert not M("192.0.2", "192.0.20.5")
    assert not M("192.0", "192.00.1.1")


def test_CIDR與星號():
    assert M("192.0.2.0/28", "192.0.2.15")
    assert not M("192.0.2.0/28", "192.0.2.16")
    assert M("192.0.2.16*", "192.0.2.163")      # 明寫星號＝照字面前綴（使用者自己要的）
    assert not M("*", "192.0.2.1")              # 只有星號不算授權全部


def test_空白與看不懂的寫法一律不命中():
    for p in ("", "   ", "192.0.2.x", "1.2.3.4.5", "192..2"):
        assert not M(p, "192.0.2.16")
    assert not M("192.0.2.16", "")


def test_主機名與IPv6維持舊的字面前綴_既有設定不停擺():
    # 檢核 #1：AD 同步、Dell Unity 的 scope 可能寫主機名
    assert M("unity01.example.test", "unity01.example.test")
    assert M("UNITY", "unity02.example.test")
    assert M("fd00::", "fd00::1")
    assert not M("unity01", "dc01.example.test")


def test_數字範圍不讓主機名鑽前綴():
    # 檢核 #3
    assert not M("192.0.2.", "192.0.2.16.evil.example")
    assert not M("192.0.2.16*", "192.0.2.16.evil.example")
    assert not M("192.0.2.16", "192.0.2.16.evil.example")


def test_CIDR遮罩太寬不算授權():
    # 檢核 #2：少打一碼變 /2、/0 不能變成整個 10.0.0.0/8
    assert not M("192.0.2.16/2", "10.1.2.3")
    assert not M("0.0.0.0/0", "192.0.2.16")
    assert M("192.0.0.0/16", "192.0.200.1")


def test_憑證scope與授權網段走同一套():
    assert cs.scope_allows("192.0.2.16", "192.0.2.16")
    assert not cs.scope_allows("192.0.2.16", "192.0.2.165")
    assert cs.scope_allows("", "192.0.2.165")    # 留空＝通用（舊行為不變）
    assert auto_onboard.matches(["192.0.2.16"], "192.0.2.16")
    assert not auto_onboard.matches(["192.0.2.16"], "192.0.2.165")
    assert auto_onboard.matches(["192.0.2.16", "198.51.100"], "198.51.100.7")
