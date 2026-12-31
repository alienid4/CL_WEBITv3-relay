"""W-U162-A：安裝程式（install.sh）在動手之前，用 deploy.sh 同一套算法預檢磁碟空間。

起因：2.127.1 的 deploy.sh 開始前檢查，對「經安裝包安裝」只警告，因為 install.sh 在停服務、備份之前只查 /opt 剩 1 GB，
跟 deploy.sh 的需求對不上；若 deploy.sh 也擋，公司機會在安裝程式已經停服務、動了檔案之後才被擋。
釘住：
  · install.sh 的預檢在停服務、備份、解包換檔之前（真的跑那一段 bash，假 systemctl／df 記錄有沒有被呼叫）
  · 預檢用 deploy.sh 的「只預檢」模式（唯讀：不建資料夾、不跑任何部署步驟、不受平日 07:00–09:30 限制）；門檻與算法只在 deploy.sh 一份
  · 全新安裝與重裝各自的需求（重裝多了備份舊版、資料庫備份與自動還原預留）
  · 不夠時：離開碼非 0、什麼都還沒動、各掛載點剩多少／需要多少、重跑指令；略過開關有效且結尾摘要有顯示
  · 經安裝程式呼叫的 deploy.sh 對封裝安裝恢復擋下，訊息照實講現在的狀態與接下來會怎樣；其他封裝情境仍只警告

bash 行為測試用 stdin 餵位元組（不傳 Windows 路徑給 bash）；df／systemctl 用函式假造（export -f 讓子 bash 繼承）；
每次都在 mktemp 的資料夾裡做事並在結束時清掉。不執行整支 install.sh／setup.sh；deploy.sh 只以「只預檢」模式執行（開頭就結束）。
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALL = (ROOT / "APP" / "asset-module" / "install.sh").read_text(encoding="utf-8")
DEPLOY = (ROOT / "APP" / "asset-module" / "deploy.sh").read_text(encoding="utf-8")
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")

_FUNC_BEGIN = 'SPACE_NOTE="（尚未檢查）"'
_STEP_REINSTALL = 'step "偵測是否為重裝、備份舊版"'
_STEP_SETUP = 'step "執行 setup.sh'


def _funcs() -> str:
    a = INSTALL.index(_FUNC_BEGIN)
    return INSTALL[a:INSTALL.index("\n# ---------------------------------------------------------------\n" + _STEP_REINSTALL, a)]


def _reinstall_step() -> str:
    a = INSTALL.index(_STEP_REINSTALL)
    b = INSTALL.index(_STEP_SETUP, a)
    return INSTALL[a:INSTALL.rindex("\n# ---", a, b)]


# 測試用的固定時鐘（台北時間「星期一 10:00」＝不在平日 07:00–09:30 不部署時段內）。
# 凡是會呼叫 deploy.sh 預檢的測試，輔助函式預設都用它，不依賴「現在幾點」；要測時段的測試才明確覆寫（CLOCK_ENV／clock=True／FAKE_CLOCK）。
# 不可以靠設 WEBIT_DEPLOY_ANYTIME=1 來躲——那會讓時段邏輯測不到。
DEFAULT_CLOCK = "1 1000 2026-12-21 10:00"
IN_WINDOW_CLOCK = "1 0800 2026-12-21 08:00"


def _run(script: str):
    r = subprocess.run(["bash", "-s"], input=script.encode("utf-8"), capture_output=True)
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def _pre(deploy_src: str = DEPLOY) -> str:
    return r'''set -uo pipefail
_T=$(mktemp -d)
trap 'rm -rf "$_T"' EXIT
WORK=$_T/work; RUNTIME=$_T/runtime; RT_SRC=$RUNTIME/.src; APP_DIR=$_T/app; DATA_DIR=$_T/data; VENV_DIR=$_T/venv
APP_SRC=$WORK/app-src
mkdir -p $WORK $RT_SRC $APP_SRC/backend $APP_SRC/frontend $APP_SRC/scripts
echo '{"version": "2.127.3"}' > $APP_SRC/backend/version.json
head -c 2097152 /dev/zero > $APP_SRC/backend/blob
cat > $APP_SRC/deploy.sh <<'__EOS_DEPLOY__'
''' + deploy_src + r'''
__EOS_DEPLOY__
REINSTALL=0; INSTALL_STARTED=0; SVC_STOPPED=0; BK_OK=0; BK_DIR=""; OLD_VER=""
die() { echo "DIE: $*"; exit 1; }
step() { :; }
CALLS=$_T/calls; : > $CALLS
systemctl() { echo "systemctl $*" >> $CALLS; }
export _T AV=100000 MT=/fake
date() { case "$*" in *%u*) echo "${FAKE_CLOCK:-''' + DEFAULT_CLOCK + r'''}";; *) command date "$@";; esac; }
export -f date
df() {
  local p="${@: -1}" av="$AV" mt="$MT"
  case "$p" in "$_T/work"*) av="${AV_W:-$AV}"; mt="${MT_W:-$MT}";; "$_T/venv"*) av="${AV_V:-$AV}"; mt="${MT_V:-$MT}";; esac
  printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/mapper/x y 99999999 1 %s 1%% %s\n' "$((av * 1024))" "$mt"
}
export -f df
# 有舊版（重裝用）：舊 app 約 3MB、資料庫 5MB
mk_old() {
  mkdir -p $APP_DIR/backend $APP_DIR/frontend $DATA_DIR
  echo '{"version": "2.127.0"}' > $APP_DIR/backend/version.json
  head -c 3145728 /dev/zero > $APP_DIR/backend/blob
  head -c 5242880 /dev/zero > $DATA_DIR/asset.db
  echo 'SVC_USER=x' > $DATA_DIR/install.conf
  REINSTALL=1; OLD_VER=2.127.0
}
''' + _funcs() + "\n"


def _fn(text: str, name: str) -> str:
    """從原文取出一個頂層函式（到單獨一行的 } 為止）。"""
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert m, name
    return m.group(0)


def _need_from(err: str) -> int:
    m = re.search(r"這次需要約 (\d+) MB", err)
    assert m, err
    return int(m.group(1))


# ───────────────────────── 讀腳本文字 ─────────────────────────

def test_預檢在停服務_備份_換檔之前_文字順序():
    seg = INSTALL.split(_STEP_REINSTALL, 1)[1].split(_STEP_SETUP, 1)[0]
    calls = [m.start() for m in re.finditer(r"^\s*space_precheck\s*$", seg, re.M)]
    assert len(calls) == 2, "重裝與全新安裝兩條路都要預檢"
    for first in ("systemctl stop", 'mkdir -p "$BK_DIR"', "tar czf", "SVC_STOPPED=1"):
        assert calls[0] < seg.index(first), first
    assert calls[1] > seg.index("全新安裝模式")           # 第二個呼叫在全新安裝那條路
    # 舊的「/opt 剩 1 GB」不再單獨存在於重裝流程裡，只剩舊格式包的退路
    assert "_free_kb" not in seg
    assert "1048576" not in seg and "_legacy_space_check" in INSTALL


def test_安裝程式不自己算門檻_算法只在deploy_sh一份():
    f = _funcs()
    code = "\n".join(l for l in f.splitlines() if not l.lstrip().startswith("#"))
    assert "WEBIT_MIN_FREE_MB" not in code and "df -P" not in code.replace("df -Pk /opt", "")
    assert "WEBIT_SPACE_PRECHECK_ONLY=install" in code and "WEBIT_SPACE_EXTRA" in code
    # 沒有預檢模式的舊 deploy.sh 不可被呼叫（它會當成整個部署跑起來）
    assert "_deploy_has_precheck" in code and "_SPACE_PRECHECK_PROTOCOL=2" in code
    # 旗子只在 export_install_env 裡、且只有 _GUARD_OK＝1（預檢真的通過）才匯出；呼叫在 INSTALL_STARTED=1 之後
    assert INSTALL.count("export WEBIT_INSTALL_SPACE_GUARD=1") == 1
    fn = _fn(INSTALL, "export_install_env")
    assert 'if [ "${_GUARD_OK:-0}" = 1 ]; then\n    export WEBIT_INSTALL_SPACE_GUARD=1' in fn
    assert INSTALL.index("\nexport_install_env\n") > INSTALL.index("\nINSTALL_STARTED=1\n")


def test_結尾摘要顯示空間檢查結果():
    tail = INSTALL[INSTALL.index("安裝工作區　　："):]
    assert 'echo "   空間檢查　　　： $SPACE_NOTE"' in tail[:200]


def test_預檢模式在deploy_sh開頭就結束_不跑任何部署步驟():
    i_call = DEPLOY.index('# 只預檢就結束，絕不往下跑任何部署步驟\nif [ -n "${WEBIT_SPACE_PRECHECK_ONLY:-}" ]; then')
    assert i_call < DEPLOY.index('echo "===== [1/7]') and i_call < DEPLOY.index('mkdir -p "$DATA"')
    assert 'exit "$_PRE_RC"' in DEPLOY[i_call:i_call + 300]
    # 預檢模式只繞過 API_HOST；平日不部署時段照判斷（專屬離開碼 12）。原本那兩段判斷一字未動
    assert 'if [ "${WEBIT_DEPLOY_ANYTIME:-0}" != "1" ] && [ "$_dow" -le 5 ]' in DEPLOY
    assert 'if [ -z "${API_HOST:-}" ]; then' in DEPLOY


@needs_bash
def test_三支腳本語法():
    for name in ("deploy", "install", "setup"):
        rc, out, err = _run("bash -n /dev/stdin <<'EOS'\n" + (ROOT / "APP" / "asset-module" / f"{name}.sh").read_text(encoding="utf-8") + "\nEOS\n")
        assert rc == 0, (name, err)


# ───────────────────────── 真的跑 install.sh 的預檢段 ─────────────────────────

@needs_bash
def test_重裝步驟_空間不夠_在動任何東西之前就停_沒有停服務沒有備份():
    body = "mk_old\nAV=100\n" + _reinstall_step() + '\necho REACHED_END\necho "CALLS=[$(cat $CALLS)]"; ls $WORK | tr "\\n" " "\n'
    rc, out, err = _run(_pre() + body)
    assert rc == 1 and "REACHED_END" not in out, (out, err)
    assert "DIE: 磁碟空間不夠，安裝沒有動手" in out
    assert "沒動的： 服務、舊版程式" in out and "裡有這次解開的檔（約" in out and "sudo WEBIT_SKIP_SPACE_CHECK=1 bash" in out and "sudo env WEBIT_SKIP_SPACE_CHECK=1" in out and "/install.sh" in out
    # 各掛載點剩多少、需要多少（deploy.sh 的訊息）
    assert "剩 100 MB" in err and "這次需要約" in err and "掛載點 /fake" in err
    assert "安裝尚未動手" in err and "服務沒停" in err
    # 沒有停服務（假 systemctl 沒被呼叫）、沒有建備份目錄
    rc2, out2, err2 = _run(_pre() + "mk_old\nAV=100\n( " + _reinstall_step() + " ) >/dev/null 2>&1\necho \"CALLS=[$(cat $CALLS)]\"\nls $WORK\n")
    assert "CALLS=[]" in out2 and "backup_" not in out2


@needs_bash
def test_重裝步驟_空間夠_預檢通過後才停服務備份():
    body = "mk_old\nAV=100000\n" + _reinstall_step() + '\necho "BK_OK=$BK_OK"\necho "NOTE=[$SPACE_NOTE]"\necho "CALLS=[$(cat $CALLS)]"\nls $WORK\n'
    rc, out, err = _run(_pre() + body)
    assert rc == 0, (out, err)
    assert "BK_OK=1" in out and "NOTE=[✓ 動手前預檢通過" in out
    assert "systemctl stop webit3-web webit3-api" in out
    assert out.index("✓ 空間夠") < out.index("停止服務")          # 先預檢、後停服務
    assert "backup_" in out


@needs_bash
def test_全新安裝步驟_也預檢_不夠就停():
    body = "AV=100\n" + _reinstall_step() + "\necho REACHED_END\n"
    rc, out, err = _run(_pre() + body)
    assert rc == 1 and "REACHED_END" not in out and "全新安裝模式" in out, (out, err)
    assert "DIE: 磁碟空間不夠" in out and "沒動的：" in out and "剩 100 MB" in err


@needs_bash
def test_全新安裝與重裝_各自的需求_重裝多了備份與還原預留():
    def need(setup: str) -> int:
        rc, out, err = _run(_pre() + setup + "AV=1\nspace_precheck\n")
        assert rc == 1, (out, err)
        return _need_from(err)
    fresh = need("")
    re_ = need("mk_old\n")
    # 差額＝備份舊版 3MB＋還原預留 3MB（舊 app 的 du；實際值含目錄開銷，所以抓下限）＋資料庫備份 5MB＋現況另存 5MB；
    # 同時資料庫 5MB×3＝15 遠小於下限 1000，所以 deploy.sh 那邊的資料需求不變
    assert re_ - fresh >= 3 + 3 + 5 + 5, (fresh, re_)
    rc, out, err = _run(_pre() + "mk_old\nspace_build_extra\nprintf '%s' \"$SPACE_EXTRA\"\n")
    assert rc == 0
    for lab in ("新版程式碼複製到", "備份舊版 app", "資料庫一致性備份", "自動還原預留：備份解到", "自動還原預留：現況資料庫另存"):
        assert lab in out, lab
    rc, out, err = _run(_pre() + "space_build_extra\nprintf '%s' \"$SPACE_EXTRA\"\n")
    assert "備份舊版" not in out and "自動還原預留" not in out and "新版程式碼複製到" in out


@needs_bash
def test_需求量剛好卡在邊界_夠一點就過_少一點就擋():
    # 門檻全設 0，只剩安裝程式自己的需求；單一掛載點：剩多少 vs 需要多少要精準
    env = "export WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=0\nmk_old\n"
    rc, out, err = _run(_pre() + env + "AV=1\nspace_precheck\n")
    n = _need_from(err)
    assert n >= 3 + 3 + 5 + 5 + 2       # 備份舊版＋還原預留＋兩份資料庫＋新程式碼（2MB blob）
    rc, out, err = _run(_pre() + env + f"AV={n}\nspace_precheck\necho OK\n")
    assert rc == 0 and "OK" in out, (out, err)
    rc, out, err = _run(_pre() + env + f"AV={n - 1}\nspace_precheck\necho OK\n")
    assert rc == 1 and "OK" not in out


@needs_bash
def test_備份與還原預留落在安裝工作區的掛載點_分開算():
    # 工作區在另一個掛載點：只有它不夠時，點名的是工作區那個掛載點
    env = "export WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=0\nmk_old\nexport MT_W=/m_work AV_W=3\nAV=100000\n"
    rc, out, err = _run(_pre() + env + "space_precheck\n")
    assert rc == 1 and "掛載點 /m_work" in err and "剩 3 MB" in err
    assert "掛載點 /fake" not in err
    assert "備份舊版 app" in err or "資料庫一致性備份" in err


@needs_bash
def test_門檻與算法是deploy_sh那一份_改它安裝程式的預檢跟著變():
    base = "mk_old\nAV=3000\nspace_precheck\necho OK\n"
    rc, out, err = _run(_pre() + base)
    assert rc == 0 and "OK" in out, (out, err)                          # 預設門檻（基本 500＋資料 1000＋安裝自己的）3000 夠
    mutated = DEPLOY.replace('WEBIT_MIN_FREE_MB_BASE="${WEBIT_MIN_FREE_MB_BASE:-500}"', 'WEBIT_MIN_FREE_MB_BASE="${WEBIT_MIN_FREE_MB_BASE:-9000}"')
    assert mutated != DEPLOY
    rc, out, err = _run(_pre(mutated) + base)                            # 只改 deploy.sh 的預設，install.sh 一字未動
    assert rc == 1 and "OK" not in out and "程式基本保留 9000 MB" in err
    rc, out, err = _run(_pre() + "export WEBIT_MIN_FREE_MB_DATA=20000\n" + base)   # 環境變數覆寫也一樣吃得到
    assert rc == 1 and "資料庫與備份 20000 MB" in err


CLOCK_ENV = "date() { case \"$*\" in *%u*) echo \"${FAKE_CLOCK:-" + IN_WINDOW_CLOCK + "}\";; *) command date \"$@\";; esac; }\nexport -f date\n"


@needs_bash
def test_略過開關_新格式的包_照樣呼叫預檢_不量空間_摘要有顯示_旗子照常匯出():
    rc, out, err = _run(_pre() + "mk_old\nAV=1\nexport WEBIT_SKIP_SPACE_CHECK=1\nspace_precheck\necho \"NOTE=[$SPACE_NOTE]\"\necho \"GUARD_OK=$_GUARD_OK\"\n")
    assert rc == 0, (out, err)
    assert "⚠️⚠️ WEBIT_SKIP_SPACE_CHECK=1 → 略過磁碟空間檢查" in out
    assert "NOTE=[⚠ 已略過磁碟空間檢查（WEBIT_SKIP_SPACE_CHECK=1）；不部署時段已判、現在不在時段內]" in out
    assert "這次需要約" not in err and "GUARD_OK=1" in out            # 明確略過＝預檢協定有跑到，deploy.sh 那邊自己也會略過


@needs_bash
def test_略過空間檢查不可以連時段檢查一起略過_預檢階段就擋_服務沒停():
    body = CLOCK_ENV + "mk_old\nAV=1\nexport WEBIT_SKIP_SPACE_CHECK=1\n" + _reinstall_step() + '\necho REACHED_END\n'
    rc, out, err = _run(_pre() + body + '\n')
    assert rc == 1 and "REACHED_END" not in out, (out, err)
    assert "DIE: 現在是平日 07:00–09:30 不部署時段，安裝沒有動手" in out and "平日 07:00–09:30 不部署" in out
    assert "略過空間檢查的開關不會放行這個時段" in out and "sudo WEBIT_DEPLOY_ANYTIME=1 bash" in out
    # 服務沒停、沒有備份（假 systemctl 沒被呼叫；備份目錄沒建）
    rc, out, err = _run(_pre() + 'trap \'echo "CALLS=[$(cat $CALLS)]"; ls $WORK | tr "\\n" " "; rm -rf "$_T"\' EXIT\n' + body)
    assert "CALLS=[]" in out and "backup_" not in out
    # 全新安裝（沒有舊版可備份）同一條路：帶略過開關也在預檢階段擋下、沒有任何動手痕跡
    for sw in ("export WEBIT_SKIP_SPACE_CHECK=1\n", ""):
        rc, out, err = _run(_pre() + 'trap \'echo "CALLS=[$(cat $CALLS)]"; rm -rf "$_T"\' EXIT\n' + CLOCK_ENV + "AV=1\n" + sw + _reinstall_step() + "\necho REACHED_END\n")
        assert rc == 1 and "REACHED_END" not in out and "全新安裝模式" in out and "DIE: 現在是平日 07:00–09:30 不部署時段，安裝沒有動手" in out and "CALLS=[]" in out, (sw, out, err)
    # 對照：放行開關有效；同一個時鐘、不帶略過開關也一樣被擋（原本的路徑）
    rc, out, err = _run(_pre() + CLOCK_ENV + "mk_old\nAV=1\nexport WEBIT_SKIP_SPACE_CHECK=1 WEBIT_DEPLOY_ANYTIME=1\nspace_precheck\necho OK\n")
    assert rc == 0 and "OK" in out, (out, err)
    rc, out, err = _run(_pre() + CLOCK_ENV + "mk_old\nAV=100000\nspace_precheck\necho OK\n")
    assert rc == 1 and "OK" not in out and "不部署時段" in out
    # 週末不擋（星期六 %u＝6）
    rc, out, err = _run(_pre() + CLOCK_ENV + "export FAKE_CLOCK='6 0800 2026-12-26 08:00'\nmk_old\nAV=1\nexport WEBIT_SKIP_SPACE_CHECK=1\nspace_precheck\necho OK\n")
    assert rc == 0 and "OK" in out


@needs_bash
def test_預檢通過時_離不部署時段開始不到幾分鐘就直接印出還有幾分鐘_只提醒不擋():
    def run(clock: str, extra: str = ""):
        return _run(_pre() + CLOCK_ENV + f"export FAKE_CLOCK='{clock}'\nmk_old\nAV=100000\n{extra}space_precheck\necho \"RC=$?\"\n")
    rc, out, err = run("1 0650 2026-12-21 06:50")
    assert "RC=0" in out and "離 07:00–09:30 不部署時段開始還有 10 分鐘" in out, (out, err)
    rc, out, err = run("3 0005 2026-12-23 00:05")
    assert "還有 415 分鐘" in out and "RC=0" in out                     # 直接印數字，不替人設「太近」的門檻
    rc, out, err = run("5 0659 2026-12-25 06:59")
    assert "還有 1 分鐘" in out
    rc, out, err = run("6 0650 2026-12-26 06:50")                       # 星期六：沒有不部署時段，不提醒
    assert "RC=0" in out and "還有" not in out
    rc, out, err = run("1 1000 2026-12-21 10:00")                       # 09:30 之後：不提醒
    assert "RC=0" in out and "不部署時段開始還有" not in out
    rc, out, err = run("1 0650 2026-12-21 06:50", "export WEBIT_DEPLOY_ANYTIME=1\n")   # 已放行：不提醒
    assert "RC=0" in out and "不部署時段開始還有" not in out
    rc, out, err = run("1 0650 2026-12-21 06:50", "export WEBIT_SKIP_SPACE_CHECK=1\n")   # 略過空間檢查也一樣提醒
    assert "RC=0" in out and "還有 10 分鐘" in out


OLD_DEPLOY_MARK = "echo OLD_DEPLOY_RAN > $_T/ran"


@needs_bash
@pytest.mark.parametrize("reinstall", [True, False])
def test_舊格式的包_不呼叫它_退回舊檢查_有記摘要(reinstall):
    # 舊 deploy.sh：被呼叫就會留下痕跡。它的註解裡有預檢字串（只比字串的舊判斷會被騙），但沒有協定標記與入口語句
    old_deploy = "#!/bin/sh\n# 這是舊版；註解裡提到 WEBIT_SPACE_PRECHECK_ONLY 與 _SPACE_PRECHECK_PROTOCOL=2 但沒有實作\n" + OLD_DEPLOY_MARK + "\n"
    pre = _pre(old_deploy)
    sane_df = "df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/x 99999999 1 %s 1%% /opt\\n' \"$((AV * 1024))\"; }\nexport -f df\n"
    pre += sane_df
    setup = ("mk_old\n" if reinstall else "") + "AV=100000\nspace_precheck\nrc=$?\necho \"RC=$rc\"\necho \"NOTE=[$SPACE_NOTE]\"\necho \"GUARD_OK=$_GUARD_OK\"\n[ -e $_T/ran ] && echo OLD_DEPLOY_WAS_RUN || echo OLD_DEPLOY_NOT_RUN\n"
    rc, out, err = _run(pre + setup)
    assert "OLD_DEPLOY_NOT_RUN" in out and "OLD_DEPLOY_WAS_RUN" not in out, (out, err)       # 真的沒被執行
    assert "不支援新的空間預檢（沒有預檢協定標記" in out and "RC=0" in out
    assert "後面的 deploy.sh 對空間不夠只警告、不擋" in out
    assert "NOTE=[⚠ 舊格式的包，只做舊檢查（重裝 1 GB）]" in out and "GUARD_OK=0" in out          # 沒預檢過 → 旗子不開
    # 舊檢查：重裝時 /opt 剩不到 1 GB 才擋；全新安裝不檢查（die 之後的斷言真的有跑到：分開一次執行）
    if reinstall:
        rc, out, err = _run(pre + "mk_old\nAV=100\nspace_precheck\necho NOT_REACHED\n")
        assert rc == 1 and "不到 1 GB" in out and "NOT_REACHED" not in out and "服務、舊版、資料庫都沒動" in out
    else:
        rc, out, err = _run(pre + "AV=100\nspace_precheck\necho REACHED\n")
        assert rc == 0 and "REACHED" in out                                               # 全新安裝＋舊格式包：沒有舊檢查可擋


@needs_bash
def test_舊格式判斷_缺協定標記或入口語句_一律當舊格式_行尾空白與註解可以_註解掉的不算():
    def has(txt):
        rc, out, err = _run("set -uo pipefail\n_T=$(mktemp -d); trap 'rm -rf \"$_T\"' EXIT\ncat > $_T/d.sh <<'__X__'\n" + txt + "\n__X__\n"
                            + _deploy_has_fn() + '\n_deploy_has_precheck $_T/d.sh && echo "YES:$_PRECHECK_WHY" || echo "NO:$_PRECHECK_WHY"\n')
        return out.strip().splitlines()[-1]
    entry = 'if [ -n "${WEBIT_SPACE_PRECHECK_ONLY:-}" ]; then'
    mark = "_SPACE_PRECHECK_PROTOCOL=2"
    assert has(mark + "\n" + entry + "\n  exit 0\nfi") == "YES:"
    assert has("# " + mark + "\n# " + entry) == "NO:no-marker"                              # 只有註解
    assert has(mark + "\necho x") == "NO:entry-mismatch"                                    # 有標記沒有入口：格式對不上
    assert has(entry + "\nfi") == "NO:no-marker"                                            # 有入口沒有標記：這包不支援（2b03d4ca 過渡包就是這樣）
    assert has("_SPACE_PRECHECK_PROTOCOL=1\n" + entry) == "NO:no-marker"                    # 協定版本不對
    assert has("") == "NO:no-marker"
    # 行尾多空白、行內註解：仍判新格式（以前行尾 $ 錨定會靜默失配）
    assert has(mark + "   \n" + entry + "   \n  exit 0\nfi") == "YES:"
    assert has(mark + "  # 協定版本\n" + entry + "  # 只預檢就結束\n  exit 0\nfi") == "YES:"
    assert has(mark + "\n" + entry + "\t\nfi") == "YES:"
    # 但入口語句後面接的是別的指令（不是註解）→ 不是我們認得的入口
    assert has(mark + "\n" + entry + " echo hi\nfi") == "NO:entry-mismatch"
    # 標記在、入口整行被註解掉 → 不算
    assert has(mark + "\n# " + entry + "\nfi") == "NO:entry-mismatch"


def _deploy_has_fn() -> str:
    a = INSTALL.index("_deploy_has_precheck() {")
    return INSTALL[a:INSTALL.index("\n}\n", a) + 3]


@needs_bash
def test_預檢輸出列出安裝程式自己要用的每一項():
    rc, out, err = _run(_pre() + "mk_old\nAV=100000\nspace_precheck\n")
    assert rc == 0, err
    assert "安裝程式自己要用" in out and "備份舊版 app" in out and "自動還原預留" in out


@needs_bash
def test_量得到的數字來自實際檔案_gz與xz的展開大小():
    body = ("head -c 4194304 /dev/zero > $_T/blob\n(cd $_T && tar czf $APP_SRC/frontend-output.tar.gz blob)\n"
            "(cd $_T && tar czf $RT_SRC/wheels.tar.gz blob)\n"
            "space_build_extra\nprintf '%s' \"$SPACE_EXTRA\"\n")
    rc, out, err = _run(_pre() + body)
    assert rc == 0, err
    rows = {l.split("|")[0]: int(l.split("|")[2]) for l in out.splitlines() if l.count("|") == 2}
    fe = [v for k, v in rows.items() if k.startswith("預建前端解開到")]
    wh = [v for k, v in rows.items() if k.startswith("離線 wheels 解開到")]
    sv = [v for k, v in rows.items() if k.startswith("wheels.tar.gz 另存一份")]
    assert fe and 4 <= fe[0] <= 6, rows                      # 4MiB 的檔 → 展開後約 4～5MB（tar 開銷）
    assert wh and 4 <= wh[0] <= 6, rows
    assert sv and sv[0] <= 1, rows                           # 壓縮後很小（全 0 位元組）
    # 沒有 wheels 來源時不憑空加這兩項
    rc, out, err = _run(_pre() + "space_build_extra\nprintf '%s' \"$SPACE_EXTRA\"\n")
    assert "離線 wheels" not in out


# ───────────────────────── deploy.sh 的「只預檢」模式 ─────────────────────────

def _deploy_precheck_script(env: str, extra: str = "", clock=False) -> str:
    """真的以 bash 執行 deploy.sh（只預檢模式，開頭就結束）；PATH 放假的 systemctl／python3.11／npm 等當罠，被呼叫就留痕。"""
    return r'''set -uo pipefail
_T=$(mktemp -d)
trap 'rm -rf "$_T"' EXIT
mkdir -p $_T/shim $_T/work $_T/repo/APP/asset-module
_REAL_DATE=$(type -P date)
for c in systemctl useradd python3.11 npm node chown sudo firewall-cmd nginx pip pip3; do
  printf '#!/bin/sh\necho "$0 $*" >> "%s"\n' "$_T/canary" > $_T/shim/$c; chmod +x $_T/shim/$c
done
''' + r'''printf '#!/bin/sh\ncase "$*" in *%%u*) echo "${FAKE_CLOCK:-''' + (IN_WINDOW_CLOCK if clock else DEFAULT_CLOCK) + r'''}";; *) exec "%s" "$@";; esac\n' "$_REAL_DATE" > $_T/shim/date; chmod +x $_T/shim/date
PATH="$_T/shim:$PATH"
cat > $_T/repo/APP/asset-module/deploy.sh <<'__EOS_DEPLOY__'
''' + DEPLOY + r'''
__EOS_DEPLOY__
export _T AV=100000 MT=/fake
df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/mapper/x y 99999999 1 %s 1%% %s\n' "$((AV * 1024))" "$MT"; }
export -f df
unset API_HOST || true
export WEBIT_APP=$_T/repo/APP/asset-module WEBIT_DATA=$_T/nodata WEBIT_VENV=$_T/novenv
''' + env + "\n" + r'''bash $_T/repo/APP/asset-module/deploy.sh
rc=$?
echo "RC=$rc"
echo "CANARY=[$(cat $_T/canary 2>/dev/null)]"
[ -e $_T/nodata ] && echo DATA_CREATED || echo DATA_NOT_CREATED
[ -e $_T/novenv ] && echo VENV_CREATED || echo VENV_NOT_CREATED
''' + extra + "\n"


@needs_bash
def test_deploy_sh只預檢_夠_離開碼0_唯讀_沒有呼叫任何部署動作():
    rc, out, err = _run(_deploy_precheck_script("export WEBIT_SPACE_PRECHECK_ONLY=install\nAV=100000"))
    assert "RC=0" in out, (out, err)
    assert "CANARY=[]" in out and "DATA_NOT_CREATED" in out and "VENV_NOT_CREATED" in out
    assert "=====" not in out                                   # 沒有進任何 [n/7] 步驟


@needs_bash
def test_deploy_sh只預檢_不夠_離開碼10_訊息照實_有掛載點與數字():
    rc, out, err = _run(_deploy_precheck_script(
        "export WEBIT_SPACE_PRECHECK_ONLY=install\nAV=700\nexport WEBIT_SPACE_EXTRA=$'新程式|'$_T$'/x|50\\n備份|'$_T$'/y|20'"))
    assert "RC=10" in out and "CANARY=[]" in out and "DATA_NOT_CREATED" in out, (out, err)
    assert "安裝尚未動手" in err and "服務沒停" in err
    assert "剩 700 MB" in err and "這次需要約 1570 MB" in err         # 基本 500＋資料 1000＋額外 50＋20
    assert "安裝程式自己要用的：新程式 50 MB、備份 20 MB" in err
    assert "sudo WEBIT_SKIP_SPACE_CHECK=1 bash" in err and "sudo env WEBIT_SKIP_SPACE_CHECK=1" in err
    assert "測試暫存" not in err                                      # 預檢不跑測試，不列這一格


@needs_bash
@pytest.mark.parametrize("env,expect", [
    ("export WEBIT_SPACE_PRECHECK_ONLY=bogus", "只接受 install"),
    ("export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_SPACE_EXTRA='只有兩欄|/x'", "格式不對"),
    ("export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_SPACE_EXTRA='a|/x|10G'", "不是純數字"),
    ("export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_SPACE_EXTRA='|/x|10'", "空的"),
    ("export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_MIN_FREE_MB_BASE=10G", "不是純數字"),
])
def test_deploy_sh只預檢_設定錯_離開碼11_不放行(env, expect):
    rc, out, err = _run(_deploy_precheck_script(env))
    assert "RC=11" in out and expect in err and "CANARY=[]" in out, (out, err)


@needs_bash
def test_deploy_sh只預檢_略過開關_離開碼0_有醒目一行():
    rc, out, err = _run(_deploy_precheck_script("export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_SKIP_SPACE_CHECK=1\nAV=1"))
    assert "RC=0" in out and "⚠️⚠️ WEBIT_SKIP_SPACE_CHECK=1 → 略過磁碟空間檢查" in out


@needs_bash
def test_deploy_sh只預檢_平日不部署時段_專屬離開碼12_放行開關有效_不需要API_HOST():
    pre = "export WEBIT_SPACE_PRECHECK_ONLY=install"
    rc, out, err = _run(_deploy_precheck_script(pre, clock=True))
    assert "RC=12" in out and "平日 07:00–09:30 不部署" in out and "安裝尚未動手（服務、舊版程式、資料庫都沒動）" in out, (out, err)
    assert "sudo WEBIT_DEPLOY_ANYTIME=1 bash" in out and "sudo env WEBIT_DEPLOY_ANYTIME=1" in out
    assert "CANARY=[]" in out and "DATA_NOT_CREATED" in out
    rc, out, err = _run(_deploy_precheck_script(pre + "\nexport WEBIT_DEPLOY_ANYTIME=1", clock=True))       # 既有放行開關：照樣放行
    assert "RC=0" in out and "不部署" not in out, (out, err)
    # 對照：同一個時鐘、沒有預檢模式 → 原本的規則照舊擋（離開碼 1，不是 12；開頭就結束，不會跑任何步驟）
    rc, out, err = _run(_deploy_precheck_script("unset WEBIT_SPACE_PRECHECK_ONLY", clock=True))
    assert "RC=1" in out and "平日 07:00–09:30 不部署" in out and "CANARY=[]" in out and "DATA_NOT_CREATED" in out


def test_開頭時段讀取不用here_string_規則本身沒變():
    head = DEPLOY[:DEPLOY.index("# 這些可由引導腳本 setup.sh")]
    code = "\n".join(l for l in head.splitlines() if not l.lstrip().startswith("#"))
    assert "<<<" not in code
    assert '[ "$_dow" -le 5 ] && [ "$((10#$_hm))" -ge 700 ] && [ "$((10#$_hm))" -lt 930 ]' in code


@needs_bash
def test_install_sh對各離開碼各自反應_其他非0一律當預檢異常_不說是空間不夠():
    def run(code: int):
        fake = f"#!/bin/sh\necho FAKE_DEPLOY_OUT >&2\nexit {code}\n"
        # 結束時印出假 systemctl 的紀錄：die 之後有沒有任何動手（停服務）的痕跡
        return _run(_pre(_fake_with_marker(fake)) + 'trap \'echo "CALLS=[$(cat $CALLS)]"; rm -rf "$_T"\' EXIT\n' + "mk_old\nspace_precheck\necho NOT_REACHED\n")
    for code, key in ((10, "磁碟空間不夠，安裝沒有動手"), (11, "空間檢查的設定有誤"), (12, "不部署時段，安裝沒有動手")):
        rc, out, err = run(code)
        assert rc == 1 and key in out and "NOT_REACHED" not in out, (code, out)
        assert "沒動的：" in out
    for code in (1, 2, 127, 139):                                   # bash 自己的錯誤、崩潰：不是結論
        rc, out, err = run(code)
        assert rc == 1 and "NOT_REACHED" not in out, (code, out)
        assert f"空間預檢程式異常結束（離開碼 {code}）" in out and "不是「空間不夠」的結論" in out and "FAKE_DEPLOY_OUT" in err
        assert "磁碟空間不夠，安裝沒有動手" not in out and "設定有誤" not in out
        assert "沒動的：" in out
    for code in (1, 10, 11, 12, 127):                                # 每一種結論都沒有停服務（以前那條 "systemctl" not in 輸出的斷言怎麼改壞都不會紅，已換成讀假 systemctl 的紀錄）
        assert "CALLS=[]" in run(code)[1], code


def _fake_with_marker(body: str) -> str:
    """假 deploy.sh（要被判成『懂預檢』，才會被呼叫）：協定標記與入口語句各一行，其餘是指定的行為。"""
    lines = body.split("\n")[1:]                                  # 去掉 shebang
    return '#!/bin/sh\n_SPACE_PRECHECK_PROTOCOL=2\nif [ -n "${WEBIT_SPACE_PRECHECK_ONLY:-}" ]; then\n' + "\n".join(lines) + "\nfi\n"


# ───────────────────────── R1 補單：量測、路徑含空白、串接、R4 落差 ─────────────────────────

needs_xz = pytest.mark.skipif(shutil.which("xz") is None, reason="需要 xz")


def _mk_small_files_tar(kind: str, n: int = 1500) -> str:
    """做 n 個空檔的壓縮包（串流只有 n×512 位元組，但每個檔實際至少占一個 4KB 區塊）。kind＝z（gz）或 J（xz）。"""
    ext = "tar.gz" if kind == "z" else "tar.xz"
    return (f"mkdir -p $_T/many; seq 1 {n} | while read i; do : > $_T/many/f$i; done\n"
            f"(cd $_T && tar c{kind}f $_T/many.{ext} many)\n")


@needs_bash
@pytest.mark.parametrize("kind", ["z", pytest.param("J", marks=needs_xz)])
def test_解開量加上檔案數乘4KB的區塊開銷(kind):
    fn = "_gz_unpacked_mb" if kind == "z" else "_xz_unpacked_mb"
    ext = "tar.gz" if kind == "z" else "tar.xz"
    body = _mk_small_files_tar(kind) + f"{fn} $_T/many.{ext}\n"
    rc, out, err = _run(_pre() + body)
    assert rc == 0, err
    mb = int(out.strip().splitlines()[-1])
    # 串流大小約 0.7MB（1500×512）；加上 1500×4KB＝約 5.9MB 的區塊開銷 → 約 7MB。沒有開銷的舊算法只會得到 1
    assert 6 <= mb <= 9, mb


@needs_bash
def test_後備倍率_gzip回0或讀不到_用壓縮檔大小乘4_xz乘8_檔案數讀不到用展開量除16KB():
    mk = "head -c 8388608 /dev/urandom > $_T/rnd\n(cd $_T && tar czf $_T/r.tar.gz rnd)\n"
    rc, out, err = _run(_pre() + mk + "_gz_unpacked_mb $_T/r.tar.gz\n")
    normal = int(out.strip().splitlines()[-1])                         # 真的 gzip -l：約 8MB＋1 個檔的區塊
    assert 8 <= normal <= 10, normal
    # gzip -l 回 0（異常壓縮檔）→ 不可信任，退回「壓縮檔大小×4」＝約 32MB
    fake = "gzip() { printf 'compressed uncompressed ratio name\\n 100 0 0%% x\\n'; }\n"
    rc, out, err = _run(_pre() + mk + fake + "_gz_unpacked_mb $_T/r.tar.gz\n")
    fb = int(out.strip().splitlines()[-1])
    assert 30 <= fb <= 36, fb
    # 讀不到（沒有輸出）也一樣
    rc, out, err = _run(_pre() + mk + "gzip() { :; }\n_gz_unpacked_mb $_T/r.tar.gz\n")
    assert 30 <= int(out.strip().splitlines()[-1]) <= 36
    # 檔案數讀不到（tar t 失敗）→ 用「展開量 ÷ 16KB」當檔案數：8MB → 512 個檔 → 多 2MB 的區塊開銷，比真的只有 1 個檔時多
    rc, out, err = _run(_pre() + mk + "tar() { return 1; }\n_gz_unpacked_mb $_T/r.tar.gz\n")
    nofiles = int(out.strip().splitlines()[-1])
    assert nofiles >= normal + 1, (normal, nofiles)


@needs_bash
@needs_xz
def test_xz後備倍率8_讀不到xz清單時():
    mk = "head -c 4194304 /dev/urandom > $_T/rnd\n(cd $_T && tar cJf $_T/r.tar.xz rnd)\n"
    rc, out, err = _run(_pre() + mk + "_xz_unpacked_mb $_T/r.tar.xz\n")
    assert 4 <= int(out.strip().splitlines()[-1]) <= 6
    rc, out, err = _run(_pre() + mk + "xz() { :; }\n_xz_unpacked_mb $_T/r.tar.xz\n")
    assert 32 <= int(out.strip().splitlines()[-1]) <= 38                  # 4MB 壓縮檔 ×8


@needs_bash
@needs_xz
def test_可攜Python與Node_只有第一次才算_系統已有或runtime已裝就不算():
    mk = ("mkdir -p $_T/pk; head -c 2097152 /dev/urandom > $_T/pk/p; (cd $_T && tar czf $RT_SRC/python311-standalone.tar.gz pk)\n"
          "head -c 2097152 /dev/urandom > $_T/pk/n; (cd $_T && tar cJf $RT_SRC/node-v20.1.0-linux-x64.tar.xz pk)\n"
          "mkdir -p $_T/shim; printf '#!/bin/sh\\necho v10.0.0\\n' > $_T/shim/node; chmod +x $_T/shim/node; PATH=\"$_T/shim:$PATH\"\n"
          # 跑測試的機器可能真的裝了 python3.11（雲端、開發機）：只認 shim 裡的，「系統有沒有」由測試自己決定
          "command() { if [ \"$*\" = '-v python3.11' ] && [ ! -x $_T/shim/python3.11 ]; then return 1; fi; builtin command \"$@\"; }\n")
    show = "space_build_extra\nprintf '%s' \"$SPACE_EXTRA\" | cut -d'|' -f1\n"
    def labels(extra):
        rc, out, err = _run(_pre() + mk + extra + show)
        assert rc == 0, err
        return out
    both = labels("")
    assert "可攜 Python 解開到" in both and "可攜 Node 解開到" in both
    py = "mkdir -p $RUNTIME/python311/bin; printf '#!/bin/sh\\n' > $RUNTIME/python311/bin/python3; chmod +x $RUNTIME/python311/bin/python3\n"
    o = labels(py)
    assert "可攜 Python" not in o and "可攜 Node 解開到" in o                      # runtime 已裝過 Python
    nd = "mkdir -p $RUNTIME/node/bin; printf '#!/bin/sh\\n' > $RUNTIME/node/bin/node; chmod +x $RUNTIME/node/bin/node\n"
    o = labels(nd)
    assert "可攜 Node" not in o and "可攜 Python 解開到" in o
    sys_py = "printf '#!/bin/sh\\n' > $_T/shim/python3.11; chmod +x $_T/shim/python3.11\n"
    assert "可攜 Python" not in labels(sys_py)                                    # 系統已有 python3.11
    sys_node20 = "printf '#!/bin/sh\\necho v20.3.1\\n' > $_T/shim/node; chmod +x $_T/shim/node\n"
    assert "可攜 Node" not in labels(sys_node20)                                  # 系統 node 20 以上
    sys_node18 = "printf '#!/bin/sh\\necho v18.9.0\\n' > $_T/shim/node; chmod +x $_T/shim/node\n"
    assert "可攜 Node 解開到" in labels(sys_node18)                                # 系統 node 太舊 → 仍要解


@needs_bash
def test_WEBIT_SPACE_EXTRA路徑含空白_照算():
    env = "export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=0\nexport WEBIT_SPACE_EXTRA=$'有空白|'$_T$'/dir with space/x y|50\\n另一項|'$_T$'/z|10'\n"
    rc, out, err = _run(_deploy_precheck_script(env + "AV=59"))
    assert "RC=10" in out and "安裝程式自己要用的：有空白 50 MB、另一項 10 MB" in err and "這次需要約 60 MB" in err, (out, err)
    rc, out, err = _run(_deploy_precheck_script(env + "AV=60"))
    assert "RC=0" in out, (out, err)


def _chain_script(svc_state: str) -> str:
    """整條串接都用原文片段實跑：
    假 deploy.sh（exit 1）←(setup.sh 的 ERR trap＋呼叫 deploy.sh 那一行，原文)← install.sh 的「呼叫 setup.sh、非 0 就 die」(原文)
    ← die() → rollback_install()（原文）。假 systemctl 的 is-active 回傳 svc_state。"""
    setup = (ROOT / "APP" / "asset-module" / "setup.sh").read_text(encoding="utf-8")
    call = 'WEBIT_E2E_ACCEPT=manual bash "$APP_DIR/deploy.sh"'
    assert call in setup and setup.count(call) == 1
    assert "|| true" not in setup[setup.index(call):setup.index(call) + len(call) + 20]      # 呼叫那行沒有吞掉失敗
    a = setup.index("on_error() {")
    trap_block = setup[a:setup.index("trap on_error ERR", a) + len("trap on_error ERR")]
    funcs = _fn(INSTALL, "die") + _fn(INSTALL, "rollback_install")
    # install.sh 裡「呼叫 setup.sh、非 0 就 die」那一段（原文）：從 bash "$APP_SRC/setup.sh" 到 die 的最後一個續行
    m = re.search(r'^WEBIT_RT_SRC="\$RT_SRC" bash "\$APP_SRC/setup\.sh"\n_rc=\$\?\n\[ "\$_rc" = 0 \] \|\| die \\\n(?:    .*\\\n)*    [^\n]*\n', INSTALL, re.M)
    assert m, "install.sh 找不到『呼叫 setup.sh、非 0 就 die』那一段（被改掉或拿掉了）"
    run_setup = m.group(0)
    return r"""set -uo pipefail
