#!/usr/bin/env python3
"""組「正式區一鍵離線安裝包」——拆成 runtime 包 + app 包兩份。

    python .project/make_install_pack.py [輸出目錄] [--app-only] [--reuse-output] [--refresh]

產出（<輸出目錄>/）：
    install.sh                                      ← 使用者只要跑這一支
    webit3-runtime-linux-x64-py311-node20.tar.gz    ← 約 93 MB，很少動
      └ 切成 .part00/.part01/.part02（每份 40 MB）+ .splits.sha256
    webit3-app-v<版本>.tar.gz                        ← 約 12 MB，每次升版都重出
    各包的 .sha256

## 為什麼拆兩包（2026-10-06 使用者定）
整包 100 MB 裡有 93 MB 是**零公司內容的第三方執行環境**（可攜 Python 46.7MB、
Node 25.0MB、離線 wheels 21.0MB），只有 12 MB 是應用程式。每次升版都重傳 100 MB
沒有意義。拆開之後：
  · 第一次安裝 → 兩包都傳（約 105 MB）
  · 之後升版　 → **只傳 app 包（12 MB）**，install.sh 偵測 runtime 已裝好就整段跳過

⚠️ wheels 放在 runtime 包裡（它也是第三方、很少變）。**改動 backend/requirements.txt
之後 runtime 包必須重出**，否則新相依沒有對應的 wheel，離線機裝不起來。
`--app-only` 不會重出 runtime 包，所以改了 requirements.txt 就不要用它。

## 安裝端（使用者只打一行）
    sudo bash /tmp/install.sh
install.sh 自己做完：搬到 /opt/webit3/install（0700）→ sha256 校驗 → 合併分割檔
→ 解 runtime（已裝過就跳過）→ 解 app → 跑 setup.sh → 印驗收結果。
程式安裝路徑沿用 setup.sh 的既有預設：/opt/webit3/{app,data,venv,runtime}。

## 前提
- 在**能上網的 PC／NB**跑（要抓 wheels／python／node）；離線正式機只消費產物、不跑這支。
- 目標平台鎖 Linux x86_64 / CPython 3.11。**若正式機平台或 Python 版本改變，改下面
  TARGET_* 常數，並且一定要重出 runtime 包。**
- 前端 .output：預設**一律重新 npm build**（要有 node）。只有明講 --reuse-output 才沿用現成建置
  （試打用，會印醒目提醒、不可發佈；建置比前端最後一次 commit 舊還是會停下來）。--rebuild 是舊參數，
  等於預設；--rebuild 與 --reuse-output 一起帶、或沒有 .output 卻帶 --reuse-output 都會報錯停下。
  （起因：2026-12-18 的 2.123.2 紀錄有「沿用」疑似帶舊畫面；比時間擋不住「分支先提交、之後才合併」。）
- python／node tarball 會快取在 <輸出目錄>/.cache，重跑不重抓；--refresh 強制重抓。

## 出包前的殘留掃描（2026-10-06 加）
app 包要放 **public relay 的 Releases**（公司正式機連不到私有庫），所以標準是
「能不能公開」。打包完成後會掃**包裡的實際內容**（含 `.output` 編譯產物）找公司識別字
與私有網段位址，命中就**刪掉剛產出的包並 exit 1**——不留壞包、不只印警告。
規則不自己抄，全部來自 `.project/desensitize_rules.py` 與
`tests/test_no_private_ip_in_shipped.py`。細節見 `scan_pack_or_die` 上面那段註解。

## 大檔提醒
**不要 commit 進版控**——這是產物不是原始碼（checks.py 的大檔關卡也會擋）。
放 dist/（已 gitignore）或直接交付。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request

from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "APP" / "asset-module"
REQ = APP / "backend" / "requirements.txt"

# ---- 目標平台（正式機）。改這裡就能出別的平台/版本的包。----
TARGET_PY = "3.11"          # 可攜 python 版本 → wheels 的 cp 版本
TARGET_ABI = "311"
TARGET_PLATFORMS = ["manylinux2014_x86_64", "manylinux_2_28_x86_64", "manylinux_2_17_x86_64"]
NODE_MAJOR = "20"
PBS_RELEASE_API = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest"
NODE_INDEX = "https://nodejs.org/dist/index.json"


def log(msg: str) -> None:
    print(f"[make_install_pack] {msg}", flush=True)


def version() -> str:
    return json.loads((APP / "backend" / "version.json").read_text(encoding="utf-8"))["version"]


def _repo_commit() -> str:
    """出包這台的 short commit；取不到就回空字串（呼叫端自己決定怎麼辦，不塞假值）。"""
    try:
        r = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "webit3-installpack"})
    with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - 固定的官方來源
        return r.read()


def _download_to(url: str, dst: Path) -> None:
    if dst.exists() and dst.stat().st_size > 0:
        log(f"快取沿用：{dst.name}（{dst.stat().st_size // 1048576} MB）")
        return
    log(f"下載：{url}")
    dst.write_bytes(_fetch(url))
    log(f"  → {dst.name}（{dst.stat().st_size // 1048576} MB）")


def build_wheels(dst: Path) -> int:
    """把 requirements.txt 全相依抓成 cp<ABI> manylinux 離線輪子。"""
    dst.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "pip", "download", "--only-binary=:all:",
           "--python-version", TARGET_ABI, "--implementation", "cp"]
    for p in TARGET_PLATFORMS:
        cmd += ["--platform", p]
    # sniffio 有時不會被多 --platform 的解析帶到，明確補；重跑會略過已存在的
    cmd += ["-r", str(REQ), "sniffio", "-d", str(dst)]
    subprocess.run(cmd, check=True)
    n = len(list(dst.glob("*.whl")))
    if n < 20:
        raise SystemExit(f"wheels 只有 {n} 個，疑似相依沒抓齊，中止。")
    log(f"wheels：{n} 個")
    return n


def stale_output_message(build_ts, commit_ts) -> str | None:
    """前端建置比前端最後一次改動舊 → 回白話訊息；不舊或判斷不出來（任一時間缺）→ None。

    規則抄自 make_patch.py（約 1290～1311 行，2026-08-14 踩過）：拿 .output/server/index.mjs 的
    修改時間，跟「前端目錄最後一次 commit 的時間」比，build 比較舊就擋。
    跟它一樣：只看已 commit 的改動（未提交的前端改動不算）；判斷不出來就放行（不擋、不亂猜）。
    """
    from datetime import datetime
    if build_ts is None or commit_ts is None or build_ts >= commit_ts:
        return None
    fmt = "%Y-%m-%d %H:%M:%S"
    return ("前端建置看起來是舊的，不能直接打進完整安裝包：\n"
            f"  前端建置（.output）時間　： {datetime.fromtimestamp(build_ts).strftime(fmt)}\n"
            f"  前端最後一次改動（commit）： {datetime.fromtimestamp(commit_ts).strftime(fmt)}\n"
            "請拿掉 --reuse-output 重打（預設會重新建置前端），否則會送出內容過期的前端畫面。")


def decide_frontend_mode(flags, output_exists: bool) -> tuple[str, str]:
    """純函式：參數＋現有 .output 在不在 → ("build"|"reuse"|"error", 說明)。

    預設一律重新建置（2026-12-24：比時間擋不住「分支先提交、之後才合併」的舊建置，
    完整包要進正式機，不靠猜）。--reuse-output 才沿用現成建置；--rebuild 是舊參數，等於預設。
    """
    if "--rebuild" in flags and "--reuse-output" in flags:
        return "error", "--rebuild 與 --reuse-output 不能一起用（一個要重建、一個要沿用）。"
    if "--reuse-output" in flags:
        if not output_exists:
            return "error", "帶了 --reuse-output 但沒有現成的前端 .output；請拿掉 --reuse-output 讓它建置。"
        return "reuse", "沿用現成前端建置"
    return "build", "重新建置前端"


def _frontend_times(out: Path) -> tuple:
    """(建置時間, 前端最後 commit 時間)；任何一個取不到就是 None（不拋例外）。"""
    build_ts = commit_ts = None
    try:
        f = out / "server" / "index.mjs"
        build_ts = f.stat().st_mtime if f.is_file() else None
        r = subprocess.run(["git", "log", "-1", "--format=%ct", "--", "APP/asset-module/frontend/"],
                           cwd=REPO, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        raw = r.stdout.strip() if r.returncode == 0 else ""
        commit_ts = float(raw) if raw else None
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return build_ts, commit_ts


#: 檔案系統時間誤差（秒）
_MTIME_SLACK = 2.0


def build_not_refreshed_message(start_ts: float, file_ts) -> str | None:
    """建置跑完後，index.mjs 要存在、且修改時間不早於開始時間（容許 2 秒誤差）；否則回白話訊息。

    舊的 .output 本來就在，只查「資料夾存在」永遠過——建置回報成功卻沒更新產物時，舊畫面會進包。
    """
    if file_ts is not None and file_ts >= start_ts - _MTIME_SLACK:
        return None
    from datetime import datetime
    if file_ts is None:
        return "建置跑完了，但找不到前端產物（.output/server/index.mjs），不能出包。"
    old = datetime.fromtimestamp(file_ts).strftime("%Y-%m-%d %H:%M:%S")
    return f"建置跑完了，但前端產物沒有更新（還是 {old} 的舊檔），不能出包。"


def restore_lock_if_changed(lock: Path, before: bytes | None) -> str | None:
    """鎖定檔跟建置前不同就寫回原樣並回一行說明；沒變回 None（不寫檔）。

    原本不存在而建置後多出來：不刪（本專案不刪東西），只回提醒。
    """
    now = lock.read_bytes() if lock.is_file() else None
    if now == before:
        return None
    if before is None:
        return "裝前端套件時多出了鎖定檔（package-lock.json），原本沒有；未刪除，請自行確認它不該進版控。"
    lock.write_bytes(before)
    return "裝前端套件時鎖定檔被改動，已還原成建置前的內容"


def ensure_frontend_output(flags) -> str:
    """確保前端 .output 可用；回傳用了哪種模式（"build" 或 "reuse"），main 結尾依它提醒。"""
    out = APP / "frontend" / ".output"
    mode, why = decide_frontend_mode(flags, out.is_dir())
    if mode == "error":
        raise SystemExit("!! " + why)
    if mode == "reuse":
        msg = stale_output_message(*_frontend_times(out))
        if msg:
            raise SystemExit("!! " + msg)
        log("!! 這一包沿用現成的前端建置，不要拿去發佈（發佈用的包請不帶 --reuse-output）")
        return "reuse"
    log("build 前端（預設一律重新建置）")
    fe = APP / "frontend"
    npm = shutil.which("npm")
    if not npm:
        raise SystemExit("!! 找不到 npm——請先安裝 node／npm 再重跑；"
                         "只是想試打可以加 --reuse-output（那種包不可發佈）。")
    start_ts = time.time()  # 不刪、不搬舊的 .output（建置工具自己處理），只在事後驗證有被更新
    lock = fe / "package-lock.json"
    lock_before = lock.read_bytes() if lock.is_file() else None
    built_ok = False  # 建置段有沒有正常走完（還原失敗時決定要不要另外停下）
    try:  # npm install 會依這台的 npm 版本改寫鎖定檔；成功失敗都要還原成建置前的內容
        if not (fe / "node_modules").is_dir():
            subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=fe, check=True, shell=(sys.platform == "win32"))
        subprocess.run([npm, "run", "build"], cwd=fe, check=True, shell=(sys.platform == "win32"))
        if not out.is_dir():
            raise SystemExit("build 後仍找不到 .output，中止。")
        idx = out / "server" / "index.mjs"
        built_ts = idx.stat().st_mtime if idx.is_file() else None
        msg = build_not_refreshed_message(start_ts, built_ts)
        if msg:
            raise SystemExit("!! " + msg)
        fmt = "%H:%M:%S"
        log(f"前端建置完成：開始 {time.strftime(fmt, time.localtime(start_ts))}、"
            f"產物時間 {time.strftime(fmt, time.localtime(built_ts))}")
        built_ok = True
    finally:
        try:
            note = restore_lock_if_changed(lock, lock_before)
            if note:
                log(note)
        except OSError as e:
            warn = (f"!! 鎖定檔還原失敗（{e}），請手動把 APP/asset-module/frontend/package-lock.json "
                    "還原成提交的內容；這一包不可發佈")
            log(warn)
            if built_ok:  # 建置本來是成功的：不出包；建置已在失敗的話，讓原本的例外照常往外
                raise SystemExit(warn)
    return "build"


# frontend 打包時要略過的「頂層」目錄。只有頂層那幾個是開發用的（node_modules 幾百 MB、
# .nuxt 是 dev 中間產物、.data 是本機暫存），.output 底下同名的一律照原樣帶走。
_FRONTEND_TOP_SKIP = frozenset({"node_modules", ".nuxt", ".data"})


def _fe_copy_ignore(dir_path, names):
    """copytree 的 ignore 函式：**只**擋 frontend/ 頂層的 node_modules/.nuxt/.data。

    為什麼不能用 shutil.ignore_patterns（2026-10-12 正式機實際炸過一次）：
    它比對的是**名稱、不分層級**，所以 `ignore_patterns("node_modules", ...)` 會連
    `frontend/.output/server/node_modules` 一起濾掉——而那份不是開發用的，是 Nuxt
    build 產物**自帶的相依**（vue-bundle-renderer／@vue／devalue…），`.output` 少一個
    檔前端就整個起不來：
        Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'vue-bundle-renderer'
        imported from .../.output/server/chunks/routes/renderer.mjs
    而且這個錯誤**只有在目標機上才看得到**：221 走 deploy.sh 在目標機 `npm run build`，
    `.output` 是當場生的、完整；只有離線安裝包這條路會把殘缺的 `.output` 送出去。
    所以除了這個函式，出包後還有 `verify_app_pack_output_or_die` 這道閘門自己驗產出物。
    """
    if Path(dir_path).resolve() == (APP / "frontend").resolve():
        return {n for n in names if n in _FRONTEND_TOP_SKIP}
    return set()


def fetch_python(cache: Path) -> Path:
    cached = cache / "python311-standalone.tar.gz"
    if cached.exists() and cached.stat().st_size > 0:   # 快取在就不連網（--refresh 會先清掉快取）
        log(f"快取沿用：{cached.name}（{cached.stat().st_size // 1048576} MB）")
        return cached
    data = json.loads(_fetch(PBS_RELEASE_API))
    pat = re.compile(rf"cpython-{re.escape(TARGET_PY)}\.\d+\+\d+-x86_64-unknown-linux-gnu-install_only\.tar\.gz$")
    urls = [a["browser_download_url"] for a in data.get("assets", []) if pat.search(a["name"])]
    if not urls:
        raise SystemExit("找不到 python-build-standalone 的 3.11 linux install_only 資產")
    dst = cache / "python311-standalone.tar.gz"
    _download_to(urls[0], dst)
    return dst


def fetch_node(cache: Path) -> Path:
    hit = sorted(cache.glob(f"node-v{NODE_MAJOR}.*-linux-x64.tar.xz"))
    if hit and hit[-1].stat().st_size > 0:               # 快取在就不連網（--refresh 會先清掉快取）
        log(f"快取沿用：{hit[-1].name}（{hit[-1].stat().st_size // 1048576} MB）")
        return hit[-1]
    idx = json.loads(_fetch(NODE_INDEX))
    ver = next((e["version"] for e in idx if e["version"].startswith(f"v{NODE_MAJOR}.")), None)
    if not ver:
        raise SystemExit(f"nodejs 沒有 v{NODE_MAJOR}.x")
    name = f"node-{ver}-linux-x64.tar.xz"
    dst = cache / name
    _download_to(f"https://nodejs.org/dist/{ver}/{name}", dst)
    return dst


def _tar_gz(items: list[tuple[Path, str]], out: Path) -> None:
    """用 tarfile 建（跨平台、避開 Windows 磁碟機冒號被當遠端主機的雷）。"""
    with tarfile.open(out, "w:gz") as t:
        for path, arc in items:
            t.add(path, arcname=arc)


# ---- 出包前的最後一關：掃「包裡的實際內容」有沒有識別字 ----
#
# 為什麼要在這裡再掃一次（2026-10-06）：
# checks.py 的 commit 前殘留掃描**先套替換表再掃**，回答的是「送進 relay 之後還剩
# 不剩」。app 包走的是**另一條管道**——它從 APP/ 原封不動打包，不經過去識別化，
# 所以 checks.py 判「乾淨」對這一包完全不成立：凡是在替換表裡的位址（開發機那台就是）
# 都會先被換成 YOUR_SERVER_IP，那邊永遠看不到它，而 app 包裡它是原值。
#
# app 包要放 public relay 的 Releases（公司正式機連不到私有庫），標準是「能不能
# 公開」。所以這裡掃的是**原始內容、不套替換表**，而且掃的是 tar 裡真正的 member
# （含 .output 的編譯產物——改了 .vue 沒重 build 時舊字串還留在那裡）。
#
# 命中就刪掉剛產出的包並 exit 1。不留壞包、也不只印警告——下次有人塞東西進去，
# 包根本產不出來，不用靠人記得檢查。
#
# ⚠️ 樣式**一條都不在這裡自己抄**。這個 repo 已經被「兩份複製的規則表」咬過兩次
# （2026-08-19，見 desensitize_rules.py 的 docstring），所以兩類規則各自只有一個來源：
#   · 公司識別字／主機名／私鑰／寫死密碼 → .project/desensitize_rules.py RESIDUAL_PATTERNS
#   · 私有網段位址（含示範網段豁免、同行標記豁免）→ tests/test_no_private_ip_in_shipped.py
# 這裡只做一件這兩邊都做不到的事：**掃 tar 裡真正被交付出去的那份內容**。
#   （checks.py 掃 git 工作區且先套替換表；那支測試掃工作區檔案系統。
#     兩者都不是「包」——包可能用的是比原始碼舊的 .output，或被誰手動塞了東西。）

# 只寫到網段前綴、沒寫滿四段的提及（形如「<網段>.x」「<網段>.*」）。四段式的位址由
# tests 那支的 PRIVATE_IP 管；前綴式不是合法位址、它抓不到，但一樣指得出是哪個機房。
# （這裡刻意不舉真實網段當例子——那正是這道關卡要擋的東西。）
# 10.9[0-8] 的範圍跟 checks.py 的 _SEG 對齊（10.99 是示範網段，不含）。
SEGMENT_PREFIX_PATTERNS: list[tuple[str, str]] = [
    (r"\b10\.9[0-8]\.(?:x\b|\*)", "公司內網網段前綴（示範請用 10.99.x）"),
    (r"\b192\.168\.\d{1,3}\.(?:x\b|\*)", "私有網段前綴 192.168/16"),
    (r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.(?:x\b|\*)", "私有網段前綴 172.16/12"),
]

# 包裡會出現、但不是識別字的誤報。寫在這裡要附理由，不准當垃圾桶用。
PACK_SCAN_ALLOW_SUBSTR: tuple[str, ...] = (
    "frontend/node_modules/",       # 開發用的 node_modules，正常不會被打包（_fe_copy_ignore
                                    # 只擋 frontend/ 頂層那一個），保險。
                                    # ⚠️ 這條**刻意不涵蓋** frontend/.output/server/node_modules/
                                    # ——那份是 build 產物自帶的相依、會被打包，就該一起掃。
)

# .output 的編譯產物／source map／內嵌 svg，副檔名不在 TEXT_EXT 裡但一定要掃。
_EXTRA_TEXT_EXT = {".mjs", ".cjs", ".map", ".svg",
                   # scripts/ 的檢核腳本（U98-R2）。刻意不加進 desensitize_rules.TEXT_EXT：
                   # 那份也決定 patch 要不要改寫檔案內容，這裡只要「掃」，不要「改」。
                   ".ksh", ".ps1", ".bash"}


def _pack_scan_rules():
    """把兩個既有規則來源拉進來（**自己不抄一份**），回 (識別字樣式, 私有IP規則, 文字副檔名)。

    **fail closed**：任一來源匯入不到就中止，不准靜默跳過。這支是閘門，
    「規則找不到」必須等於「不出包」，否則閘門會在沒人注意時變成裝飾
    （relay 副本裡 desensitize_rules.py 不存在，那裡本來也不該出官方包）。
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(REPO / "tests"))
    try:
        from desensitize_rules import RESIDUAL_PATTERNS, TEXT_EXT
    except ImportError as exc:
        raise SystemExit(
            "找不到 .project/desensitize_rules.py，無法做出包前的殘留掃描 → 中止，不產出包。"
            f"（{exc}）"
        ) from exc
    try:
        from test_no_private_ip_in_shipped import DEMO_SEGMENT, MARKER, PRIVATE_IP
    except ImportError as exc:
        raise SystemExit(
            "找不到 tests/test_no_private_ip_in_shipped.py 的私有網段規則 → 中止，不產出包。"
            f"（{exc}）"
        ) from exc
    ident = list(RESIDUAL_PATTERNS) + SEGMENT_PREFIX_PATTERNS
    return ident, (PRIVATE_IP, DEMO_SEGMENT, MARKER), set(TEXT_EXT) | _EXTRA_TEXT_EXT


