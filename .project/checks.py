#!/usr/bin/env python3
# 強制關卡（可攜版）— pre-commit 會呼叫；也可手動 `python .project/checks.py`。
# 規則：任一項 FAIL -> exit 1 -> commit 被擋。輸出本身就是證據。
# 可攜設計：沒有測試時「警告放行」（不硬擋），讓任何專案丟進去就能跑；
#           想更嚴格 -> 設環境變數 REQUIRE_TESTS=1，沒測試就 FAIL。
#
# 風險分級（5.0.0.36 新增，取自 NEXT_BACKLOG N3）：loop.py 依切片的 "risk" 欄位
# 傳入 SLICE_RISK／SLICE_REVIEW 環境變數，分級跑不同深度的檢查——不是每次都跑同一組。
# 手動單獨跑（沒有 SLICE_RISK）視同 small，行為跟 5.0.0.35 以前完全一樣，向後相容。
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

# 在別的目錄操作 repo 的 git 呼叫一律清掉 GIT_DIR，否則會打到真 repo（見 git_env.py）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from git_env import clean_git_env  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]
REQUIRE_TESTS = os.environ.get("REQUIRE_TESTS", "0") == "1"
RISK_LEVELS = ("small", "medium", "large", "high-risk")
SLICE_RISK = os.environ.get("SLICE_RISK", "small")
if SLICE_RISK not in RISK_LEVELS:
    SLICE_RISK = "small"  # 沒帶/帶壞值一律當 small，不因為髒輸入而誤擋或誤放行
SLICE_REVIEW = os.environ.get("SLICE_REVIEW", "0") == "1"
# medium 以上：測試不能只是警告放行，要真的有跑；large 以上：多跑一輪更廣的敏感字串掃描；
# high-risk：backlog 裡這個切片一定要標 review:true，不能漏標
REQUIRE_TESTS_EFFECTIVE = REQUIRE_TESTS or SLICE_RISK in ("medium", "large", "high-risk")
RUN_EXTENDED_SCAN = SLICE_RISK in ("large", "high-risk")

BIN_EXT = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".xlsx", ".xls",
           ".zip", ".7z", ".rar", ".pyc", ".ico", ".woff", ".woff2"}
# 「程式碼」副檔名：本次 commit 有碰到才需要跑測試；純文件/資料檔（如 backlog.json、*.md）
# 不會改變測試結果，跳過那 30 秒白等（跟 stop-sanity hook 與 CLAUDE.md 的 .py/.html/.js 一致）
CODE_EXT = {".py", ".html", ".js", ".css", ".ts", ".jsx", ".tsx", ".sql",
            ".vue", ".sh", ".ksh", ".ps1", ".bash"}
SECRET_PATTERNS = [
    (r'(?i)password\s*[:=]\s*["\'][^"\']{3,}["\']', "疑似寫死密碼"),
    (r'(?i)(api[_-]?key|secret|access[_-]?token|token)\s*[:=]\s*["\'][^"\']{6,}["\']', "疑似寫死金鑰/Token"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "私鑰內容"),
]
# large/high-risk 才加開的較廣敏感字串掃描（比對照 SECURITY_COMMANDS.md 舊版 rg 清單精簡版）：
# 小修不用背這個成本，改動範圍大/風險高才值得多花時間全部掃一次
EXTENDED_SECRET_PATTERNS = [
    (r"(?i)connection[_ ]?string", "疑似連線字串"),
    (r"(?i)Trusted_Connection|UID\s*=|PWD\s*=", "疑似資料庫連線憑證"),
    (r"-----BEGIN OPENSSH PRIVATE KEY-----|-----BEGIN RSA PRIVATE KEY-----", "私鑰內容"),
    (r"(?i)\bBEGIN\s+CERTIFICATE\b", "憑證內容"),
]
SECRET_ALLOW = {".env.example", "checks.py"}  # checks.py 自己定義了這些正則字串，會自我命中，排除掉
# 引擎狀態檔：backlog/decisions/run_report 會記錄「失敗原因」，內容可能引用被擋下的密鑰字樣當證據，
# 不能因為留了證據就永遠過不了關（5.0 修正：自測抓到的真實 bug）
SECRET_ALLOW_PATHS = {".project/backlog.json", ".project/decisions.json", ".project/run_report.md"}
# 第三方壓縮過的函式庫：壓縮後的變數名跟長字串會踩到 token=「xxx」這種正則，
# 但那是它自己的程式碼不是我們的金鑰（2026-09-21 xlsx.full.min.js）。
# 放行的是**確切路徑**，不是整個 vendor 目錄——整目錄放行等於後門，
# 任何人把帶金鑰的檔丟進 vendor/ 就永遠掃不到。換版本要重新放行。
SECRET_ALLOW_PATHS |= {
    "APP/asset-module/frontend/public/patch-app/assets/vendor/xlsx.full.min.js",
    "APP/asset-module/frontend/public/patch-app/assets/vendor/chart.umd.min.js",
}


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace")


def tracked() -> list[Path]:
    out = run(["git", "ls-files"])
    return [ROOT / line for line in out.stdout.splitlines() if line.strip()]


def staged_files() -> list[str]:
    # 本次 commit 已 staged 的檔案（pre-commit 情境）。手動單獨跑 checks.py、沒 stage 任何
    # 東西時回傳空 list，呼叫端據此保守處理（照跑測試，不亂跳過）。
    out = run(["git", "diff", "--cached", "--name-only"])
    return [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]


def only_non_code_staged() -> bool:
    # True 代表：這次 commit 確實有 stage 東西，但沒有一個是程式碼 -> 測試結果不會變 -> 可跳過。
    # 空 staged（手動跑）回 False，維持舊行為照跑測試。
    files = staged_files()
    if not files:
        return False
    return not any(Path(f).suffix.lower() in CODE_EXT for f in files)


def _norm(f: str) -> str:
    # git 對含非 ASCII 的路徑會加引號（core.quotepath），不正規化會讓 "APP/... 判成別的目錄。
    return f.strip().strip('"').replace("\\", "/")


