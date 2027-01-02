#!/usr/bin/env bash
# 資產盤點模組 — .221 原生部署腳本（可重現，冪等）
# 用法：在目標主機上以 root 執行： bash <程式所在目錄>/deploy.sh
# 前提：程式碼已放好（backend/ 與 frontend/ 在本腳本旁邊）；runtime 已裝（Python3.11 + Node20）。
# 決策依據：D34（app/ 與 data/ 分離）、D8（本機帳號）、D6/D7（備份/清除）。長官指示：不用容器/CICD，走原生。
set -euo pipefail

# 2.060.x（1.5 每日檢查上線）：平日 07:00–09:30 不部署——06:30 產生每日檢查快照、值班 08:30 開盤前要確認送出，
# 這段時間重啟服務會讓值班打不開頁面、快照／提醒排程漏跑。週六日不擋。真的要部署（例如修正每日檢查本身的故障）：
#   WEBIT_DEPLOY_ANYTIME=1 bash deploy.sh
# 一律用台北時間判斷（不吃呼叫端繼承的 TZ）；只取一次時間，星期／時分／訊息出自同一個時間點。
# 只做空間預檢（WEBIT_SPACE_PRECHECK_ONLY=install，給 install.sh 在動手前呼叫，見下方 SPACE_CHECK 段）：唯讀、不部署、不需要 API_HOST；
# 但「平日 07:00–09:30 不部署」照樣判斷（尊重 WEBIT_DEPLOY_ANYTIME），好讓安裝程式在什麼都還沒動時就擋下，而不是停服務換檔之後才被擋；
# 此時離開碼是專屬的 12（一般 1 會跟 bash 自己的錯誤撞碼）。
_TIME_RC=1
if [ -n "${WEBIT_SPACE_PRECHECK_ONLY:-}" ]; then _TIME_RC=12; fi
_now="$(TZ=Asia/Taipei date '+%u %H%M %F %H:%M')"
# 不用 here-string（<<<）：bash 4.4 會為它在 /tmp 寫暫存檔，/tmp 滿了會在印出任何訊息前就失敗；改用純參數展開（讀法換了，時段規則不變）
_dow="${_now%% *}"; _rest="${_now#* }"; _hm="${_rest%% *}"; _rest="${_rest#* }"; _day="${_rest%% *}"; _clock="${_rest#* }"
if [ "${WEBIT_DEPLOY_ANYTIME:-0}" != "1" ] && [ "$_dow" -le 5 ] && [ "$((10#$_hm))" -ge 700 ] && [ "$((10#$_hm))" -lt 930 ]; then
  echo "✗ 平日 07:00–09:30 不部署（每日檢查與開盤前；現在台北時間 ${_day} ${_clock}）。"
  if [ "$_TIME_RC" = "12" ]; then
    echo "  安裝尚未動手（服務、舊版程式、資料庫都沒動）。請 09:30 後再跑；緊急安裝：sudo WEBIT_DEPLOY_ANYTIME=1 bash <install.sh 的完整路徑>（變數要放在 sudo 之後；若這台 sudo 不允許帶環境變數，改用 sudo env WEBIT_DEPLOY_ANYTIME=1 bash …）"
  else
    echo "  請 09:30 後再跑；緊急修正：sudo WEBIT_DEPLOY_ANYTIME=1 bash <原本的部署指令>（變數要放在 sudo 之後，放前面會被 sudo 清掉；若這台 sudo 不允許帶環境變數，改用 sudo env WEBIT_DEPLOY_ANYTIME=1 bash …；沒有用 sudo 時直接在指令前加 WEBIT_DEPLOY_ANYTIME=1 即可）"
  fi
  exit "$_TIME_RC"