def scan_pack_or_die(pack: Path, extra_files: list[Path] | None = None) -> None:
    """掃 tar 裡每個文字 member（＋隨包一起交付的檔）；命中就刪包 + exit 1。

    私有網段位址的豁免語意跟 tests 那支完全一樣：示範網段（10.20/10.30/10.99）免標記，
    其餘要同行 `webit3:allow-private-ip`。**`.output` 的 minify 產物帶不了註解標記**，
    所以它的允許清單從包裡的原始碼推導——bundle 沒有自己的豁免管道，
    而且「改完沒重 build」會因此紅燈（舊字串還留在產物裡）。
    """
    ident_patterns, (private_ip, demo_seg, marker), text_ext = _pack_scan_rules()
    compiled = [(re.compile(pat), why) for pat, why in ident_patterns]
    hits: list[str] = []            # 識別字：直接成立
    ip_hits: list[tuple[str, str]] = []   # (位址, 說明) 待用 approved 過濾
    approved: set[str] = set()
    scanned = 0

    def scan_text(label: str, txt: str, *, is_output: bool) -> None:
        nonlocal scanned
        scanned += 1
        reported = False
        for lineno, line in enumerate(txt.splitlines(), 1):
            if not reported:
                for rx, why in compiled:
                    m = rx.search(line)
                    if m:
                        hits.append(f"{label}:{lineno} [{why}] {m.group(0)[:60]}")
                        reported = True     # 同一檔的識別字報第一筆就夠，不要洗版
                        break
            for m in private_ip.finditer(line):
                ip = m.group(0)
                if demo_seg.match(ip):
                    continue
                if not is_output and marker in line:
                    approved.add(ip)        # 人簽過名的例外
                    continue
                ip_hits.append((ip, f"{label}:{lineno} [私有網段位址] {ip}"))

    with tarfile.open(pack, "r:gz") as t:
        for member in t.getmembers():
            if not member.isfile():
                continue
            name = member.name
            if any(s in name for s in PACK_SCAN_ALLOW_SUBSTR):
                continue
            suffix = Path(name).suffix.lower()
            # 沒有副檔名的（例如 LICENSE、.output 裡的雜檔）也當文字掃。
            if suffix and suffix not in text_ext:
                continue
            if member.size > 8 * 1024 * 1024:
                continue
            f = t.extractfile(member)
            if f is None:
                continue
            scan_text(name, f.read().decode("utf-8", errors="ignore"),
                      is_output="/.output/" in f"/{name}")

    for p in extra_files or []:
        if p.is_file():
            scan_text(p.name, p.read_text(encoding="utf-8", errors="ignore"),
                      is_output=False)

    hits += sorted({msg for ip, msg in ip_hits if ip not in approved})

    # 「0 命中」必須能跟「根本沒掃到檔案」分辨開——後者的綠燈是假的。
    if scanned < 100:
        pack.unlink(missing_ok=True)
        raise SystemExit(
            f"殘留掃描只掃到 {scanned} 個文字檔，不合理（app 包裡應該有幾百個）——"
            "這種『通過』是假的，已刪除剛產出的包。"
            "請檢查副檔名清單／PACK_SCAN_ALLOW_SUBSTR 是否被改壞。")

    if hits:
        log(f"殘留掃描命中 {len(hits)} 處（掃過 {scanned} 個文字檔）：")
        for h in hits:
            print(f"    {h}", flush=True)
        pack.unlink(missing_ok=True)
        (pack.parent / (pack.name + ".sha256")).unlink(missing_ok=True)
        raise SystemExit(
            "\napp 包要放 public relay，含識別字不可出包 → 已刪除剛產出的包。\n"
            "改掉上面列出的位置後重跑；若改的是 .vue／.ts，重跑時不要帶 --reuse-output（預設會重新建置）讓 "
            ".output 一起更新（舊字串會留在編譯產物裡）。"
        )
    # 刻意把掃描規模與豁免清單印出來，讓「乾淨」這句話有依據可看。
    log(f"殘留掃描：乾淨（掃過包裡 {scanned} 個文字檔，"
        f"同行標記核可的位址 {sorted(approved) or '無'}）")


