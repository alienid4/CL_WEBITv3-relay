"""2.123.0 B1：補跑結果判讀（scan_service._catchup_result）只把 failed is True 當失敗。

起因：2.122.x 審查留下的小加固——補跑函式若在成功結果裡放「失敗台數」（整數）會被當成整體失敗；
failed=True 但沒附原因時，原因欄會出現字串 None。
"""
from __future__ import annotations

import pytest

import scan_service


def test_failed_是台數_其他正常_不算失敗():
    assert scan_service._catchup_result({"targets": 5, "saved": 2, "failed": 3}) == (True, "")


def test_failed_是零_不算失敗():
    assert scan_service._catchup_result({"targets": 5, "saved": 5, "failed": 0}) == (True, "")


def test_failed_是True_沒附原因_用預設字():
    ok, detail = scan_service._catchup_result({"targets": 0, "saved": 0, "failed": True})
    assert ok is False
    assert detail == "補跑失敗（未附原因）"
    assert "None" not in detail


def test_failed_是True_有error_用error():
    assert scan_service._catchup_result({"failed": True, "error": "讀不到名單"}) == (False, "讀不到名單")


@pytest.mark.parametrize("res, expect", [
    ({"status": "failed"}, (False, "failed")),
    ({"status": "error", "message": "壞了"}, (False, "壞了")),
    ({"ok": False, "error": "連不上"}, (False, "連不上")),
    ({"error": "x"}, (False, "x")),
    ({"refused": True}, (True, "refused")),
    ({"refused": True, "failed": True}, (True, "refused")),
    ({"status": "ok"}, (True, "")),
    (None, (True, "")),
    (False, (False, "補跑函式回傳 False")),
])
def test_原本的情況行為不變(res, expect):
    assert scan_service._catchup_result(res) == expect


def test_ok_False_沒附任何原因_也不出現None():
    ok, detail = scan_service._catchup_result({"ok": False})
    assert ok is False and detail == "補跑失敗（未附原因）"