def app_code_staged() -> list[str]:
    """這次 staged 裡、位於 APP/ 底下的程式碼檔（沒有就回空 list）。

    為什麼需要這個（2026-10-13 事故）：
      有人改了 `APP/.../onboard_eligibility.classify_os`（儲存設備從 appliance 拆成
      storage），閘門的子集模式只跑了對得上的那幾條、全綠、順利 commit；但
      `test_san_archive.py` 裡有一條寫死舊答案的斷言不在子集裡，完全沒被跑到。
      push 上去 GitHub CI 跑全套（2500+ 條）就紅，**連紅 5 次、relay 停止同步、
      公司正式機有 6 個 commit 拿不到**。

    閘門不因此改跑全套（全套約 26 分鐘，使用者定案由別的 session 在背景跑，
    commit 要維持快），這裡只負責在輸出上把後果講清楚——真正該擋的位置是 push。

    判斷不準時寧可多印一條提醒，不要漏印（失敗方向是「吵」不是「靜默」）。
    """
    hit: list[str] = []
    for f in staged_files():
        raw = _norm(f)
        if Path(raw).suffix.lower() not in CODE_EXT:
            continue
        parts = raw.split("/")
        if parts and parts[0].upper() == "APP":
            hit.append(raw)
    return hit


results: list[tuple[str, bool, str]] = []


def rec(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))


def hook_commit_with_nothing_staged() -> bool:
    """是「提交掛鉤叫起來的」、而且「確定沒有任何已暫存改動」嗎？是才回 True（U163，2026-12-21）。

    起因：12-21 誤下一次沒有任何改動的 commit，掛鉤沒有馬上結束，而是跑起整套測試（占 PC 8 分鐘）。
    舊程式把「沒有已暫存的檔」一律當成「人手動單獨跑」，分不出「掛鉤叫的、只是這次剛好沒東西」。

    怎麼分辨「掛鉤叫的」：看環境變數 GIT_INDEX_FILE。git 每次跑 pre-commit 掛鉤都會設它
    （builtin/commit.c 的 run_commit_hook；`git commit -a`／`git commit <路徑>` 時指向暫存索引）。
    選它而不是在掛鉤檔加參數，是因為掛鉤檔（.project/hooks/pre-commit）不在這次可動範圍，
    且 git 自己設的變數不會因為人手打 `python .project/checks.py` 就憑空出現。
    手動單獨跑（沒有這個變數）一律走舊路：照跑整套。

    不放寬任何閘門的理由：
      1. 「判不出來就照跑」：變數沒設、git 指令出錯（回傳碼非 0）、SLICE_RISK 不是 small、
         REQUIRE_TESTS=1，全部回 False，走原本的路（整套）。
      2. 沒有已暫存改動＝這次 commit 不會把任何新內容寫進歷史（空 commit、只改訊息的 amend、
         內容等同 HEAD 的 merge），沒有東西需要驗；有任何一個檔已暫存就回 False，行為與以前完全一樣。
      3. 沒有新增任何能略過測試的環境變數開關。
    """
    if not os.environ.get("GIT_INDEX_FILE"):
        return False
    if SLICE_RISK != "small" or REQUIRE_TESTS:
        return False
    r = run(["git", "diff", "--cached", "--ignore-submodules=none", "--name-only"])
    if r.returncode != 0:
        return False           # git 自己出錯：不確定是不是真的沒東西，寧可多跑
    return not [ln for ln in r.stdout.splitlines() if ln.strip()]


if hook_commit_with_nothing_staged():
    # 沒有東西要驗：不跑後面的密鑰／識別字／測試／relay 對帳（relay 對帳還會連網 30 秒）。
    print("[PASS] 沒有已暫存的改動，沒有跑測試（提交掛鉤叫起、無內容可驗；要驗整套請手動跑 python .project/checks.py）")
    sys.exit(0)


# 1. GIT 脊椎
git_ok = run(["git", "rev-parse", "--is-inside-work-tree"]).returncode == 0
rec("GIT 版控", git_ok, "" if git_ok else "尚未 git init")

# 2. 密鑰掃描（只掃 git 追蹤的檔）
leaks: list[str] = []
for f in tracked():
    if f.name in SECRET_ALLOW or f.suffix.lower() in BIN_EXT or not f.is_file():
        continue
    if f.relative_to(ROOT).as_posix() in SECRET_ALLOW_PATHS:
        continue
    try:
        txt = f.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        continue
    for pat, why in SECRET_PATTERNS:
        if re.search(pat, txt):
            leaks.append(f"{f.relative_to(ROOT).as_posix()} ({why})")
            break
rec("無寫死密鑰", not leaks, "; ".join(leaks[:6]))

# 2.5 去識別化殘留掃描（2026-08-19 新增，這是三次同樣故障的解法）
#
# 為什麼要在 commit 前擋：這個掃描本來只跑在 CI（push 之後）。公司識別字寫進
# APP/ 或 tests/ 時，要等 push → CI 跑完 → 失敗 → 有人注意到，才知道出事。
# 實際代價：2026-08-15 停一整天、2026-08-18 停了五天五個 commit（公司完全拿不到
# 更新，而且沒有人發現）。同樣一個檢查搬到 commit 前，代價是 5 秒。
#
# 只掃「會進 relay 的路徑」（INCLUDE 那幾個）——AI/ 與 docs/ 本來就是內網情報
# 集中處、不進 relay，在那裡寫真實 IP 是既有慣例，不該擋。
#
# 規則來自 desensitize_rules.py（跟 make_relay/make_patch 同一份）。那支檔案不進
# relay，所以 relay 副本裡 import 會失敗——那是正常的，副本本來就已經去識別化過，
# 不需要再掃，略過即可。用 SKIP 而不是靜默通過，免得哪天在主 repo 也悄悄不掃。
RELAY_SHIPPED_PREFIXES = ("APP/", "tests/", ".project/")
try:
    sys.path.insert(0, str(ROOT / ".project"))
    from desensitize_rules import (
        REPLACEMENTS,
        PROJECT_ONLY_RESIDUAL_PATTERNS,
        RESIDUAL_ALLOW,
        RESIDUAL_PATTERNS,
        TEXT_EXT,
        regex_sanitize,
    )

    residual: list[str] = []
    for f in tracked():
        rel = f.relative_to(ROOT).as_posix()
        if not rel.startswith(RELAY_SHIPPED_PREFIXES) or rel in RESIDUAL_ALLOW:
            continue
        # PM 資料不進 relay（make_relay.EXCLUDE，2026-11-01），不必掃
        if rel in (".project/backlog.json", ".project/decisions.json"):
            continue
        if f.suffix.lower() not in (TEXT_EXT | {".ksh", ".ps1", ".bash"}) or not f.is_file():
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:  # noqa: BLE001
            continue
        # ⚠️ 一定要先套替換表再掃，順序跟 make_relay 完全一致。
        # 直接掃原始碼會把「本來就會被替換掉」的正常內容（例如 deploy.sh 裡的
        # YOUR_SERVER_IP）通通判成失敗，變成一個天天誤報、最後被無視的檢查。
        # 這裡要回答的是：「送出去之後還會不會剩下識別字」。
        for old, new in REPLACEMENTS:
            txt = txt.replace(old, new)
        txt, _ = regex_sanitize(txt, rel)      # 真實主機名／MAC 的正規式替換（同 make_relay）
        _pats = list(RESIDUAL_PATTERNS) + (PROJECT_ONLY_RESIDUAL_PATTERNS if rel.startswith(".project/") else [])
        for pat, why in _pats:
            m = re.search(pat, txt)
            if m:
                residual.append(f"{rel} [{why}] {m.group(0)[:40]}")
                break
    rec("無內網/公司識別字（會進 relay 的路徑）", not residual,
        "; ".join(residual[:6]) if residual
        else f"掃過 {'/'.join(RELAY_SHIPPED_PREFIXES)}，乾淨")