# 必須在 .output/server/node_modules/ 裡找到的套件。清單刻意短：放「少了就確定起不來」
# 的，不是把 96 個檔案抄一份（抄一份會變成每次改 nuxt 版本都要維護的死清單）。
# vue-bundle-renderer 是 2026-10-12 正式機實際噴的那一個。
_OUTPUT_REQUIRED_PKGS: tuple[str, ...] = ("vue-bundle-renderer",)
_OUTPUT_NM_PREFIX = "frontend/.output/server/node_modules/"


def verify_app_pack_output_or_die(pack: Path) -> None:
    """解開剛產出的 app 包，確認 `.output` 是**完整的** build 產物；缺就刪包 + exit 1。

    為什麼要有這一關（2026-10-12）：
    `.output` 是**自帶相依的 build 產物**，`server/node_modules/` 少一個檔，前端就整個
    起不來（ERR_MODULE_NOT_FOUND），而**錯誤訊息只有在目標機上才看得到**——221 走
    deploy.sh 在目標機 build，`.output` 當場生、永遠完整；離線安裝包是本機打的，壞了
    也要等正式機 500 才會被發現。所以不靠人在正式機上發現，包自己驗自己。
    形狀照 `scan_pack_or_die`：沒過就刪掉剛產出的包（連 .sha256），不留壞包。
    """
    files = 0
    pkgs: set[str] = set()
    with tarfile.open(pack, "r:gz") as t:
        for m in t.getmembers():
            if not m.isfile() or not m.name.startswith(_OUTPUT_NM_PREFIX):
                continue
            files += 1
            rest = m.name[len(_OUTPUT_NM_PREFIX):].split("/")
            pkgs.add("/".join(rest[:2]) if rest[0].startswith("@") and len(rest) > 1
                     else rest[0])

    problems: list[str] = []
    if files == 0:
        problems.append(
            f"{_OUTPUT_NM_PREFIX} 不存在或沒有任何檔案 —— 前端一定起不來。"
            "最可能的原因：複製 frontend 時用了不分層級的 ignore 樣式"
            "（見 _fe_copy_ignore 的註解）。")
    for need in _OUTPUT_REQUIRED_PKGS:
        if need not in pkgs:
            problems.append(f"{_OUTPUT_NM_PREFIX}{need}/ 不在包裡")

    if problems:
        log("app 包的 .output 驗證失敗：")
        for p in problems:
            print(f"    {p}", flush=True)
        pack.unlink(missing_ok=True)
        (pack.parent / (pack.name + ".sha256")).unlink(missing_ok=True)
        raise SystemExit(
            "\n.output 是自帶相依的 build 產物，少一個檔整個前端就起不來，"
            "而且錯誤只有在目標機上才看得到 → 已刪除剛產出的包。\n"
            "修好複製／build 流程後重跑（預設會重新建置前端）。")

    log(f".output 驗證：通過（server/node_modules 共 {files} 個檔、"
        f"{len(pkgs)} 個套件，必備的 {', '.join(_OUTPUT_REQUIRED_PKGS)} 都在）")