_T=$(mktemp -d); trap 'rm -rf "$_T"' EXIT
APP_DIR=$_T/app; DATA_DIR=$_T/data; BK_DIR=$_T/bk; WORK=$_T/work; RT_SRC=$_T/rt; APP_SRC=$_T/src; mkdir -p $APP_DIR/backend $APP_DIR/frontend $DATA_DIR $BK_DIR $APP_SRC
echo '{"version": "2.127.0"}' > $APP_DIR/backend/version.json; echo old > $APP_DIR/frontend/f.txt; echo OLD-DB > $DATA_DIR/asset.db
echo 'SVC_USER=nobody_such_user' > $DATA_DIR/install.conf
(cd $APP_DIR && tar czf $BK_DIR/app.tar.gz backend frontend); cp $DATA_DIR/asset.db $BK_DIR/asset.db
# 模擬安裝途中：新檔已換上、資料庫已被遷移
echo '{"version": "2.127.3"}' > $APP_DIR/backend/version.json; echo NEW-DB > $DATA_DIR/asset.db
printf '#!/bin/sh\necho "deploy.sh：磁碟空間不夠（假的）" >&2\nexit 1\n' > $APP_DIR/deploy.sh
SVC_STATE=""" + svc_state + r"""
systemctl() { echo "systemctl $*" >> $_T/calls; case "$1" in is-active) echo "$SVC_STATE";; esac; return 0; }
sleep() { :; }
export APP_DIR
""" + "\n" + funcs + r"""
# ---- 假的 setup.sh：setup.sh 的 ERR trap＋呼叫 deploy.sh 那一行（原文），放進子行程實跑 ----
cat > $APP_SRC/setup.sh <<'__SETUP__'
set -uo pipefail
STEP=7; CURRENT="呼叫 deploy.sh"; LOG=/tmp/fake.log
""" + trap_block + r"""
echo BEFORE_DEPLOY
""" + call + r"""
echo AFTER_DEPLOY_SHOULD_NOT_PRINT
__SETUP__
# ---- install.sh 呼叫 setup.sh、非 0 就 die（原文）→ die 觸發重裝自動還原 ----
INSTALL_STARTED=1; REINSTALL=1; ROLLED_BACK=0; BK_OK=1; SVC_STOPPED=1; OLD_VER=2.127.0; STEP=11
(
""" + run_setup + r"""
echo AFTER_DIE_SHOULD_NOT_PRINT
)
echo "CHAIN_RC=$?"
echo "VERSION_AFTER=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' $APP_DIR/backend/version.json)"
echo "DB_AFTER=$(cat $DATA_DIR/asset.db)"
# ---- 還原函式本身的回傳值（對同一份備份再還原一次）----
( rollback_install >/dev/null 2>&1; echo "ROLLBACK_RC=$?" )
"""


@needs_bash
def test_串接_deploy_sh非0_setup_sh的ERR_trap中止_install_sh看到非0就die_重裝自動還原_服務起來():
    rc, out, err = _run(_chain_script("active"))
    assert "BEFORE_DEPLOY" in out and "AFTER_DEPLOY_SHOULD_NOT_PRINT" not in out and "AFTER_DIE_SHOULD_NOT_PRINT" not in out, (out, err)
    assert "安裝中斷" in out and "磁碟空間不夠（假的）" in err                      # setup.sh 的 ERR trap 立刻中止（假 deploy.sh 的訊息在 stderr）
    assert "setup.sh 以離開碼 1 結束" in out and "安裝停止" in out                  # install.sh 看到非 0 → die（拿掉那個判斷這裡就不會有）
    assert "↩ 自動還原到安裝前的版本（2.127.0）" in out and "CHAIN_RC=1" in out     # die 直接觸發回滾
    assert "VERSION_AFTER=2.127.0" in out and "DB_AFTER=OLD-DB" in out            # 真的還原了 app 與資料庫
    assert "服務狀態： api=active web=active" in out and "還原後服務沒有全部起來" not in out   # 假 systemctl 回 active：還原走成功分支
    assert "ROLLBACK_RC=0" in out                                                # 還原函式回傳成功


@needs_bash
def test_串接_還原後服務沒起來_印出還原沒有完全成功_還原函式回傳非0():
    rc, out, err = _run(_chain_script("inactive"))
    assert "↩ 自動還原到安裝前的版本（2.127.0）" in out and "VERSION_AFTER=2.127.0" in out and "DB_AFTER=OLD-DB" in out
    assert "!! 還原後服務沒有全部起來（api=inactive web=inactive）" in out and "請交給 AI／維運處理" in out
    assert "ROLLBACK_RC=1" in out


@needs_bash
def test_串接_全新安裝時die不會回滾_不動任何東西():
    def func(text: str, name: str) -> str:
        m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
        return m.group(0)
    funcs = func(INSTALL, "die") + func(INSTALL, "rollback_install")
    script = "set -uo pipefail\nsystemctl() { echo \"systemctl $*\"; }\nrollback_called=0\n" + funcs.replace("rollback_install() {", "rollback_install() {\n  echo ROLLBACK_CALLED_WRONGLY\n", 1) + \
        "\nSTEP=11; INSTALL_STARTED=1; REINSTALL=0; ROLLED_BACK=0; SVC_STOPPED=0\n( die \"setup.sh 以離開碼 1 結束。\" )\necho DIE_RC=$?\n"
    rc, out, err = _run(script)
    assert "DIE_RC=1" in out and "ROLLBACK_CALLED_WRONGLY" not in out and "systemctl" not in out


@needs_bash
def test_R4_asset_db的wal兩邊同一個量法_預檢與deploy_sh得到同一個數字():
    env = "export WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=10\nmk_old\nhead -c 41943040 /dev/zero > $DATA_DIR/asset.db-wal\nAV=1\n"      # db 5MB＋wal 40MB＝45MB
    rc, out, err = _run(_pre() + env + "space_precheck\n")
    assert rc == 1, (out, err)
    assert "asset.db 約 45 MB 的 3 倍" in err and "已含 asset.db-wal" in err                    # deploy.sh 的算法：3×(db＋wal)
    rc, out, err = _run(_pre() + env.replace("AV=1", "AV=1000") + "space_build_extra\nprintf '%s' \"$SPACE_EXTRA\" | grep '資料庫一致性備份'\n")
    assert out.strip().endswith("|45"), out                                                  # 安裝程式量的資料庫備份：同一個 45
    # 沒有 wal 時是 5：證明 wal 真的有算進去
    rc, out, err = _run(_pre() + "export WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=10\nmk_old\nAV=1\nspace_precheck\n")
    assert "asset.db 約 5 MB 的 3 倍" in err


@needs_bash
def test_R4_venv所在掛載點納入檢查_全新安裝有一項_重裝且venv已存在就不算():
    wh = "head -c 4194304 /dev/urandom > $_T/w; (cd $_T && tar czf $RT_SRC/wheels.tar.gz w)\n"
    env = "export WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=0\n" + wh + "mkdir -p $VENV_DIR\nexport MT_V=/m_venv AV_V=5\nAV=100000\n"
    rc, out, err = _run(_pre() + env + "space_precheck\n")
    assert rc == 1 and "掛載點 /m_venv" in err and "Python 環境（建 venv＋離線裝套件" in err, (out, err)
    assert "剩 5 MB" in err
    rc, out, err = _run(_pre() + env + "mk_old\nmkdir -p $VENV_DIR/bin; printf '#!/bin/sh\\n' > $VENV_DIR/bin/python; chmod +x $VENV_DIR/bin/python\nspace_precheck\necho OK\n")
    assert rc == 0 and "OK" in out and "Python 環境" not in out                              # venv 已存在 → 這一項不算


@needs_bash
def test_R4_目標機殘留node_modules_預檢就把前端建置算進去_與後面同一個判斷():
    env = "export WEBIT_MIN_FREE_MB_BASE=0 WEBIT_MIN_FREE_MB_DATA=0\nAV=1\n"
    rc, out, err = _run(_pre() + env + "mk_old\nspace_precheck\n")
    base = _need_from(err)
    rc, out, err = _run(_pre() + env + "mk_old\nmkdir -p $APP_DIR/frontend/node_modules\nspace_precheck\n")
    assert _need_from(err) == base + 1500, err                                                # 多算 BUILD 1500
    assert "frontend/node_modules 有殘留" in err and "會判成要重建前端" in err and "前端建置 1500 MB" in err
    # 與 [4/7] 同一個判斷：共用 _frontend_no_dev_modules
    assert DEPLOY.count("_frontend_no_dev_modules") >= 3
    assert "[ ! -d \"$APP/frontend/node_modules\" ]" in DEPLOY and DEPLOY.count('[ ! -d "$APP/frontend/node_modules" ]') == 1


def _rough_gate_src() -> str:
    return _fn(INSTALL, "_space_df") + _fn(INSTALL, "_rg_existing") + _fn(INSTALL, "rough_space_gate")


def _gate_pre(fake_df: str, files: str = "whole") -> str:
    """粗略檢查的測試環境：HERE 放假的安裝檔（app 2MB、runtime 3MB；files＝parts 時 runtime 分成 2MB＋1MB 兩份），WORK／RT_SRC 各自一個資料夾。"""
    if files == "parts":
        rt = "head -c 2097152 /dev/zero > $HERE/webit3-runtime-linux.tar.gz.part00; head -c 1048576 /dev/zero > $HERE/webit3-runtime-linux.tar.gz.part01\n"
    else:
        rt = "head -c 3145728 /dev/zero > $HERE/webit3-runtime-linux.tar.gz\n"
    return ("set -uo pipefail\n_T=$(mktemp -d); trap 'rm -rf \"$_T\"' EXIT\nHERE=$_T/here; WORK=$_T/work/install; RT_SRC=$_T/runtime/.src\n"
            "mkdir -p $HERE $_T/work $_T/runtime\nhead -c 2097152 /dev/zero > $HERE/webit3-app-v1.tar.gz\n" + rt +
            "die() { echo \"DIE: $*\"; exit 1; }\nexport _T\n" + fake_df + "\nexport -f df\n" + _rough_gate_src() + "\n")


# df 假造：W／R＝工作區／runtime 素材目錄那邊的剩餘 MB（KB 另算）；掛載點 MW／MR
_DF_MB = ("df() { local p=\"${@: -1}\" av=$AV_W mt=${MT_W:-/fake}; case \"$p\" in \"$_T/runtime\"*) av=${AV_R:-$AV_W}; mt=${MT_R:-${MT_W:-/fake}};; esac;\n"
          "  printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/mapper/x y 99999999 1 %s 1%% %s\\n' \"$((av * 1024))\" \"$mt\"; }\n")


@needs_bash
def test_最早的粗略檢查_複製任何安裝檔之前就擋_略過開關有效():
    pre = _gate_pre(_DF_MB)
    # 需求＝複製 5 + 合併 0（已是整包）+ 解 app 2×4＝13（同一個掛載點再加 runtime 解開 3＝16MB）
    rc, out, err = _run(pre + "AV_W=15\nrough_space_gate\necho PASSED\nls $_T/work | head -1\n")
    assert rc == 1 and "PASSED" not in out and "至少要 16 MB" in out and "什麼都沒動：還沒複製任何安裝檔" in out, out
    assert "sudo WEBIT_SKIP_SPACE_CHECK=1 bash" in out and "sudo env WEBIT_SKIP_SPACE_CHECK=1" in out
    rc, out, err = _run(pre + "AV_W=16\nrough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out
    rc, out, err = _run(pre + "AV_W=1\nexport WEBIT_SKIP_SPACE_CHECK=1\nrough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out
    # 呼叫位置：在複製之前（cp 之前、mkdir 工作區之前）
    seg = INSTALL[INSTALL.index('  rough_space_gate\n'):]
    assert seg.index("rough_space_gate") < seg.index('cp -f "$f" "$WORK/$_b"')
    assert INSTALL.index("  rough_space_gate\n") < INSTALL.index('mkdir -p "$WORK" || die')


@needs_bash
def test_粗略檢查_可用欄是負數_要擋_不是當讀不到放行():
    # ext4／xfs 寫超過保留區後 df 的可用欄會是負數：磁碟最滿的時候不可以反而放行
    neg = ("df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/sda1 99999999 99999999 -2048 101%% /fake\\n'; }\n")
    rc, out, err = _run(_gate_pre(neg) + "rough_space_gate\necho PASSED\n")
    assert rc == 1 and "PASSED" not in out and "剩 0 MB" in out and "掛載點 /fake" in out, (out, err)


@needs_bash
def test_粗略檢查_裝置名與掛載點含空白_不會切錯欄():
    # 裝置名含空白：以前用 awk 的第 4 欄會抓到「Used」那欄的數字（或字串）而放行／誤判
    sp = ("df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/mapper/my vg-root 99999999 7 %s 1%% /mnt/my disk\\n' \"$((AV_W * 1024))\"; }\n")
    pre = _gate_pre(sp)
    rc, out, err = _run(pre + "AV_W=15\nrough_space_gate\necho PASSED\n")
    assert rc == 1 and "PASSED" not in out and "剩 15 MB" in out and "掛載點 /mnt/my disk" in out, (out, err)
    rc, out, err = _run(pre + "AV_W=16\nrough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out, (out, err)


@needs_bash
def test_粗略檢查_讀不到剩餘空間_放行但印警告_不靜默():
    none = "df() { return 1; }\n"
    rc, out, err = _run(_gate_pre(none) + "rough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out
    assert "讀不到" in out and "沒有檢查到" in out and "後面的預檢會再查一次" in out


@needs_bash
def test_粗略檢查_分割檔合併出的整包有算進去_弄成0要紅():
    # runtime 分成 2MB＋1MB 兩份：複製 2+1+2(app)＝5、合併再一份 3、解 app 2×4＝8、同掛載點解 runtime 3 → 19MB
    pre = _gate_pre(_DF_MB, files="parts")
    rc, out, err = _run(pre + "AV_W=18\nrough_space_gate\necho PASSED\n")
    assert rc == 1 and "PASSED" not in out and "至少要 19 MB" in out, (out, err)
    rc, out, err = _run(pre + "AV_W=19\nrough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out, (out, err)
    # 對照：同樣大小但是整包（不用合併）→ 16MB
    rc, out, err = _run(_gate_pre(_DF_MB) + "AV_W=16\nrough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out


@needs_bash
def test_粗略檢查_工作區與runtime不同掛載點_各算各的_不把runtime算到工作區頭上():
    pre = _gate_pre(_DF_MB)
    ok = "export MT_W=/m_work MT_R=/m_rt\n"
    # 工作區 13（5 複製＋8 解 app）、runtime 3：各自剛好夠 → 通過（若把 runtime 加到工作區上會要 16 而誤擋）
    rc, out, err = _run(pre + ok + "AV_W=13 AV_R=3\nrough_space_gate\necho PASSED\n")
    assert rc == 0 and "PASSED" in out, (out, err)
    rc, out, err = _run(pre + ok + "AV_W=12 AV_R=100\nrough_space_gate\necho PASSED\n")
    assert rc == 1 and "掛載點 /m_work" in out and "剩 12 MB，粗估至少要 13 MB" in out and "/m_rt" not in out, (out, err)
    rc, out, err = _run(pre + ok + "AV_W=100 AV_R=2\nrough_space_gate\necho PASSED\n")
    assert rc == 1 and "掛載點 /m_rt" in out and "剩 2 MB，粗估至少要 3 MB" in out and "/m_work" not in out, (out, err)
    rc, out, err = _run(pre + ok + "AV_W=1 AV_R=1\nrough_space_gate\necho PASSED\n")
    assert rc == 1 and "掛載點 /m_work" in out and "掛載點 /m_rt" in out                      # 兩個都不夠：兩個都點名


def test_粗略檢查用的df解析與deploy_sh那一份逐字相同_不自己再寫一份():
    def body(text):
        return _fn(text, "_space_df")
    assert body(INSTALL) == body(DEPLOY)
    assert "awk 'NR==2{print $4}'" not in _fn(INSTALL, "rough_space_gate")               # 舊的自己解析 df 的寫法不在了
    assert "_space_df" in _fn(INSTALL, "rough_space_gate")


@needs_bash
def test_匯出環境_只有預檢真的通過才匯出旗子_舊格式或沒預檢過就不匯出_外面帶進來的也清掉():
    fn = _fn(INSTALL, "export_install_env")
    def env(guard_ok: str, outer: str = ""):
        return _run("set -uo pipefail\nREINSTALL=1; WORK=/w/install\n" + outer + fn + f"_GUARD_OK={guard_ok}\nexport_install_env\n"
                    "env | grep -E '^WEBIT_(INSTALL_SPACE_GUARD|REINSTALL|INSTALL_WORK)=' | sort\n")
    rc, out, err = env("1")
    assert "WEBIT_INSTALL_SPACE_GUARD=1" in out and "WEBIT_REINSTALL=1" in out and "WEBIT_INSTALL_WORK=/w/install" in out
    rc, out, err = env("0")
    assert "WEBIT_INSTALL_SPACE_GUARD" not in out and "WEBIT_REINSTALL=1" in out
    rc, out, err = env("0", "export WEBIT_INSTALL_SPACE_GUARD=1\n")       # 外面帶進來的旗子也不算數
    assert "WEBIT_INSTALL_SPACE_GUARD" not in out


@needs_bash
@pytest.mark.parametrize("case,deploy_body,want_guard", [
    ("新格式且通過", "exit 0", "1"),
    ("舊格式（沒有協定標記）", None, "0"),
    ("標記在但入口格式對不上", "MISMATCH", "0"),
])
def test_退回舊格式時預檢那一段實跑後旗子是0_新格式通過才是1(case, deploy_body, want_guard):
    if deploy_body is None:
        dep = "#!/bin/sh\necho OLD_DEPLOY_RAN > $_T/ran\n"
    elif deploy_body == "MISMATCH":
        dep = "#!/bin/sh\n_SPACE_PRECHECK_PROTOCOL=2\necho OLD_DEPLOY_RAN > $_T/ran\n"
    else:
        dep = _fake_with_marker("#!/bin/sh\nexit 0\n")
    pre = _pre(dep) + "df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/x 99999999 1 %s 1%% /opt\\n' \"$((AV * 1024))\"; }\nexport -f df\nAV=100000\n"   # _funcs() 已含 space_precheck 與 export_install_env（原文）
    rc, out, err = _run(pre + "mk_old\nspace_precheck\nexport_install_env\necho \"GUARD_ENV=[${WEBIT_INSTALL_SPACE_GUARD:-}]\"\n[ -e $_T/ran ] && echo RAN || echo NOT_RAN\n")
    assert rc == 0 and f"GUARD_ENV=[{'1' if want_guard == '1' else ''}]" in out and "NOT_RAN" in out, (case, out, err)
    # 訊息讓人分得出是「這包不支援」還是「格式對不上」
    if deploy_body is None:
        assert "不支援新的空間預檢" in out and "格式對不上" not in out
    elif deploy_body == "MISMATCH":
        assert "入口語句的格式對不上" in out and "不支援新的空間預檢" not in out


@needs_bash
def test_略過開關_舊格式的包_不呼叫它_旗子不開_摘要註明():
    dep = "#!/bin/sh\necho OLD_DEPLOY_RAN > $_T/ran\n"
    rc, out, err = _run(_pre(dep) + "mk_old\nexport WEBIT_SKIP_SPACE_CHECK=1\nspace_precheck\necho \"NOTE=[$SPACE_NOTE]\"\necho \"GUARD_OK=$_GUARD_OK\"\n[ -e $_T/ran ] && echo RAN || echo NOT_RAN\n")
    assert rc == 0 and "NOT_RAN" in out and "GUARD_OK=0" in out and "舊格式的包，且已略過磁碟空間檢查" in out, (out, err)


@needs_bash
def test_資料庫大小讀不到_install_sh不靜默當0_印警告():
    shim = "wc() { return 1; }\n"
    rc, out, err = _run(_pre() + "mk_old\n" + shim + "_file_bytes $DATA_DIR/asset.db\n")
    assert out.strip().splitlines()[-1] == "0" and "讀不到" in err and "只用了下限" in err, (out, err)
    rc, out, err = _run(_pre() + "mk_old\n_file_bytes $DATA_DIR/asset.db\n")                # 正常讀得到：5MB、沒有警告
    assert out.strip().splitlines()[-1] == "5242880" and "讀不到" not in err
    rc, out, err = _run(_pre() + "mk_old\n_file_bytes $DATA_DIR/no_such\n")                  # 檔案不存在不是錯誤
    assert out.strip().splitlines()[-1] == "0" and "讀不到" not in err


@needs_bash
def test_deploy_sh預檢_資料庫大小讀不到_照實講只用了下限_不靜默降回():
    env = "export WEBIT_SPACE_PRECHECK_ONLY=install\nmkdir -p $_T/nodata; head -c 1048576 /dev/zero > $_T/nodata/asset.db\n"
    rc, out, err = _run(_deploy_precheck_script(env + "printf '#!/bin/sh\\nexit 1\\n' > $_T/shim/wc; chmod +x $_T/shim/wc\nAV=100000"))
    assert "RC=0" in out, (out, err)                                                      # 不擋（沒有依據說不夠），但要講
    assert "資料庫大小讀不到" in err and "只用了下限 1000 MB" in err and "三倍規則沒有套用" in err
    rc, out, err = _run(_deploy_precheck_script(env + "AV=100000"))                       # 讀得到時沒有這句
    assert "RC=0" in out and "資料庫大小讀不到" not in err


@needs_bash
def test_deploy_sh預檢_離不部署時段開始還有幾分鐘_直接在deploy_sh裡算():
    pre = "export WEBIT_SPACE_PRECHECK_ONLY=install\nAV=100000\n"
    rc, out, err = _run(_deploy_precheck_script(pre + "export FAKE_CLOCK='2 0635 2026-12-22 06:35'", clock=True))
    assert "RC=0" in out and "還有 25 分鐘" in out, (out, err)
    rc, out, err = _run(_deploy_precheck_script(pre + "export FAKE_CLOCK='7 0635 2026-12-27 06:35'", clock=True))    # 星期日
    assert "RC=0" in out and "還有" not in out
    rc, out, err = _run(_deploy_precheck_script(pre + "export FAKE_CLOCK='2 0700 2026-12-22 07:00'", clock=True))    # 07:00 整：已在時段內，擋
    assert "RC=12" in out


@needs_bash
def test_deploy_sh預檢_略過空間檢查不放行不部署時段_放行開關才放行():
    pre = "export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_SKIP_SPACE_CHECK=1\nAV=1\n"
    rc, out, err = _run(_deploy_precheck_script(pre, clock=True))
    assert "RC=12" in out and "平日 07:00–09:30 不部署" in out and "CANARY=[]" in out, (out, err)
    rc, out, err = _run(_deploy_precheck_script(pre + "export WEBIT_DEPLOY_ANYTIME=1\n", clock=True))
    assert "RC=0" in out and "略過磁碟空間檢查" in out, (out, err)


def test_粗略檢查只在要複製的那條路徑跑_已在工作區內重跑時不跑():
    a = INSTALL.index('if [ "$HERE" = "$WORK" ]; then')
    i_else = INSTALL.index("\nelse\n", a)
    i_call = INSTALL.index("\n  rough_space_gate\n", a)
    i_fi = INSTALL.index("\nfi\n", i_call)
    assert i_else < i_call < i_fi                      # 呼叫在 else（要從別處複製）分支裡
    assert INSTALL.count("\n  rough_space_gate\n") == 1


@needs_bash
@pytest.mark.parametrize("reinstall", [True, False])
def test_舊格式的包在不部署時段_預檢無從判斷_照舊放行_但畫面講清楚(reinstall):
    # 這一格是已知、刻意不修的缺口：舊格式 deploy.sh 不能被呼叫（它會當成整個部署跑起來），所以預檢階段看不到時段；
    # 這個測試把「現在的行為」與「有警語」釘住，改成別的行為（例如開始擋、或警語消失）都要有人同時改這裡。
    dep = "#!/bin/sh\necho OLD_DEPLOY_RAN > $_T/ran\n"
    sane = "df() { printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/x 99999999 1 %s 1%% /opt\\n' \"$((AV * 1024))\"; }\nexport -f df\nAV=100000\n"
    rc, out, err = _run(_pre(dep) + sane + CLOCK_ENV + ("mk_old\n" if reinstall else "") + "space_precheck\necho \"RC=$?\"\necho \"GUARD_OK=$_GUARD_OK\"\n[ -e $_T/ran ] && echo RAN || echo NOT_RAN\n")
    assert "RC=0" in out and "NOT_RAN" in out and "GUARD_OK=0" in out, (out, err)
    assert "無從預先判斷平日 07:00–09:30 不部署時段" in out and "重裝時會自動還原" in out


# ───────────────────────── R3：測試不依賴「現在幾點」、時段放行後空間照量 ─────────────────────────

@needs_bash
def test_輔助函式預設就固定時鐘_不依賴現在幾點_拿掉預設會紅():
    show = "date '+%u %H%M %F %H:%M'\n"
    rc, out, err = _run(_pre() + show)
    assert out.strip().splitlines()[-1] == DEFAULT_CLOCK, (out, err)            # _pre()：預設假時鐘（拿掉預設，這裡會印真的時間）
    rc, out, err = _run(_deploy_precheck_script("export WEBIT_SPACE_PRECHECK_ONLY=install\nAV=100000", extra=show))
    assert "RC=0" in out and out.strip().splitlines()[-1] == DEFAULT_CLOCK, (out, err)   # 預檢腳本：PATH 上的假 date 預設不在時段內
    rc, out, err = _run(_deploy_precheck_script("export WEBIT_SPACE_PRECHECK_ONLY=install\nAV=100000", extra=show, clock=True))
    assert out.strip().splitlines()[-1] == IN_WINDOW_CLOCK                       # 要測時段的才明確覆寫
    # 預設時鐘不在不部署時段內（07:00–09:30），而且是平日——時段判斷照常被走到、只是結論是「放行」
    hm = int(DEFAULT_CLOCK.split()[1])
    assert int(DEFAULT_CLOCK.split()[0]) <= 5 and not (700 <= hm < 930)
    # 沒有靠 WEBIT_DEPLOY_ANYTIME 躲：預設環境裡根本沒設
    rc, out, err = _run(_pre() + 'echo "ANYTIME=[${WEBIT_DEPLOY_ANYTIME:-UNSET}]"\n')
    assert "ANYTIME=[UNSET]" in out
    rc, out, err = _run(_deploy_precheck_script("export WEBIT_SPACE_PRECHECK_ONLY=install", extra='echo "ANYTIME=[${WEBIT_DEPLOY_ANYTIME:-UNSET}]"'))
    assert "ANYTIME=[UNSET]" in out
    # 同一個預設時鐘下，平日時段內的測試（I05 那種）仍能把時段擋出來：時段邏輯沒被預設蓋掉
    rc, out, err = _run(_deploy_precheck_script("export WEBIT_SPACE_PRECHECK_ONLY=install", clock=True))
    assert "RC=12" in out


@needs_bash
@pytest.mark.parametrize("reinstall", [True, False])
def test_時段放行後空間不夠仍回空間不夠_install_sh全新安裝與重裝_不帶略過空間檢查(reinstall):
    body = CLOCK_ENV + ("mk_old\n" if reinstall else "") + "AV=1\nexport WEBIT_DEPLOY_ANYTIME=1\n" + _reinstall_step() + "\necho REACHED_END\n"
    rc, out, err = _run(_pre() + 'trap \'echo "CALLS=[$(cat $CALLS)]"; rm -rf "$_T"\' EXIT\n' + body)
    assert rc == 1 and "REACHED_END" not in out, (out, err)
    assert "DIE: 磁碟空間不夠，安裝沒有動手" in out and "不部署時段" not in out and "CALLS=[]" in out     # 時段放行了，空間照量、照擋
    assert "剩 1 MB" in err


@needs_bash
def test_時段放行後空間不夠仍回10_只預檢直接呼叫_E8_D格離開碼是0_10_11():
    pre = "export WEBIT_SPACE_PRECHECK_ONLY=install WEBIT_DEPLOY_ANYTIME=1\n"
    rc, out, err = _run(_deploy_precheck_script(pre + "AV=700", clock=True))
    assert "RC=10" in out and "剩 700 MB" in err, (out, err)
    rc, out, err = _run(_deploy_precheck_script(pre + "AV=100000", clock=True))
    assert "RC=0" in out
    rc, out, err = _run(_deploy_precheck_script(pre + "export WEBIT_MIN_FREE_MB_BASE=10G\nAV=100000", clock=True))
    assert "RC=11" in out


@needs_bash
def test_全新安裝預檢通過後旗子有匯出_重裝也是():
    for setup in ("", "mk_old\n"):
        rc, out, err = _run(_pre() + setup + "AV=100000\nspace_precheck\necho \"GUARD_OK=$_GUARD_OK\"\nexport_install_env\n"
                            "echo \"GUARD_ENV=[${WEBIT_INSTALL_SPACE_GUARD:-}]\"\n")
        assert rc == 0 and "GUARD_OK=1" in out and "GUARD_ENV=[1]" in out, (setup, out, err)
    rc, out, err = _run(_pre() + "AV=1\n(space_precheck)\necho \"AFTER_DIE_GUARD_OK=$_GUARD_OK\"\n")      # 不夠 → die，沒有匯出
    assert "DIE:" in out and "GUARD_ENV" not in out