except ImportError:
    rec("無內網/公司識別字（SKIP）", True,
        "找不到 .project/desensitize_rules.py——這裡應該是 relay 副本，內容已去識別化，不需再掃")

# 2a-2. APP/ 這次新增的註解，不准出現公司網段
#
# 上面那道掃的是「送出去之後還剩不剩」——它會**先套替換表**再掃，
# 所以寫在註解裡的真實網段只要在替換表內，就會被遮掉而通過。
# 那道關卡回答的是「會不會外洩」，答案是不會；**但它不會叫你別再寫**。
#
# 這道回答的是另一個問題：**這次 commit 有沒有又把真實環境寫進註解**。
# 在 commit 當下擋，成本遠低於等產出時才靠替換表兜——而且寫的人當下就知道。
#
# 為什麼特別盯註解：解釋一個 bug 的時候最容易寫進真實環境，
# 因為那當下想的是「怎麼講清楚」，不是「這會不會送出去」
# （2026-09-24 一天內兩個 session 各犯一次）。
_SEG = re.compile(r"\b10\.9[0-8]\.\d{1,3}\.\d{1,3}\b")
_CMT = re.compile(r"(^|\s)(#|//|/\*|\*|<!--)")
_bad_cmt = []
_diff = run(["git", "diff", "--cached", "-U0", "--", "APP/"]).stdout or ""
_cur = ""
for _ln in _diff.splitlines():
    if _ln.startswith("+++ b/"):
        _cur = _ln[6:]
    elif _ln.startswith("+") and not _ln.startswith("+++"):
        _body = _ln[1:]
        if _CMT.search(_body) and _SEG.search(_body):
            _bad_cmt.append(f"{_cur}: {_SEG.search(_body).group(0)}")
rec("APP/ 新增註解沒有公司網段", not _bad_cmt,
    "; ".join(_bad_cmt[:6]) + "　→ 換成 10.99.x，語意不要改" if _bad_cmt
    else "這次沒有在 APP/ 的註解裡寫進公司網段")

# 2c. 這個版號在 origin/main 的歷史裡用過沒有
#
# 2026-09-24：兩個 session 各自看到 main 是 1.375.0，各自 +1 變成 1.376.0。
# **兩邊都照規矩 bump，結果還是撞。** 而撞的時候每個人都覺得自己沒錯——
# 那比有人違規更難查。**一條要人自己查、自己算的規矩，人數一多就一定會撞。**
#
# 為什麼比「跟上次部署的版號比」強：那種只看得到「已經部署出去的那一版」，
# **兩包都還沒部署時它是瞎的**——而那正是今天的情況。
# 這裡比的是整個 origin/main 歷史，同一號用過就擋。
#
# 刻意**不自動改寫 version.json**：自動寫檔在 merge 衝突與多分支下很容易
# 寫出誰也沒預期的值，風險比它省下的手工高。擋下來、把下一個可用號印出來就夠了。
_ver_path = "APP/asset-module/backend/version.json"
if _ver_path in staged_files():
    _cur_ver = json.loads(Path(_ver_path).read_text(encoding="utf-8")).get("version", "")
    _seen = set()
    _log = run(["git", "log", "--format=%H", "origin/main", "--", _ver_path]).stdout.split()
    for _sha in _log[:400]:
        _blob = run(["git", "show", f"{_sha}:{_ver_path}"]).stdout
        try:
            _seen.add(json.loads(_blob).get("version", ""))
        except (ValueError, TypeError):
            continue
    if _cur_ver in _seen:
        def _next_free(v: str) -> str:
            a, b, c = (v.split(".") + ["0", "0", "0"])[:3]
            n = int(b)
            while f"{a}.{n}.{c}" in _seen:
                n += 1
            return f"{a}.{n}.{c}"
        rec("版號沒有跟 origin/main 歷史撞號", False,
            f"{_cur_ver} 在 origin/main 用過了——下一個沒用過的是 {_next_free(_cur_ver)}。"
            "版號要以 origin/main 當下的值為準再往上加，不是從自己分支的值加")
    else:
        rec("版號沒有跟 origin/main 歷史撞號", True,
            f"{_cur_ver} 在 origin/main 的歷史裡沒出現過（比對 {len(_seen)} 個版本）")