def req_fingerprint() -> str:
    """requirements.txt 的指紋（LF 正規化後 sha256）。app 包與 runtime 包各放一份，
    install.sh 比對：不一致＝app 要的套件 runtime 的離線 wheels 裡沒有，動手前就擋下。"""
    import hashlib

    data = REQ.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def verify_app_pack_complete_or_die(pack: Path) -> None:
    """git 追蹤的 backend 檔（含所有 *.json 規則檔）必須全部在 app 包裡；少一個就刪包。

    起因 2026-11-16：增量 patch 套到正式機，缺 machine_identity.json、onboard_platform_rules.json，
    API 起不來。完整包不該再發生，所以出包時自己對一次清單，不靠人。
    """
    r = subprocess.run(["git", "-C", str(REPO), "ls-files", "APP/asset-module/backend"],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        pack.unlink(missing_ok=True)
        raise SystemExit("git ls-files 失敗，無法核對 app 包完整性 → 已刪除剛產出的包。")
    want = {ln.strip().replace("APP/asset-module/", "", 1)
            for ln in r.stdout.splitlines()
            if ln.strip() and not ln.strip().endswith((".db", ".pyc"))}
    with tarfile.open(pack, "r:gz") as t:
        have = {m.name for m in t.getmembers() if m.isfile()}
    missing = sorted(w for w in want if w not in have)
    if len(want) < 100:
        pack.unlink(missing_ok=True)
        raise SystemExit(f"git 追蹤的 backend 檔只有 {len(want)} 個，不合理 → 已刪除剛產出的包。")
    if missing:
        log(f"app 包缺 {len(missing)} 個 git 追蹤的檔：")
        for m in missing[:30]:
            print(f"    {m}", flush=True)
        pack.unlink(missing_ok=True)
        (pack.parent / (pack.name + ".sha256")).unlink(missing_ok=True)
        raise SystemExit("app 包不完整 → 已刪除剛產出的包。")
    n_json = sum(1 for w in want if w.endswith(".json"))
    log(f"完整性：git 追蹤的 backend {len(want)} 個檔（含 {n_json} 個 json 規則檔）全部在包裡")


# ---- scripts/（檢核腳本）----
# 起因 2026-12-16（U98）：公司正式機用完整包重裝後，納管後自動收集失敗：
#     FileNotFoundError：找不到 fcb_rhelV*.sh（scripts/ 下沒有檢核腳本）
# config_audit／win_fcb／script_downloads 執行時都到 backend 上一層的 scripts/ 找腳本，
# 但這支原本只打包三支 .sh、backend、frontend，scripts/ 從來沒進過完整包；221 走 git 部署
# scripts/ 本來就在，所以一直沒被發現。現在：出包時照 git 追蹤清單帶（扣掉開發工具）、
# 出包後逐檔雙向核對＋三種腳本各至少一支。
SCRIPTS_REQUIRED_GLOBS: tuple[str, ...] = ("fcb_rhelV*.sh", "fcb_aixV*.ksh", "fcb_windowsV*.ps1")
_SH_SUFFIXES = {".sh", ".ksh", ".bash"}


sys.path.insert(0, str(Path(__file__).resolve().parent))
from ship_excludes import SCRIPTS_SHIP_EXCLUDE_GLOBS, is_excluded_script  # noqa: E402  與 make_patch 共用同一份


def _scripts_skip(rel: Path) -> bool:
    """scripts/ 底下不帶的：快取、編譯檔、開發／測試工具（ship_excludes，U98-R1）。"""
    return (any(p == "__pycache__" for p in rel.parts) or rel.suffix in (".pyc", ".pyo")
            or is_excluded_script(rel.as_posix()))


def is_shell_script(name: str, head: bytes) -> bool:
    """這個檔要不要當 shell 腳本處理（複製時轉 LF、出包核對查 CR）——兩處共用這一支，不要各寫一份。

    .sh／.ksh／.bash 直接算；沒有副檔名但檔頭是 `#!` 的也算（稽核腳本上游曾經沒有副檔名，見 .gitattributes）。
    """
    suffix = Path(name).suffix.lower()
    return suffix in _SH_SUFFIXES or (suffix == "" and head[:2] == b"#!")


def copy_scripts_dir(src: Path, dst: Path, names: list[str] | None = None) -> list[str]:
    """把 scripts/ 裡「git 追蹤的檔」（扣掉排除清單）複製到 dst；shell 腳本強制 LF，其餘（含 .ps1）照原樣。

    為什麼照 git 清單而不是整個資料夾抄（U98-R2 審查）：工作區裡沒 commit 的檔（暫存輸出、試寫的腳本）
    不該被帶進正式包；這也跟 patch 的來源（git ls-files）一致。
    names＝相對於 src 的路徑（POSIX）；None＝讀 git。回傳實際複製的相對路徑。
    """
    if not src.is_dir():
        raise SystemExit(f"找不到 {src}（檢核腳本資料夾），中止出包。")
    if names is None:
        tracked = _git_ls_scripts()
        if tracked is None:
            raise SystemExit("git ls-files 失敗，無法決定 scripts/ 要帶哪些檔，中止出包。")
        names = [t[len("scripts/"):] for t in tracked if t.startswith("scripts/")]
    copied: list[str] = []
    for name in sorted(names):
        rel = Path(name)
        if _scripts_skip(rel):
            continue
        p = src / rel
        if not p.is_file():
            raise SystemExit(f"git 追蹤的 scripts/{name} 在工作區不存在（刪了沒 commit？），中止出包。")
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if is_shell_script(name, p.read_bytes()[:2]):
            _copy_sh_lf(p, out)
        else:
            shutil.copy2(p, out)
        copied.append(rel.as_posix())
    return copied


def _git_ls_scripts() -> list[str] | None:
    """git 追蹤的 scripts/ 檔（去掉 APP/asset-module/ 前綴）。用 -z：中文檔名不會被加引號跳脫。"""
    r = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "APP/asset-module/scripts"],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        return None
    return [x.replace("APP/asset-module/", "", 1)
            for x in r.stdout.decode("utf-8", "replace").split("\0")
            if x and not _scripts_skip(Path(x))]


