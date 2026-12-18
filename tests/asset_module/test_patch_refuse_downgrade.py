"""公司包的更新程式（patch.sh）遇到比這台舊的包要拒絕（U130）。

起因：2026-12-18 08:31 正式機被拿 12-11 的舊包（2.102.0）套在 2.121.0 上，
更新程式沒擋就照做，把一批檔蓋回舊內容。完整安裝包 install.sh 早有「不准默默降版」。

做法：取真正的 PATCH_SH 樣板，截到「[ id -u = 0 ]」那一行為止（含檢查、不含備份與換檔），
補一行 REACHED 標記，用 bash 實跑。沒印 REACHED ＝ 被擋；沒有 patch_backup_* 目錄 ＝ 什麼都沒動。
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".project"))

try:
    import make_patch as mp
except ImportError:  # pragma: no cover - relay 快照裡沒有 make_patch
    pytest.skip("make_patch 不在 relay 快照裡，本測試只在主 repo 執行",
                allow_module_level=True)

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="沒有 bash")

CUT = '[ "$(id -u)" = "0" ]'


def _snippet() -> str:
    text = mp.PATCH_SH
    assert CUT in text, "樣板裡找不到 id -u 那一行，測試需要跟著改"
    head = text.split(CUT, 1)[0]
    return head + 'echo REACHED_CHECKPOINT\n'


def _run(tmp_path: Path, old, new, env_extra=None):
    app = tmp_path / "app"
    data = tmp_path / "data"
    here = tmp_path / "pack_20261211_v2.102.0"
    (app / "backend").mkdir(parents=True)
    (here / "files" / "backend").mkdir(parents=True)
    data.mkdir()
    if old is not None:
        (app / "backend" / "version.json").write_text('{"version": "%s"}' % old, encoding="utf-8")
    (here / "files" / "backend" / "version.json").write_text('{"version": "%s"}' % new, encoding="utf-8")
    extra = dict(env_extra or {})
    prelude = extra.pop("_PRELUDE", "")
    snip = _snippet()
    if prelude:  # 插在 shebang 之後、樣板之前
        first, rest = snip.split("\n", 1)
        snip = first + "\n" + prelude + rest
    (here / "patch.sh").write_text(snip, encoding="utf-8", newline="\n")
    env = {"PATH": __import__("os").environ["PATH"], "WEBIT_APP": app.as_posix(),
           "WEBIT_DATA": data.as_posix(), "WEBIT_RUNTIME": (tmp_path / "rt").as_posix()}
    env.update(extra)
    r = subprocess.run([BASH, (here / "patch.sh").as_posix()], env=env, capture_output=True,
                       encoding="utf-8", errors="replace")
    out = r.stdout + r.stderr
    backups = list(data.glob("patch_backup_*"))
    return r.returncode, out, backups


def test_older_pack_on_newer_machine_is_refused(tmp_path):
    rc, out, backups = _run(tmp_path, "2.121.0", "2.102.0")
    assert rc != 0
    assert "REACHED_CHECKPOINT" not in out
    assert "2.121.0" in out and "2.102.0" in out
    assert "pack_20261211_v2.102.0" in out
    assert "拿錯包" in out and "什麼都還沒動" in out
    assert "WEBIT_ALLOW_DOWNGRADE=1" in out
    assert backups == []


def test_allow_downgrade_env_passes_this_check(tmp_path):
    rc, out, _ = _run(tmp_path, "2.121.0", "2.102.0", {"WEBIT_ALLOW_DOWNGRADE": "1"})
    assert "REACHED_CHECKPOINT" in out


def test_same_version_not_blocked(tmp_path):
    rc, out, _ = _run(tmp_path, "2.121.0", "2.121.0")
    assert "REACHED_CHECKPOINT" in out
    assert "版號相同" in out


def test_normal_upgrade_not_blocked(tmp_path):
    rc, out, _ = _run(tmp_path, "2.102.0", "2.121.0")
    assert "REACHED_CHECKPOINT" in out


def test_numeric_order_not_string_order(tmp_path):
    rc, out, _ = _run(tmp_path, "2.99.0", "2.100.0")
    assert "REACHED_CHECKPOINT" in out, "2.99.0 → 2.100.0 是升級"
    rc, out, backups = _run(tmp_path / "b", "2.100.0", "2.99.0")
    assert rc != 0 and "REACHED_CHECKPOINT" not in out, "2.100.0 → 2.99.0 是降版"
    rc, out, _ = _run(tmp_path / "c", "1.9.0", "1.10.0")
    assert "REACHED_CHECKPOINT" in out


def test_empty_old_version_not_blocked(tmp_path):
    rc, out, _ = _run(tmp_path, None, "2.102.0")
    assert "REACHED_CHECKPOINT" in out


def _fake_sort_env(tmp_path: Path) -> dict:
    """假的 sort：收到 -V 就回非 0、不輸出；其他參數轉給真的 sort。"""
    real = shutil.which("sort")
    d = tmp_path / "fakebin"
    d.mkdir()
    (d / "sort").write_text(
        '#!/usr/bin/env bash\nfor a in "$@"; do [ "$a" = "-V" ] && exit 2; done\n'
        'exec "%s" "$@"\n' % Path(real).as_posix(), encoding="utf-8", newline="\n")
    # Linux 的 bash 會略過 PATH 裡沒有執行權限的檔，改用真的 sort；Windows Git Bash 不看執行位元
    (d / "sort").chmod(0o755)
    # Git Bash 會把自己的 /usr/bin 排到 PATH 最前面，BASH_ENV 也不可靠；
    # 所以在腳本第一行（樣板之前）把假 sort 目錄放回 PATH 最前面。樣板本身一個字不動。
    # PATH 用冒號分隔，所以 C:/ 要換成 /c/ 寫法。
    px = d.as_posix()
    if len(px) > 1 and px[1] == ":":
        px = "/" + px[0].lower() + px[2:]
    return {"_PRELUDE": 'PATH="%s:$PATH"\n' % px}


def test_sort_v_unusable_refuses_with_own_message(tmp_path):
    env = _fake_sort_env(tmp_path)
    # 防呆：先確認假 sort 真的被用到，否則這支測試會悄悄變成在測真的 sort
    probe = subprocess.run([BASH, "-c", env["_PRELUDE"] + "sort -V </dev/null; echo rc=$?"],
                           capture_output=True, encoding="utf-8", errors="replace")
    assert "rc=2" in probe.stdout, "假 sort 沒生效，測試環境有問題：" + probe.stdout + probe.stderr
    rc, out, backups = _run(tmp_path / "w", "2.121.0", "2.122.0", env)
    assert rc != 0
    assert "REACHED_CHECKPOINT" not in out
    assert backups == []
    assert "sort -V" in out and "無法比較" in out
    assert "還新" not in out and "拿錯包" not in out
    assert "什麼都還沒動" in out and "WEBIT_ALLOW_DOWNGRADE=1" in out
    rc, out, _ = _run(tmp_path / "w2", "2.121.0", "2.122.0",
                      {**env, "WEBIT_ALLOW_DOWNGRADE": "1"})
    assert "REACHED_CHECKPOINT" in out


def test_check_is_before_backup_and_mkdir():
    text = mp.PATCH_SH
    pos = text.index("WEBIT_ALLOW_DOWNGRADE")
    assert pos < text.index('mkdir -p "$BACKUP"')
    assert pos < text.index("[1/5]")
