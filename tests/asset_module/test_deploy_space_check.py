"""W-U160-A／R1：deploy.sh 開始前檢查剩餘磁碟空間；跑 pytest 的暫存只留失敗的。

起因：2026-12-21 內部測試機部署 2.127.0，磁碟只剩 4.7G，[2c/7] 全套測試的暫存把磁碟塞滿（No space left on device）。
釘住：不夠就在動任何東西之前中止（離開碼非 0、訊息有剩多少與需要多少）、前端有改動時開始前就把建置需求算進去、
中段重查的訊息不說謊、封裝安裝（非經安裝程式）只警告不擋、經安裝程式呼叫則照擋、略過開關有效、腳本裡沒有為了騰空間而刪檔的指令。

bash 的行為測試是真的執行 deploy.sh 裡 SPACE_CHECK 那一段：用 stdin 餵位元組（不傳 Windows 路徑給 bash；WSL 的 bash
吃不下），df／git／node 用函式假造；每次都在 mktemp 的資料夾裡做事並在結束時清掉。
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "APP" / "asset-module" / "deploy.sh"
SRC = DEPLOY.read_text(encoding="utf-8")

BEGIN = "# >>> SPACE_CHECK_BEGIN"
END = "# <<< SPACE_CHECK_END"
CALL = "# --- 開始前檢查（呼叫）---"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")


def _block() -> str:
    a = SRC.index(BEGIN)
    return SRC[a:SRC.index(END, a)]


def _defs() -> str:
    """門檻變數與函式（不含最後那段『呼叫』）。"""
    b = _block()
    return b[: b.index(CALL)]


def _call() -> str:
    b = _block()
    return b[b.index(CALL):]


def _run(script: str):
    r = subprocess.run(["bash", "-s"], input=script.encode("utf-8"), capture_output=True)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


# 假的 df（依路徑回不同掛載點）、git、node。AV_*＝剩餘 MB，MT_*＝掛載點；預設全部同一個掛載點 /fake、剩 AV。
PRE = r'''set -euo pipefail
_T=$(mktemp -d)
trap 'rm -rf "$_T"' EXIT
mkdir -p $_T/repo/APP/asset-module/frontend $_T/repo/tests $_T/data $_T/tmp
APP=$_T/repo/APP/asset-module; DATA=$_T/data; VENV=$_T/venv; TMPDIR=$_T/tmp
API_BASE=http://10.99.0.1:8000
AV=100000; MT=/fake; CAP=1; FAKE_DF_FAIL_DATA=0
# 固定時鐘：台北時間星期一 10:00（不在平日 07:00–09:30 不部署時段內）。這一組測試只取 deploy.sh 空間檢查那一段，
# 本來不會走到開頭的時段判斷；先固定好，之後有人把時段判斷帶進這一段，也不會依賴「現在幾點」。
date() { case "$*" in *%u*) echo "${FAKE_CLOCK:-1 1000 2026-12-21 10:00}";; *) command date "$@";; esac; }
AV_T=; AV_A=; AV_D=; MT_T=; MT_A=; MT_D=
df() {
  local p="${@: -1}" av mt
  case "$p" in
    "$DATA"*) [ "$FAKE_DF_FAIL_DATA" = 1 ] && return 1; av=${AV_D:-$AV}; mt=${MT_D:-$MT};;
    "$_T/repo"*) av=${AV_A:-$AV}; mt=${MT_A:-$MT};;
    *) av=${AV_T:-$AV}; mt=${MT_T:-$MT};;
  esac
  printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/mapper/x y 99999999 1 %s %s%% %s\n' "$((av * 1024))" "$CAP" "$mt"
}
FAKE_GIT_RC=0; FAKE_FE_TREE=abc123; FAKE_FE_DIRTY=
git() {
  echo "${GIT_OPTIONAL_LOCKS:-UNSET} $*" >> "$_T/gitenv.log"
  case "$*" in
    *"rev-parse --is-inside-work-tree"*) [ "$FAKE_GIT_RC" = 0 ] && echo true; return "$FAKE_GIT_RC";;
    *"rev-parse HEAD:./"*) echo "$FAKE_FE_TREE";;
    *"status --porcelain"*) printf '%s' "$FAKE_FE_DIRTY";;
    *) return 1;;
  esac
}
node() { echo v20.0.0; }
# 前端「沒改」的狀態：有 node_modules（不是離線包）、.output 完整、stamp 跟現況一致
fe_unchanged() {
  mkdir -p $APP/frontend/node_modules $APP/frontend/.output/server/node_modules/vue-bundle-renderer
  : > $APP/frontend/.output/server/index.mjs
  echo "tree=abc123 node=v20.0.0 api=$API_BASE" > $DATA/frontend_build.stamp
}
'''


def _script(body: str, with_defs: bool = True) -> str:
    return PRE + (_defs() if with_defs else "") + "\n" + body + "\n"


def _early(body: str):
    """跑完整的「開始前檢查」那段（含 exit 1），成功時印 PASSED。"""
    return _run(_script(body + "\n" + _call() + '\necho PASSED\necho "STATUS=[$SPACE_STATUS]"\n'))


# ───────────────────────── 讀腳本文字 ─────────────────────────

def test_檢查在所有動作之前():
    i = SRC.index(BEGIN)
    assert i < SRC.index('echo "===== [1/7]')
    assert i < SRC.index('mkdir -p "$DATA"')
    assert i < SRC.index('echo "===== [2c/7]')
    assert i < SRC.index("npm ci")
    assert SRC.index('if [ -z "${API_HOST:-}" ]') < i
    assert "_space_early_main || exit 1" in _call()


def test_略過開關_門檻變數集中_純參數展開():
    blk = _block()
    assert "WEBIT_SKIP_SPACE_CHECK" in blk and "df -P" in blk
    code = "\n".join(l for l in blk.splitlines() if not l.lstrip().startswith("#"))
    assert "<<<" not in code, "here-string 在 bash 4.4 會建暫存檔，磁碟 0 位元組時會先失敗"
    # 預設值：主管定的 5000／10000／1500／1500／1000／500，皆可被環境變數覆寫
    for name, v in (("TESTS_FULL_FAILED_ONLY", 5000), ("TESTS_FULL", 10000), ("TESTS_REMAIN", 1500), ("BUILD", 1500), ("DATA", 1000), ("BASE", 500)):
        assert f'WEBIT_MIN_FREE_MB_{name}="${{WEBIT_MIN_FREE_MB_{name}:-{v}}}"' in blk
    assert "沒有在 Linux 實量" in blk


def test_空間檢查那段沒有任何刪檔指令():
    code = "\n".join(l for l in _block().splitlines() if not l.lstrip().startswith("#"))
    for pat in (r"\brm\b", r"\brmdir\b", r"\bunlink\b", r"-delete\b", r"\bshred\b", r"\btruncate\b", r"rmtree", r"\bmv\b", r"\bfind\b"):
        assert not re.search(pat, code), f"空間檢查那段出現了不該有的指令：{pat}"


def test_前端重建判斷只有一份_檢查與_4_7_共用():
    assert SRC.count('_FE_TREE="$(GIT_OPTIONAL_LOCKS=0 git -C') == 1
    assert SRC.count("_frontend_build_needed") >= 4          # 定義＋開始前＋跑全套前＋[4/7]
    assert "if ! _frontend_build_needed; then" in SRC          # [4/7]
    assert "_frontend_is_prebuilt" in SRC.split('echo "===== [4/7]')[1]


def test_全套與前端重建前各有一次保險重查_訊息不說什麼都沒改():
    assert '"跑全套測試前" mid' in SRC and '"前端重建前" mid' in SRC
    assert SRC.index('"跑全套測試前" mid') < SRC.index("-m pytest -q $PAR $PYTMP tests")
    assert SRC.index('"前端重建前" mid') < SRC.index("npm ci --no-audit")
    # 只有開始前才可能講「尚未開始、什麼都沒改」：_space_check 的 early 一處＋門檻非數字／前導 0 兩處（都在開始前檢查裡）
    assert SRC.count("部署尚未開始、什麼都沒改") == 2
    mid = SRC[SRC.index('echo "!! 磁碟剩餘空間不夠，部署已經進行到一半'):][:300]
    assert "什麼都沒改" not in mid
    # 跑全套前那次要把前端建置需求一起算
    seg = SRC[SRC.index("動手前用「確定要跑全套」"):SRC.index('"跑全套測試前" mid')]
    assert "_frontend_build_needed" in seg


def test_pytest暫存只留失敗的_兩處呼叫都帶_版本判斷共用():
    assert '-m pytest -q -p no:cacheprovider $PAR $PYTMP "@$_REMAIN"' in SRC
    assert "-m pytest -q $PAR $PYTMP tests" in SRC
    assert 'if _space_retention_ok "$VENV/bin/python"; then' in SRC
    assert "v>=(7,3)" in _block()


def test_結尾摘要有略過空間檢查的顯示_且被擋時的略過指令不寫死_deploy_sh():
    tail = SRC[SRC.index('echo "端到端　:'):]
    assert '空間檢查: ${SPACE_STATUS}' in tail[:400]
    blk = _block()
    assert "SPACE_STATUS=" in blk
    assert "bash $(basename" not in blk and "bash deploy.sh" not in blk


def test_離線與封裝判斷沿用既有依據():
    blk = _block()
    assert '[ -d "$APP/wheels" ]' in blk                              # [2c/7] 的離線包依據
    assert "-c safe.directory='*' rev-parse --is-inside-work-tree" in blk    # [4/7]／[4.5/7] 的 git 工作區依據


def test_通過證明預檢只讀_用同一份判斷函式_不呼叫check():
    blk = _block()
    assert '"$_py" -B -c' in blk                                      # -B：不寫 .pyc，不動 .project/
    for fn in ("key_of", "trees", "dirty", "validate"):
        assert f"p.{fn}(" in blk
    code = "\n".join(l for l in blk.splitlines() if not l.lstrip().startswith("#"))
    assert "pass_stamp.py check" not in code and "--remainder" not in code


@needs_bash
def test_語法正確():
    rc, out, err = _run("bash -n /dev/stdin <<'EOS'\n" + SRC + "\nEOS\n")
    assert rc == 0, err


# ───────────────────────── 真的執行那段 bash ─────────────────────────

@needs_bash
def test_開始前空間不夠_repo部署_中止且離開碼非0_訊息有剩多少與需要多少():
    rc, out, err = _early("AV=1024\nexport WEBIT_SKIP_TESTS=1\n")
    assert rc != 0 and "PASSED" not in out
    assert "部署尚未開始、什麼都沒改" in err
    assert "剩 1024 MB" in err and "這次需要約 3000 MB" in err and "掛載點 /fake" in err
    assert "怎麼處理" in err and "WEBIT_SKIP_SPACE_CHECK=1" in err
    assert "bash deploy.sh" not in err and "照原本的方式重跑" in err


@needs_bash
def test_封裝安裝空間不夠_只警告_離開碼0_結尾摘要有值():
    rc, out, err = _early("AV=1024\nFAKE_GIT_RC=1\nexport WEBIT_SKIP_TESTS=1\n")
    assert rc == 0 and "PASSED" in out, err
    assert "只警告、不中止" in err and "剩 1024 MB" in err
    assert "部署尚未開始" not in err
    assert "STATUS=[⚠ 空間不足但封裝安裝只警告" in out


@needs_bash
@pytest.mark.parametrize("git_rc", [1, 0])        # 1＝封裝（沒有 git 工作區）；0＝git 工作區，兩種都一樣擋
def test_經安裝程式呼叫_空間不夠_封裝安裝也擋_訊息照實(git_rc):
    base = f"export WEBIT_INSTALL_SPACE_GUARD=1\nexport WEBIT_INSTALL_WORK=/w/install\nAV=1024\nFAKE_GIT_RC={git_rc}\nexport WEBIT_SKIP_TESTS=1\n"
    rc, out, err = _early(base + "export WEBIT_REINSTALL=1\n")
    assert rc != 0 and "PASSED" not in out and "STATUS=" not in out
    assert "只警告" not in err and "部署尚未開始、什麼都沒改" not in err
    assert "deploy.sh 本身還沒做任何事" in err                                    # 開頭被擋（early）才可以這樣說
    # 重裝：照 setup.sh 的 ERR trap → install.sh die → rollback_install 的實際行為寫；不可說 setup.sh 會照常往下走
    assert "這是重裝" in err and "已停服務、備份了舊版（/w/install/backup_*）" in err
    assert "ERR trap 立刻中止" in err and "立刻自動還原到舊版" in err and "還原本身也要空間" in err and "不要重複執行 install.sh" in err
    assert "會照常往下走" not in err and "最後自驗" not in err and "不檢查 deploy.sh 的離開碼" not in err
    assert "剩 1024 MB" in err and "掛載點 /fake" in err
    assert "sudo WEBIT_SKIP_SPACE_CHECK=1 bash" in err and "sudo env WEBIT_SKIP_SPACE_CHECK=1" in err
    rc, out, err = _early(base)                                                   # 沒有 WEBIT_REINSTALL＝全新安裝
    assert rc != 0
    assert "這是全新安裝" in err and "沒有服務被停" in err and "不會自動還原" in err and "清出空間後重跑原本的安裝指令" in err
    assert "已停服務" not in err and "備份了舊版" not in err and "自動還原到舊版" not in err    # 全新安裝不可說停了服務
    assert "/opt/webit3" not in err                                              # 路徑用變數，不寫死
    rc, out, err = _early(base.replace("AV=1024", "AV=100000"))                   # 空間夠就照常過
    assert rc == 0 and "PASSED" in out


@needs_bash
def test_經安裝程式呼叫_中段被擋_不可蓋成開頭被擋的說法():
    body = ('export WEBIT_INSTALL_SPACE_GUARD=1 WEBIT_REINSTALL=1\nFAKE_GIT_RC=1\nAV=1\n'
            '_space_check 0 1500 "前端重建前" mid "[1/7] 資料夾已建立、[2/7] 後端 venv 已安裝" && echo OK || echo RC=$?\n')
    rc, out, err = _run(_script(body))
    assert "RC=1" in out
    assert "進行到一半被擋下" in err and "已經做完的：[1/7] 資料夾已建立" in err
    assert "deploy.sh 本身還沒做任何事" not in err and "在開頭被擋下" not in err


@needs_bash
def test_沒有安裝程式的標記_封裝安裝仍只警告_patch_sh與手動執行不受影響():
    # patch.sh 在停服務、換檔「之後」才呼叫 deploy.sh 且沒有回滾；這時擋下只會把服務留在停止狀態
    rc, out, err = _early("AV=1024\nFAKE_GIT_RC=1\nexport WEBIT_SKIP_TESTS=1\nexport WEBIT_INSTALL_SPACE_GUARD=0\n")
    assert rc == 0 and "PASSED" in out and "只警告、不中止" in err


@needs_bash
def test_帶wheels的離線包也只警告_且不為測試預留空間():
    rc, out, err = _early("AV=1400\nmkdir -p $APP/wheels\n")
    assert rc == 0 and "PASSED" in out
    # 沒有測試需求：資料 1000＋基本 500＋建置 1500＝3000 才不夠；若錯把測試算進去，需求會是 13000 以上
    assert "這次需要約 3000 MB" in err


@needs_bash
def test_前端有改動時_開始前檢查就把建置需求算進去():
    base = "fe_unchanged\nexport WEBIT_SKIP_TESTS=1\nAV=2000\n"
    rc, out, err = _early(base)                                   # 前端沒改：只要 資料 1000＋基本 500＝1500，剩 2000 夠
    assert rc == 0 and "PASSED" in out, err
    rc2, out2, err2 = _early(base + "FAKE_FE_TREE=zzz999\n")      # 前端有改動：多算建置 1500＝3000，剩 2000 不夠
    assert rc2 != 0 and "PASSED" not in out2
    assert "部署尚未開始" in err2 and "這次需要約 3000 MB" in err2 and "前端建置 1500 MB" in err2
    rc3, out3, err3 = _early(base + "FAKE_FE_DIRTY=' M x.vue'\n")  # 工作區有未提交改動：也要重建
    assert rc3 != 0 and "前端建置 1500 MB" in err3
    rc4, out4, err4 = _early(base + "export WEBIT_FORCE_BUILD=1\n")
    assert rc4 != 0 and "前端建置 1500 MB" in err4


@needs_bash
def test_離線預建產物_不重建前端():
    rc, out, err = _early("mkdir -p $APP/frontend/.output\nexport WEBIT_SKIP_TESTS=1\nAV=1600\n")
    assert rc == 0 and "PASSED" in out, err


@needs_bash
def test_這次要跑什麼測試_估算():
    def need(setup):
        rc, out, err = _run(_script(setup + '\n_space_tests_need\n'))
        assert rc == 0, err
        return out.strip()
    assert need("") == "10000"                                                   # 沒證明 → 全套（查不到 pytest 版本 → 10000）
    assert need("export WEBIT_SKIP_TESTS=1") == "0"
    assert need("mkdir -p $APP/wheels") == "0"                                   # 離線包
    assert need("rmdir $_T/repo/tests") == "0"                                   # 不是完整 repo
    assert need("_space_stamp_ok() { return 0; }") == "1500"                     # 有對得上的證明 → 只補跑
    assert need("_space_stamp_ok() { return 0; }\nexport WEBIT_FORCE_TESTS=1") == "10000"
    assert need("_space_stamp_ok() { return 1; }") == "10000"                    # 證明對不上 → 全套
    assert need("mkdir -p $DATA/test_pass") == "10000"                           # 目錄在不等於有證明（預檢真的跑，找不到證明 → 全套）


@needs_bash
def test_pytest支援只留失敗的_全套門檻5000_否則10000():
    mk = 'mkdir -p $VENV/bin; printf "#!/bin/sh\\nexit %s\\n" {rc} > $VENV/bin/python; chmod +x $VENV/bin/python\n'
    rc, out, err = _run(_script(mk.format(rc=0) + "_space_full_mb\n"))
    assert rc == 0 and out.strip() == "5000", err
    rc, out, err = _run(_script(mk.format(rc=1) + "_space_full_mb\n"))
    assert rc == 0 and out.strip() == "10000", err


@needs_bash
def test_中段重查_訊息照實_不說什麼都沒改():
    body = '_space_check 100000 1500 "跑全套測試前" mid "[1/7] 資料夾已建立、[2/7] 後端 venv 已安裝" && echo OK || echo "RC=$?"\n'
    rc, out, err = _run(_script("AV=2000\n" + body))
    assert "RC=1" in out
    assert "什麼都沒改" not in err and "尚未開始" not in err
    assert "已經進行到一半" in err and "已經做完的：[1/7] 資料夾已建立" in err
    assert "服務還沒重啟" in err and "照原本的方式重跑" in err


@needs_bash
def test_不同掛載點分開算_不會無腦加總():
    # 測試暫存要 10000（剩 12000 夠）、程式 2000（剩 2000 剛好夠）、資料要 1000（剩 600 不夠）→ 只有資料那個掛載點被點名
    body = ("AV_T=12000; MT_T=/m_tmp; AV_A=2000; MT_A=/m_app; AV_D=600; MT_D=/m_data\n"
            "_space_check 10000 1500 x early && echo OK || echo RC=$?\n")
    rc, out, err = _run(_script(body))
    assert "RC=1" in out
    assert "掛載點 /m_data" in err and "剩 600 MB" in err and "需要約 1000 MB" in err
    assert "掛載點 /m_tmp" not in err and "掛載點 /m_app" not in err


@needs_bash
def test_同一掛載點的需求加總():
    body = "AV=%d\n_space_check 10000 1500 x early && echo OK || echo RC=$?\n"
    rc, out, err = _run(_script(body % 11000))
    assert "RC=1" in out and "需要約 13000 MB" in err
    rc, out, err = _run(_script(body % 14000))
    assert "OK" in out


@needs_bash
def test_asset_db三倍有算進資料庫那一格():
    pre = "export WEBIT_MIN_FREE_MB_DATA=10 WEBIT_MIN_FREE_MB_BASE=0\nhead -c 5242880 /dev/zero > $DATA/asset.db\n"   # 5MB → 3 倍 15MB
    rc, out, err = _run(_script(pre + "AV=14\n_space_check 0 0 x early && echo OK || echo RC=$?\n"))
    assert "RC=1" in out and "需要約 15 MB" in err and "asset.db 約 5 MB 的 3 倍" in err
    rc, out, err = _run(_script(pre + "AV=15\n_space_check 0 0 x early && echo OK || echo RC=$?\n"))
    assert "OK" in out


@needs_bash
def test_掛載點含空白不被截斷():
    rc, out, err = _run(_script('AV=7; MT="/mnt/my data disk"\n_space_df /\n_space_check 0 0 x early && echo OK || echo RC=$?\n'))
    assert "7168 /mnt/my data disk" in out                         # _space_df 本身：剩餘 KB＋整段掛載點（裝置名也含空白）
    assert "RC=1" in out and "掛載點 /mnt/my data disk（" in err


@needs_bash
def test_門檻不是數字_開始前中止_訊息清楚_沒有算術語法錯():
    rc, out, err = _early("export WEBIT_MIN_FREE_MB_BUILD=10G\n")
    assert rc != 0 and "PASSED" not in out
    assert "WEBIT_MIN_FREE_MB_BUILD" in err and "不是純數字" in err and "10G" in err
    assert "syntax error" not in err and "operand expected" not in err


@needs_bash
def test_略過開關有效_印醒目一行_並留下結尾摘要用的值():
    rc, out, err = _early("AV=1\nexport WEBIT_SKIP_SPACE_CHECK=1\n")
    assert rc == 0 and "PASSED" in out
    assert "⚠️⚠️ WEBIT_SKIP_SPACE_CHECK=1" in out and "略過磁碟空間檢查" in out
    assert "STATUS=[⚠ 已略過磁碟空間檢查（WEBIT_SKIP_SPACE_CHECK=1）]" in out


@needs_bash
def test_門檻可用環境變數覆寫():
    env = "export WEBIT_MIN_FREE_MB_TESTS_FULL=1 WEBIT_MIN_FREE_MB_BUILD=1 WEBIT_MIN_FREE_MB_DATA=1 WEBIT_MIN_FREE_MB_BASE=1\nAV=100\n"
    rc, out, err = _early(env)
    assert rc == 0 and "PASSED" in out, err


@needs_bash
def test_最占空間只列自己的pytest暫存_沒有就不印空清單():
    mk = ('me=$(id -un)\nmkdir -p "$TMPDIR/pytest-of-$me/pytest-7" "$TMPDIR/pytest-of-someone_else/pytest-9"\n'
          'head -c 3145728 /dev/zero > "$TMPDIR/pytest-of-$me/pytest-7/f"\nhead -c 3145728 /dev/zero > "$TMPDIR/pytest-of-someone_else/pytest-9/f"\n')
    run = "AV=1\n_space_check 0 0 x early && echo OK || echo RC=$?\n"
    rc, out, err = _run(_script(mk + run))
    assert "RC=1" in out and "pytest-7" in err and "someone_else" not in err
    rc, out, err = _run(_script(run))                              # 沒有任何 pytest 暫存
    assert "RC=1" in out and "最占空間" not in err


@needs_bash
def test_df讀不到時不擋_只警告():
    rc, out, err = _run(_script("df() { return 1; }\nexport WEBIT_SKIP_TESTS=1\n" + _call() + "\necho PASSED\n"))
    assert rc == 0 and "PASSED" in out
    assert "無法檢查" in err


# ───────────────────────── R2 補單 ─────────────────────────

# 真的 python（python3 在 Windows 可能是商店捷徑，要實際能跑才算）；找不到就整個測試跳過
FIND_PY = r'''_PY=""
for c in python3 python; do
  if "$c" -c "import sys" >/dev/null 2>&1; then _PY="$(command -v "$c")"; break; fi
done
[ -n "$_PY" ] || { echo NOPY; exit 0; }
mkdir -p $VENV/bin
'''


def _skip_if_nopy(out):
    if "NOPY" in out:
        pytest.skip("這台 bash 裡找不到可執行的 python")


@needs_bash
@pytest.mark.parametrize("ver,expect", [("7.2.9", "10000"), ("7.3.0", "5000"), ("9.1.1", "5000"), (None, "10000")])
def test_pytest版本判斷_真的跑內嵌python(ver, expect):
    # ver=None：一定匯入不到 pytest（假模組一匯入就 raise ImportError，且排在 PYTHONPATH 最前面；不靠「這台沒裝 pytest」）
    body_ = ('__version__ = \\"%s\\"' % ver) if ver else 'raise ImportError(\\"no pytest here\\")'
    fake = "mkdir -p $_T/fp/pytest; echo \"%s\" > $_T/fp/pytest/__init__.py\n" % body_
    wrap = 'printf \'#!/bin/sh\\nPYTHONPATH="%s" exec "%s" "$@"\\n\' "$_T/fp" "$_PY" > $VENV/bin/python; chmod +x $VENV/bin/python\n'
    rc, out, err = _run(_script(FIND_PY + fake + wrap + "_space_full_mb\n"))
    _skip_if_nopy(out)
    assert rc == 0 and out.strip() == expect, (out, err)


STAMP_SETUP = r'''mkdir -p $_T/repo/.project $_T/repo/APP/asset-module $_T/repo/tests $DATA/test_pass
cat > $_T/repo/.project/pass_stamp.py <<'PYEOF'
import subprocess
PATHS = ("APP", "tests", ".project")
def trees(repo):
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", *["HEAD:" + p for p in PATHS]], capture_output=True, text=True)
    h = r.stdout.split()
    if r.returncode != 0 or len(h) != len(PATHS):
        raise RuntimeError("no trees")
    return dict(zip(PATHS, h))
def key_of(t):
    return "key-" + t["APP"][:8] + t["tests"][:8] + t[".project"][:8]
def dirty(repo):
    r = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all", "--", *PATHS], capture_output=True, text=True)
    return [l for l in r.stdout.splitlines() if l.strip()]
def validate(stamp, key):
    return None if stamp.get("ok") else "壞了"
PYEOF
echo a > $_T/repo/APP/asset-module/a.txt; echo t > $_T/repo/tests/t.txt
(cd $_T/repo && command git init -q && command git add -A && command git -c user.email=a@b.c -c user.name=n commit -q -m x)
printf '#!/bin/sh\nexec "%s" "$@"\n' "$_PY" > $VENV/bin/python; chmod +x $VENV/bin/python
KEY=$(cd $_T/repo && "$_PY" -B -c "import sys;sys.path.insert(0,'.project');import pass_stamp as p;from pathlib import Path;print(p.key_of(p.trees(Path('.'))))" | tr -d '\r')
'''


@needs_bash
def test_通過證明預檢_真的跑內嵌python_臨時git_repo_假pass_stamp():
    def ok(extra):
        rc, out, err = _run(_script(FIND_PY + STAMP_SETUP + extra + '\n_space_stamp_ok && echo YES || echo NO\n'))
        _skip_if_nopy(out)
        assert rc == 0, err
        return out.strip().splitlines()[-1]
    assert ok('echo \'{"ok": true}\' > $DATA/test_pass/$KEY.json') == "YES"                         # 對得上 → 只補跑
    assert ok('echo \'{"ok": true}\' > $DATA/test_pass/$KEY.json; echo x > $_T/repo/tests/new.txt') == "NO"   # 工作區髒（未追蹤檔）→ 全套
    assert ok("") == "NO"                                                                            # 證明檔不在 → 全套
    assert ok('echo \'{"ok": false}\' > $DATA/test_pass/$KEY.json') == "NO"                          # validate 回有問題 → 全套
    assert ok('echo \'{"ok": true}\' > $DATA/test_pass/$KEY.json; rm -rf $DATA/test_pass') == "NO"   # 證明目錄不在 → 全套


@needs_bash
def test_df單項讀不到_其餘照算_不夠仍擋():
    body = "FAKE_DF_FAIL_DATA=1\nAV=1\n_space_check 0 0 x early && echo OK || echo RC=$?\n"
    rc, out, err = _run(_script(body))
    assert "RC=1" in out, (out, err)                      # continue 不可變成整支放行
    assert "無法檢查" in err and "資料庫與備份" in err.split("無法檢查")[0].splitlines()[-1]
    assert "剩 1 MB" in err


@needs_bash
@pytest.mark.parametrize("av,cap", [(-5, 105), (0, 100), (-1, 100)])
def test_可用欄負數或0_當成剩0_會被擋(av, cap):
    rc, out, err = _run(_script(f"AV={av}\nCAP={cap}\n_space_df /\n_space_check 0 0 x early && echo OK || echo RC=$?\n"))
    assert out.splitlines()[0].startswith("0 /fake"), out
    assert "RC=1" in out and "剩 0 MB" in err and "讀不到" not in err


@needs_bash
def test_封裝判斷_dubious_ownership時不誤判成封裝():
    pk = "FAKE_GIT_RC=128\n%s\n_space_is_packaged && echo PKG || echo REPO\n"
    rc, out, err = _run(_script(pk % "mkdir -p $_T/repo/.git"))
    assert out.strip() == "REPO"                                             # git 失敗但有 .git 資料夾 → repo 部署（會擋）
    rc, out, err = _run(_script(pk % "echo 'gitdir: x' > $_T/repo/.git"))
    assert out.strip() == "REPO"                                             # .git 是檔案（worktree／submodule）也算
    rc, out, err = _run(_script(pk % ":"))
    assert out.strip() == "PKG"                                              # 真的沒有 .git 也沒有 wheels → 封裝
    rc, out, err = _run(_script(pk % "mkdir -p $_T/repo/.git $APP/wheels"))
    assert out.strip() == "PKG"                                              # 有 wheels 一律離線包
    rc, out, err = _run(_script("FAKE_GIT_RC=0\n_space_is_packaged && echo PKG || echo REPO\n"))
    assert out.strip() == "REPO"
    # dubious ownership 時開始前檢查仍然會擋（整道檢查沒有靜默失效）
    rc, out, err = _early("AV=1\nFAKE_GIT_RC=128\nmkdir -p $_T/repo/.git\nexport WEBIT_SKIP_TESTS=1\n")
    assert rc != 0 and "部署尚未開始" in err


@needs_bash
def test_所有git呼叫都帶GIT_OPTIONAL_LOCKS_0():
    body = "fe_unchanged\n_space_is_packaged || true\n_frontend_build_needed || true\nFAKE_GIT_RC=1\n_space_is_packaged || true\ncat $_T/gitenv.log\n"
    rc, out, err = _run(_script(body))
    lines = [l for l in out.splitlines() if l.strip()]
    assert len(lines) >= 4, out
    assert all(l.split()[0] == "0" for l in lines), out
    # 內嵌 python（pass_stamp 的 dirty 會跑 git status）那一行：靜態檢查
    code = [l for l in _block().splitlines() if not l.lstrip().startswith("#")]
    assert any(l.strip().startswith('GIT_OPTIONAL_LOCKS=0 "$_py" -B -c') for l in code)
    assert all("GIT_OPTIONAL_LOCKS=0" in l for l in code if re.search(r"\bgit -C\b", l))
    # [4/7] 共用的函式也帶（同一份）
    assert SRC.count("GIT_OPTIONAL_LOCKS=0 git -C") >= 3


@needs_bash
def test_du超過8筆只列8筆_濾掉pytest_current_不因SIGPIPE中止():
    # pytest-current 要做成「全場最大」：不濾掉它的話它會排第一、擠進前 8 名（上一版它是空資料夾，濾不濾都過，沒有真的釘住）
    mk = ('me=$(id -un); mkdir -p "$TMPDIR/pytest-of-$me/pytest-current"; head -c 4194304 /dev/zero > "$TMPDIR/pytest-of-$me/pytest-current/f"\n'
          'for i in 1 2 3 4 5 6 7 8 9 10 11 12; do mkdir -p "$TMPDIR/pytest-of-$me/pytest-$i"; head -c $((i*65536)) /dev/zero > "$TMPDIR/pytest-of-$me/pytest-$i/f"; done\n')
    rc, out, err = _run(_script(mk + "AV=1\n_space_check 0 0 x early && echo OK || echo RC=$?\necho AFTER\n"))
    assert "RC=1" in out and "AFTER" in out
    rows = [l for l in err.splitlines() if re.search(r"\d+ MB  /", l)]
    assert len(rows) == 8, err
    assert not any("pytest-current" in l for l in rows)
    assert "pytest-12" in rows[0]                                            # 最大的排最前


MID_CALL = re.search(r'if ! (_space_check 0 "\$WEBIT_MIN_FREE_MB_BUILD" "前端重建前" mid .*?); then\n', SRC, re.S).group(1)


@needs_bash
def test_中段訊息照實_略過測試不說已通過_有收集金鑰_有儘快重跑():
    skipped = ('_DONE_TESTS="測試關卡已略過（WEBIT_SKIP_TESTS=1，這次沒跑）"; _DONE_VERIFY="數字核對已略過（全新安裝，沒有 asset.db）"\n'
               '_DONE_KEY="[3b/7] 收集金鑰原本沒有、已新建（x）"\n')
    rc, out, err = _run(_script(skipped + "AV=1\n" + MID_CALL + " && echo OK || echo RC=$?\n"))
    assert "RC=1" in out
    assert "已通過" not in err and "略過" in err and "全新安裝" in err
    assert "收集金鑰" in err and "[3/7] 資料庫已初始化並遷移" in err
    assert "資料庫已是新版結構、服務仍是舊版在跑" in err and "儘快清出空間後重跑" in err and "不要長期停在這個狀態" in err
    assert "什麼都沒改" not in err
    ran = '_DONE_TESTS="測試已通過"; _DONE_VERIFY="數字核對已通過"; _DONE_KEY="[3b/7] 收集金鑰已存在、沒動"\n'
    rc, out, err = _run(_script(ran + "AV=1\n" + MID_CALL + " && echo OK || echo RC=$?\n"))
    assert "測試已通過" in err and "數字核對已通過" in err and "收集金鑰已存在" in err


def test_各步驟都會更新做了沒有的狀態變數():
    for v in ("_DONE_TESTS", "_DONE_VERIFY", "_DONE_KEY"):
        assert SRC.count(f'{v}="') >= 3, v
    for key in ("WEBIT_SKIP_TESTS=1，這次沒跑", "離線包，這次沒跑", "全新安裝，沒有 asset.db", "收集金鑰原本沒有、已新建", "測試已通過", "數字核對已通過"):
        assert key in SRC, key


@needs_bash
def test_門檻有前導零_拒收並說清楚_不噴八進位錯誤():
    rc, out, err = _early("export WEBIT_MIN_FREE_MB_BUILD=0800\n")
    assert rc != 0 and "PASSED" not in out
    assert "前導 0" in err and "WEBIT_MIN_FREE_MB_BUILD" in err and "800" in err
    assert "value too great" not in err and "syntax error" not in err
    rc, out, err = _early("export WEBIT_MIN_FREE_MB_BUILD=0\n")        # 單一個 0 是合法的
    assert "前導 0" not in err


# ───────────────────────── W-U162-A R2：全新安裝＋中段被擋的訊息、資料庫大小讀不到 ─────────────────────────

def _mid_call_lines() -> list[str]:
    """deploy.sh 裡兩個『中段』呼叫點（原文，從 _space_check 到 ; then 之前）。"""
    calls = re.findall(r"if ! (_space_check [^\n]*?); then", SRC)
    mids = [c for c in calls if " mid " in c]
    assert len(mids) == 2, mids
    return mids


_MID_PRE = ('export WEBIT_INSTALL_SPACE_GUARD=1 WEBIT_INSTALL_WORK=/w/install\nunset WEBIT_REINSTALL\nFAKE_GIT_RC=1\nAV=1\n'
            '_DONE_TESTS="測試已通過"; _DONE_VERIFY="數字核對已通過"; _DONE_KEY="[3b/7] 收集金鑰已存在、沒動"; _sc_b=1500\n')


@needs_bash
@pytest.mark.parametrize("idx", [0, 1])
def test_全新安裝_中段被擋_已做完的與還沒做的不重疊_也不說還沒建已經建好的(idx):
    call = _mid_call_lines()[idx]
    rc, out, err = _run(_script(_MID_PRE + call + ' && echo OK || echo RC=$?\n'))
    assert "RC=1" in out, (out, err)
    done = re.search(r"deploy\.sh 已經做完的：(.*)", err)
    pend = re.findall(r"(?:deploy\.sh 還沒做|^   還沒做)：(.*)", err, re.M)
    assert done and pend, err
    # 已經做完的名詞，不可以同時出現在「還沒做」裡（以前同一份訊息先說 venv 已安裝、資料庫已初始化，下一行又說還沒建 venv、資料庫）
    for noun in ("venv", "資料庫", "前端", "systemd"):
        for p in pend:
            assert not (noun in done.group(1) and noun in p), (noun, done.group(1), p)
    assert "還沒建：venv" not in err and "還沒建：" not in err                     # 開頭才用的固定清單，中段不用
    assert "已經留下" in err and "這是全新安裝" in err and "沒有服務被停" in err
    assert "已停服務" not in err and "備份了舊版" not in err


@needs_bash
def test_全新安裝_開頭被擋_仍是固定的還沒建清單_重裝中段照舊():
    rc, out, err = _early("export WEBIT_INSTALL_SPACE_GUARD=1 WEBIT_INSTALL_WORK=/w/install\nAV=1024\nFAKE_GIT_RC=1\nexport WEBIT_SKIP_TESTS=1\n")
    assert rc != 0 and "還沒建：venv、資料庫、systemd 服務、install.conf" in err and "已經做完的" not in err
    call = _mid_call_lines()[0]
    rc, out, err = _run(_script(_MID_PRE.replace("unset WEBIT_REINSTALL", "export WEBIT_REINSTALL=1") + call + ' && echo OK || echo RC=$?\n'))
    assert "RC=1" in out and "這是重裝" in err and "ERR trap 立刻中止" in err and "deploy.sh 已經做完的：[1/7]" in err
    assert "這是全新安裝" not in err and "還沒建：" not in err


@needs_bash
def test_資料庫大小讀不到_不靜默降回下限_警告照實講():
    body = ("mkdir -p $DATA; head -c 1048576 /dev/zero > $DATA/asset.db\n"
            "wc() { return 1; }\n_space_check 0 0 x early && echo OK || echo RC=$?\n")
    rc, out, err = _run(_script(body))
    assert "OK" in out, (out, err)                                              # 沒有依據說不夠 → 不擋
    assert "資料庫大小讀不到" in err and "只用了下限 1000 MB" in err and "三倍規則沒有套用" in err
    rc, out, err = _run(_script("mkdir -p $DATA; head -c 1048576 /dev/zero > $DATA/asset.db\n_space_check 0 0 x early && echo OK || echo RC=$?\n"))
    assert "OK" in out and "資料庫大小讀不到" not in err
    rc, out, err = _run(_script("_space_check 0 0 x early && echo OK || echo RC=$?\n"))        # 沒有資料庫檔：不是錯誤
    assert "OK" in out and "資料庫大小讀不到" not in err