def verify_app_pack_scripts_or_die(pack: Path, want: list[str] | None = None) -> None:
    """app 包裡的 scripts/ 必須完整；不完整就刪包（連 .sha256）+ exit 1。

    1) git 追蹤的 scripts/ 每個檔包裡都要有（扣掉 ship_excludes 的開發工具；want 可由測試注入；預設讀 git），
       而且被排除的開發工具不可以出現在包裡
    2) SCRIPTS_REQUIRED_GLOBS 三種腳本各至少一支（直接在 scripts/ 底下）
    3) 包裡 scripts/ 的每個檔都必須在 git 追蹤清單內（排除清單另外擋）——多出來＝工作區雜物混進來
    4) shell 腳本（判斷同 is_shell_script：含沒副檔名但開頭 `#!` 的）不可帶 CR
    """
    import fnmatch

    problems: list[str] = []
    if want is None:
        want = _git_ls_scripts()
        if want is None:
            problems.append("git ls-files 失敗，無法核對 scripts/")
            want = []
    with tarfile.open(pack, "r:gz") as t:
        members = {m.name: m for m in t.getmembers() if m.isfile()}
        have = set(members)
        missing = sorted(w for w in want if w not in have)
        if missing:
            problems.append(f"缺 {len(missing)} 個 git 追蹤的 scripts 檔：" + "、".join(missing[:20]))
        want_set = set(want)
        extra = sorted(n for n in have if n.startswith("scripts/") and n not in want_set
                       and not is_excluded_script(n))
        if extra:
            problems.append(f"包裡多出 {len(extra)} 個 git 沒追蹤的 scripts 檔：" + "、".join(extra[:20]))
        leaked = sorted(n for n in have if n.startswith("scripts/") and is_excluded_script(n))
        if leaked:
            problems.append("開發／測試工具不該進正式包（"
                            + "／".join(SCRIPTS_SHIP_EXCLUDE_GLOBS) + "）：" + "、".join(leaked))
        top = [n[len("scripts/"):] for n in have
               if n.startswith("scripts/") and "/" not in n[len("scripts/"):]]
        for pat in SCRIPTS_REQUIRED_GLOBS:
            if not any(fnmatch.fnmatchcase(n, pat) for n in top):
                problems.append(f"scripts/ 底下沒有任何 {pat}")
        for n in sorted(have):
            if not n.startswith("scripts/"):
                continue
            f = t.extractfile(members[n])
            data = f.read() if f is not None else b""
            if is_shell_script(n, data[:2]) and b"\r" in data:
                problems.append(f"{n} 帶 CR（CRLF），到 Linux 上會跑不動")
    if problems:
        log("app 包的 scripts/（檢核腳本）驗證失敗：")
        for p in problems:
            print(f"    {p}", flush=True)
        pack.unlink(missing_ok=True)
        (pack.parent / (pack.name + ".sha256")).unlink(missing_ok=True)
        raise SystemExit("scripts/（檢核腳本）不完整或不乾淨 → 已刪除剛產出的包：\n"
                         + "\n".join("  " + p for p in problems))
    n_scripts = sum(1 for n in have if n.startswith("scripts/"))
    log(f"完整性：scripts/ 共 {n_scripts} 個檔（git 追蹤 {len(want)} 個全部在包裡，"
        f"{'／'.join(SCRIPTS_REQUIRED_GLOBS)} 都有，shell 腳本皆為 LF）")


