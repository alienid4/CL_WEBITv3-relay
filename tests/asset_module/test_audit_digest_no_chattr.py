"""U170：測試期間稽核摘要檔不可以被下 ``chattr +a``（Linux 上 root 跑測試會留下刪不掉的暫存檔）。

閘門在 ``tests/conftest.py``。這支刻意不放在 test_audit_digest.py：那支自己就把 chattr 關掉了，
放在裡面測不出共用設定有沒有生效。在 Windows 上也要測得到，所以把 audit_digest 看到的
os／shutil／subprocess 換成「有 chattr 的 Linux」。
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import audit_digest as ad  # noqa: E402


class _PosixOs:
    name = "posix"

    def __getattr__(self, item):
        return getattr(os, item)


def test_建立紀錄檔不呼叫_chattr(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(ad, "os", _PosixOs())
    monkeypatch.setattr(ad, "shutil", SimpleNamespace(which=lambda name: "/usr/bin/chattr"))
    monkeypatch.setattr(ad, "subprocess", SimpleNamespace(run=lambda args, **kw: ran.append(args)))
    path = tmp_path / ad.LOG_NAME
    ad._append(path, b"x\n")
    assert path.read_bytes() == b"x\n"
    assert ran == []
