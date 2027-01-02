"""U152：提交閘門「無大檔進版控」——verify_numbers.py 的暫時放行必須帶上限（600KB），別的檔照舊 500KB。

checks.py 是一支會直接執行的腳本，不能 import；這裡用 ast 只取出常數與 _big_file_over 函式來跑。"""
import ast
from pathlib import Path

CHECKS = Path(__file__).resolve().parents[2] / ".project" / "checks.py"
VN = "APP/asset-module/backend/verify_numbers.py"


def _load():
    tree = ast.parse(CHECKS.read_text(encoding="utf-8"))
    want = {"MAX_TRACKED_KB", "BIG_FILE_ALLOW", "BIG_FILE_CAP_KB", "_big_file_over"}
    body = [n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name in want)
            or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in want for t in n.targets))]
    ns: dict = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(CHECKS), "exec"), ns)  # noqa: S102
    return ns


def test_verify_numbers_518KB_放行():
    ns = _load()
    assert ns["_big_file_over"](VN, 518_143) is False
    assert ns["_big_file_over"](VN, 614_400) is False          # 剛好 600KB 不擋


def test_verify_numbers_超過上限_照擋():
    ns = _load()
    assert ns["_big_file_over"](VN, 614_401) is True
    assert ns["BIG_FILE_CAP_KB"][VN] == 600
    assert VN not in ns["BIG_FILE_ALLOW"], "不可同時放在無上限名單，否則帶上限就失效"


def test_別的檔超過500KB_照擋_白名單原檔不受影響():
    ns = _load()
    assert ns["_big_file_over"]("APP/asset-module/backend/other.py", 512_001) is True
    assert ns["_big_file_over"]("APP/asset-module/backend/other.py", 512_000) is False
    assert ns["_big_file_over"]("APP/asset-module/frontend/package-lock.json", 5_000_000) is False