# ---- 另外兩樣 deploy.sh 會讀、原本完整包沒帶的東西（U98-R1）----
# 1) 舊版 SSH 函式庫（paramiko 3.5.1 wheel，隔離安裝給「SSH 測連線」與舊 SAN switch 用）：
#    deploy.sh 找 $APP/../../.project/tools/ssh_legacy_probe/ 或 $APP/legacy_ssh/，完整包兩者都沒有；
#    patch 是把它放在包的 legacy_ssh/（make_patch.py），這裡照同一個來源、放到 app 包的 legacy_ssh/，
#    setup.sh 搬到 $APP_DIR/legacy_ssh/。runtime 包的 wheels 是 requirements 的 paramiko>=3.4（裝進 venv），
#    不是這個隔離的 3.5.1，所以不算重複。wheel 是二進位，原樣複製。
LEGACY_SSH_SRC_DIR = REPO / ".project" / "tools" / "ssh_legacy_probe"
LEGACY_SSH_GLOB = "paramiko-3.5.1-*.whl"
LEGACY_SSH_MAX_BYTES = 5 * 1024 * 1024        # 主管 2026-12-16 給的門檻：超過就不硬帶、中止讓人決定
# 2) deploy_e2e_accept.py：deploy.sh [7.8] 自動模式會執行 $APP/deploy_e2e_accept.py，少了就 exit 1。
E2E_ACCEPT = "deploy_e2e_accept.py"


def legacy_ssh_wheels() -> list[Path]:
    return sorted(LEGACY_SSH_SRC_DIR.glob(LEGACY_SSH_GLOB))


def copy_legacy_ssh(dst_dir: Path) -> list[str]:
    """把舊版 paramiko wheel 原樣複製到 dst_dir（app 包的 legacy_ssh/）；超過上限就中止出包。"""
    whls = legacy_ssh_wheels()
    if not whls:
        raise SystemExit(f"找不到 {LEGACY_SSH_SRC_DIR / LEGACY_SSH_GLOB}（舊版 SSH 函式庫），中止出包。")
    total = sum(w.stat().st_size for w in whls)
    if total > LEGACY_SSH_MAX_BYTES:
        raise SystemExit(f"舊版 SSH 函式庫共 {total:,} bytes，超過上限 {LEGACY_SSH_MAX_BYTES:,}——"
                         "請決定要不要調上限，中止出包。")
    dst_dir.mkdir(parents=True, exist_ok=True)
    for w in whls:
        shutil.copy2(w, dst_dir / w.name)        # 二進位，不轉換行
    return [w.name for w in whls]


def verify_app_pack_extras_or_die(pack: Path) -> None:
    """legacy_ssh/ 的 wheel 與 deploy_e2e_accept.py 必須在包裡；缺就刪包（連 .sha256）+ exit 1。"""
    import fnmatch

    with tarfile.open(pack, "r:gz") as t:
        have = {m.name for m in t.getmembers() if m.isfile()}
    problems: list[str] = []
    want_whl = [f"legacy_ssh/{w.name}" for w in legacy_ssh_wheels()]
    if not want_whl or not any(fnmatch.fnmatchcase(n, "legacy_ssh/" + LEGACY_SSH_GLOB) for n in have):
        problems.append(f"legacy_ssh/{LEGACY_SSH_GLOB} 不在包裡")
    problems += [f"{w} 不在包裡" for w in want_whl if w not in have]
    if E2E_ACCEPT not in have:
        problems.append(f"{E2E_ACCEPT} 不在包裡（deploy.sh 自動驗收會 exit 1）")
    if problems:
        log("app 包的附帶檔驗證失敗：")
        for p in problems:
            print(f"    {p}", flush=True)
        pack.unlink(missing_ok=True)
        (pack.parent / (pack.name + ".sha256")).unlink(missing_ok=True)
        raise SystemExit("app 包缺 deploy.sh 會用到的檔 → 已刪除剛產出的包。")
    log(f"完整性：legacy_ssh（{len(want_whl)} 個 wheel）與 {E2E_ACCEPT} 都在包裡")


RUNTIME_PACK = "webit3-runtime-linux-x64-py311-node20.tar.gz"
SPLIT_BYTES = 40 * 1024 * 1024      # 每份 40 MB（使用者 2026-10-06 定）