fi
# 平日 07:00 之前：算出「現在到 07:00 還有幾分鐘」（只用在預檢通過後提醒；不擋、不設門檻——幾分鐘算太近由看的人判斷）
_MIN_TO_BLOCK=""
if [ "${WEBIT_DEPLOY_ANYTIME:-0}" != "1" ] && [ "$_dow" -le 5 ] && [ "$((10#$_hm))" -lt 700 ]; then
  _MIN_TO_BLOCK=$(( 420 - ( 10#${_hm:0:2} * 60 + 10#${_hm:2:2} ) ))
fi

# 這些可由引導腳本 setup.sh（或手動 export）覆蓋。路徑類的沒設就用預設；
# **API_HOST 沒有預設，沒設一律失敗**（理由見下方那段）。
#
# APP 預設改成「這支腳本自己所在的目錄」，不再寫死 /opt/webit3/app。
# 2026-08-25 查證踩到：221 是 git clone 到 /opt/webit3/src/APP/asset-module，
# **根本沒有 /opt/webit3/app 這個目錄**——照原本的預設跑下去會建出空目錄、
# 把 systemd unit 指到沒有程式的地方，服務直接起不來。
# 而這支腳本本來就跟程式放在一起，所以「自己在哪就部署哪」永遠是對的，
# 也不必每台機器各記一組環境變數（記不住就會有人繞過腳本自己手打指令，
# 那正是 2026-08-20~21 十幾次部署都漏掉 stamp 的原因）。
_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="${WEBIT_APP:-$_SELF_DIR}"
DATA="${WEBIT_DATA:-/opt/webit3/data}"
VENV="${WEBIT_VENV:-/opt/webit3/venv}"
SVC_USER="${SVC_USER:-sysctl}"

# API_HOST 刻意**沒有預設值**（2026-10-06）。
# 為什麼不給預設：這裡原本預設成開發機位址，而那個字面值就這樣被打進交付給公司正式機
# 的 app 包裡。換成別的預設值（localhost／另一個 IP）只是把問題藏起來——下一個人還是
# 會塞一個進來，而且錯的時候一樣是「靜默壞」：CORS 白名單算錯 → 畫面只寫「匯出失敗」。
# 沒設就大聲失敗，一秒就知道要補什麼（2026-09-09 公司機器為此停過一輪）。
#
# 正常路徑都會帶進來，不會踩到這裡：
#   · setup.sh → 步驟 3 問「對外服務 IP」，沒填直接 exit 1，再 export API_HOST
#   · patch.sh → 讀 $DATA/install.conf（或從既有 systemd unit 反推）後 export
# 會踩到的只有「手動直接跑 deploy.sh」，照下面訊息補一個環境變數即可。
if [ -n "${WEBIT_SPACE_PRECHECK_ONLY:-}" ] && [ -z "${API_HOST:-}" ]; then API_HOST="precheck-only.invalid"; fi   # 預檢不連線、不用位址
if [ -z "${API_HOST:-}" ]; then
  echo "!! 沒有設定 API_HOST —— 這台 Server 對外服務的位址，別台機器要用它連進來。" >&2
  echo "   CORS 白名單與前端的 NUXT_PUBLIC_API_BASE 都靠它算；猜錯會變成「匯出失敗」那種看不出原因的故障。" >&2
  echo >&2
  echo "   怎麼設（三種任一）：" >&2
  echo "     1. 走引導安裝（建議）： bash setup.sh      ← 它會問你，問完自動帶進來" >&2
  echo "     2. 這次手動指定：       API_HOST=<本機對外IP> bash deploy.sh" >&2
  echo "     3. 先 export：          export API_HOST=<本機對外IP>; bash deploy.sh" >&2
  echo >&2
  echo "   本機對外位址可用這行查： hostname -I | awk '{print \$1}'" >&2
  exit 1
fi

API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
API_BASE="http://${API_HOST}:${API_PORT}"
WEB_ORIGIN="http://${API_HOST}:${WEB_PORT}"
# WEBIT_HTTPS=1（2026-11-16，正式機 168.13）：對外只開 443，nginx 反向代理；
# 3000／8000 改只聽 127.0.0.1。預設 0＝維持原本 http 3000／8000（221、.14 不變）。
# 前端 apiBase 與 CORS 來源都變成 https://<IP>（同源，/api/ 由 nginx 轉後端）。
WEBIT_HTTPS="${WEBIT_HTTPS:-0}"
BIND_HOST="0.0.0.0"
COOKIE_SECURE_LINE=""
COLLECTOR_URL_LINE=""
NODE_CA_LINE=""
TLS_DIR="/opt/webit3/data/tls"
LOCAL_API="$API_BASE"   # 部署後自我驗證打的位址；HTTPS 模式下改打本機（3000/8000 只聽本機、憑證自簽）
LOCAL_WEB="$WEB_ORIGIN"
if [ "$WEBIT_HTTPS" = "1" ]; then
  BIND_HOST="127.0.0.1"
  API_BASE="https://${API_HOST}"
  WEB_ORIGIN="https://${API_HOST}"
  LOCAL_API="http://127.0.0.1:${API_PORT}"
  LOCAL_WEB="http://127.0.0.1:${WEB_PORT}"
  COOKIE_SECURE_LINE="Environment=WEBIT3_COOKIE_SECURE=1"
  COLLECTOR_URL_LINE="Environment=ASSET_COLLECTOR_URL=https://${API_HOST}"
  # 前端 SSR 由 node 自己連 https://<IP>/api，自簽憑證要讓 node 信任（換公司憑證後這行無害）
  NODE_CA_LINE="Environment=NODE_EXTRA_CA_CERTS=${TLS_DIR}/server.crt"
fi

# >>> SPACE_CHECK_BEGIN（W-U160-A／R1）
# 開始前先檢查剩餘磁碟空間（2026-12-21 內部測試機部署 2.127.0：磁碟只剩 4.7G，[2c/7] 跑後端全套時
# pytest 暫存 16 分鐘內塞滿 100%，部署中止，同機其他系統也受影響）。
# 只檢查、只說明；**本腳本絕不為了騰空間刪任何檔案**——要清什麼由人決定，腳本只告訴你最占空間的是哪些。
# 門檻（單位 MB，可用環境變數覆寫）。⚠ 下列數字**都沒有在 Linux 實量**：PC（Windows）實測值加餘裕，或直接是估的；
# 上測試機後要依實量校正（量法見報告）：
#   TESTS_FULL_FAILED_ONLY  跑後端全套、且 pytest 支援「只留失敗的」暫存：5000（主管 12-21 先定的暫定值；沒有實量依據，
#                           PC 未開此政策的整套暫存是 8905MB，開了之後的峰值還沒量）
#   TESTS_FULL              跑後端全套、pytest 不支援（<7.3）或查不到版本：10000（PC 實測整套暫存 8905MB ×約 1.12）
#   TESTS_REMAIN            只補跑 PC 沒跑到的測試（有對得上的通過證明時）：1500（估，未量）
#   BUILD                   前端重建（npm ci＋build）：1500（PC 實測 .output 37＋.nuxt 49＋node_modules 270＝約 356MB，留約 4 倍給 npm 快取）
#   DATA                    資料庫與備份所在：至少 1000，且至少是 asset.db 的 3 倍（核對複本＋備份＋遷移備份；估，asset.db 大小未量）
#   BASE                    程式所在（git／venv 相依）基本保留：500（估）
# 略過：WEBIT_SKIP_SPACE_CHECK=1（開頭與部署結尾摘要都會顯示；磁碟真的滿了部署會半途失敗）
# 封裝安裝（沒有 git 工作區、或帶 wheels/ 的離線包）怎麼處理（W-U162-A）：
#   · 經 install.sh 呼叫（它會 export WEBIT_INSTALL_SPACE_GUARD=1）→ 不夠就擋。install.sh 在停服務、備份「之前」已用本檔同一套算法
#     預檢過（WEBIT_SPACE_PRECHECK_ONLY=install 模式，見檔尾 _space_precheck_main），這裡是保險；被擋時 install.sh 會照它的回滾邏輯收尾。
#   · 其餘封裝情境（patch.sh 在停服務、換檔之後才呼叫本檔且沒有回滾；手動直接跑 setup.sh／deploy.sh）→ 仍只警告、不中止：
#     這時擋下只會把服務留在停止狀態，比警告更危險。
#   判斷沿用本檔既有的兩個依據：[2c/7] 用 $APP/wheels 認離線包、[4/7]／[4.5/7] 用 git -C "$APP" 認有沒有 git 工作區。
# 只做預檢：執行本檔並設 WEBIT_SPACE_PRECHECK_ONLY=install（唯讀：不建資料夾、不動任何東西；離開碼 0＝夠、10＝不夠、11＝設定有誤、12＝不部署時段）。
#   安裝程式自己會用掉的空間由呼叫端算好，用 WEBIT_SPACE_EXTRA 傳進來（每行「標籤|路徑|MB」）；門檻與算法只在本檔一份。
WEBIT_MIN_FREE_MB_TESTS_FULL="${WEBIT_MIN_FREE_MB_TESTS_FULL:-10000}"
WEBIT_MIN_FREE_MB_TESTS_FULL_FAILED_ONLY="${WEBIT_MIN_FREE_MB_TESTS_FULL_FAILED_ONLY:-5000}"
WEBIT_MIN_FREE_MB_TESTS_REMAIN="${WEBIT_MIN_FREE_MB_TESTS_REMAIN:-1500}"
WEBIT_MIN_FREE_MB_BUILD="${WEBIT_MIN_FREE_MB_BUILD:-1500}"
WEBIT_MIN_FREE_MB_DATA="${WEBIT_MIN_FREE_MB_DATA:-1000}"
WEBIT_MIN_FREE_MB_BASE="${WEBIT_MIN_FREE_MB_BASE:-500}"
SPACE_STATUS=""   # 部署結尾摘要用：略過或只警告時才有值
# 只預檢模式的協定版本（install.sh 用它判斷這份 deploy.sh 懂不懂預檢模式與專屬離開碼 10／11／12；沒有這行＝舊格式，不可呼叫）
_SPACE_PRECHECK_PROTOCOL=2
_SPACE_CTX="deploy"        # deploy＝部署本身；precheck＝install.sh 動手前的預檢（WEBIT_SPACE_PRECHECK_ONLY=install）
_SPACE_EXTRA_ITEMS=()      # 預檢時由呼叫端帶進來的額外需求（安裝程式自己要用的空間），每筆「標籤|路徑|MB」
_SPACE_EXTRA_DESC=""       # 上面那些的一行說明，印在「需要的算法」裡
# 各步驟做了沒有（中段被擋時照實講「已經做完的」；各步驟自己更新這幾個變數）
_DONE_TESTS="測試關卡還沒執行"; _DONE_VERIFY="數字核對還沒執行"; _DONE_KEY="收集金鑰還沒處理"

# 取某路徑所在檔案系統的「剩餘 KB」與「掛載點」，輸出一行：<剩餘KB> <掛載點>（測試會覆寫這個函式）
# 掛載點／裝置名可能含空白：df -P 的格式固定是「裝置 總量 已用 可用 使用率% 掛載點」，用「連續四個數字＋百分比＋/」
# 當錨點，錨點之後到行尾整段都是掛載點（不能用 awk 的 $6 截）。
_space_df() {
  df -P -k "$1" 2>/dev/null | awk 'NR==2 {
    if (match($0, /[ \t]+[0-9]+[ \t]+[0-9]+[ \t]+-?[0-9]+[ \t]+[0-9]+%[ \t]+\//)) {
      n = split(substr($0, RSTART, RLENGTH), f, /[ \t]+/)
      if (f[4] + 0 < 0) f[4] = 0     # 寫超過保留區（約 95%）時 df 的可用欄可能是負數 → 當成剩 0（會被擋），不是「讀不到」
      print f[4], substr($0, RSTART + RLENGTH - 1)
    }
  }' || true
}

# 取某個目錄實際存在的最近上層（路徑還沒建好時，df 要問它的上層）
_space_existing() {
  local _p="$1"
  while [ -n "$_p" ] && [ ! -e "$_p" ]; do _p="$(dirname "$_p")"; done
  echo "${_p:-/}"
}

# 門檻必須是純數字（誤設 10G 會讓算術噴語法錯）；有錯印清楚的原因並回傳 1
_space_validate_env() {
  local _n _nm _v _bad=0 _w="部署尚未開始、什麼都沒改"
  if [ "$_SPACE_CTX" = "precheck" ]; then _w="安裝尚未開始、服務與舊版都沒動"; fi
  for _n in TESTS_FULL TESTS_FULL_FAILED_ONLY TESTS_REMAIN BUILD DATA BASE; do
    _nm="WEBIT_MIN_FREE_MB_${_n}"; _v="${!_nm}"
    case "$_v" in
      ''|*[!0-9]*)
        echo "!! WEBIT_MIN_FREE_MB_${_n}=\"${_v}\" 不是純數字（單位 MB，例如 5000）——${_w}。" >&2
        _bad=1 ;;
      0[0-9]*)
        # 前導 0 會被 bash 算術當八進位（0800 直接語法錯）——拒收，不做 10# 轉換，免得誤設的值被默默接受
        echo "!! WEBIT_MIN_FREE_MB_${_n}=\"${_v}\" 不可以有前導 0（bash 會當八進位算；請寫成 $((10#${_v}))）——${_w}。" >&2
        _bad=1 ;;
    esac
  done
  return "$_bad"
}

# 這是封裝安裝（不是 git 工作區直接部署）嗎？0＝是（只警告不擋）
_space_is_packaged() {
  [ -d "$APP/wheels" ] && return 0
  # GIT_OPTIONAL_LOCKS=0：唯讀查詢不准重寫 .git/index（root 寫過會變 root 擁有，服務帳號之後讀不到）；
  # safe.directory='*' 只影響這一次查詢：root 對服務帳號擁有的 repo 跑 git 會被 dubious ownership 擋（rc 128），
  # 不能因此把 repo 部署誤判成封裝安裝（那樣整道檢查會靜默變成只警告）。
  [ "$(GIT_OPTIONAL_LOCKS=0 git -C "$APP" -c safe.directory='*' rev-parse --is-inside-work-tree 2>/dev/null)" = "true" ] && return 1
  # 保底：git 指令失敗但 repo 根目錄有 .git（資料夾或檔案都算）→ 仍當 repo 部署（會擋）。判不準寧可擋。
  local _root
  _root="$(cd "$APP/../.." 2>/dev/null && pwd || true)"
  [ -n "$_root" ] && [ -e "$_root/.git" ] && return 1
  return 0
}

# pytest 是否支援 tmp_path_retention_policy（7.3 起）：參數＝python 路徑；查不到（還沒有 venv、沒裝 pytest）一律回 1
_space_retention_ok() {
  [ -x "$1" ] || return 1
  "$1" -c "import sys,pytest; v=tuple(int(x) for x in pytest.__version__.split('.')[:2]); sys.exit(0 if v>=(7,3) else 1)" >/dev/null 2>&1
}

# 跑全套要多少 MB：pytest 支援只留失敗的 → FAILED_ONLY；不支援或查不到 → TESTS_FULL（venv 還沒建就查不到，照 10000 算）
_space_full_mb() {
  if _space_retention_ok "$VENV/bin/python"; then
    echo "$WEBIT_MIN_FREE_MB_TESTS_FULL_FAILED_ONLY"
  else
    echo "$WEBIT_MIN_FREE_MB_TESTS_FULL"
  fi
}

# 唯讀判斷「有沒有對得上的全套通過證明」：用跟 [2c/7] 的 pass_stamp.py check 同一份邏輯（key_of／trees／dirty／validate），
# 但不呼叫 check 本身（它要 venv＋pytest 收集、還會寫補跑清單）。只讀 git 與證明檔，-B 不寫 .pyc。任何一步不確定就回 1（＝照全套算）。
_space_stamp_ok() {
  local _repo _py="" _c
  _repo="$(cd "$APP/../.." 2>/dev/null && pwd)" || return 1
  [ -f "$_repo/.project/pass_stamp.py" ] && [ -d "$DATA/test_pass" ] || return 1
  for _c in "$VENV/bin/python" "${PYTHON311:-python3.11}" python3; do
    if [ -x "$_c" ] || command -v "$_c" >/dev/null 2>&1; then _py="$_c"; break; fi
  done
  [ -n "$_py" ] || return 1
  GIT_OPTIONAL_LOCKS=0 "$_py" -B -c '
import sys, json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import pass_stamp as p
repo = Path(sys.argv[2])
key = p.key_of(p.trees(repo))
if p.dirty(repo):
    sys.exit(1)
st = json.loads((Path(sys.argv[3]) / (key + ".json")).read_text(encoding="utf-8"))
sys.exit(1 if p.validate(st, key) else 0)
' "$_repo/.project" "$_repo" "$DATA/test_pass" >/dev/null 2>&1
}

# 這次要為跑測試預留多少 MB（輸出數字）：0＝不跑；補跑；全套。依據同 [2c/7]。
_space_tests_need() {
  local _repo
  _repo="$(cd "$APP/../.." 2>/dev/null && pwd || true)"
  if [ "${WEBIT_SKIP_TESTS:-0}" = "1" ] || [ -d "$APP/wheels" ] || [ -z "$_repo" ] || [ ! -d "$_repo/tests" ]; then
    echo 0; return 0
  fi
  if [ "${WEBIT_FORCE_TESTS:-0}" = "1" ] || [ "${REQUIRE_TESTS:-0}" = "1" ]; then
    _space_full_mb; return 0
  fi
  if _space_stamp_ok; then
    echo "$WEBIT_MIN_FREE_MB_TESTS_REMAIN"
  else
    _space_full_mb
  fi
}

# 離線包帶預先 build 好的 .output、沒有開發用 node_modules → 一律沿用、不 build（[4/7] 與開始前檢查共用）
_frontend_no_dev_modules() {   # 沒有開發用 node_modules（預檢與 [4/7] 共用：有殘留就會被當成要重建）
  [ ! -d "$APP/frontend/node_modules" ]
}
_frontend_is_prebuilt() {
  [ -d "$APP/frontend/.output" ] && _frontend_no_dev_modules
}

# 這次要不要重建前端：0＝要、1＝沿用。唯讀（只讀 git／node／stamp 檔）。
# [4/7] 與開始前檢查共用這一份；順便設好 [4/7] 之後要用的 _FE_STAMP／_FE_TREE／_FE_WANT／_FE_DIRTY。
_frontend_build_needed() {
  _frontend_is_prebuilt && return 1
  _FE_STAMP="$DATA/frontend_build.stamp"
  _FE_TREE="$(GIT_OPTIONAL_LOCKS=0 git -C "$APP/frontend" rev-parse HEAD:./ 2>/dev/null || true)"
  _FE_WANT="tree=${_FE_TREE} node=$(node -v 2>/dev/null || echo none) api=${API_BASE}"
  _FE_DIRTY="$(GIT_OPTIONAL_LOCKS=0 git -C "$APP/frontend" status --porcelain --untracked-files=all -- . 2>/dev/null || echo '?')"
  if [ "${WEBIT_FORCE_BUILD:-0}" != "1" ] && [ -n "$_FE_TREE" ] && [ -z "$_FE_DIRTY" ] \
     && [ -f "$APP/frontend/.output/server/index.mjs" ] && [ -d "$APP/frontend/.output/server/node_modules/vue-bundle-renderer" ] \
     && [ -f "$_FE_STAMP" ] && [ "$(cat "$_FE_STAMP" 2>/dev/null)" = "$_FE_WANT" ]; then
    return 1
  fi
  return 0
}

# 檢查剩餘空間。用法：_space_check <測試暫存需要MB> <前端建置需要MB> <階段名> <early|mid> [<mid 時：已經做完的>] [<mid 時：額外提醒>] [<mid 時：還沒做的>]
# 「已經做完的」與「還沒做的」兩個集合不可重疊（訊息要照實；兩者由呼叫點依實際做到哪一步組出）。
# 回傳 0＝夠（或封裝安裝只警告）、1＝不夠（已印原因）。只有 early 可以說「尚未開始、什麼都沒改」。
_space_check() {
  local _t_need="$1" _b_need="$2" _stage="$3" _mode="${4:-early}" _done="${5:-}" _extra="${6:-}" _pending="${7:-}"
  [ "${WEBIT_SKIP_SPACE_CHECK:-0}" = "1" ] && return 0
  local _tmpdir="${TMPDIR:-/tmp}"
  local _ctx="${_SPACE_CTX:-deploy}"     # deploy＝部署本身；precheck＝安裝程式動手前的預檢（沒有測試暫存、帶安裝程式自己的需求）
  local _db_mb=0 _db_b=0 _db_unread="" _sz _f
  # 含 -wal：服務停下後 WAL 併回主檔，三倍的基準要把它算進去（安裝程式量資料庫備份用同一個量法）
  # 讀大小失敗（檔案存在但 wc 回非數字）不可靜默當 0：照實講「只用了下限」。（本函式常在 if／|| 左側執行，set -e 不生效，所以要自己檢查）
  for _f in "$DATA/asset.db" "$DATA/asset.db-wal"; do
    [ -f "$_f" ] || continue
    _sz="$(wc -c < "$_f" 2>/dev/null || true)"; _sz="${_sz//[[:space:]]/}"
    case "$_sz" in
      ''|*[!0-9]*) _db_unread="${_db_unread:+${_db_unread}、}${_f}" ;;
      *) _db_b=$(( _db_b + _sz )) ;;
    esac
  done
  _db_mb=$(( ( _db_b + 1048575 ) / 1048576 ))
  if [ -n "$_db_unread" ]; then
    echo "  ⚠ 資料庫大小讀不到（${_db_unread}），資料需求只用了下限 ${WEBIT_MIN_FREE_MB_DATA} MB——實際的三倍規則沒有套用，資料庫大的話可能不夠。" >&2
  fi
  local _d_need=$(( _db_mb * 3 ))
  [ "$_d_need" -lt "$WEBIT_MIN_FREE_MB_DATA" ] && _d_need="$WEBIT_MIN_FREE_MB_DATA"
  # 會被寫入的位置：<標籤>|<路徑>|<這個位置需要MB>
  local _items=()
  if [ "$_ctx" != "precheck" ]; then
    _items+=("測試暫存|$(_space_existing "$_tmpdir")|$_t_need")
  fi
  _items+=("程式與建置產物|$(_space_existing "$APP")|$(( _b_need + WEBIT_MIN_FREE_MB_BASE ))")
  _items+=("資料庫與備份|$(_space_existing "$DATA")|$_d_need")
  local _ex _exl _exr _exp
  if [ "${#_SPACE_EXTRA_ITEMS[@]}" -gt 0 ]; then       # 安裝程式自己要用的（已由 _space_parse_extra 驗過格式）；先判長度，bash 4.2 以前空陣列展開會出錯
    for _ex in "${_SPACE_EXTRA_ITEMS[@]}"; do
      _exl="${_ex%%|*}"; _exr="${_ex#*|}"; _exp="${_exr%%|*}"
      _items+=("${_exl}|$(_space_existing "$_exp")|${_exr#*|}")
    done
  fi
  # 同一個檔案系統可能被多個位置共用（例如全都在 /）→ 以掛載點加總需求再比
  local _mounts=() _need_by=() _avail_by=() _labels_by=()
  local _it _rest _label _path _need _info _avail_kb _mnt _i _found
  for _it in "${_items[@]}"; do
    # 純參數展開，不用 here-string（bash 4.4 的 <<< 會在 /tmp 建暫存檔；磁碟已 0 位元組時會在印訊息前就失敗）
    _label="${_it%%|*}"; _rest="${_it#*|}"; _path="${_rest%%|*}"; _need="${_rest#*|}"
    _info="$(_space_df "$_path")"
    _avail_kb="${_info%% *}"; _mnt="${_info#* }"
    if ! [[ "$_avail_kb" =~ ^[0-9]+$ ]] || [ -z "$_mnt" ]; then
      echo "  ⚠ 讀不到 ${_label}（$_path）所在的剩餘空間（df 沒有回應）——這一項無法檢查，繼續。" >&2
      continue
    fi
    _found=-1
    for ((_i = 0; _i < ${#_mounts[@]}; _i++)); do
      [ "${_mounts[$_i]}" = "$_mnt" ] && _found=$_i
    done
    if [ "$_found" -ge 0 ]; then
      _need_by[$_found]=$(( ${_need_by[$_found]} + _need ))
      _labels_by[$_found]="${_labels_by[$_found]}、$_label"
    else
      _mounts+=("$_mnt"); _need_by+=("$_need"); _avail_by+=("$(( _avail_kb / 1024 ))")
      _labels_by+=("$_label")
    fi
  done
  local _bad=0 _lines=""
  for ((_i = 0; _i < ${#_mounts[@]}; _i++)); do
    if [ "${_avail_by[$_i]}" -lt "${_need_by[$_i]}" ]; then
      _bad=1
      _lines="${_lines}   · 掛載點 ${_mounts[$_i]}（放：${_labels_by[$_i]}）：剩 ${_avail_by[$_i]} MB，這次需要約 ${_need_by[$_i]} MB（差 $(( ${_need_by[$_i]} - ${_avail_by[$_i]} )) MB）"$'\n'
    fi
  done
  [ "$_bad" = "1" ] || return 0
  local _packaged=0 _guard=0
  if [ "$_ctx" = "deploy" ]; then
    # 經 install.sh 呼叫（它預檢過、也有回滾邏輯）→ 一律擋；其餘封裝情境只警告
    if [ "${WEBIT_INSTALL_SPACE_GUARD:-0}" = "1" ]; then
      _guard=1
    elif _space_is_packaged; then
      _packaged=1
    fi
  fi
  local _warn_only=0
  if [ "$_packaged" = "1" ]; then _warn_only=1; fi
  if [ "$_warn_only" = "1" ]; then
    echo "!! ⚠ 磁碟剩餘空間可能不夠（${_stage}）——這是封裝安裝，只警告、不中止，請盯著磁碟：" >&2
    SPACE_STATUS="⚠ 空間不足但封裝安裝只警告（${_stage}）"
  elif [ "$_ctx" = "precheck" ]; then
    echo "!! 磁碟剩餘空間不夠，安裝尚未動手（${_stage}）。" >&2
    echo "   沒動的：服務沒停、舊版程式（${APP}）與資料庫（${DATA}）都沒碰、沒有備份、沒換任何檔。" >&2
    echo "   已經有的：安裝工作區與 runtime 素材目錄裡這次解開的安裝檔（大小與位置見安裝程式的說明），不影響正在跑的系統。" >&2
  elif [ "$_guard" = "1" ]; then
    local _wk="${WEBIT_INSTALL_WORK:-<安裝工作區>}"
    if [ "$_mode" = "early" ]; then
      echo "!! 磁碟剩餘空間不夠，deploy.sh 在開頭被擋下（${_stage}）。安裝程式動手前的預檢是過了的，代表空間在安裝途中被用掉了（或預檢沒算到）。" >&2
      echo "   deploy.sh 本身還沒做任何事（沒建 venv、沒遷移資料庫、沒重啟服務）。" >&2
    else
      echo "!! 磁碟剩餘空間不夠，deploy.sh 進行到一半被擋下（${_stage}）。安裝程式動手前的預檢是過了的，代表空間在安裝途中被用掉了（或預檢沒算到）。" >&2
      echo "   deploy.sh 已經做完的：${_done}" >&2
      [ -n "$_pending" ] && echo "   deploy.sh 還沒做：${_pending}" >&2
    fi
    if [ "${WEBIT_REINSTALL:-0}" = "1" ]; then
      echo "   這是重裝：安裝程式已停服務、備份了舊版（${_wk}/backup_*）、setup.sh 已換上新檔案。" >&2
      echo "   接下來會發生的事：deploy.sh 回非 0 → setup.sh 的 ERR trap 立刻中止（不會往下建管理員）→ install.sh 立刻自動還原到舊版（app 與資料庫，從上面的備份還原）。" >&2
      echo "   ⚠ 還原本身也要空間（備份解開約等於舊版 app 大小，再加現況資料庫另存一份）；空間不夠時還原可能失敗、服務會停著。" >&2
      echo "     若看到「還原沒有完全成功」：先清出空間，把畫面交給維運／AI，不要重複執行 install.sh；備份留在 ${_wk}/backup_*，不會被刪。" >&2
    else
      echo "   這是全新安裝：沒有舊版，所以沒有服務被停、也沒有可還原的東西，安裝程式不會自動還原、也不會刪任何檔；setup.sh 會中止、install.sh 停止。" >&2
      echo "   已經留下（安裝程式與 setup.sh 做的）：${_wk} 與 runtime 目錄裡解開的檔、可攜 Python／Node、${APP} 的新程式與 wheels、服務帳號、${DATA}/logs 的 log。" >&2
      if [ "$_mode" = "early" ]; then
        echo "   還沒建：venv、資料庫、systemd 服務、install.conf。清出空間後重跑原本的安裝指令即可（可重複執行，會照全新安裝重做）。" >&2
      else
        echo "   還沒做：${_pending:-上面「已經做完的」之後的步驟}；install.conf 也還沒寫。上面「已經做完的」是真的已經建好、留在機器上的；清出空間後重跑原本的安裝指令即可（各步驟可重複執行，已建好的會沿用）。" >&2
      fi
    fi
  elif [ "$_mode" = "early" ]; then
    echo "!! 磁碟剩餘空間不夠，部署尚未開始、什麼都沒改（${_stage}）。" >&2
  else
    echo "!! 磁碟剩餘空間不夠，部署已經進行到一半被擋下（${_stage}）。" >&2
    echo "   已經做完的：${_done}" >&2
    [ -n "$_pending" ] && echo "   還沒做：${_pending}" >&2
  fi
  printf '%s' "$_lines" >&2
  if [ "$_ctx" = "precheck" ]; then
    echo "   需要的算法：程式基本保留 ${WEBIT_MIN_FREE_MB_BASE} MB＋資料庫與備份 ${_d_need} MB（asset.db 約 ${_db_mb} MB 的 3 倍，至少 ${WEBIT_MIN_FREE_MB_DATA}；已含 asset.db-wal）＋前端建置 ${_b_need} MB＋安裝程式自己要用的：${_SPACE_EXTRA_DESC:-（無）}" >&2
  else
    echo "   需要的算法：測試暫存 ${_t_need} MB＋前端建置 ${_b_need} MB＋程式基本保留 ${WEBIT_MIN_FREE_MB_BASE} MB＋資料庫與備份 ${_d_need} MB（asset.db 約 ${_db_mb} MB 的 3 倍，至少 ${WEBIT_MIN_FREE_MB_DATA}；已含 asset.db-wal）" >&2
  fi
  # 最占空間的：只列執行者自己的 pytest 暫存（不掃別的帳號的），一次掃完不重複；沒有就不印
  local _me _top=""
  _me="$(id -un 2>/dev/null || true)"
  if [ -n "$_me" ] && [ "$_ctx" != "precheck" ]; then
    _top="$(du -sk "$_tmpdir/pytest-of-$_me"/* 2>/dev/null | sort -rn | grep -v 'pytest-current$' | head -8 | awk -F'\t' '{printf "     %8.0f MB  %s\n", $1/1024, $2}' || true)"
  fi
  if [ -n "$_top" ]; then
    echo "   最占空間的（只列出，腳本不會刪；只列 ${_me} 自己的 pytest 暫存，garbage-* 是 pytest 改名後沒刪完的舊暫存）：" >&2
    echo "$_top" >&2
  fi
  if [ "$_warn_only" = "1" ]; then
    return 0
  fi
  if [ "$_ctx" = "precheck" ]; then
    echo "   怎麼處理（由你決定，腳本不會替你刪）：" >&2
    echo "     1. 清出上面點名的掛載點的空間，或擴充磁碟（不要動 ${DATA} 與 ${APP} 底下的檔案）" >&2
    echo "     2. 查整個掛載點誰最大：  du -xh --max-depth=1 <掛載點> | sort -h | tail" >&2
    echo "     3. 確定空間其實夠（門檻估太高）：略過這道保護請用  sudo WEBIT_SKIP_SPACE_CHECK=1 bash <install.sh 的完整路徑>  （變數要放在 sudo 之後，放前面會被 sudo 清掉；若這台 sudo 不允許帶環境變數，改用  sudo env WEBIT_SKIP_SPACE_CHECK=1 bash …）；調低門檻 WEBIT_MIN_FREE_MB_* 同樣的寫法" >&2
    return 1
  fi
  if [ "$_guard" = "1" ]; then
    echo "   要略過這道檢查（確定空間夠）：重跑 install.sh 時用  sudo WEBIT_SKIP_SPACE_CHECK=1 bash <install.sh 的完整路徑>  （變數放在 sudo 之後；sudo 不允許帶環境變數時改用 sudo env WEBIT_SKIP_SPACE_CHECK=1 bash …）。" >&2
    return 1
  fi
  if [ "$_mode" = "mid" ]; then
    echo "   現在該怎麼辦：服務還沒重啟（仍是舊版在跑）；騰出空間後，照原本的方式重跑部署（各步驟可重複執行）。" >&2
    [ -n "$_extra" ] && echo "   ${_extra}" >&2
  fi
  echo "   怎麼處理（由你決定，腳本不會替你刪）：" >&2
  echo "     1. 確認沒有 pytest／部署正在跑，再自行清掉舊的測試暫存，或擴充磁碟" >&2
  echo "     2. 查整個掛載點誰最大：  du -xh --max-depth=1 <掛載點> | sort -h | tail" >&2
  echo "     3. 確定空間其實夠（例如門檻估太高）：調低 WEBIT_MIN_FREE_MB_*；或把原本的指令改成  sudo WEBIT_SKIP_SPACE_CHECK=1 bash …  （變數要放在 sudo 之後；sudo 不允許帶環境變數時改用  sudo env WEBIT_SKIP_SPACE_CHECK=1 bash …）後，照原本的方式重跑部署（經 setup.sh／install.sh 來的，就重跑原本那個指令）" >&2
  return 1
}

# 解析 WEBIT_SPACE_EXTRA（每行「標籤|路徑|MB」）。格式錯＝回傳 2（呼叫端要中止，不可當作沒有額外需求而放行）。
_space_parse_extra() {
  _SPACE_EXTRA_ITEMS=(); _SPACE_EXTRA_DESC=""
  local _l _lab _rest _path _mb _bad=0 _old_ifs="$IFS"
  IFS=$'\n'; set -f
  for _l in ${WEBIT_SPACE_EXTRA:-}; do
    [ -n "$_l" ] || continue
    _lab="${_l%%|*}"; _rest="${_l#*|}"; _path="${_rest%%|*}"; _mb="${_rest#*|}"
    case "$_l" in *"|"*"|"*) ;; *) _bad=1; echo "!! WEBIT_SPACE_EXTRA 有一行格式不對（要 標籤|路徑|MB）：${_l}" >&2; continue ;; esac
    case "$_mb" in ''|*[!0-9]*|*"|"*) _bad=1; echo "!! WEBIT_SPACE_EXTRA 的需求量不是純數字（MB）：${_l}" >&2; continue ;; esac
    if [ -z "$_lab" ] || [ -z "$_path" ]; then _bad=1; echo "!! WEBIT_SPACE_EXTRA 的標籤或路徑是空的：${_l}" >&2; continue; fi
    _mb=$((10#$_mb))
    _SPACE_EXTRA_ITEMS+=("${_lab}|${_path}|${_mb}")
    _SPACE_EXTRA_DESC="${_SPACE_EXTRA_DESC:+${_SPACE_EXTRA_DESC}、}${_lab} ${_mb} MB"
  done
  set +f; IFS="$_old_ifs"
  return "$_bad"
}

# 只做預檢（WEBIT_SPACE_PRECHECK_ONLY=install）：唯讀。離開碼（專屬值，避免跟 bash 自己的錯誤 1／2 撞碼）：
#   0＝夠（或已略過）　10＝空間不夠　11＝設定有誤　12＝現在是不部署時段（見檔案開頭）
# 不跑測試、前端是預先建好的（但目標機若殘留 frontend/node_modules，安裝後 [4/7] 會判成要重建，這裡先把建置需求算進去）、不建資料夾；
# 需求＝本檔的基本保留＋資料庫與備份（同一套門檻與算法）＋呼叫端帶來的安裝程式自己的需求。
# 平日 07:00 之前通過預檢時提醒：現在到 07:00 還有幾分鐘（只提醒不擋；互動提問或解包拖過 07:00，後面的 deploy.sh 會被時段擋下）
_space_precheck_clock_note() {
  [ -n "${_MIN_TO_BLOCK:-}" ] || return 0
  echo "  ℹ 現在是平日 07:00 之前：離 07:00–09:30 不部署時段開始還有 ${_MIN_TO_BLOCK} 分鐘。安裝（含 setup.sh 的互動提問）若拖過 07:00，進到 deploy.sh 時會被時段擋下，重裝時會觸發自動還原；沒把握做完就等 09:30 後再跑。"
  return 0
}
_space_precheck_main() {
  _SPACE_CTX="precheck"
  if [ "${WEBIT_SPACE_PRECHECK_ONLY:-}" != "install" ]; then
    echo "!! WEBIT_SPACE_PRECHECK_ONLY 只接受 install（收到：${WEBIT_SPACE_PRECHECK_ONLY:-}）——什麼都沒做。" >&2
    return 11
  fi
  if [ "${WEBIT_SKIP_SPACE_CHECK:-0}" = "1" ]; then
    echo "  ⚠️⚠️ WEBIT_SKIP_SPACE_CHECK=1 → 略過磁碟空間檢查（磁碟真的滿了，安裝會在半途失敗）；平日 07:00–09:30 不部署的時段照判（上面沒有被擋＝現在不在那個時段）"
    _space_precheck_clock_note
    return 0
  fi
  _space_validate_env || return 11
  _space_parse_extra || return 11
  local _pb=0
  if ! _frontend_no_dev_modules; then
    _pb="$WEBIT_MIN_FREE_MB_BUILD"
    echo "  · ${APP}/frontend/node_modules 有殘留：安裝後 deploy.sh 會判成要重建前端，已把建置需求 ${_pb} MB 算進去。" >&2
    echo "    離線的機器只略過空間檢查沒有用（重建要 npm ci 連網）：要先把殘留的 ${APP}/frontend/node_modules 移走（搬到旁邊，不要直接刪），安裝才會沿用預先建好的前端。" >&2
  fi
  if _space_check 0 "$_pb" "安裝前檢查" early; then _space_precheck_clock_note; return 0; fi
  return 10
}

# --- 開始前檢查（呼叫）---
_space_early_main() {
  if [ "${WEBIT_SKIP_SPACE_CHECK:-0}" = "1" ]; then
    SPACE_STATUS="⚠ 已略過磁碟空間檢查（WEBIT_SKIP_SPACE_CHECK=1）"
    echo "  ⚠️⚠️ WEBIT_SKIP_SPACE_CHECK=1 → 略過磁碟空間檢查（磁碟真的滿了，部署會在半途失敗、同機其他系統也會受影響）"
    return 0
  fi
  _space_validate_env || return 1
  # 早期就用跟後面同一份判斷算準：這次跑不跑測試／跑全套還是補跑、前端要不要重建
  local _sc_tests _sc_build=0
  _sc_tests="$(_space_tests_need)"
  if _frontend_build_needed; then _sc_build="$WEBIT_MIN_FREE_MB_BUILD"; fi
  _space_check "$_sc_tests" "$_sc_build" "開始前檢查" early
}
# 只預檢就結束，絕不往下跑任何部署步驟
if [ -n "${WEBIT_SPACE_PRECHECK_ONLY:-}" ]; then
  _PRE_RC=0; _space_precheck_main || _PRE_RC=$?
  exit "$_PRE_RC"
fi
_space_early_main || exit 1
# <<< SPACE_CHECK_END

# >>> COLLECT_GUARD_BEGIN（U227）
# 有收集正在跑就停下來、服務與資料庫都不動（重啟服務會把它打斷）。放行：WEBIT_ALLOW_INTERRUPT_COLLECT=1
# 資料庫還沒有＝全新安裝，沒有收集可打斷。服務已停（install.sh／patch.sh 呼叫時）檢查會自己通過。
if [ -f "$DATA/asset.db" ]; then
  _CG_PY="$VENV/bin/python"
  [ -x "$_CG_PY" ] || _CG_PY="${WEBIT_RUNTIME:-/opt/webit3/runtime}/python311/bin/python3"
  [ -x "$_CG_PY" ] || _CG_PY="$(command -v "${PYTHON311:-python3.11}" || command -v python3 || echo python3)"
  _CG_ENV="API_HOST=$API_HOST"; [ "${WEBIT_HTTPS:-0}" = "1" ] && _CG_ENV="$_CG_ENV WEBIT_HTTPS=1"
  if ! "$_CG_PY" "$APP/backend/running_collect_check.py" --db "$DATA/asset.db" --rerun "$APP/deploy.sh" --rerun-env "$_CG_ENV"; then
    [ "${WEBIT_ALLOW_INTERRUPT_COLLECT:-0}" = "1" ] || { echo "!! 收集狀態檢查沒過，部署中止（服務、資料庫、已安裝的程式都還沒動）。放行變數： WEBIT_ALLOW_INTERRUPT_COLLECT=1"; exit 1; }
    echo "  ⚠ WEBIT_ALLOW_INTERRUPT_COLLECT=1：收集狀態檢查沒過仍繼續"
  fi
fi
# <<< COLLECT_GUARD_END

echo "===== [1/7] 目錄與資料夾 ====="
mkdir -p "$DATA" "$DATA/logs" "$DATA/backups"

echo "===== [2/7] 後端 venv + 相依 ====="
if [ ! -x "$VENV/bin/python" ]; then
  # PYTHON311 由 setup.sh 帶進來（隔離環境會指向隨包的可攜式 Python）；沒設就用系統的。
  "${PYTHON311:-python3.11}" -m venv "$VENV"
fi
# 離線包情境：$APP/wheels 存在就代表這是離線包，改從本地 wheel 裝、完全不連 PyPI。
# 為什麼要這樣：公司主機常常整台不能上網（2026-07-28 公司 198-014 就是），
# 一連 PyPI 就卡在這一步，而且是「部署到一半」才爆，比事前準備難處理得多。
if [ -d "$APP/wheels" ]; then
  echo "  偵測到 wheels/ → 離線安裝（不連 PyPI）"
  "$VENV/bin/python" -m pip install --no-index --find-links="$APP/wheels" -r "$APP/backend/requirements.txt"
else
  "$VENV/bin/python" -m pip install --upgrade pip >/dev/null
  "$VENV/bin/python" -m pip install -r "$APP/backend/requirements.txt"
fi
# 舊版 SSH 函式庫（隔離；只給「SSH 測連線」與舊 SAN switch 用，理由見 patch.sh [4.7/5]）
LEGACY_LIB="${WEBIT_LEGACY_SSH_LIB:-/opt/webit3/legacy_ssh/lib}"
_LW="$(ls "$APP"/../../.project/tools/ssh_legacy_probe/paramiko-3.5.1-*.whl "$APP"/legacy_ssh/paramiko-3.5.1-*.whl 2>/dev/null | head -1 || true)"
if [ ! -d "$LEGACY_LIB/paramiko-3.5.1.dist-info" ] && [ -n "$_LW" ]; then
  mkdir -p "$LEGACY_LIB"
  if ( umask 022; "$VENV/bin/python" -m pip install --no-index --no-deps --target "$LEGACY_LIB" "$_LW" ) >/dev/null 2>&1; then
    chmod -R a+rX "$(dirname "$LEGACY_LIB")" || true
    echo "  ✓ 舊版 SSH 函式庫已安裝到 $LEGACY_LIB"
  else
    echo "  !! 舊版 SSH 函式庫安裝失敗（只影響 SSH 測連線的舊版測試）"
  fi
fi

echo "===== [2c/7] 部署前測試關卡（全套；方案 A：commit 只跑改到的檔，全套在這裡擋）====="
# 2026-09-10 使用者定案「方案 A」：把全套測試從 pre-commit 搬到這裡（見 CLAUDE.md
# 「測試閘門分兩段」）。commit 只跑改到的檔 → 幾秒過；全套在部署 221「之前」跑，
# 沒過就中止、不把未通過測試的碼放上正式機。這裡是天生的守門點：部署一律走這支腳本。
#
# 為什麼放在 [2] 之後 [3] 之前：測試需要 backend 相依（[2] 剛裝好），又要在動到 DB／
# build／服務「之前」失敗（fail fast，別改壞一半才發現測試紅）。測試用 tempfile DB，
# 不碰 $DATA/asset.db，正式資料安全。
_REPO_ROOT="$(cd "$APP/../.." && pwd)"   # deploy.sh 在 APP/asset-module/ 下，往上兩層是 repo 根
if [ "${WEBIT_SKIP_TESTS:-0}" = "1" ]; then
  echo "  ⚠️ WEBIT_SKIP_TESTS=1 → 略過測試關卡（你自己確認過才該用；會少一道守門）"
  _DONE_TESTS="測試關卡已略過（WEBIT_SKIP_TESTS=1，這次沒跑）"
elif [ -d "$APP/wheels" ]; then
  # 原本寫「此包在出包前已跑過全套」—— 那是推課不是事実：make_install_pack.py 並不跑 pytest。
  # 測試跑過沒跑過是出包那台的事，這裡沒證據，所以不替它背書。
  echo "  離線包情境（偵測到 wheels/）→ 略過：離線機沒測試環境"
  _DONE_TESTS="測試關卡已略過（離線包，這次沒跑）"
  echo "    ⚠ 這一關這次沒守到。全套測試要在出包那台自己跑過（pytest tests），"
  echo "      本脚本無法從這裡確認它跑過了。"
elif [ ! -d "$_REPO_ROOT/tests" ]; then
  echo "  找不到 $_REPO_ROOT/tests → 略過（這裡不是完整 repo，可能是只帶 APP 的精簡佈署）"
  _DONE_TESTS="測試關卡已略過（不是完整 repo，這次沒跑）"
elif "$VENV/bin/python" -c "import pytest" >/dev/null 2>&1; then
  # Q97：固定語系。221 的 shell 若是中文語系，find -ls 的月份會印成「11月」，測試與腳本會誤判。
  export LC_ALL=C LANG=C
  # 平行跑測試（2026-09-17）：實測全套 10 分 21 秒 → 3 分 42 秒。
  # 沒裝 pytest-xdist 就自動補裝一次；裝不起來（離線機）就照舊序列跑——
  # **絕不能因為裝不到而讓部署失敗**，快只是加分，能部署才是底線。
  PAR=""
  if "$VENV/bin/python" -c "import xdist" >/dev/null 2>&1; then
    PAR="-n auto"
  elif "$VENV/bin/pip" install -q pytest-xdist >/dev/null 2>&1        && "$VENV/bin/python" -c "import xdist" >/dev/null 2>&1; then
    PAR="-n auto"
    echo "  （已補裝 pytest-xdist，測試改平行跑）"
  else
    echo "  （沒有 pytest-xdist，測試序列跑，會比較久）"
  fi
  # 同一份程式只跑一次全套（2026-10-19，使用者：「小更新都要30分」）：
  # PC 跑過全套會留一張「通過證明」（.project/pass_stamp.py run --push），檔名＝內容鍵
  # （HEAD 的 APP/ tests/ .project/ 三個 tree hash 算出來的，改一個字就對不上）。
  # 這台核對內容鍵＋工作區乾淨＋failed=0＋同 Python 主版本，全部成立才沿用；
  # **PC 沒實際跑過的（Windows 上 skip 的 Linux 專屬測試等）在這台補跑**，全過才放行。
  # 對不上任何一項 → 照舊跑全套。紅線不變：沒過全套的碼進不了正式機，只是不重跑第二次。
  # 強制在這台重跑全套：WEBIT_FORCE_TESTS=1（或 REQUIRE_TESTS=1）。
  # 測試暫存不要越堆越多（W-U160-A）：只留「失敗的」測試的暫存。
  # 起因：2026-12-21 內部測試機全套 pytest 把暫存塞滿磁碟（pytest 預設每個測試的 tmp_path 都留到整個 session 結束，
  # 全套約 9GB），中途 No space left on device。tmp_path_retention_policy 是 pytest 7.3 起才有，版本不夠就不加
  # （不加＝行為跟以前一樣，不會讓部署失敗）。取捨：通過的測試暫存當場刪掉，之後看不到；失敗的照舊保留（最近 1 次 session）供查現場。
  # 跟 xdist 相容：每個 worker 在自己的測試結束時刪自己通過的暫存。
  PYTMP=""
  if _space_retention_ok "$VENV/bin/python"; then
    PYTMP="-o tmp_path_retention_policy=failed -o tmp_path_retention_count=1"
  else
    echo "  （pytest 版本低於 7.3 或查不到，不支援限制暫存保留；測試暫存會照舊累積，注意磁碟）"
  fi
  _STAMP_PY="$_REPO_ROOT/.project/pass_stamp.py"
  _STAMP_DIR="$DATA/test_pass"
  _REMAIN="$(mktemp)"
  _stamp_ok=1
  if [ -f "$_STAMP_PY" ] && [ -d "$_STAMP_DIR" ]; then
    ( cd "$_REPO_ROOT" && GIT_OPTIONAL_LOCKS=0 "$VENV/bin/python" "$_STAMP_PY" check --repo "$_REPO_ROOT"         --dir "$_STAMP_DIR" --remainder "$_REMAIN" ) && _stamp_ok=0 || _stamp_ok=$?
  else
    echo "  沒有全套通過證明（$_STAMP_DIR 不存在）→ 這台跑全套"
  fi
  if [ "$_stamp_ok" = "0" ]; then
    if [ -s "$_REMAIN" ]; then
      echo "  補跑 PC 沒跑到的 $(wc -l < "$_REMAIN") 條${PAR:+（平行）}..."
      if ( cd "$_REPO_ROOT" && "$VENV/bin/python" -m pytest -q -p no:cacheprovider $PAR $PYTMP "@$_REMAIN" ); then
        echo "  ✓ 全套測試通過（PC 全套＋這台補跑）"
      else
        rm -f "$_REMAIN"
        echo "!! 這台補跑的測試沒過——中止部署，不把未通過測試的碼放上正式機。"
        echo "   要先修測試；確定要略過（緊急）：WEBIT_SKIP_TESTS=1 bash $(basename "${BASH_SOURCE[0]}")"
        exit 1
      fi
    else
      echo "  ✓ 全套測試通過（PC 全套已涵蓋這台收得到的每一條）"
    fi
  else
    # 動手前用「確定要跑全套」再查一次空間（保險：早期檢查已用同一份判斷算過；走到這裡表示情況變了）。
    # 這時 [1/7]、[2/7] 已經做完，所以訊息不能再說「什麼都沒改」；前端建置的需求一起算進去。
    _sc_b=0
    if _frontend_build_needed; then _sc_b="$WEBIT_MIN_FREE_MB_BUILD"; fi
    if ! _space_check "$(_space_full_mb)" "$_sc_b" "跑全套測試前" mid "[1/7] 資料夾已建立、[2/7] 後端 venv 與相依套件已安裝" "" "[3/7] 資料庫初始化與遷移、前端建置、systemd 服務與重啟（資料庫、服務、前端都還沒動）"; then
      rm -f "$_REMAIN"
      exit 1
    fi
    echo "  跑全套 pytest（$_REPO_ROOT/tests）${PAR:+，平行}..."
    if ( cd "$_REPO_ROOT" && "$VENV/bin/python" -m pytest -q $PAR $PYTMP tests ); then
      echo "  ✓ 全套測試通過"
    else
      rm -f "$_REMAIN"
      echo "!! 測試沒過——中止部署，不把未通過測試的碼放上正式機。"
      echo "   要先修測試；確定要略過（緊急）：WEBIT_SKIP_TESTS=1 bash $(basename "${BASH_SOURCE[0]}")"
      exit 1
    fi
  fi
  rm -f "$_REMAIN"
  _DONE_TESTS="測試已通過"
  # 證明檔只留最新 30 張（一張約 300KB；舊的對不上任何現行內容，留著沒用）
  ls -1t "$_STAMP_DIR"/*.json 2>/dev/null | tail -n +31 | xargs -r rm -f || true
else
  echo "!! venv 沒有 pytest，跑不了部署前測試關卡。"
  echo "   家裡 221 應該要能跑，補裝： $VENV/bin/python -m pip install pytest"
  echo "   確定要略過（離線／緊急）：WEBIT_SKIP_TESTS=1 bash $(basename "${BASH_SOURCE[0]}")"
  exit 1
fi

echo "===== [2d/7] 數字核對關卡（用真實資料重驗每頁數字；方案 A 的機制保證）====="
# 2026-09-17 使用者問「你怎麼保證每次邏輯都對？以後改會不會再犯？」——答案就是這一關：
# 每次部署都拿**這台的真實 asset.db** 跑 verify_numbers.py（獨立重算＋加總=下鑽＋子集≤母體
# ＋去重口徑一致等不變式）。任何一次改動弄錯了被覆蓋到的數字，這裡會 ❌ 並**中止部署**，
# 錯的數字上不了線。不靠 AI、不靠人眼看。新增有數字的頁面就要補 verify_numbers 不變式。
# 例外：「掃描空殼自動併回」那段模擬只印 ⚠️ 不擋（2026-10-18；它驗的是「假如現在併」，
# 模擬沒過時 [3a2] 本來就拒寫正式庫——一個功能不能卡住不相干的上線，同 [3a] 的 M3 教訓）。
if [ "${WEBIT_SKIP_TESTS:-0}" = "1" ]; then
  echo "  ⚠️ WEBIT_SKIP_TESTS=1 → 略過數字核對關卡"
  _DONE_VERIFY="數字核對已略過（WEBIT_SKIP_TESTS=1，這次沒跑）"
elif [ ! -f "$DATA/asset.db" ]; then
  echo "  尚無 $DATA/asset.db（全新安裝）→ 略過：沒有資料可核對，等有資料後每次部署會驗"
  _DONE_VERIFY="數字核對已略過（全新安裝，沒有 asset.db）"
elif [ ! -f "$APP/backend/verify_numbers.py" ]; then
  echo "  找不到 verify_numbers.py → 略過（精簡佈署）"
  _DONE_VERIFY="數字核對已略過（沒有 verify_numbers.py）"
else
  # 2026-11-03：在正式庫上直接跑，連續三次在讀取中途 Bus error（SIGBUS，core dump）——服務同時在用同一個
  # WAL 檔，正式庫在讀的過程中被動到；同一份資料的「複本」跑 534 項全過、不當。所以改成：先用 SQLite 線上
  # 備份（唯讀開正式庫）做一份一致的複本，核對只讀複本，跑完刪掉。也順便讓核對的懶建表不寫進正式庫。
  # ⚠ 例外：verify_numbers 不是完全唯讀——它呼叫 inventory_flow.list_tasks，盤點比對規則版本過期時會
  # 寫回 inv_task 的 diff_count／diff_done（等同使用者開盤點頁 GET 時的重算）。這裡跑在複本上所以不影響正式庫；
  # 下面 [3/7] 生命週期遷移後那次是直接對正式庫跑，會發生這個寫回（內容跟頁面 GET 會寫的一樣）。
  # 做不出複本（磁碟滿等）就中止部署：不退回正式庫（核對會懶建表，不能寫進正式庫）。
  VERIFY_DB="$DATA/.verify_snapshot.db"
  _vdb_clean() { rm -f "$VERIFY_DB" "$VERIFY_DB-wal" "$VERIFY_DB-shm" "$VERIFY_DB-journal"; }
  trap _vdb_clean EXIT INT TERM          # 中途被中斷也不留快照；這一段結束時就解除，不影響後面步驟
  _vdb_clean
  if ! "$VENV/bin/python" -c "import sqlite3,sys; s=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro', uri=True); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" "$DATA/asset.db" "$VERIFY_DB"; then
    _vdb_clean; trap - EXIT INT TERM
    echo "!! 做不出正式庫的核對複本（磁碟空間？權限？）——中止部署。確定要略過（緊急）：WEBIT_SKIP_TESTS=1 bash $(basename "${BASH_SOURCE[0]}")"
    exit 1
  fi
  # 2026-11-16 正式機首次重裝踩到：正式庫是舊版結構（欄位要等服務啟動時 init_db 才補），核對卻在服務啟動前跑，
  # 新碼讀舊結構就 no such column（例：pending_status）→ 誤判「數字對不上」而中止。解法：先在**複本**上做一次
  # 啟動時的遷移（init_db），核對的才是「新碼＋新結構」。只動複本，正式庫不碰。
  if ! (cd "$APP/backend" && ASSET_DB_PATH="$VERIFY_DB" "$VENV/bin/python" -c "import db; db.init_db()" >/tmp/webit3_verify_migrate.log 2>&1); then
    echo "  ⚠ 複本上的結構遷移失敗（看 /tmp/webit3_verify_migrate.log），核對可能因此失敗"
  fi
  echo "  用正式庫的一致複本跑數字核對（$VERIFY_DB）..."
  if ASSET_DB_PATH="$VERIFY_DB" "$VENV/bin/python" "$APP/backend/verify_numbers.py"; then
    _vdb_clean; trap - EXIT INT TERM
    echo "  ✓ 數字核對全過"
    _DONE_VERIFY="數字核對已通過"
  else
    _vdb_clean; trap - EXIT INT TERM
    echo "!! 數字核對有對不上的（上面標 ❌）——中止部署，不把會顯示錯數字的碼放上正式機。"
    echo "   要先修到全過；確定要略過（緊急）：WEBIT_SKIP_TESTS=1 bash $(basename "${BASH_SOURCE[0]}")"
    exit 1
  fi
fi

echo "===== [3/7] 初始化 DB（冪等，schema 用 CREATE IF NOT EXISTS）====="
ASSET_DB_PATH="$DATA/asset.db" "$VENV/bin/python" "$APP/backend/db.py"
# 生命週期一次性遷移（v1.472.0：資產狀態只有 CIA 可寫）跑在上面這步。它有動到資料時，[2d] 驗的是
# 遷移前的資料——這裡用遷移後的資料再核對一次（審查 #6），有 ❌ 中止；還原：python lifecycle.py revert
if [ -f "$APP/backend/lifecycle.py" ] && [ -f "$APP/backend/verify_numbers.py" ]    && ASSET_DB_PATH="$DATA/asset.db" "$VENV/bin/python" "$APP/backend/lifecycle.py" changed-today; then
  echo "  生命週期遷移今天動到資料 → 用遷移後的資料重跑數字核對..."
  # 這次直接對正式庫跑：verify_numbers 可能經 list_tasks 寫回 inv_task 的 diff_count／diff_done（規則版本過期時，等同頁面 GET），見 [2d/7] 註解
  # 2.066.3 起 check_v2_sections 也在這次裡：抽 4 台逐段讀主機履歷（跟使用者開主機履歷同一支讀取，可能懶建表），同樣是頁面 GET 會做的事
  set +e
  ASSET_DB_PATH="$DATA/asset.db" "$VENV/bin/python" "$APP/backend/verify_numbers.py" >/tmp/webit3_lcverify.log 2>&1
  _lc_rc=$?
  set -e
  grep '❌' /tmp/webit3_lcverify.log | head -20 || true
  tail -2 /tmp/webit3_lcverify.log || true
  if [ "$_lc_rc" != "0" ]; then
    echo "!! 遷移後數字核對有 ❌——中止部署。還原遷移：ASSET_DB_PATH=$DATA/asset.db $VENV/bin/python $APP/backend/lifecycle.py revert"
    exit 1
  fi
fi

echo "===== [3a/7] 台數口徑判定＋切換後數字核對（Q79；WEBIT_SKIP_TESTS 也不略過）====="
# [2d] 的數字核對跑在判定之前，驗不到「切換之後」的數字（2026-10-17 審查 #1）。
# 這一步：在副本上判一次＋切換前後各跑一次 verify_numbers，過了才切正式庫（machine_identity.decide_and_verify）。
if [ -f "$APP/backend/machine_identity.py" ]; then
  # rc=3＝試切後數字核對沒過：**沒有切換**、正式庫沒動，維持舊規則——只警告、部署照常繼續
  # （不然每次部署都卡在這裡，連不相干的修正都上不了線；審查 M3）。其他非 0＝這一步本身壞了，中止。
  set +e
  echo "  … 台數口徑判定：第一次會在資料庫副本上核對兩輪，可能要數分鐘到十幾分鐘；已判過會直接略過。請勿中斷。"
  ASSET_DB_PATH="$DATA/asset.db" "$VENV/bin/python" -u "$APP/backend/machine_identity.py" decide-verify
  _mk_rc=$?
  set -e
  if [ "$_mk_rc" = "3" ]; then
    echo "  ⚠️ 台數口徑沒有切換（試切後數字核對沒過，維持舊規則）——部署繼續。原因看上面與 /machine-key。"
    echo "     要永久停在舊規則：系統設定 machine_key_mode=legacy"
  elif [ "$_mk_rc" != "0" ]; then
    echo "!! 台數口徑判定這一步本身出錯（rc=$_mk_rc）——中止部署。看上面的錯誤訊息。"
    exit 1
  fi
fi

echo "===== [3a2/7] 掃描空殼自動併回（決策 DYN2；冪等，已併過的不會再出現）====="
# 證據確定是同一台的 DYN- 空殼（主機名＋IP 相同、CIA 非退役、MAC／序號不衝突、候選全屬同一台）併回 CIA 正本。
# 先在記憶體副本上模擬＋核對（帳外筆數差＝併回筆數、在管台數不變、沒有退役被併），過了才寫正式庫；
# 每筆留快照、3-13 併回紀錄可逐筆還原。跑在 [3a] 台數口徑判定之後（同一台的判定要用定案的口徑）。
# rc=3＝副本核對沒過、正式庫沒動 → 只警告、部署照常；其他非 0＝這一步本身壞了，也只警告（不擋上線）。
if [ -f "$DATA/asset.db" ] && [ -f "$APP/backend/dyn_shell.py" ]; then
  set +e
  ASSET_DB_PATH="$DATA/asset.db" "$VENV/bin/python" -u "$APP/backend/dyn_shell.py" auto-merge
  _dyn_rc=$?
  set -e
  if [ "$_dyn_rc" = "3" ]; then
    echo "  ⚠️ 掃描空殼自動併回：副本核對沒過，正式庫沒動（原因如上）——部署繼續，空殼留在 3-13 由人工處理。"
  elif [ "$_dyn_rc" != "0" ]; then
    echo "  ⚠️ 掃描空殼自動併回這一步出錯（rc=$_dyn_rc）——正式庫維持原狀，部署繼續。"
  fi
fi

echo "===== [3a3/7] 機櫃名稱遷移（2.043.15／.16；冪等，只改確定的：存成畫面櫃名的舊紀錄改存系統櫃名）====="
# 位置更正／預留／重疊決定若存成 Excel 櫃名（A1）就會跟實體櫃（1-1）失聯。只改「確定是畫面櫃名、CIA 沒有同名櫃、
# 只有一個系統櫃名對到」的；認不出原本是哪一櫃的列「待確認」不改。有東西要改才先備份，備份失敗不改；建表＋改資料
# 同一個交易，出錯整個退回。每筆留 rack_name_migration_log。另補記舊對照的生效時間（只寫系統設定）。
# 結束碼：0 資料沒改／5 改了（重跑數字核對，沒過就中止並講怎麼退回）／1 備份失敗、資料沒改／4 出錯、已整個退回。
if [ -f "$DATA/asset.db" ] && [ -f "$APP/backend/rack_name_migrate.py" ]; then
  set +e
  ASSET_DB_PATH="$DATA/asset.db" "$VENV/bin/python" -u "$APP/backend/rack_name_migrate.py" apply
  _rnm_rc=$?
  set -e
  case "$_rnm_rc" in
    0) ;;
    5)
      if [ -f "$APP/backend/verify_numbers.py" ] && [ "${WEBIT_SKIP_TESTS:-0}" != "1" ]; then
        echo "  機櫃名稱遷移改了資料 → 用遷移後的資料（一致複本）重跑數字核對..."
        RNM_DB="$DATA/.verify_rnm.db"
        rm -f "$RNM_DB" "$RNM_DB-wal" "$RNM_DB-shm"
        set +e
        "$VENV/bin/python" -c "import sqlite3,sys; s=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro', uri=True); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" "$DATA/asset.db" "$RNM_DB" \
          && ASSET_DB_PATH="$RNM_DB" "$VENV/bin/python" "$APP/backend/verify_numbers.py" >/tmp/webit3_rnmverify.log 2>&1
        _rv_rc=$?
        set -e
        rm -f "$RNM_DB" "$RNM_DB-wal" "$RNM_DB-shm"
        grep '❌' /tmp/webit3_rnmverify.log | head -20 || true
        tail -2 /tmp/webit3_rnmverify.log || true
        if [ "$_rv_rc" != "0" ]; then
          echo "!! 機櫃名稱遷移後數字核對沒過——中止部署。正式庫的櫃名已改（改之前有備份，見上面）。"
          echo "   退回遷移：ASSET_DB_PATH=$DATA/asset.db $VENV/bin/python $APP/backend/rack_name_migrate.py revert"
          exit 1
        fi
        echo "  ✓ 遷移後數字核對全過"
      fi
      ;;
    1) echo "  ⚠️ 機櫃名稱遷移：改之前的備份失敗，資料沒有改（可能已補記對照生效時間，只寫系統設定）——部署繼續。" ;;
    4) echo "  ⚠️ 機櫃名稱遷移：改的時候出錯，已整個退回，資料與 log 表都沒動——部署繼續。" ;;
    *) echo "  ⚠️ 機櫃名稱遷移這一步本身出錯（rc=$_rnm_rc，原因如上）——資料有沒有動要看上面的訊息；部署繼續。" ;;
  esac
fi

echo "===== [3b/7] 收集金鑰（冪等：已存在就不動）====="
# 2026-08-16 公司主機發現：**整個專案從來沒有任何地方會產生這把金鑰**。
# 221 上那把是當初手動建的，所以家裡一直看不出問題；公司主機一按「一鍵納管」
# 就死在「讀不到收集端公鑰」。而且當時的錯誤訊息還寫著「deploy.sh 會建立」——
# 那句話是錯的，等於叫人去跑一個不會解決問題的指令。現在讓它變成真的。
#
# 私鑰永遠只留在收集器這台；公鑰才是要佈到各目標主機 authorized_keys 的東西。
COLLECTOR_KEY="$(dirname "$DATA")/.collector_key"
if [ ! -f "$COLLECTOR_KEY" ]; then
  ssh-keygen -t ed25519 -N '' -C "webit3 collector" -f "$COLLECTOR_KEY" >/dev/null
  echo "  已產生收集金鑰：$COLLECTOR_KEY"
  _DONE_KEY="[3b/7] 收集金鑰原本沒有、已新建（$COLLECTOR_KEY）"
else
  echo "  收集金鑰已存在，不動它（重新產生會讓所有已納管主機當場失聯）"
  _DONE_KEY="[3b/7] 收集金鑰已存在、沒動"
fi
chown "$SVC_USER":"$SVC_USER" "$COLLECTOR_KEY" "$COLLECTOR_KEY.pub" 2>/dev/null || true
chmod 600 "$COLLECTOR_KEY"; chmod 644 "$COLLECTOR_KEY.pub"

echo "===== [4/7] 前端 build（Node20）====="
cd "$APP/frontend"
# 離線包情境：帶了預先 build 好的 .output 但沒有 node_modules —— 直接沿用，不 build。
# 敢這樣做的兩個理由：
#   1. Nuxt3 的 .output 是自包含的，執行只需要 node，不需要**開發用的**
#      frontend/node_modules。
#      ⚠️ 「自包含」指的是 .output **自己帶著** server/node_modules（vue-bundle-renderer、
#      @vue、devalue…）。那一份是產物的一部分、不是開發雜物，打包時整個都要帶走；
#      少了就是 ERR_MODULE_NOT_FOUND、前端整個起不來（2026-10-12 正式機實際炸過：
#      離線安裝包的複製規則把它一起濾掉了）。
#   2. apiBase 走 runtimeConfig.public，執行時由 NUXT_PUBLIC_API_BASE 覆蓋（見下面的
#      systemd unit），所以「換一台機器、換一個 IP」不需要重新 build。
# 221 就地開發時 node_modules 與 .output 都在，會走 else 正常 build，行為不變。
if _frontend_is_prebuilt; then
  # ★ 要沿用這份 .output 之前先驗它完不完整 —— 不驗就沿用，等於「不知道」當「沒問題」。
  #   2026-10-12 正式機實況：這裡印「且無 node_modules → 沿用（離線模式）」，
  #   安裝全綠通過，然後前端 500（ERR_MODULE_NOT_FOUND: vue-bundle-renderer）。
  #   原本那句訊息還把「無 node_modules」講得像離線模式的正常狀態 —— 它指的是
  #   **開發用的** frontend/node_modules 不在（那是正常的），但同一句話讀起來像是
  #   「.output 裡面也沒有 node_modules 而且沒關係」（那是包壞了）。措辭一併改掉。
  #
  #   .output/server/node_modules 是 Nuxt 產物的一部分，不是可選的：少了就起不來。
  #   所以缺了一律**中止安裝**，不要用一份跑不起來的前端繼續裝下去 —— 繼續裝的下場是
  #   後面每一關都綠、最後印「安裝完成 ✅」，人卻打不開畫面。
  _FE_NM=".output/server/node_modules"
  _fe_bad=""
  if [ ! -d "$_FE_NM" ]; then
    _fe_bad="整個 frontend/$_FE_NM 目錄不存在"
  elif [ -z "$(ls -A "$_FE_NM" 2>/dev/null)" ]; then
    _fe_bad="frontend/$_FE_NM 存在但是空的"
  elif [ ! -d "$_FE_NM/vue-bundle-renderer" ]; then
    _fe_bad="frontend/$_FE_NM 裡找不到 vue-bundle-renderer（SSR 必要，缺它就是 ERR_MODULE_NOT_FOUND）"
  fi
  if [ -n "$_fe_bad" ]; then
    echo "!! 前端 .output 不完整 —— $_fe_bad"
    echo "!!"
    echo "!! 這不是「離線模式的正常狀態」，是**這份安裝包壞了**。"
    echo "!! .output/server/node_modules/ 是 Nuxt3 build 產物自帶的相依（vue-bundle-renderer、"
    echo "!! @vue、devalue…），執行期一定要在。少了它前端會起來但每個請求都 500："
    echo "!!     ERR_MODULE_NOT_FOUND: Cannot find package 'vue-bundle-renderer'"
    echo "!! 中止安裝，不拿一份跑不起來的前端繼續裝（硬裝下去會全程綠燈、最後打不開畫面）。"
    echo "!!"
    echo "!! 怎麼辦："
    echo "!!   1. 回出包那台重出 app 包： py -3 .project/make_install_pack.py dist --app-only"
    echo "!!      （出包時的 .output 完整性閘門會擋住這種包，所以重出的那份不會再缺）"
    echo "!!   2. 重傳 app 包、重跑 install.sh"
    echo "!!   3. 若是手動部署：在有 node 的機器 npm run build，把整個 .output 原封不動帶過來"
    echo "!!      （複製時不要用「排除 node_modules」這種規則，它會連這一份一起濾掉）"
    exit 1
  fi
  echo "  ✓ 預先 build 的 .output 完整（$_FE_NM 共 $(find "$_FE_NM" -type f 2>/dev/null | wc -l) 個檔，含 vue-bundle-renderer）"
  echo "    → 沿用產物，不需要 npm install/build"
  echo "    （沒有**開發用的** frontend/node_modules 是離線包的正常狀態，不影響執行）"
else
  # npm ci，不是 npm install（2026-10-17）：install 會依「這台的 npm 版本」改寫
  # package-lock.json（221 的 npm 10.8.2 會刪掉新版 npm 寫的 libc 欄位，每次 114 行），
  # 部署完 repo 就髒了，/api/version 一直回 dirty:true，真正的改動被它蓋掉看不出來。
  # ci 嚴格照 lock 裝、從不寫回 lock；lock 跟 package.json 對不上時直接失敗（那是該修的錯，不該默默改）。
  #
  # 前端沒改就不重 build（2026-10-19）：npm ci＋build 每次約 50 秒，小改動多半只動後端。
  # 「沒改」的判準是 git 依內容算的 frontend/ tree hash（含 package-lock.json），
  # 加上 node 版本與 API_BASE，跟上次成功 build 時記下的完全相同，而且 frontend/ 沒有
  # 未提交改動、.output 完整（含 vue-bundle-renderer）。任一不符 → 照舊 npm ci＋build。
  # 強制重 build：WEBIT_FORCE_BUILD=1。
  # 判斷邏輯在 _frontend_build_needed（開始前空間檢查也用同一份；會設好 _FE_STAMP／_FE_TREE／_FE_WANT／_FE_DIRTY）
  if ! _frontend_build_needed; then
    echo "  前端內容跟上次 build 的一樣（frontend tree ${_FE_TREE:0:12}）→ 沿用現有 .output，不重 build"
    echo "  （強制重 build：WEBIT_FORCE_BUILD=1）"
  else
    # 動手前用「確定要重建」再查一次空間（早期檢查只能估前端會不會重建）
    # 這時資料庫已初始化／遷移完（[3/7]～[3a3/7]），所以訊息不能再說「什麼都沒改」。
    if ! _space_check 0 "$WEBIT_MIN_FREE_MB_BUILD" "前端重建前" mid "${_DONE_TESTS}；${_DONE_VERIFY}；[3/7] 資料庫已初始化並遷移（含台數口徑、掃描空殼併回、機櫃名稱遷移，有動到的已寫進 $DATA/asset.db）；${_DONE_KEY}" "⚠ 資料庫已是新版結構、服務仍是舊版在跑——請儘快清出空間後重跑，完成換版；不要長期停在這個狀態。" "前端重建、systemd 服務與重啟（服務還沒重啟、前端還沒重建）"; then
      exit 1
    fi
    rm -f "$_FE_STAMP"
    npm ci --no-audit --no-fund
    # 2026-12-04（2.079.0 部署）：前端頁數變多後，Node 預設約 2GB 堆積在 221 build 到一半記憶體不足 core dump（Aborted）。
    # 預設給 3GB（221 總共 8GB、跑 7 個服務，build 當下實測可用約 5GB）；外部已設 NODE_OPTIONS 就照外部的，不覆蓋。
    # 記憶體真的不夠的機器：外部帶 NODE_OPTIONS=--max-old-space-size=<MB> 調小或調大。
    export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=3072}"
    NUXT_PUBLIC_API_BASE="$API_BASE" npm run build
    # 只有 build 成功（set -e 沒中止）才記；工作區有改動時不記，下次一定重 build
    if [ -n "$_FE_TREE" ] && [ -z "$_FE_DIRTY" ]; then
      echo "$_FE_WANT" > "$_FE_STAMP"
    fi
  fi
fi

echo "===== [4.5/7] stamp 版本建置資訊（/api/version 用，讓畫面看得出換版成功）====="
# git_commit 優先自己從 repo 取——221 現在是 git clone（原本的註解假設「無 git repo」
# 已經不成立）。取不到才退回外部帶進來的 GIT_COMMIT（離線包/公司主機那種情境）。
#
# 2026-08-25 踩到：這一步漏掉的後果是 /api/version 回報一個**過期的 commit**，
# 而畫面上它看起來跟版號一樣確定。當時 221 顯示 `1d8464f`、實際 HEAD 是 `a6d7467`，
# 差 74 個 commit——拿它去比對排查會整個查錯方向。
# 字面值 "n/a" 要跟「沒設」一樣處理：setup.sh 取不到 commit 時會 export GIT_COMMIT=n/a，
# 原本的 `[ -z ... ]` 判不到它（非空字串），於是就算這台有 git 也不會去問 repo。
if { [ -z "${GIT_COMMIT:-}" ] || [ "${GIT_COMMIT:-}" = "n/a" ]; } \
   && git -C "$APP" rev-parse --short HEAD >/dev/null 2>&1; then
  GIT_COMMIT="$(git -C "$APP" rev-parse --short HEAD)"
fi
printf '{"git_commit":"%s","built_at":"%s"}\n' "${GIT_COMMIT:-n/a}" "$(date '+%Y-%m-%d %H:%M')" \
  > "$APP/backend/build_info.json"
if [ -z "${GIT_COMMIT:-}" ] || [ "${GIT_COMMIT:-}" = "n/a" ]; then
  # 寫了一個 n/a 進去就要講出來：下游 [7.6] 會因此「驗不了」，而不是「通過」。
  echo "  ⚠ stamp: n/a —— 這次標不出是哪一份 commit"
  echo "     離線包的 commit 應該由出包時寫進 app 包根目錄的 PACK_COMMIT，setup.sh 讀它當 GIT_COMMIT。"
  echo "     兩邊都沒給值才會變 n/a → [7.6/7] 這一關這次驗不了（不是通過）。"
else
  echo "  stamp: ${GIT_COMMIT}"
fi

echo "===== [5/7] systemd services + timers ====="
# 台數口徑的環境變數回退（WEBIT3_MACHINE_KEY=legacy）是人手動加進 unit 的——重寫 unit 時帶過去，
# 不然部署一次就被洗掉（審查 #9）。主要的回退方式是 app_settings（machine_identity.py rollback）。
_NL=$'\n'
MK_ENV_LINE="$(grep -h '^Environment=WEBIT3_MACHINE_KEY=' /etc/systemd/system/webit3-api.service 2>/dev/null | head -1 || true)"  # 沒有這行時 grep 回 1：set -euo pipefail 下不加 || true 會讓整支腳本在這裡靜默結束（2026-10-17 221 實際踩到）
# HTTPS 模式才追加的環境行（預設關時 unit 與舊版完全一致，不多空行）
if [ "$WEBIT_HTTPS" = "1" ]; then
  _NL=$'\n'
  MK_ENV_LINE="${MK_ENV_LINE:+${MK_ENV_LINE}${_NL}}${COLLECTOR_URL_LINE}${_NL}${COOKIE_SECURE_LINE}"
fi
cat > /etc/systemd/system/webit3-api.service <<UNIT
[Unit]
Description=資產盤點模組 後端 API (FastAPI/uvicorn)
After=network.target

[Service]
Type=simple
User=${SVC_USER}
Group=${SVC_USER}
WorkingDirectory=${APP}/backend
Environment=ASSET_DB_PATH=${DATA}/asset.db
Environment=ASSET_API_CORS_ORIGINS=${WEB_ORIGIN}
Environment=ASSET_SCHEDULER=1
# 收集器自己的位址。納管腳本會把它寫進目標主機 authorized_keys 的 from=（來源限制），
# 也是 Push Agent 回報的目的地——**一定要是這台的真實位址**。
# 沒設過的後果（2026-08-16 在公司主機發現）：程式退回原始碼裡的預設值，而 patch 走
# 去識別化管道送出去時那個預設值被換成佔位字串，於是 from="YOUR_SERVER_IP" 被寫進
# 目標主機，sshd 永遠比對不到 → 金鑰被拒 → 腳本印「完成」、畫面顯示已納管，
# 但收集永遠連不進去。最難查的那種安靜故障，所以這裡明確帶進 unit。
Environment=ASSET_COLLECTOR_IP=${API_HOST}
${MK_ENV_LINE}
ExecStart=${VENV}/bin/uvicorn api:app --host ${BIND_HOST} --port ${API_PORT}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/webit3-web.service <<UNIT
[Unit]
Description=資產盤點模組 前端 (Nuxt3 node server)
After=network.target webit3-api.service

[Service]
Type=simple
User=${SVC_USER}
Group=${SVC_USER}
WorkingDirectory=${APP}/frontend
Environment=HOST=${BIND_HOST}
Environment=PORT=${WEB_PORT}
Environment=NUXT_PUBLIC_API_BASE=${API_BASE}${NODE_CA_LINE:+${_NL}${NODE_CA_LINE}}
ExecStart=${NODE_BIN:-/usr/bin/node} ${APP}/frontend/.output/server/index.mjs
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

# S12：每日備份（保留份數在系統設定，預設 3 份；邏輯在 backup.py）
# 先記下「寫 unit 之前」timer 的狀態（審查 H1）：寫完 unit 後新裝的機器也會回 disabled，
# 拿那個值判斷會把新裝／重裝當成「有人手動關掉」，每日備份永遠不開。原本沒有 unit 檔＝新裝。
if [ -f /etc/systemd/system/webit3-backup.timer ]; then
  _BK_STATE="$(systemctl is-enabled webit3-backup.timer 2>/dev/null || true)"
else
  _BK_STATE="not-found"
fi
cat > /etc/systemd/system/webit3-backup.service <<UNIT
[Unit]
Description=資產盤點模組 每日備份 (保留份數見系統設定)

[Service]
Type=oneshot
User=${SVC_USER}
Group=${SVC_USER}
WorkingDirectory=${APP}/backend
Environment=ASSET_DB_PATH=${DATA}/asset.db
ExecStart=${VENV}/bin/python ${APP}/backend/backup.py
UNIT

cat > /etc/systemd/system/webit3-backup.timer <<UNIT
[Unit]
Description=每日觸發資產盤點備份

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT

# S12：掃描紀錄清除（保留90天，邏輯在 cleanup.py）
cat > /etc/systemd/system/webit3-cleanup.service <<UNIT
[Unit]
Description=資產盤點模組 掃描紀錄清除 (D7 保留90天)

[Service]
Type=oneshot
User=${SVC_USER}
Group=${SVC_USER}
WorkingDirectory=${APP}/backend
Environment=ASSET_DB_PATH=${DATA}/asset.db
ExecStart=${VENV}/bin/python ${APP}/backend/cleanup.py
UNIT

cat > /etc/systemd/system/webit3-cleanup.timer <<UNIT
[Unit]
Description=每日觸發掃描紀錄清除

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT

# 註：真實網段掃描的排程改由「App 內建排程器」處理（ASSET_SCHEDULER=1，讀 app_settings，
# UI 可改頻率/時間、可暫停），不再用 systemd timer——才能讓使用者在畫面上調、不用碰主機。

echo "===== [6/7] 權限（服務以 ${SVC_USER} 執行）+ 防火牆 ====="
chown -R "${SVC_USER}:${SVC_USER}" /opt/webit3
# 安裝工作區（install.sh 搬進來的包與備份）一律回 root：服務帳號不可改 root 之後要執行／還原的檔（2026-11-16 審查）
[ -d /opt/webit3/install ] && chown -R root:root /opt/webit3/install && chmod 700 /opt/webit3/install

# ---------------------------------------------------------------
# 原則（比這一段的實作更重要）：
#   **安裝腳本的核心任務是把系統裝起來。**
#   周邊的環境調整（防火牆、SELinux、時區…）失敗時一律「警告並繼續」，
#   不要因為裝不了周邊就讓核心任務失敗 —— 那會逼人為了過關去關掉安全機制，更糟。
#   會讓系統「裝不起來或裝壞」的才中止：校驗不符、解壓失敗、service 起不來。
#
# 所以這一段全程用 `|| true` 包著，而且不吃 set -e：
#   · firewalld 沒跑、沒有 firewall-cmd、開埠被拒 → 警告 + 可直接貼的補救指令，繼續裝
#   · 開成功 → **回查 --list-ports 的實際值再印**，不印「已開」這種宣告
#
# 分工（寫清楚，不然收集不到時人會查錯邊）：
#   · 主機層（入站 3000／8000）＝這裡處理
#   · 網段層（出站 22／5985／掃描埠）＝由使用者另向網路單位申請，不在本腳本範圍
# ---------------------------------------------------------------
# 這兩個變數留給 [7/7] 之後的總結用，讓防火牆狀態有一行明確結論，
# 不要藏在中間一大串輸出裡（2026-10-06 使用者要求）。
FW_STATUS="未開"
FW_HINT="之後若需要開埠，執行：
    sudo firewall-cmd --permanent --add-port=${WEB_PORT}/tcp
    sudo firewall-cmd --permanent --add-port=${API_PORT}/tcp
    sudo firewall-cmd --reload"

if ! command -v firewall-cmd >/dev/null 2>&1; then
  FW_STATUS="未開（這台沒有 firewall-cmd）"
  echo "[警告] 未能自動開埠（找不到 firewall-cmd）。安裝繼續，服務照樣會起來。"
  echo "       若這台用的是別的防火牆（nftables／iptables／外部設備），請自行放行"
  echo "       入站 ${WEB_PORT}/tcp 與 ${API_PORT}/tcp。"
elif ! systemctl is-active --quiet firewalld; then
  FW_STATUS="未開（firewalld 未啟用）"
  echo "[警告] 未能自動開埠（firewalld 未啟用）。安裝繼續，服務照樣會起來。"
  echo "       firewalld 沒在跑，通常代表這台不靠它控管入站 —— 但**不要以為埠已經開好了**。"
  echo "       $FW_HINT"
else
  # 指令的離開碼刻意不看 —— 下面一律以回查結果為準。
  if [ "$WEBIT_HTTPS" = "1" ]; then
    # HTTPS 模式：只對外開 443；3000／8000 只聽本機，順手把舊的開放關掉。
    firewall-cmd --permanent --add-port=443/tcp >/dev/null 2>&1 || true
    firewall-cmd --permanent --remove-port=${API_PORT}/tcp >/dev/null 2>&1 || true
    firewall-cmd --permanent --remove-port=${WEB_PORT}/tcp >/dev/null 2>&1 || true
    firewall-cmd --reload >/dev/null 2>&1 || true
    _fw_ports="$(firewall-cmd --list-ports 2>/dev/null || true)"
    _miss=""
    case " $_fw_ports " in *" 443/tcp "*) : ;; *) _miss=" 443/tcp" ;; esac
    if [ -z "$_miss" ]; then
      FW_STATUS="已開 443/tcp（3000／8000 只聽本機）"
      echo "firewalld: active；已開放埠: $_fw_ports"
    else
      FW_STATUS="未開（回查不到:$_miss）"
      echo "[警告] 未能確認 443 開埠成功。回查 firewall-cmd --list-ports： ${_fw_ports:-（空）}"
      echo "       手動：sudo firewall-cmd --permanent --add-port=443/tcp && sudo firewall-cmd --reload"
    fi
  else
    firewall-cmd --permanent --add-port=${API_PORT}/tcp >/dev/null 2>&1 || true
    firewall-cmd --permanent --add-port=${WEB_PORT}/tcp >/dev/null 2>&1 || true
    firewall-cmd --reload >/dev/null 2>&1 || true
    # ★ 不信「指令沒報錯」就等於開好了 —— 回查實際生效的清單。
    #   原本的寫法是下完指令就印「已開」，firewall-cmd 失敗也照印，等於騙人。
    _fw_ports="$(firewall-cmd --list-ports 2>/dev/null || true)"
    _miss=""
    case " $_fw_ports " in *" ${API_PORT}/tcp "*) : ;; *) _miss="$_miss ${API_PORT}/tcp" ;; esac
    case " $_fw_ports " in *" ${WEB_PORT}/tcp "*) : ;; *) _miss="$_miss ${WEB_PORT}/tcp" ;; esac
    if [ -z "$_miss" ]; then
      FW_STATUS="已開 ${WEB_PORT}/tcp ${API_PORT}/tcp"
      echo "firewalld: active"
      echo "已開放埠: $_fw_ports   （firewall-cmd --list-ports 回查的實際值）"
    else
      FW_STATUS="未開（回查不到:$_miss）"
      echo "[警告] 未能確認開埠成功。安裝繼續，服務照樣會起來。"
      echo "       回查 firewall-cmd --list-ports 得到： ${_fw_ports:-（空）}"
      echo "       缺少：$_miss"
      echo "       $FW_HINT"
      echo "       若這台的防火牆由集中政策（zone／rich rule／外部設備）控管，請走那個管道申請。"
    fi
  fi
fi
export FW_STATUS

# ---- HTTPS 模式：nginx 443 反向代理（3000／8000 只聽本機）----
# 失敗就中止：443 起不來，使用者根本連不進來，不能假裝裝好了。
if [ "$WEBIT_HTTPS" = "1" ]; then
  echo "===== [6.5/7] nginx 443 反向代理 ====="
  if ! command -v nginx >/dev/null 2>&1; then
    dnf -y install nginx || { echo "!! nginx 裝不起來（離線／repo 不通？）。請先 dnf install nginx 後重跑"; exit 1; }
  fi
  mkdir -p "$TLS_DIR"; chmod 755 "$TLS_DIR"
  if [ ! -s "$TLS_DIR/server.crt" ] || [ ! -s "$TLS_DIR/server.key" ]; then
    # 自簽憑證（先能用；日後換公司憑證只要換這兩個檔再 systemctl reload nginx）
    if printf '%s' "$API_HOST" | grep -Eq '^[0-9.]+$'; then _san="IP:${API_HOST}"; else _san="DNS:${API_HOST}"; fi
    openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=${API_HOST}"       -addext "subjectAltName=${_san}" -keyout "$TLS_DIR/server.key" -out "$TLS_DIR/server.crt" >/dev/null 2>&1       || { echo "!! 產生自簽憑證失敗（openssl）"; exit 1; }
    echo "  已產生自簽憑證（$TLS_DIR，825 天）；瀏覽器會提示不信任，換公司憑證後消失"
  fi
  # 私鑰只給 root（nginx master 以 root 讀）；crt 要讓 node（服務帳號）讀得到。每次部署都重設，因為上面 chown -R 會改 owner
  chown root:root "$TLS_DIR/server.key" "$TLS_DIR/server.crt"; chmod 600 "$TLS_DIR/server.key"; chmod 644 "$TLS_DIR/server.crt"
  cat > /etc/nginx/conf.d/webit3.conf <<NGINX
server_tokens off;
server {
    listen 80 default_server;
    return 444;
}
server {
    listen 443 ssl;
    server_name _;
    ssl_certificate     ${TLS_DIR}/server.crt;
    ssl_certificate_key ${TLS_DIR}/server.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 200m;
    location /api/ {
        proxy_pass http://127.0.0.1:${API_PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For \$remote_addr;
        proxy_read_timeout 600s;
    }
    location / {
        proxy_pass http://127.0.0.1:${WEB_PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For \$remote_addr;
    }
}
NGINX
  # SELinux enforcing 時 nginx 要被允許連本機後端（disabled 時略過）
  if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null)" = "Enforcing" ]; then
    setsebool -P httpd_can_network_connect 1 2>/dev/null || echo "[警告] setsebool httpd_can_network_connect 失敗"
  fi
  nginx -t || { echo "!! nginx 設定檢查不過"; exit 1; }
  systemctl enable nginx >/dev/null 2>&1 || true
  systemctl restart nginx || { echo "!! nginx 起不來"; journalctl -u nginx -n 20 --no-pager; exit 1; }
fi

echo "===== [7/7] 啟用並重啟 ====="
systemctl daemon-reload
# ⚠️ 這裡一定要 restart，不能只用 `enable --now`：
# `--now` 只在服務「沒在跑」時才啟動，對已經在跑的服務不做任何事。
# 換版時服務本來就是 active，於是新程式碼根本沒被載入——但 /api/version 是每次請求
# 即時讀 version.json/build_info.json，畫面上版號照樣跳到新版，看起來像部署成功。
# （2026-07-18 實際踩到：版號顯示 0.6.0，實際跑的還是 0.4.1 的程式，
#   新端點 404、未登入仍可讀資料，靠 systemctl show ActiveEnterTimestamp 才抓到。）
systemctl enable webit3-api.service webit3-web.service
systemctl restart webit3-api.service webit3-web.service
# 每日備份 timer：不可把使用者手動關掉的重新打開（公司測試機 2.07x）。
# 依系統設定「每日自動備份」（app_settings.backup_timer_enabled）決定；沒設過且 timer 現在是 disabled
# ＝有人手動關的 → 視為關閉並寫回 0。判斷在 retention.py（以服務帳號跑，不讓 root 在 data/ 產生檔案）；
# 判斷程式本身失敗時只看現況：disabled 就維持 disabled。
# _BK_STATE 在寫 unit 檔之前就記好了（見 S12 那段）
_BK_DECISION="$(sudo -u "${SVC_USER}" ASSET_DB_PATH="${DATA}/asset.db" "$VENV/bin/python" "$APP/backend/retention.py" timer-decision "$_BK_STATE" 2>/dev/null | tail -1)"
case "$_BK_DECISION" in
  enable|disable) ;;
  *) if [ "$_BK_STATE" = "disabled" ]; then _BK_DECISION=disable; else _BK_DECISION=enable; fi ;;
esac
if [ "$_BK_DECISION" = "enable" ]; then
  systemctl enable --now webit3-backup.timer
else
  systemctl disable --now webit3-backup.timer >/dev/null 2>&1 || true
  echo "  - 每日自動備份：系統設定為關閉，webit3-backup.timer 維持停用（要開：⚙ 系統設定 → 備份與還原）"
fi
systemctl enable --now webit3-cleanup.timer

echo "===== [7.5/7] 換版驗證（版號會騙人，這裡驗「跑的是不是新碼」）====="
sleep 4
for svc in webit3-api webit3-web; do
  if ! systemctl is-active --quiet "$svc"; then
    echo "!! $svc 沒起來"
    systemctl status "$svc" --no-pager -l | tail -20
    # systemctl status 只給退出碼，真正的錯誤（Python traceback、Permission denied、
    # Address already in use）都在 journal 裡。不印出來的話，log 貼回來也查不出原因。
    echo "--- journalctl（真正的錯誤通常在這裡） ---"
    journalctl -u "$svc" -n 40 --no-pager 2>/dev/null | tail -30 || echo "（取不到 journal）"
    echo "--- 以服務帳號實際載入一次，看是不是 import 失敗 ---"
    sudo -u "${SVC_USER}" ASSET_DB_PATH="${DATA}/asset.db" \
      "$VENV/bin/python" -c "import sys; sys.path.insert(0,'${APP}/backend'); import api" 2>&1 | tail -15 || true
    echo "--- SELinux 模式（enforcing 時常是元凶） ---"
    getenforce 2>/dev/null || echo "（無 SELinux）"
    exit 1
  fi
  echo "$svc: active（啟動於 $(systemctl show "$svc" -p ActiveEnterTimestamp --value)）"
done

# 上面那圈只證明「服務起得來」，**不等於「跑的是新碼」**——標題寫「驗跑的是不是新碼」
# 但實際上沒有驗，這一段補上真正的比對（2026-08-25 發現這個落差）。
#
# 三個值必須一致：repo 的 HEAD、stamp 檔記的、以及 API 實際回報的。
# 任兩個不一致就代表有一步沒生效：
#   HEAD ≠ stamp   → [4.5] 沒跑到（就是 2026-08-20~21 那十幾次手動部署的情況）
#   stamp ≠ API    → 服務沒真的重啟，還是舊的行程在跑（2026-07-18 踩過）
echo "===== [7.6/7] 驗證跑的確實是這份 commit ====="
_head="$(git -C "$APP" rev-parse --short HEAD 2>/dev/null || echo n/a)"
_stamp="$(sed -n 's/.*"git_commit"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' \
          "$APP/backend/build_info.json" 2>/dev/null || echo n/a)"
# 2.060.x：服務剛重啟時 uvicorn 還在載入（221 實測 2.060.3／.5 兩次都「取不到 API」，幾秒後就有），
# 最多等 60 秒（每 2 秒問一次）才判定取不到；取到就立刻往下。仍取不到＝照舊三態的「驗不了」，不放水。
# （set -euo pipefail 下 curl 失敗會讓指派失敗而整支結束，所以每次都 `|| true`；用真的 60 秒期限，不是次數×逾時。）
_api=""
_deadline=$(( $(date +%s) + 60 ))
while :; do
  _api="$(curl -s --max-time 3 "${LOCAL_API}/api/version" 2>/dev/null \
          | sed -n 's/.*"git_commit"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' || true)"
  [ -n "$_api" ] && break
  [ "$(date +%s)" -ge "$_deadline" ] && break
  sleep 2
done
[ -n "$_api" ] || _api="n/a"
echo "  repo HEAD = ${_head}"
echo "  stamp     = ${_stamp}"
echo "  API 回報   = ${_api}"
# ★ 三態，不是兩態（2026-10-12 修）。
#   原本的寫法是 `[ "$_head" != "n/a" ] && { 比對 }`：repo HEAD 取不到就整段跳過，
#   直接印「✓ 一致」。正式機 17:35 那次就是三個值**全部是 n/a**，它照樣印「✓ 一致」，
#   於是「版號會騙人、這裡驗真的」這一關自己變成整個流程裡最會騙人的一關 ——
#   任何裝壞的情況都能一路綠燈走到「安裝完成 ✅」。
#
#   這跟專案既有的戒律是同一條：`Error` 不准併進 `Compliant`、`changed` 的 NULL
#   不准塌成 0、空白要分得出是哪一種空白。**「不知道」不等於「沒問題」。**
#
#   三態：
#     · 三個值都取到且相同          → ✓ 一致
#     · 取到的值之間有不同          → ✗ 不一致，中止（這是真的壞了）
#     · 有值取不到（n/a）           → ⚠ 驗不了，明講「無法確認跑的是不是新碼」，不中止
#   「驗不了」刻意不中止：離線安裝沒有 git，repo HEAD 本來就取不到，不該因此擋掉安裝。
#   但它**絕對不能印「一致」** —— 驗不了就是驗不了，要讓人知道這一關這次沒有保護到他。
_known=""; _n_known=0; _na_which=""
for _pair in "HEAD:$_head" "stamp:$_stamp" "API:$_api"; do
  _k="${_pair%%:*}"; _v="${_pair#*:}"
  case "$_v" in
    ""|n/a|N/A|null) _na_which="$_na_which $_k" ;;
    *) _n_known=$((_n_known + 1)); _known="$_known $_v" ;;
  esac
done
# 取到的那幾個先彼此比對：就算只有兩個有值，兩個不同一樣是確定壞了，不用等第三個。
_mismatch=0; _first=""
for _v in $_known; do
  [ -z "$_first" ] && _first="$_v"
  [ "$_v" = "$_first" ] || _mismatch=1
done
if [ "$_mismatch" = 1 ]; then
  VERIFY_STATUS="✗ 不一致（$_known）"
  echo "  ✗ 不一致——畫面上的版本資訊會騙人，請查上面哪一步沒生效"
  echo "     HEAD ≠ stamp → [4.5] 沒跑到；stamp ≠ API → 服務沒真的重啟，還是舊行程在跑"
  exit 1
elif [ "$_n_known" -lt 3 ]; then
  VERIFY_STATUS="⚠ 驗不了（取不到:$_na_which）"
  echo "  ⚠ 驗不了——**無法確認跑的是不是新碼**（取不到的值：$_na_which）"
  echo "     這一關不是通過，是沒驗到。取到的那幾個彼此一致，但那證明不了什麼。"
  # 每一個取不到的值只印它自己的後果與查法，不要把三段全印——印不相關的那幾段
  # 本身就是一種誤導（讀的人会以為 HEAD 也沒取到）。
  case " $_na_which " in *" HEAD "*)
    echo "     · repo HEAD 取不到：離線安裝沒有 git repo，**這是預期的**。"
    echo "       但那代表「這一關在離線情境下驗不了」，不是「驗過了而且通過」。" ;;
  esac
  case " $_na_which " in *" stamp "*)
    echo "     · stamp 取不到：**這是問題**。stamp 由 [4.5] 自己寫，離線安裝也該有值。"
    echo "       查：出包時有沒把 commit 寫進 app 包根目錄的 PACK_COMMIT，"
    echo "           以及 setup.sh 步驟 6 有沒把 GIT_COMMIT 帶進 deploy.sh。" ;;
  esac
  case " $_na_which " in *" API "*)
    echo "     · API 回報取不到：**這是問題**。API 讀的是同一份 build_info.json。"
    echo "       查： curl -s ${API_BASE}/api/version   （不通？沒 git_commit 欄？讀不到檔？）" ;;
  esac
  echo "     安裝不因此中止（這一關只是驗收，不是安裝步驟），但換版之後請自己確認跑的是新碼。"
else
  VERIFY_STATUS="✓ 一致（$_head）"
  echo "  ✓ 一致"
fi

# [7.7] 每一頁真的打得開嗎（2026-09-20 教訓）：
# 那天 /reports/scan-gaps 的樣板把第二個 <tr> 寫在 v-for 外面 —— pytest 1748 全綠、
# nuxt build 也綠、API 也對，使用者打開卻是整頁空白。Vue 樣板是執行期才解析的，
# 只有真的去打那一頁才知道。tests/smoke_pages.py 本來就為此而生，但沒人叫它。
echo "===== [7.7/7] 逐頁冒煙（SSR 打得開嗎）====="
_tok=""
[ -f /opt/webit3/.verify_token ] && _tok="$(cat /opt/webit3/.verify_token)"
# 這支在 repo 根目錄的 tests/ 底下（APP=<repo>/APP/asset-module）
_SMOKE="$(cd "$APP/../.." 2>/dev/null && pwd)/tests/smoke_pages.py"
if [ -n "$_tok" ] && [ -f "$_SMOKE" ]; then
  # --api：拿來現查一筆資產序號，巡資產詳細頁的分頁（/assets/{serial}?tab=schedule）
  if "$VENV/bin/python" "$_SMOKE" --base "$LOCAL_WEB" --api "$LOCAL_API" --token "$_tok"; then
    SMOKE_STATUS="✓ 每一頁都打得開"
    echo "  ✓ 每一頁都打得開"
  else
    echo "!! 有頁面打不開（見上面清單）——這種錯測試抓不到，只有打頁面才知道"
    exit 1
  fi
else
  # 跳過也要有狀態：原本只印一行「（跳過…）」就過去，而整份安裝最後照樣印
  # 「安裝完成 ✅」—— 讀的人分不出「每頁都驗過」跟「一頁都沒驗」。同一條戒律。
  _sk=""
  [ -n "$_tok" ] || _sk="沒有 verify token"
  [ -f "$_SMOKE" ] || _sk="${_sk:+$_sk，}找不到 $_SMOKE"
  SMOKE_STATUS="⚠ 沒驗到（${_sk}）"
  echo "  $SMOKE_STATUS —— 頁面打不打得開這次沒有驗，不代表都正常"
fi

# [7.8] 端到端驗收（決策 ACCEPT-E2E1，2026-10-18 使用者方向）：
# 使用者在公司機重新納管後，資產頁 OS 重建「尚未收集」。之前的「驗證」是直接呼叫內部函式，
# 沒走瀏覽器那條路——驗了等於沒驗。這一關只打瀏覽器會打的 HTTP 端點：重新納管收集器自己
# （OnboardModal「本機執行」＋「驗證」，不需要密碼）→ 等納管後六樣 → 用資產頁分頁讀的端點
# 確認 OS 重建／組態檢核是**這次之後**寫進去的。六樣任一樣沒收到（且不是正當略過）→ 中止部署。
#   · WEBIT_E2E_ACCEPT=manual：patch.sh／setup.sh 用（公司機不保證收集器自己已納管）→ 印手動三步驟
#   · WEBIT_SKIP_E2E=1：緊急略過（大聲警告；這次部署沒有證明納管後資料進得來）
echo "===== [7.8/7] 端到端驗收（重新納管收集器自己 → 六樣 → 資產頁分頁；ACCEPT-E2E1）====="
_E2E_PY="$APP/deploy_e2e_accept.py"
_e2e_manual() {
  echo "  請在畫面上手動驗收（三步，約 3 分鐘）："
  echo "   1. 2-1 已納管主機 → 挑一台 Linux 按「↻ 重新納管」→ 完成（帳密或本機執行＋驗證都可以）"
  echo "   2. 打開那台的資產頁，等上方那一列六樣跑完（收集中… → ✓／✕／略過）"
  echo "   3. 點「OS 重建」與「組態檢核」分頁：最後收集時間要是剛剛；空的話分頁裡會寫原因——把那句貼回來"
}
if [ "${WEBIT_SKIP_E2E:-}" = "1" ]; then
  E2E_STATUS="⚠ 已略過（WEBIT_SKIP_E2E=1）"
  echo "  !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  echo "  !! WEBIT_SKIP_E2E=1：端到端驗收**略過**——這次部署沒有證明「重新納管後"
  echo "  !! OS 重建／組態檢核進得來」。請自己照下面三步驗一次。"
  echo "  !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  _e2e_manual
elif [ "${WEBIT_E2E_ACCEPT:-auto}" = "manual" ]; then
  E2E_STATUS="⚠ 未自動驗（patch／安裝：請照三步手動驗收）"
  echo "  這台不保證有自己納管自己，端到端改手動驗收。"
  _e2e_manual
elif [ ! -f "$_E2E_PY" ]; then
  E2E_STATUS="✗ 找不到 $_E2E_PY"
  echo "  ✗ 找不到 $_E2E_PY——這一關不能「沒驗到就當通過」，中止"
  exit 1
fi
# 沒改到納管／收集那條路就不重新納管（2026-10-19，使用者：「小更新都要30分」）。
# 比對對象是「上一次端到端驗收**通過**的 commit」（$DATA/e2e_last_pass），不是上一次部署的——
# 上次部署若卡在這一關，下一次一定重驗，不會被一個不相干的小改動帶過去。
# 判定為相關的：納管／收集／帳號遷移／組態檢核／OS 重建／SSH／WinRM 的程式與腳本、
# 資料庫結構（db.py／schema.sql）、api.py、相依、這支腳本與驗收腳本本身、資產頁前端。
# 沒有紀錄、紀錄的 commit 找不到、工作區有改動 → 一律跑。強制跑：WEBIT_FORCE_E2E=1。
_E2E_MARK="$DATA/e2e_last_pass"
_E2E_RE='(onboard|collect|agent|bootstrap|config_audit|host_spec|rebuild|ssh|winrm|manage_state|machine_scope)[^/]*$|/agent_scripts/|backend/(db\.py|schema\.sql|api\.py|requirements\.txt)$|asset-module/(deploy\.sh|deploy_e2e_accept\.py)$|frontend/pages/assets/'
_E2E_NEED=1; _E2E_WHY=""
if [ "${WEBIT_SKIP_E2E:-}" != "1" ] && [ "${WEBIT_E2E_ACCEPT:-auto}" != "manual" ] \
   && [ "${WEBIT_FORCE_E2E:-0}" != "1" ] && [ -f "$_E2E_MARK" ]; then
  _e2e_prev="$(head -1 "$_E2E_MARK" 2>/dev/null | tr -d '[:space:]')"
  if [ -n "$_e2e_prev" ] && git -C "$APP" cat-file -e "${_e2e_prev}^{commit}" 2>/dev/null \
     && [ -z "$(git -C "$APP" status --porcelain --untracked-files=no -- . 2>/dev/null || echo '?')" ]; then
    _e2e_hits="$(git -C "$APP" diff --name-only "$_e2e_prev" HEAD -- . 2>/dev/null | grep -E "$_E2E_RE" || true)"
    if [ -z "$_e2e_hits" ]; then
      _E2E_NEED=0
      _E2E_WHY="上次端到端通過的 ${_e2e_prev:0:8} 之後沒改到納管／收集相關程式"
    else
      _E2E_WHY="改到納管／收集相關：$(echo "$_e2e_hits" | head -3 | tr '\n' ' ')"
    fi
  fi
fi
if [ "${WEBIT_SKIP_E2E:-}" = "1" ] || [ "${WEBIT_E2E_ACCEPT:-auto}" = "manual" ]; then
  :
elif [ "$_E2E_NEED" = "0" ]; then
  # 輕量冒煙：納管入口端點打得通（唯讀；不重新納管、不動任何主機）
  _e2e_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 \
               ${_tok:+-H "Cookie: session_token=${_tok}"} \
               "${LOCAL_API}/api/onboard/script?platform=linux" 2>/dev/null || echo 000)"
  if [ "$_e2e_code" = "200" ]; then
    E2E_STATUS="✓ 輕量（${_E2E_WHY}；納管入口 /api/onboard/script 200）"
    echo "  $E2E_STATUS"
    echo "  （要重新納管完整驗一次：WEBIT_FORCE_E2E=1）"
  else
    echo "!! 輕量冒煙：納管入口 /api/onboard/script 回 ${_e2e_code}（不是 200）——中止，不算部署成功"
    echo "   完整驗一次：WEBIT_FORCE_E2E=1 bash deploy.sh"
    exit 1
  fi
else
  [ -n "$_E2E_WHY" ] && echo "  要重新納管完整驗：$_E2E_WHY"
  _E2E_DIR="$DATA/e2e_evidence/$(date +%Y%m%d_%H%M%S)"
  if "$VENV/bin/python" "$_E2E_PY" --api "$LOCAL_API" --web "$LOCAL_WEB" --ip "$API_HOST" \
       --mode script --token "${_tok:-}" --evidence "$_E2E_DIR" --wait "${WEBIT_E2E_WAIT:-600}"; then
    E2E_STATUS="✓ 重新納管後六樣都進來、資產頁分頁讀得到（證據 $_E2E_DIR）"
    echo "  $E2E_STATUS"
    git -C "$APP" rev-parse HEAD > "$_E2E_MARK" 2>/dev/null || rm -f "$_E2E_MARK"
  else
    echo "!! 端到端驗收不通過（證據 $_E2E_DIR）——重新納管後資產頁的資料進不來，不算部署成功"
    echo "   緊急要先上線：WEBIT_SKIP_E2E=1 bash deploy.sh（會大聲警告，事後一定要補驗）"
    exit 1
  fi
fi
chown -R "${SVC_USER}:${SVC_USER}" "$DATA/e2e_evidence" 2>/dev/null || true

echo
echo "部署完成。前端： ${WEB_ORIGIN}   後端： ${API_BASE}"
# 驗收狀態攤在結尾：這兩關可能是「通過」、也可能是「沒驗到」，兩者差很多，
# 不能都藏在中間一大串輸出裡讓人以為整份綠燈就是都驗過了。
echo "換版驗證: ${VERIFY_STATUS:-⚠ 未執行}"
echo "逐頁冒煙: ${SMOKE_STATUS:-⚠ 未執行}"
echo "端到端　: ${E2E_STATUS:-⚠ 未執行}"
[ -n "${SPACE_STATUS:-}" ] && echo "空間檢查: ${SPACE_STATUS}"
# 留一份給 setup.sh 的結尾橫幅：deploy.sh 是子行程，變數帶不回去，但那張
# 「安裝完成 ✅」的橫幅不能在「其實沒驗到」的時候看起來像全部驗過了。
{
  echo "VERIFY_STATUS=${VERIFY_STATUS:-⚠ 未執行}"
  echo "SMOKE_STATUS=${SMOKE_STATUS:-⚠ 未執行}"
  echo "E2E_STATUS=${E2E_STATUS:-⚠ 未執行}"
  echo "FW_STATUS=${FW_STATUS:-未知}"
} > "$DATA/.deploy_verify" 2>/dev/null || true
# 防火牆狀態給一行明確結論（成功是回查到的實際值，失敗要看得見）。
echo "防火牆: ${FW_STATUS:-未知}$( [ "${FW_STATUS:-}" = "已開 ${WEB_PORT}/tcp ${API_PORT}/tcp" ] || echo " — 見上方 [警告] 的補救指令" )"
echo "　　　　（入站由本腳本處理；出站 22／${_WINRM_PORT:-5985}／掃描埠屬網段層級，須另向網路單位申請）"

# 這句原本是**無條件印**的，於是每次部署都喊「尚未建立管理員帳號」——
# 而 221 上的 admin 2026-07-29 就建好了，使用者一直用它在匯資料。
# 2026-08-26 使用者問「你是指 root 嗎」才發現這是假警報，而且它連問了兩天。
#
# 假警報比沒有警報更糟：喊久了真的沒帳號時也不會有人當一回事。
# 改成真的去查 users 表，沒有才印。
_admin_n="$("$VENV/bin/python" - "$DATA/asset.db" <<'PY' 2>/dev/null || echo -1
import sqlite3, sys
try:
    print(sqlite3.connect(sys.argv[1]).execute("SELECT COUNT(*) FROM users").fetchone()[0])
except Exception:
    print(-1)
PY
)"
if [ "$_admin_n" = "0" ]; then
  echo "⚠️ 尚未建立管理員帳號，請手動執行（互動輸入密碼）："
  echo "    cd ${APP}/backend && ASSET_DB_PATH=${DATA}/asset.db ${VENV}/bin/python seed_admin.py admin"
elif [ "$_admin_n" = "-1" ]; then
  echo "（查不到 users 表，無法判斷有沒有管理員帳號——不臆測，請自行確認）"
else
  echo "登入帳號：已有 ${_admin_n} 個"
fi