# 2b. 這道關卡本身有沒有接上
#
# 2026-08-19 查證：這台開發機的 .git/hooks/ 是空的、core.hooksPath 也沒設，
# 也就是說 .project/pre-commit 寫好之後，從來沒有真的攔下過任何一次 commit。
# 上面那些檢查寫得再周全，沒接上就等於不存在——8/15、8/16、8/19 三次公司主機
# 拿不到更新，根因都在這裡，不是「有人忘了跑」。
#
# 所以 checks.py 要反過來檢查自己有沒有被掛上去。CI 也跑這支，因此哪台 clone
# 沒設定會在 CI 被指名講出來，不會再靜默失效。
# （relay 副本或非 git 環境不適用，略過。）
if (ROOT / ".git").exists():
    try:
        hooks_path = subprocess.run(
            ["git", "config", "core.hooksPath"],
            cwd=ROOT, capture_output=True, text=True,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        hooks_path = ""
    # 光是「檔案在」不夠，還要 git 記錄的模式是 100755。Windows 檔案系統沒有執行位元，
    # 在這邊 chmod +x 不會寫進版本；Linux clone 拿到的就是不可執行的 hook，而 git 對
    # 不可執行的 hook 是**安靜跳過**——不報錯、不警告，跟沒裝一模一樣。
    # 2026-08-19 部署到 221 時實際踩到（-rw-r-----）。修：git update-index --chmod=+x <path>
    hook_rel = ".project/hooks/pre-commit"
    try:
        mode = subprocess.run(
            ["git", "ls-files", "-s", hook_rel],
            cwd=ROOT, capture_output=True, text=True,
        ).stdout.split(" ", 1)[0]
    except Exception:  # noqa: BLE001
        mode = ""
    # 絕對路徑只要指到本 repo 的 .project/hooks 也算接上（2026-10-20：共用 .git/config
    # 反覆被不明來源改成絕對路徑，原本只認字面值＝假警報擋下所有 commit）。見 hooks_path.py。
    from hooks_path import hooks_path_ok  # noqa: E402
    try:
        _common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=ROOT, capture_output=True, text=True, env=clean_git_env(),
        ).stdout.strip()
    except Exception:  # noqa: BLE001  拿不到 common dir＝只比對目前 worktree，不會因此誤放行
        _common = ""
    problems = []
    if not hooks_path_ok(hooks_path, ROOT, Path(_common) if _common else None):
        problems.append(f"core.hooksPath 是 {hooks_path!r}，這台機器的 commit 沒有被攔檢"
                        f"（修：git config core.hooksPath .project/hooks）")
    if not (ROOT / ".project" / "hooks" / "pre-commit").exists():
        problems.append(f"{hook_rel} 不存在")
    elif mode != "100755":
        problems.append(f"{hook_rel} 版控模式是 {mode or '未知'} 而非 100755，"
                        f"Linux 上 git 會安靜跳過（修：git update-index --chmod=+x {hook_rel}）")
    rec("pre-commit 關卡已接上", not problems,
        "；".join(problems) if problems else f"已生效（core.hooksPath={hooks_path}，模式 100755）")

# 2c. 不得把大檔（多半就是資料）放進版控
#
# 2026-08-20：`git add -A` 把 docs/asset_dump.7z（1.88MB 的資產庫傾印）掃進版控並
# push 上 GitHub，違反「真實資料別上 git」。事後用改寫歷史才清掉。
#
# 當時補了 .gitignore 擋副檔名，但那只擋得住「我想得到的格式」——下一次可能是 .bak、
# .tar.gz、.xlsx，或根本沒有副檔名。**大小是比副檔名更可靠的訊號**：程式碼不會大，
# 資料才會大。
#
# 閾值 500KB 是量出來的不是拍的：這個 repo 現有 298 個檔，最大的是 408KB 的
# package-lock.json（純文字），沒有任何檔案超過 500KB。所以現有 0 個誤報，
# 而那份 1880KB 的 dump 必被擋。誤報率為零很重要——會誤報的關卡，第一次就會有人
# 用 --no-verify 繞過去，從此形同虛設。
#
# 檢查的是 **index（暫存區）**不是 HEAD：pre-commit 執行時新檔還沒進 HEAD，
# 只看 HEAD 等於永遠抓不到當下這次要 commit 的東西。
MAX_TRACKED_KB = 500
# 已知且正當的大檔。加白名單要寫清楚為什麼，不能只是「它一直都在」。
BIG_FILE_ALLOW = {
    "APP/asset-module/frontend/package-lock.json",      # npm 鎖定檔，本來就大
    "APP/asset-module/frontend/public/vendor/cytoscape.min.js",  # 前端圖形函式庫
    "APP/asset-module/frontend/public/vendor/dagre.min.js",      # 同上，版面演算法
    # 公司主機離線、patch 要自帶納管／SAN 收集用的 paramiko 相依套件（2026-09-11 v1.94.2）。
    # 這些是 PyPI 公開的二進位 wheel，不是資料；只放行確切檔名，換版本要重新放行。
    ".project/patch_wheels/pynacl-1.6.2-cp38-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
    # cryptography 是 paramiko 的必要相依（2026-09-14）。後端 venv 是 Python 3.11，用 cp311 輪子。
    ".project/patch_wheels/cryptography-50.0.1-cp311-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
    # 弱點彙總（CL_Patch）搬上系統版需要的 Excel 解析函式庫（2026-09-21）。
    # 公司主機離線，不能從 CDN 拉；這是 SheetJS 公開發行的實作，不是資料。
    # 另一支 chart.umd.min.js 只有 201KB，不需要放行。
    "APP/asset-module/frontend/public/patch-app/assets/vendor/xlsx.full.min.js",
}
# 帶上限的暫時放行（路徑 → 這個檔的上限 KB）：不是無限放行，超過這個數字照樣擋。
# 數字核對腳本是程式碼不是資料；主線 2.126.0 已 500,175 位元組，U152 併入 7.2／C／B 三波的不變式後
# 約 518KB（2026-12-21 併版）。上限 600KB（614,400 位元組）。等拆檔工作 U154 做完移除這一行。
BIG_FILE_CAP_KB = {
    "APP/asset-module/backend/verify_numbers.py": 600,
}


def _big_file_over(path: str, size_bytes: int) -> bool:
    """這個檔（暫存區的大小）算不算「過大」：白名單內不擋；有專屬上限的看專屬上限；其餘一律 MAX_TRACKED_KB。"""
    if path in BIG_FILE_ALLOW:
        return False
    return size_bytes / 1024 > BIG_FILE_CAP_KB.get(path, MAX_TRACKED_KB)


