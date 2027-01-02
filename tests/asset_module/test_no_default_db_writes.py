"""測試不可以寫到預設資料庫（工作區的 backend/data/asset.db；正式環境同一個預設路徑就是真的庫）。

另起一個測試行程，把 ``db.DEFAULT_DB_PATH`` 換成暫存夾裡一個不存在的哨兵檔，跑曾經開到預設庫的案例，
跑完哨兵檔仍然不存在。用哨兵而不是比對工作區那個檔的 sha256：整套平行跑時別的行程可能同時在寫它，
而且開了卻寫出一樣的內容時 sha256 看不出來。

只守 test_onboard_verify.py 與 test_win_onboard.py（2026-12-31）；其他會開預設庫的測試另排。
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_HERE = Path(__file__).resolve().parent

#: test_win_onboard.py 用整支的 autouse 夾具擋，挑走到納管與走到端點的各一個代表
CASES = [
    "test_onboard_verify.py::test_verify_success_returns_hostname_and_os",
    "test_win_onboard.py::test_納管_登入記管理員_排進全部收集_健康快照",
    "test_win_onboard.py::test_端點_取消納管要確認_IP格式錯回400",
]

_RUNNER = """
import sys, threading
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import db
db.DEFAULT_DB_PATH = Path(sys.argv[2])
import pytest
rc = pytest.main(sys.argv[3:])
for t in threading.enumerate():          # 背景收集執行緒可能在測試結束後才開庫：等它
    if t is not threading.current_thread():
        t.join(20)
sys.exit(rc)
"""


def test_這兩支測試不開預設資料庫(tmp_path):
    sentinel = tmp_path / "default" / "asset.db"
    sentinel.parent.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("ASSET_DB_PATH", "PYTEST_ADDOPTS")}
    r = subprocess.run(
        [sys.executable, "-c", _RUNNER, str(ROOT / "APP" / "asset-module" / "backend"), str(sentinel),
         *[str(_HERE / c) for c in CASES], "-q", "-p", "no:cacheprovider", f"--basetemp={tmp_path / 'bt'}"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert f"{len(CASES)} passed" in r.stdout, r.stdout[-2000:]
    assert not sentinel.exists(), "有案例開了預設資料庫（沒設 ASSET_DB_PATH，或背景收集沒換掉）"
