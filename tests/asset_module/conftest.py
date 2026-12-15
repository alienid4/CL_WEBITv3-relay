"""資產模組測試共用。

2026-12-14 起收集分派只對「已納管」的主機試 SSH 登入（collect_dispatch._ssh_onboarded）。
既有的分派測試驗的是登入「之後」的判定（banner 自報、寫回已納管、排六樣收集…），
它們的假主機沒有納管紀錄；這裡預設把閘門打開，讓那些測試照原本的情境跑。
要驗閘門本身的測試在模組裡寫 `REAL_SSH_GATE = True`（見 test_ssh_only_onboarded.py）。
"""
import pytest


@pytest.fixture(autouse=True)
def _ssh_gate_open_by_default(request, monkeypatch):
    if getattr(request.module, "REAL_SSH_GATE", False):
        yield
        return
    try:
        import collect_dispatch
    except Exception:  # noqa: BLE001 - 沒有這個模組的測試環境
        yield
        return
    monkeypatch.setattr(collect_dispatch, "_ssh_onboarded", lambda *a, **k: True)
    yield


@pytest.fixture(autouse=True)
def _root_key_deploy_on_by_default(request, monkeypatch):
    """E8（2026-12-15）：「佈 root 收集金鑰」總開關預設開（沒設定＝開，U44 評估中維持現狀）。
    這裡把開關釘成開：既有的納管／root 金鑰測試驗的是開著時的腳本內容與流程，不能因為某台開發機的本機 DB
    剛好被管理員關掉就紅綠不定。要驗開關本身（沒設定＝開、明確關＝不佈＋擋沒 sudo）的測試在模組裡寫
    `REAL_ROOT_KEY_GATE = True`（見 test_e7_e8_backup_rootkey.py）。"""
    if getattr(request.module, "REAL_ROOT_KEY_GATE", False):
        yield
        return
    try:
        import root_key
    except Exception:  # noqa: BLE001 - 沒有這個模組的測試環境
        yield
        return
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    yield
