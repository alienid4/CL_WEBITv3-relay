"""全套（pytest）也要跑前端測試（vitest）。

起因（2026-12-06）：部署前的全套關卡只跑 pytest，前端 vitest 沒人跑，壞掉的前端測試累積到 33 個都沒發現；
同一晚又因為系統履歷頁換頁籤、測試沒跟上。這支把 `npx vitest run` 包進 pytest，全套綠＝前端測試也綠。
沒有 node／node_modules 的機器（例：乾淨的打包環境）跳過，並寫明原因。
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

FE = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "frontend"
NPX = shutil.which("npx") or shutil.which("npx.cmd")

pytestmark = pytest.mark.skipif(not NPX or not (FE / "node_modules").exists(),
                                reason="沒有 npx 或 frontend/node_modules，前端測試在有 node 的機器跑")


# vitest 預設單一測試 5 秒就算逾時。後端整套平行（-n auto、16 個行程）同時跑時，掛元件的前端規格會被搶不到 CPU，
# 沒有任何斷言錯誤卻報 "Test timed out in 5000ms"（2026-12-21 兩次整套各 15、6 支，單獨跑全過；W-U161-A 重現）。
# 這裡只放寬「單項逾時」，斷言一個都沒動；真的卡死仍由外層 timeout=900 擋。
_SLOW_BOX_TIMEOUT_MS = "30000"


def test_前端_vitest_全部通過():
    env = {**os.environ, "CI": "1", "FORCE_COLOR": "0"}
    p = subprocess.run([NPX, "vitest", "run", "--reporter=dot",
                        f"--testTimeout={_SLOW_BOX_TIMEOUT_MS}", f"--hookTimeout={_SLOW_BOX_TIMEOUT_MS}"], cwd=FE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900, env=env)
    out = (p.stdout + p.stderr)
    fails = [ln.strip() for ln in out.splitlines() if ln.strip().startswith(("FAIL", "×"))][:15]
    assert p.returncode == 0, "前端測試沒過：\n" + "\n".join(fails or out.splitlines()[-30:])