def _sha256(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_lf(path: Path, text: str) -> None:
    """寫文字檔，**強制 LF**。

    這支在 Windows 跑，而 Path.write_text 走文字模式會把 \\n 翻成 \\r\\n。
    產物是要在 Linux 上被 `sha256sum -c` 讀、被 bash 執行的，所以不能帶 CR：
      · .sha256 帶 CR → 自己寫的解析（awk 取檔名）會拿到 "檔名\\r"，判成檔案不存在
      · .sh 帶 CR 　　→ bash 直接噴 `$'\\r': command not found`
        （2026-07-28 公司 198-014 踩過，整支 setup.sh 跑不起來）
    2026-10-06 又踩一次：.sha256 是 CRLF，導致整包校驗那一步變成「全部略過」——
    看起來過了，其實沒驗。所以統一走這個函式，不用 write_text。
    """
    path.write_bytes(text.replace("\r\n", "\n").encode("utf-8"))


def _copy_sh_lf(src: Path, dst: Path) -> None:
    """複製 shell 腳本並保證 LF（不信任工作區的行尾狀態）。

    .gitattributes 有 `*.sh text eol=lf`，但那只管 git 的 checkout／commit；
    編輯器或工具直接寫出 CRLF 時工作區還是會變 CRLF，而這支是**從工作區打包**的。
    所以這裡自己再轉一次，讓包裡的腳本在任何情況下都是 LF。
    """
    dst.write_bytes(src.read_bytes().replace(b"\r\n", b"\n"))


def _write_sha256(target: Path) -> Path:
    """產 sha256sum 格式的清單檔（離線機可直接 sha256sum -c）。"""
    out = target.parent / (target.name + ".sha256")
    _write_lf(out, "{}  {}\n".format(_sha256(target), target.name))
    log(f"sha256：{out.name}")
    return out


def _split(target: Path, size: int = SPLIT_BYTES) -> list[Path]:
    """切成 <name>.part00、part01…（**後綴補零**）並產 .splits.sha256。

    後綴一定要補零：合併端是 `cat *.part*`，靠的是 shell 的字典序。沒補零的話
    part0…part10 會排成 0,1,10,2,…，合出來的檔案大小正常、解壓才爆，而且錯誤訊息
    長得像「包壞了」而不是「順序錯了」——所以合併後一定要再驗整包 sha256。

    清單檔刻意叫 .splits.sha256 而**不是** .parts.sha256：後者會被 `*.part*` 這個
    glob 命中，於是合併時被 cat 進結果裡，合出一個壞檔（2026-10-06 實際踩到）。
    """
    for old in target.parent.glob(target.name + ".part*"):
        old.unlink()
    parts: list[Path] = []
    with target.open("rb") as f:
        idx = 0
        while True:
            chunk = f.read(size)
            if not chunk:
                break
            part = target.parent / "{}.part{:02d}".format(target.name, idx)
            part.write_bytes(chunk)
            parts.append(part)
            idx += 1
    listing = target.parent / (target.name + ".splits.sha256")
    _write_lf(listing, "".join("{}  {}\n".format(_sha256(p), p.name) for p in parts))
    log(f"切割：{len(parts)} 份（每份 {size // 1048576} MB）→ {listing.name}")
    return parts


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    _mode, _why = decide_frontend_mode(flags, (APP / "frontend" / ".output").is_dir())
    if _mode == "error":  # 參數衝突趁早停，不要等下載完 wheels 才發現
        raise SystemExit("!! " + _why)
    out_dir = Path(args[0]).resolve() if args else (REPO / "dist" / "install")
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = out_dir / ".cache"
    cache.mkdir(exist_ok=True)
    if "--refresh" in flags:
        for f in cache.glob("*.tar.*"):
            f.unlink()

    if "--allow-dirty" not in flags:
        _d = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "APP/asset-module"],
                            capture_output=True, text=True, timeout=60)
        _dirty = [ln for ln in _d.stdout.splitlines() if ln.strip() and "frontend/.output" not in ln]
        if _dirty:
            raise SystemExit("APP/asset-module 有未 commit 的變更，PACK_COMMIT 會跟包內容不一致 → 中止。\n"
                             + "\n".join(_dirty[:15]) + "\n先 commit，或明知故犯加 --allow-dirty。")
    ver = version()
    log(f"版本 v{ver}　目標 Linux x86_64 / CPython {TARGET_PY}")

    rt_pack = out_dir / RUNTIME_PACK
    app_only = "--app-only" in flags

    # ========== runtime 包（第三方執行環境，零公司內容，很少動）==========
    if app_only and rt_pack.exists():
        log(f"--app-only：沿用現有 {rt_pack.name}"
            f"（{rt_pack.stat().st_size // 1048576} MB）")
        log("  [注意] 若這次改過 backend/requirements.txt，不可以用 --app-only："
            "新相依沒有對應的 wheel，離線機會裝不起來")
    else:
        stage_rt = out_dir / ".stage-rt"
        if stage_rt.exists():
            shutil.rmtree(stage_rt)
        stage_rt.mkdir()

        # wheels → wheels.tar.gz（.whl 放在壓縮檔根，setup.sh 會解進 $APP/wheels）
        wheeldir = out_dir / ".wheels"
        if wheeldir.exists():
            shutil.rmtree(wheeldir)
        build_wheels(wheeldir)
        _tar_gz([(w, w.name) for w in sorted(wheeldir.glob("*.whl"))],
                stage_rt / "wheels.tar.gz")
        shutil.rmtree(wheeldir)

        # 可攜 python / node（快取）
        shutil.copy2(fetch_python(cache), stage_rt / "python311-standalone.tar.gz")
        node_tar = fetch_node(cache)
        shutil.copy2(node_tar, stage_rt / node_tar.name)

        _write_lf(stage_rt / "REQ_SHA256", req_fingerprint() + "\n")
        _write_lf(stage_rt / "RUNTIME.txt",
            "webit3 執行環境包（第三方內容，不含任何公司資料）\n"
            "========================================\n"
            f"可攜 CPython {TARGET_PY}（python-build-standalone，x86_64 linux-gnu，install_only）\n"
            f"可攜 Node {NODE_MAJOR}（nodejs.org 官方 linux-x64 建置）\n"
            "離線 wheels（backend/requirements.txt 的全部相依，cp311 manylinux）\n"
            "\n"
            "最低 glibc 需求：2.28\n"
            "  · 可攜 Python 的 ELF 版本化符號最高到 GLIBC_2.17\n"
            "  · wheels 裡有一個 manylinux_2_28 的（sspilib）→ 整包門檻由它決定\n"
            "  目標機確認方式： ldd --version | head -1\n"
            "\n"
            "這一包只有第一次安裝要傳。裝好之後它的內容在 /opt/webit3/runtime，\n"
            "之後升版只需要 app 包（install.sh 會自動偵測並跳過這一包）。\n"
            "\n"
            "改動 backend/requirements.txt 之後必須重出這一包。\n",
        )

        _tar_gz([(p, p.name) for p in sorted(stage_rt.iterdir())], rt_pack)
        shutil.rmtree(stage_rt)
        log(f"runtime 包：{rt_pack.name}（{rt_pack.stat().st_size // 1048576} MB）")

    _write_sha256(rt_pack)
    _split(rt_pack)

    # ========== app 包（應用程式，每次升版都重出）==========
    stage = out_dir / ".stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()

    # 腳本（install.sh 是使用者唯一要跑的那一支）
    for s in ("setup.sh", "deploy.sh", "install.sh"):
        _copy_sh_lf(APP / s, stage / s)
    # backend（去雜物與資料）
    shutil.copytree(APP / "backend", stage / "backend",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db", "data"))
    # scripts（檢核腳本；backend 執行時到上一層 scripts/ 找，U98）
    _sc = copy_scripts_dir(APP / "scripts", stage / "scripts")
    log(f"scripts：{len(_sc)} 個檔（shell 腳本已轉 LF）")
    # 舊版 SSH 函式庫與端到端驗收腳本（deploy.sh 會讀，U98-R1）
    _lw = copy_legacy_ssh(stage / "legacy_ssh")
    log(f"legacy_ssh：{'、'.join(_lw)}")
    shutil.copy2(APP / E2E_ACCEPT, stage / E2E_ACCEPT)
    # frontend（含 .output 整包、只去「頂層」的開發用目錄）
    fe_mode = ensure_frontend_output(flags)
    shutil.copytree(APP / "frontend", stage / "frontend", ignore=_fe_copy_ignore)
    if not (stage / "frontend" / ".output" / "server" / "index.mjs").is_file():
        raise SystemExit("包裡的 frontend 缺 .output/server/index.mjs，中止。")

    # app 包根目錄留一份 commit：離線正式機沒有 git，少了這個 setup.sh 只能把版本
    # 標記寫成 n/a，於是 /api/version 也回報 n/a，換版後根本無從確認「跑的是不是新碼」
    # （2026-10-12 公司機實況：repo HEAD／stamp／API 三個全 n/a）。
    # 出包的這台一定知道 commit，寫進去就不必在目標機裝 git。
    _commit = _repo_commit()
    if _commit:
        _write_lf(stage / "PACK_COMMIT", _commit + "\n")
        log(f"PACK_COMMIT：{_commit}（setup.sh 會拿它當版本標記）")
    else:
        log("[注意] 取不到 repo commit（不是 git repo？）→ 包裡不放 PACK_COMMIT，"
            "目標機的換版驗證會是「驗不了」而不是「通過」")

    _write_lf(stage / "REQ_SHA256", req_fingerprint() + "\n")

    # 安裝說明（包內那份；完整版見 docs/系統文件/06_正式區離線安裝說明.md）
    _write_lf(stage / "安裝說明.txt",
        "資產盤點模組 — 正式區 一鍵離線安裝（app 包）\n"
        f"版本：v{ver}\n"
        "========================================\n"
        "使用者只要打這一行，其餘全部由腳本自己處理：\n"
        "\n"
        "    sudo bash /tmp/install.sh\n"
        "\n"
        "把下載到的檔案跟 install.sh 放在同一個目錄即可（放 /tmp 沒問題，\n"
        "install.sh 會自己搬到 /opt/webit3/install 再執行）。\n"
        "不需要人工 mkdir / chmod / mv / sha256sum —— 腳本自己做。\n"
        "\n"
        "第一次安裝要兩包：\n"
        f"  {RUNTIME_PACK}（或它的 .part00/.part01/.part02）\n"
        f"  webit3-app-v{ver}.tar.gz\n"
        "之後升版只要 app 包（約 12 MB），runtime 不用再傳。\n"
        "\n"
        "安裝路徑： /opt/webit3/app  /opt/webit3/data  /opt/webit3/venv  /opt/webit3/runtime\n"
        "服務：     webit3-api(8000)  webit3-web(3000)\n"
        "           webit3-backup.timer(02:00)  webit3-cleanup.timer(03:00)\n"
        "安裝途中會問：對外服務 IP、跑服務的系統帳號、埠衝突處理，最後設 admin 密碼。\n"
        "\n"
        "入站 3000/8000 由安裝腳本開本機 firewalld（失敗只警告、不中止安裝）。\n"
        "出站（SSH 22、WinRM 5985、網段掃描埠）屬網段層級，須另向網路單位申請。\n"
        "\n"
        "出錯時腳本會印出是什麼失敗、該怎麼辦，以及完整 log 路徑\n"
        "（/opt/webit3/data/logs/setup_*.log）。修好後重跑安全（冪等）。\n"
        "\n"
        "-- 驗收／數字核對（不靠 AI，程式獨立重算每頁數字）--\n"
        "  sudo -u <服務帳號> ASSET_DB_PATH=/opt/webit3/data/asset.db \\\n"
        "    /opt/webit3/venv/bin/python /opt/webit3/app/backend/verify_numbers.py \\\n"
        "    --html /opt/webit3/data/logs/數字核對報告.html\n"
        "全過印「全部通過 ✅」並回離開碼 0；有對不上回非 0（可接 CI／排程）。\n"
        "--html 那份是自成一頁的 HTML 報告，可直接寄出／存檔給主管留存。\n"
        "（帳號／路徑若安裝時改過，照 /opt/webit3/data/install.conf 內的值換。）\n"
        "\n"
        "詳細的事前確認、連線需求表、常見失敗排查：見交付文件\n"
        "「正式區離線安裝說明」（docs/系統文件/06_正式區離線安裝說明.md）。\n",
    )

    app_pack = out_dir / f"webit3-app-v{ver}.tar.gz"
    _tar_gz([(p, p.name) for p in sorted(stage.iterdir())], app_pack)
    shutil.rmtree(stage)
    log(f"app 包：{app_pack.name}（{app_pack.stat().st_size // 1048576} MB）")

    # 出包後的兩道閘門，任一沒過就刪包 + exit 1（不產出 .sha256）：
    #   1) .output 是不是完整的 build 產物（缺了前端整個起不來，錯誤只在目標機看得到）
    #   2) 包裡的實際內容有沒有識別字（這一包要放 public relay）
    verify_app_pack_output_or_die(app_pack)
    verify_app_pack_complete_or_die(app_pack)
    verify_app_pack_scripts_or_die(app_pack)
    verify_app_pack_extras_or_die(app_pack)
    if "--internal" in flags:
        # 內部交付（使用者親手帶進公司正式機，不經公開 relay）：包裡有公司主機名範例不是外洩，
        # 略過「能不能公開」的識別字掃描；但留一份標記檔，提醒這包不可上傳公開 relay。
        log("[--internal] 略過公開 relay 的識別字殘留掃描：這包只能內部交付，不可上傳公開 relay")
        _write_lf(out_dir / "INTERNAL_ONLY.txt",
                  "這一包含公司識別字（主機名範例等），只能親手帶進公司內部，不可上傳公開 relay／GitHub。\n")
    else:
        scan_pack_or_die(app_pack)

    _write_sha256(app_pack)
    # app 包 12 MB，不切割（使用者 2026-10-06：40MB 切割只套用在 runtime 包）

    # install.sh 要能單獨拿到 —— 它比任何一包都先被執行。
    _copy_sh_lf(APP / "install.sh", out_dir / "install.sh")

    print("\n交付這些檔給正式機（放同一個目錄，然後 sudo bash install.sh）：")
    print(f"  {out_dir / 'install.sh'}")
    for f in sorted(out_dir.glob("webit3-*")):
        print(f"  {f}　（{f.stat().st_size:,} bytes）")
    print("\n升版時只要重出並重傳 app 包：")
    print("  py -3 .project/make_install_pack.py dist --app-only")
    if fe_mode == "reuse":
        print("\n!! 這一包沿用現成的前端建置，不要拿去發佈（發佈用的包請不帶 --reuse-output）")


if __name__ == "__main__":
    main()