try:
    idx = subprocess.run(
        ["git", "ls-files", "-s", "-z"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    entries = []
    for ent in idx.split("\0"):
        if not ent.strip():
            continue
        meta, _, path = ent.partition("\t")
        parts = meta.split()
        if len(parts) >= 3:
            entries.append((parts[1], path))   # (blob sha, path)

    big: list[str] = []
    if entries:
        # 一次問完所有 blob 的大小，不要一個檔開一次 git（298 個檔會慢到有感）
        query = "\n".join(sha for sha, _ in entries) + "\n"
        sizes_out = subprocess.run(
            ["git", "cat-file", "--batch-check=%(objectsize)"],
            cwd=ROOT, input=query, capture_output=True, text=True,
        ).stdout.split()
        for (sha, path), raw in zip(entries, sizes_out):
            if not raw.isdigit():
                continue
            if _big_file_over(path, int(raw)):
                big.append(f"{path}（{int(raw) / 1024:.0f}KB）")

    rec("無大檔進版控", not big,
        "；".join(big[:5]) + f"　超過 {MAX_TRACKED_KB}KB。這通常是資料不是程式碼——"
        f"真實資料不進版控。確定要留就加進 .gitignore；真的是必要的大檔，"
        f"加進 checks.py 的 BIG_FILE_ALLOW 並寫明理由" if big
        else f"版控中無超過 {MAX_TRACKED_KB}KB 的檔案")
except Exception as exc:  # noqa: BLE001
    rec("無大檔進版控（無法檢查）", False, f"檢查本身出錯：{type(exc).__name__}: {exc}")

# 3. 驗收測試（可攜：沒測試時警告放行，除非 REQUIRE_TESTS=1 或切片風險 >= medium）
# 本次 commit 只碰文件/資料檔（沒動程式碼）時跳過測試，省下白等——測試結果不會變。
# 保守閘門：只有低風險（small，含手動 commit）才跳；medium 以上或 REQUIRE_TESTS=1 一律照跑。
#
# 測試閘門分兩段（2026-09-10 使用者定案「方案 A」，見 CLAUDE.md「測試閘門分兩段」）：
#   互動式 commit（small 風險）＝只跑「改到的檔」對應的測試當冒煙測試 → commit 幾秒過；
#   全套（106 檔）搬到 deploy.sh 部署 221 前擋——沒過全套的碼進不了正式機。
#   medium 以上切片 / REQUIRE_TESTS=1 / 手動單獨跑，一律仍跑全套（自動化風險切片不放寬）。
test_dir = ROOT / "tests"
test_files = list(test_dir.rglob("test_*.py")) if test_dir.exists() else []
skip_tests = (
    test_files
    and SLICE_RISK == "small"
    and not REQUIRE_TESTS
    and only_non_code_staged()
)


#: 冒煙最多跑幾個測試檔。超過就退回「同名」那套——commit 要幾秒過，
#: 不能因為改到 api.py 這種全站都 import 的檔就等三分鐘。
#: 漏掉的由 deploy.sh 的全套關卡擋（它已經證明有效：2026-09-23 攔下 v1.342.0）。
SMOKE_MAX = 25


def _smoke_targets() -> list[str] | None:
    """staged 的程式碼檔 -> 要跑哪些測試檔。

    []   ＝有改碼但對不到任何測試（例如純前端 .vue）-> commit 放行，交給 deploy.sh
    None ＝沒 staged（手動單獨跑）-> 呼叫端跑全套，維持舊行為
          （掛鉤叫起且沒 staged 的情況，在檔案前段 hook_commit_with_nothing_staged() 已先結束，走不到這裡）

    ## 為什麼不只看「同名」（2026-09-23）

    原本只對同名：`manage_state.py` -> `test_manage_state.py`。
    那天改了 `manage_state._ssh_runner` 的回傳介面（開始讀 returncode／stderr），
    同名那支補好了、閘門全綠，**但 `test_collect_account.py` 裡也有三個手捏的
    假 CompletedProcess**——它用 manage_state，卻不叫這個名字，於是完全沒被跑到。
    結果是 221 部署前跑全套才擋下來，繞了一圈。

    所以再加一條：**測試檔內容有提到這個模組名，也算它的消費者。**
    改回傳結構時真正該找的就是這種「假造它的地方」，而那多半不同名。

    數量有上限（SMOKE_MAX）：`api.py` 這種全站都 import 的檔會命中一大片，
    commit 就不是幾秒的事了。超過就退回同名那套，缺口由部署前的全套關卡補。
    """
    staged = staged_files()
    if not staged:
        return None
    want: set[str] = set()
    mods: set[str] = set()
    for f in staged:
        pf = Path(f)
        if pf.suffix.lower() not in CODE_EXT:
            continue
        if pf.name.startswith("test_") and pf.suffix == ".py":
            want.add(pf.name)
            continue
        want.add(f"test_{pf.stem}.py")
        if pf.suffix == ".py":
            mods.add(pf.stem)

    by_name = {p for p in test_files if p.name in want}
    by_use: set = set()
    for t in test_files:
        if t in by_name:
            continue
        try:
            body = t.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if any(m in body for m in mods):
            by_use.add(t)

    hit = by_name | by_use
    if len(hit) > SMOKE_MAX:
        hit = by_name          # 太多就退回同名，交給部署前的全套關卡
    return sorted(p.relative_to(ROOT).as_posix() for p in hit)


def _pytest_summary(r: subprocess.CompletedProcess) -> str:
    """摘要行 ＋ **失敗的測試名稱**。

    2026-09-22：閘門報「1 failed」但只留摘要，沒有名字——追不下去的 FAIL
    等於沒報。重跑一次又過了（偶發），更沒線索。所以把 FAILED/ERROR 那幾行
    一起帶出來，偶發也查得到是哪一條。
    """
    out = (r.stdout + r.stderr).strip().splitlines()
    head = next((ln.strip() for ln in reversed(out)
                 if "passed" in ln or "failed" in ln or "error" in ln),
                out[-1].strip() if out else "")
    bad = [ln.strip() for ln in out
           if ln.startswith(("FAILED", "ERROR")) and "::" in ln][:10]
    return head + ("" if not bad else "｜失敗：" + "；".join(bad))


use_smoke = bool(test_files) and not skip_tests and SLICE_RISK == "small" and not REQUIRE_TESTS
def _parallel_args() -> list[str]:
    """有裝 pytest-xdist 才平行跑（2026-09-17 使用者：「這兩天 commit 都很久 WHY」）。

    實測：全套序列 10 分 21 秒 → 平行（-n auto）3 分 42 秒，1392 項全過、沒有互相干擾。

    ⚠️ **不可以寫死 `-n auto`**：沒裝 xdist 的機器（公司機、乾淨的新環境）會直接
    「unrecognized arguments: -n」而讓整個部署失敗——為了快而讓部署掛掉是壞交易。
    所以先偵測，沒有就照舊序列跑。
    """
    try:
        import xdist  # noqa: F401
    except ImportError:
        return []
    return ["-n", "auto"]


PAR = _parallel_args()
RAN_FULL_SUITE = False      # 下面哪一條分支真的跑了全套，決定要不要印那條 push 前提醒

smoke = _smoke_targets() if use_smoke else None

if skip_tests:
    rec("驗收測試（本次無程式異動，跳過）", True,
        "只 staged 文件/資料檔，未碰 " + "/".join(sorted(CODE_EXT)) + "；測試結果不受影響")
elif use_smoke and smoke is not None:
    # 方案 A：只跑改到的檔對應的測試（全套在 deploy.sh 部署前擋）
    if smoke:
        # 1～2 個檔：平行的行程啟動成本划不來，序列跑。3 個檔以上才平行
        # （11-14 實測：5 個每日檢查相關檔序列 3 分 23 秒、平行 35 秒；沒裝 xdist 時 PAR 是空的，照舊序列）
        r = run([sys.executable, "-m", "pytest", "-q", *(PAR if len(smoke) >= 3 else []), *smoke])
        rec("驗收測試（只跑改到的檔，未跑全套）", r.returncode == 0,
            f"{_pytest_summary(r)}｜{len(smoke)} 檔："
            + ", ".join(Path(t).name for t in smoke)
            + "｜未涵蓋其他檔案的過期斷言（CI 跑的是全套）")
    # 2026-12-06：改到 .vue 就把全部 .vue 用 Vue 官方編譯器編一次（同 nuxi build 的 SFC 那一步）。
    # 起因：dailycheck.vue 重複宣告變數，vitest 全綠、到 221 build 才炸、部署中止。幾秒鐘，失敗就擋 commit。
    _vue = [f for f in (staged_files() or []) if f.lower().endswith(".vue")]
    _fe = ROOT / "APP" / "asset-module" / "frontend"
    if _vue and (_fe / "tests" / "sfcCompileAll.spec.ts").exists() and (_fe / "node_modules").exists():
        import shutil as _sh
        _npx = _sh.which("npx") or _sh.which("npx.cmd")
        if _npx:
            rv = subprocess.run([_npx, "vitest", "run", "tests/sfcCompileAll.spec.ts"], cwd=_fe, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=300)
            _bad = [ln.strip() for ln in (rv.stdout + rv.stderr).splitlines() if ".vue:" in ln][:5]
            rec(f"前端編譯（改到 {len(_vue)} 個 .vue，全部 .vue 編一次）", rv.returncode == 0,
                "通過" if rv.returncode == 0 else "；".join(_bad) or "vitest 失敗，請在 frontend 跑 npx vitest run tests/sfcCompileAll.spec.ts")
    if smoke:
        pass
    else:
        rec("驗收測試（完全沒跑｜改到的檔對不到任何測試）", True,
            "staged 的程式碼沒有對應 test_*.py；這一輪等於沒有測試證據，"
            "全套未跑。")
elif test_files:
    # 全套：medium+ 切片 / REQUIRE_TESTS / 手動單獨跑
    _why_full = ("REQUIRE_TESTS=1" if REQUIRE_TESTS
                 else f"切片風險 {SLICE_RISK}" if SLICE_RISK != "small"
                 else "手動單獨跑，沒有 staged 檔")
    # 只收 tests/：版控內的測試全在這裡；不帶路徑會把 docs/ 底下未進版控的舊測試也收進來而假紅（12-09）
    r = run([sys.executable, "-m", "pytest", "-q", *PAR, "tests"])
    RAN_FULL_SUITE = True
    rec(f"驗收測試（全套，因為 {_why_full}）"
        + ("｜平行" if PAR else "｜序列（沒裝 pytest-xdist）"),
        r.returncode == 0, _pytest_summary(r))
elif REQUIRE_TESTS_EFFECTIVE:
    why = "REQUIRE_TESTS=1" if REQUIRE_TESTS else f"切片風險等級 {SLICE_RISK}（medium 以上強制要求）"
    rec("驗收測試", False, f"{why} 但 tests/ 沒有 test_*.py")
else:
    rec("驗收測試（警告放行）", True, "此專案尚無 pytest 測試；建議補上。設 REQUIRE_TESTS=1 或切片風險 >= medium 可改為強制")

# 3b. 進階敏感字串掃描（只有 large/high-risk 切片才跑，small/medium 不用背這個成本）
if RUN_EXTENDED_SCAN:
    ext_leaks: list[str] = []
    for f in tracked():
        if f.name in SECRET_ALLOW or f.suffix.lower() in BIN_EXT or not f.is_file():
            continue
        if f.relative_to(ROOT).as_posix() in SECRET_ALLOW_PATHS:
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for pat, why in EXTENDED_SECRET_PATTERNS:
            if re.search(pat, txt):
                ext_leaks.append(f"{f.relative_to(ROOT).as_posix()} ({why})")
                break
    rec(f"進階敏感字串掃描（{SLICE_RISK} 切片才跑）", not ext_leaks, "; ".join(ext_leaks[:6]))

# 3c. high-risk 切片一定要標 review:true，不能漏標（review.py 實際跑不跑是 loop.py 的事，這裡只管有沒有標）
if SLICE_RISK == "high-risk":
    rec("high-risk 切片已標 review:true", SLICE_REVIEW,
        "" if SLICE_REVIEW else "backlog.json 這個切片沒標 review:true，high-risk 一定要過對抗式審查")

# 4. 決策 <-> 文件一致性
conflicts: list[str] = []
dfile = ROOT / ".project" / "decisions.json"
try:
    data = json.loads(dfile.read_text(encoding="utf-8"))
except Exception:
    data = {"decisions": [], "doc_scan_ignore": []}

ignore = data.get("doc_scan_ignore", [])


def ignored(p: Path) -> bool:
    s = p.as_posix()
    return any(tok in s for tok in ignore)


mds = [p for p in ROOT.rglob("*.md") if not ignored(p)]
for d in data.get("decisions", []):
    if d.get("status") != "confirmed":
        continue
    for term in d.get("contradicts", []):
        for p in mds:
            try:
                if term.lower() in p.read_text(encoding="utf-8", errors="ignore").lower():
                    conflicts.append(f'{p.relative_to(ROOT).as_posix()} 出現「{term}」，'
                                     f'違反已確認決策 {d.get("id")}={d.get("choice")}')
            except Exception:
                pass
rec("決策與文件一致", not conflicts, "; ".join(conflicts[:6]))

# N. 遠端自動化有沒有壞（2026-08-16 加）
#
# 為什麼要在這裡看：實際發生過——relay 同步從 2026-08-15 15:19 起連續失敗 9 次
# （去識別化殘留掃描擋下一個公司識別字），整整一天不只更新包沒出去，連程式碼都沒出去，
# 而**沒有任何人發現**。GitHub Actions 失敗是安靜的，要主動去點才看得到；最後是使用者
# 問「怎麼沒看到 patch」才偶然摸到。
#
# 這一項刻意**不是 FAIL**：紅燈的原因往往跟你手上這次改動無關，擋住 commit 會連
# 「要修它的那個 commit」都推不出去，結果就是大家學會繞過去——那比沒有還糟。
# 改成「一定看得到」：只有壞掉時才印，而且會寫進最後的結論行。
#
# 不裝 gh、沒網路、不是 GitHub repo 一律安靜跳過——這是額外的眼睛，不是新的相依。
ci_bad: str = ""
if os.environ.get("SKIP_CI_CHECK") != "1":
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import ci_status

        ci_bad = ci_status.last_failure()
    except Exception:  # noqa: BLE001 - 查不到就當沒這回事，不要因為它讓 checks 掛掉
        pass

# 輸出
print("=" * 56)
print("強制層檢查結果")
print("=" * 56)
all_ok = True
for name, ok, detail in results:
    tag = "PASS" if ok else "FAIL"
    all_ok = all_ok and ok
    line = f"[{tag}] {name}"
    if detail:
        line += f" -- {detail}"
    print(line)
# 改到 APP/ 程式、但這一輪只跑了子集：把後果講清楚。WARN 不是 FAIL，不擋 commit——
# commit 在本機，錯了還來得及；真正會害到公司端的是 push（CI + relay 同步）。
_app_hit = app_code_staged() if not RAN_FULL_SUITE else []
if _app_hit:
    _shown = ", ".join(Path(f).name for f in _app_hit[:5])
    if len(_app_hit) > 5:
        _shown += f" 等 {len(_app_hit)} 檔"
    print(f"[WARN] 這次改到 APP/ 程式（{_shown}），閘門只跑了子集，沒有跑全套。")
    print("       push 前必須有「全套綠」的證據：")
    print("         .venv/Scripts/python.exe -m pytest tests/ -q")
    print("       沒有全套綠就 push 的後果（2026-10-13 真的發生）：CI 全套一跑就紅、")
    print("       連紅 5 次後 relay 停止同步，公司正式機有 6 個 commit 拿不到更新。")
    print("       子集全綠 ≠ CI 會綠：子集照不到其他檔案裡寫死舊答案的斷言。")

if ci_bad:
    print(f"[WARN] 遠端自動化紅燈 -- 上一次 CI 失敗：{ci_bad}")
    print("       relay 同步壞著＝公司主機拿不到任何更新（程式碼與更新包都不會前進）。")
    print("       看原因： gh run view <run-id>   ← 先看 annotation，")
    print("                job 沒被啟動時 --log-failed 是空的，會讓人以為沒事")

# ===== relay 有沒有落後（2026-09-29 加；2026-10-01 改為跟 relay 真實對帳，方案 A）=====
# 背景：GitHub Actions 停用那陣子，「push main 就自動同步 relay」沒了，改人工跑
# relay_local.py，於是出現 CI 時代不可能有的狀態：**程式碼推了，公司端什麼都沒拿到，
# 而且沒有任何地方會出聲。** 這正是 pre-commit hook 開頭那段教訓的翻版。
#
# 原本的判斷只信本機 relay_state.json（relay_local.py 推完才寫）。但 2026-10-01 CI
# billing 重置、自動同步恢復後，那個 state 檔會**永遠誤報落後**——而且改它也沒用：
# 一 commit → CI 又推 → 又落後，自我追逐。state-file 做法跟 CI 自動推根本不相容。
#
# 改成直接問 relay repo 本身：它每次重建的 HEAD commit 訊息都帶「來自 main@<sha>」
# （CI 的 relay-sync.yml 與 relay_local.py 兩種推法格式都含這串）。把那個 sha 跟
# origin/main 比，不管誰推的都準。只抓 commit 物件（--filter=tree:0 --depth=1，實測 ~27KB，
# 不下載 543 個檔）。查不到（離線／沒權限）就退回本機 state 檔，再不行才閉嘴。
_state = ROOT / ".project" / "relay_state.json"
RELAY_SSH = "git@github.com:alienid4/CL_WEBITv3-relay.git"


def _relay_source_sha() -> str:
    """問 relay repo：它目前這份是從 origin/main 哪個 commit 建的（查不到回空字串）。"""
    import re
    import shutil as _sh
    import tempfile
    d = tempfile.mkdtemp(prefix="relay_behind_")
    # pre-commit 的環境帶著 GIT_DIR＝真 repo；不清掉的話下面這個 init 是對真 repo 做，
    # 會把它設成 core.bare=true（2026-10-13 每次 commit 都翻一次）。
    env = clean_git_env()
    try:
        if subprocess.run(["git", "-C", d, "init", "-q"],
                          capture_output=True, env=env).returncode != 0:
            return ""
        f = subprocess.run(
            ["git", "-C", d, "fetch", "-q", "--depth=1", "--filter=tree:0",
             RELAY_SSH, "main"], capture_output=True, timeout=30, env=env)
        if f.returncode != 0:
            return ""
        msg = subprocess.run(
            ["git", "-C", d, "log", "-1", "--format=%s%n%b", "FETCH_HEAD"],
            capture_output=True, encoding="utf-8", errors="replace", env=env).stdout
        m = re.search(r"main@([0-9a-f]{7,40})", msg or "")
        return m.group(1) if m else ""
    except Exception:  # noqa: BLE001 - 查不到就回空，交給下面退回 state 檔
        return ""
    finally:
        _sh.rmtree(d, ignore_errors=True)


try:
    _sent = _relay_source_sha()
    _via = "跟 relay 對帳"
    if not _sent and _state.exists():
        _sent = json.loads(_state.read_text(encoding="utf-8")).get("main_sha", "")
        _via = "relay 查不到，退回本機 state 檔"
    if _sent:
        _behind = run(["git", "rev-list", "--count", f"{_sent}..origin/main"]).stdout.strip()
        if _behind.isdigit() and int(_behind) > 0:
            print(f"[WARN] relay 落後 -- origin/main 比 relay 現有的多 {_behind} 個 commit（{_via}）")
            print(f"       relay 來源：{_sent[:8]}")
            try:
                import ci_status as _cs
                _ci_off = _cs.all_workflows_disabled()
            except Exception:  # noqa: BLE001
                _ci_off = False
            if _ci_off:
                print("       GitHub Actions 已停用（2026-11-01 使用者決定不儲值）：relay 只靠人工 py -3 .project/relay_local.py 同步；發版收尾那一步不能省")
            else:
                print("       通常是 CI 還在同步（稍等再看）；CI 真的失敗才需人工 py -3 .project/relay_local.py")
    elif not _state.exists():
        print("[WARN] relay 落後 -- relay 查不到來源、也沒有本機 state 檔，無從判斷")
        print("       確認網路／relay 權限，或跑一次 py -3 .project/relay_local.py")
except Exception:  # noqa: BLE001 - 判斷不了就不要害 checks 掛掉，但上面該講的已經講了
    pass
# 本機與 221 的 Python 版本不同時，明講「這裡綠不代表那裡綠」。
# **不擋，只講**——擋下來會讓人為了過關去改版本，那不是重點；
# 重點是知道這輪測試證明了什麼、沒證明什麼。
#
# 2026-09-24 實例：`Path.read_text(newline=...)` 是 3.13 才有的參數，
# 本機 3.14 全綠、221 是 3.11 直接 TypeError，整個部署被擋。
# **而那條測試本來就是在防「這台好好的、到別台會壞」**，它自己踩到自己要防的東西。
# 同一個家族這是第三次（Windows 會 skip POSIX 測試 → 版號沒 bump → 版本差異）。
_LOCAL_PY = f"{sys.version_info.major}.{sys.version_info.minor}"
_TARGET_PY = "3.11"          # 221／公司機的執行環境
if _LOCAL_PY != _TARGET_PY:
    print(f"[註] 本機 Python {_LOCAL_PY}，目標主機是 {_TARGET_PY}——"
          f"本機綠不代表那邊綠。")
    print("     新語法／新參數在這裡過得了、到那邊會 TypeError，"
          "而且是部署當下才發現。")

# ===== 前端清單世代（2026-10-16）=====
# 打 patch 的增量前端包，差集是拿「baseline 那個 commit 版控裡的
# frontend_manifest.json」算的。那份清單是 make_patch build 完覆寫、再**順手**跟著
# 某次 commit 進版控的，跟 release_baseline 前進的時機從來沒對齊過——實際查到
# baseline 733ec45（v1.383.0）拿到的是 fb7b004（v1.378.0）那次 build 的清單。
#
# make_patch 現在會自己驗（baseline_manifest_trust），驗不過就自動改送完整包，
# 所以**不會再送出套不上的包**。但「為什麼每次都是完整包」要講出來，不然下一個人
# 又會以為是哪裡壞了。這裡只負責讓它看得見：**不擋，只講**。
#
# 不擋的理由：baseline 指的是歷史上某個 commit，它當時有沒有附清單已成定局，
# 擋在這裡只會逼人去改 baseline（那是最不該亂動的東西）。代價只是包大一點。
try:
    sys.path.insert(0, str(ROOT / ".project"))
    import make_patch as _mp  # noqa: E402

    _bl = json.loads((ROOT / ".project" / "release_baseline.json")
                     .read_text(encoding="utf-8"))["baseline"]
    _files, _distrust = _mp.baseline_manifest_trust(_bl)
    if _distrust:
        print(f"[WARN] 前端清單世代 -- baseline（{_bl}）的前端清單不可信：{_distrust}")
        print("       後果：打 patch 時前端一律送**完整包**（大一點，但套得上）。")
        print("       要恢復增量：前進 baseline 時，把那個 commit 當下 build 出來的")
        print("       .project/frontend_manifest.json 一起 commit（它會自己記 commit 欄）。")
    else:
        print(f"[註] 前端清單世代 -- baseline（{_bl}）的清單對得上（{len(_files)} 檔），"
              f"前端可走增量包。")
except Exception:  # noqa: BLE001 - relay 副本沒有 make_patch；判不了就閉嘴
    pass

print("=" * 56)
conclusion = "全部 PASS，可以 commit / 宣稱完成" if all_ok else "有 FAIL，commit 會被擋，不得宣稱完成"
if _app_hit:
    # 「這裡綠」只代表子集綠。不在結論行講，就會被一排 PASS 蓋過去——
    # 而「被蓋過去」正是 2026-10-13 那次事故的成因。
    conclusion += "；但只驗了子集（改到 APP/ 程式），push 前要先有全套綠"
if ci_bad:
    # 結論行也要講。只印在上面那幾行的話，會淹在一堆 PASS 裡被滑過去——
    # 而「被滑過去」正是這道檢查要防的事。
    conclusion += "；但遠端 CI 紅燈，公司拿不到更新，修完再交接"
print("結論:", conclusion)
sys.exit(0 if all_ok else 1)
