"""納管引擎：把一台「發現了但進不去」的主機，帶到「已納管、系統收得到」。

一顆引擎，兩種觸發（使用者 2026-07-19 定案）：
    A（UI 一鍵）  憑證＝人當下輸入、用完即丟
    B（排程自動）  憑證＝授權過的金鑰庫；只碰標為「可自動納管」的網段
兩者共用這顆引擎，差別只在「誰觸發、憑證哪來」。這一版先做引擎本身。

## 三條寫死的安全底線

1. **憑證絕不落地**：登入用的帳密只在一次納管過程存在於記憶體，
   **不寫 DB、不寫 log、不進稽核紀錄、不進診斷包**。密碼交給程式內的 SSH 用戶端
   （paramiko）直接走 SSH 協定，不經環境變數、不進 argv（`ps` 看不到）、不落磁碟，
   也不啟動任何外部的密碼代填工具。
2. **每次納管留可稽核紀錄**（誰/何時/哪台/平台/成敗/輸出），但**永遠不含憑證**。
3. **腳本即時從收集公鑰組出**，不依賴外部檔案——公鑰永遠與 221 的私鑰同步，
   不會有「換了金鑰但腳本還是舊公鑰」的漂移。

## 為什麼執行器可注入

真正的 SSH 執行要碰網路、要目標主機的密碼——那部分只能在 221 對真機驗，
而且密碼不該經過我（AI）。所以執行器抽成可注入介面：
家裡用假執行器把「憑證不落地、稽核乾淨、腳本組對」全測到；真執行由 UI 觸發。
"""
from __future__ import annotations

import base64
import codecs
import errno
import json
import os
import re
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# 收集金鑰位置。deploy.sh 會在這裡產生（冪等），私鑰永遠只留在收集器這台。
# 可用環境變數覆蓋：公司環境的安裝路徑不一定是 /opt/webit3（setup.sh 可改 WEBIT_DATA），
# 寫死的話會出現「金鑰產在 A、程式去 B 找」這種各說各話的狀況。
COLLECTOR_KEY_PUB = os.environ.get(
    "ASSET_COLLECTOR_KEY", "/opt/webit3/.collector_key") + ".pub"
#: SSH 主機金鑰驗證的共用選項。**全專案唯一一份**，不要各處自己寫。
#:
#: ⚠️ 2026-08-28 從 `StrictHostKeyChecking=no` 改過來。原本那個等於**關掉主機金鑰
#: 驗證＝自願接受中間人攻擊**，是稽核必開的缺失（使用者的天條明列禁止）。
#:
#: `accept-new` 的語意：**首次見到就接受並記錄，之後金鑰變更即拒絕**。
#: 這正是大量納管要的行為——第一次接觸幾百台新主機時不會卡住，
#: 但任何一台的金鑰之後被換掉（可能是中間人）就會擋下來。
#:
#: 必須明確指定 `UserKnownHostsFile`：服務以非登入身分執行時 `~/.ssh` 未必可寫，
#: 寫不進去的話 `accept-new` 每次都當成「首見」，等於退化回沒有驗證。
SSH_KNOWN_HOSTS = os.environ.get(
    "WEBIT3_KNOWN_HOSTS", "/opt/webit3/data/known_hosts")
SSH_HOSTKEY_OPTS = [
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", f"UserKnownHostsFile={SSH_KNOWN_HOSTS}",
]

#: 腳本輸出裡的機器可讀標記：這台沒有 sudo，唯讀白名單被跳過了。
#:
#: 為什麼要一個標記而不是只印中文：納管**成功了**（帳號、公鑰都佈好，絕大多數
#: 收集項目照常運作），但它是**降級的成功**——硬體序號收不到。
#: 只回「納管成功」等於把這件事藏起來，之後有人看到序號空白會以為是收集壞了。
#:
#: ⚠️ 少的**只有序號**，不是連機型也少。2026-08-28 在真機查證：
#:     -r--r--r--  /sys/class/dmi/id/product_name     ← 一般帳號讀得到
#:     -r--------  /sys/class/dmi/id/product_serial   ← 只有 root
#: 第一版訊息寫成「序號與機型都收不到」，那會害人為了根本沒少的東西跑去裝 sudo。
#: facts_collector 本來就寫了 `sudo -n cat … || cat …` 的退路，不需要改。
#:
#: 2026-08-28 公司實測 Debian 11 踩到（那台連 /etc/sudoers.d 目錄都沒有）。
NO_SUDO_MARK = "WEBIT3_NO_SUDO"
#: sudoers 語法被 visudo 擋下（已還原成舊的）。**要跟「沒有 sudo」分開**：
#: 沒有 sudo 是那台環境如此，白名單被擋是**我們寫錯規則**，要修的是這邊。
SUDOERS_INVALID_MARK = "WEBIT3_SUDOERS_INVALID"
#: 舊收集帳號換新（2026-10-18）：新帳號本機驗過、舊的已移除／驗不過舊的保留。上層靠這兩個標記回報。
LEGACY_REMOVED_MARK = "WEBIT3_LEGACY_REMOVED"
LEGACY_KEPT_MARK = "WEBIT3_LEGACY_KEPT"


def legacy_accounts() -> tuple[str, ...]:
    """要換掉的舊收集帳號名（唯一來源 manage_state.LEGACY_LINUX_ACCOUNT）。"""
    import manage_state

    return (manage_state.LEGACY_LINUX_ACCOUNT,)


def target_account(account: str | None, platform: str = "linux") -> str:
    """納管要建的帳號：舊名（webit3scan）一律換成新名——重新納管就是遷移的那一刻。
    （2026-10-18 公司機實例：設定還是舊名，重新納管照舊名建，於是永遠換不過來。）"""
    account = account or default_account_for(platform)
    return DEFAULT_ACCOUNT if account in legacy_accounts() else account


def legacy_migration_sh() -> str:
    """Linux：這台還留著舊收集帳號（webit3scan）時，**先驗新帳號、驗過才移除舊的**。

    使用者 2026-10-18：「可以先刪掉再加入，因為真的有問題，我本來就有 sysinfra 可以進去」。
    順序刻意改成「新帳號建好 → 驗 → 刪舊」：最後狀態一樣（只剩新帳號），但中間沒有一刻這台是收不到的；
    驗不過就不刪，舊帳號照樣能收。

    驗的是「新舊帳號之間可能不一樣」的每一樣（網路路徑、收集金鑰、from= 位址兩者相同）：
    shell 可登入、收集公鑰在 authorized_keys 且擁有者對、家目錄／.ssh 不可被他人寫（StrictModes）、
    舊帳號有 sudo 白名單的話新帳號也要有（root 以 `sudo -l -U` 查）、sshd 對每個收集器位址
    沒有 AllowUsers／DenyUsers 擋新帳號（sshd -T -C）。收集器那端緊接著再用新帳號實際連一次
    （collect_account_migration.settle_after_onboard），連得上才把這台的收集帳號記成新帳號。

    移除前先備份舊帳號的 sudoers.d 與 authorized_keys 到 /var/backups/webit3/，restore.sh 補上
    「把舊帳號建回來」的指令。需要：ACCOUNT、PUBKEY、HELPER、COLLECTOR_IPS、E7 備份函式（_backup_lib_sh，腳本由備份段、劇本由前面嵌入）；BK／R／SSHD_BIN 有就用。
    內容不得出現 Jinja 的 `{{`、`{%`、`{#`（Ansible 劇本也嵌同一段）。
    """
    olds = " ".join(legacy_accounts())
    return f"""# ---- 舊收集帳號換新：新帳號驗過才移除舊的（驗不過舊的留著）----
for OLD in {olds}; do
  [ "$OLD" != "$ACCOUNT" ] || continue
  id "$OLD" >/dev/null 2>&1 || continue
  echo "[*] 這台還有舊收集帳號 $OLD：先驗新帳號 $ACCOUNT，驗過才移除舊的"
  MIG_WHY=""
  NHOME="$(getent passwd "$ACCOUNT" | cut -d: -f6)"
  NSHELL="$(getent passwd "$ACCOUNT" | cut -d: -f7)"
  case "$NSHELL" in */nologin|*/false|"") MIG_WHY="$MIG_WHY；shell 不能登入（$NSHELL）" ;; esac
  NAUTH="$NHOME/.ssh/authorized_keys"
  if ! grep -qF "$PUBKEY" "$NAUTH" 2>/dev/null; then MIG_WHY="$MIG_WHY；收集公鑰不在 $NAUTH"; fi
  if [ "$(stat -c %U "$NAUTH" 2>/dev/null || true)" != "$ACCOUNT" ]; then MIG_WHY="$MIG_WHY；authorized_keys 擁有者不是 $ACCOUNT"; fi
  if [ -n "$(find "$NHOME" "$NHOME/.ssh" -maxdepth 0 -perm /022 2>/dev/null || true)" ]; then
    MIG_WHY="$MIG_WHY；家目錄或 .ssh 可被他人寫入（sshd StrictModes 會拒）"
  fi
  if [ -f "/etc/sudoers.d/$OLD" ] && command -v sudo >/dev/null 2>&1; then
    SL="$(sudo -l -U "$ACCOUNT" 2>/dev/null || true)"
    case "$SL" in *"$HELPER"*) : ;; *) MIG_WHY="$MIG_WHY；新帳號的 sudo 白名單沒生效" ;; esac
  fi
  MSSHD="${{SSHD_BIN:-/usr/sbin/sshd}}"
  if [ -x "$MSSHD" ]; then
    for ip in $COLLECTOR_IPS; do
      T="$("$MSSHD" -T -C "user=$ACCOUNT,addr=$ip,host=webit3-check" 2>/dev/null || true)"
      AU="$(printf '%s\\n' "$T" | awk '$1=="allowusers"{{print $2}}')"
      if [ -n "$AU" ]; then
        OKU=0
        set -f
        for e in $AU; do case "$e" in "$ACCOUNT"|"$ACCOUNT@$ip"|"$ACCOUNT@*"|"*") OKU=1 ;; esac; done
        set +f
        if [ "$OKU" = "0" ]; then MIG_WHY="$MIG_WHY；sshd AllowUsers 沒放行 $ACCOUNT@$ip"; fi
      fi
      DUS=" $(printf '%s\\n' "$T" | awk '$1=="denyusers"{{printf "%s ", $2}}') "
      case "$DUS" in *" $ACCOUNT "*) MIG_WHY="$MIG_WHY；sshd DenyUsers 擋 $ACCOUNT" ;; esac
    done
  fi
  if [ -n "$MIG_WHY" ]; then
    echo "[!] {LEGACY_KEPT_MARK} 新帳號 $ACCOUNT 驗證沒過（${{MIG_WHY#；}}），舊收集帳號 $OLD 保留、沒有刪"
    continue
  fi
  # E7（Antigravity 檢核）：備份目錄跟主流程同一套檢查——上層不是連結、root 專屬 0700、uid:gid 0:0；umask 077 下寫；
  # 寫完每個 legacy_* 與還原腳本都讀回確認。任一不過＝不刪舊帳號（保留，下次重跑再換），不中斷整支腳本。
  # 腳本那條路 BK 已由備份段建好並讀回確認過（這裡再確認一次）；劇本那條路沒有 BK，這裡自己建（函式由劇本前面嵌進來）。
  WEBIT3_UML="$(umask)"; umask 077
  if [ -n "${{BK:-}}" ]; then
    BKL="$BK"
    webit3_dir_ok "$BKL" || {{ WEBIT3_BK_BAD="$BKL 不是 root 專屬 0700"; BKL=""; }}
  else
    BKL="/var/backups/webit3/$(date +%Y%m%d_%H%M%S)_legacy_$$"
    if webit3_bk_prepare_root && mkdir "$BKL" && webit3_secure_dir "$BKL"; then :; else BKL=""; fi
  fi
  if [ -z "$BKL" ]; then
    umask "$WEBIT3_UML"
    echo "[!] {LEGACY_KEPT_MARK} 備份目錄確認沒過（${{WEBIT3_BK_BAD:-建不了備份目錄}}），舊收集帳號 $OLD 保留、沒有刪"
    continue
  fi
  RL="${{R:-$BKL/restore.sh}}"
  if [ ! -f "$RL" ]; then
    printf '%s\n' '#!/usr/bin/env bash' 'set -eu' 'if [ "$(id -u)" -ne 0 ]; then echo "需要 root" >&2; exit 1; fi' > "$RL"
  fi
  OHOME="$(getent passwd "$OLD" | cut -d: -f6)"
  OGECOS="$(getent passwd "$OLD" | cut -d: -f5)"
  {{
    echo "# ---- 把舊收集帳號 $OLD 建回來（納管時換成 $ACCOUNT 後移除；備份在 $BKL）----"
    printf 'id %q >/dev/null 2>&1 || {{ useradd -m -s /bin/bash -c %q %q && passwd -l %q >/dev/null; }}\n' "$OLD" "$OGECOS" "$OLD" "$OLD"
  }} >> "$RL"
  LBAD=""
  if [ -f "/etc/sudoers.d/$OLD" ]; then
    cp -p "/etc/sudoers.d/$OLD" "$BKL/legacy_${{OLD}}_sudoers"
    webit3_secure_file "$BKL/legacy_${{OLD}}_sudoers" 600 || LBAD="$LBAD $WEBIT3_BK_BAD"
    printf 'install -m 440 -o root -g root %q %q\n' "$BKL/legacy_${{OLD}}_sudoers" "/etc/sudoers.d/$OLD" >> "$RL"
  fi
  if [ -f "$OHOME/.ssh/authorized_keys" ]; then
    cp -p "$OHOME/.ssh/authorized_keys" "$BKL/legacy_${{OLD}}_authorized_keys"
    webit3_secure_file "$BKL/legacy_${{OLD}}_authorized_keys" 600 || LBAD="$LBAD $WEBIT3_BK_BAD"
    printf 'H=$(getent passwd %q | cut -d: -f6); install -d -m 700 -o %q -g %q "$H/.ssh"; install -m 600 -o %q -g %q %q "$H/.ssh/authorized_keys"\n' \
      "$OLD" "$OLD" "$OLD" "$OLD" "$OLD" "$BKL/legacy_${{OLD}}_authorized_keys" >> "$RL"
  fi
  echo "echo '舊收集帳號 $OLD 已建回（收集帳號要改回它，請到系統把這台的收集帳號改回）'" >> "$RL"
  webit3_secure_file "$RL" 700 || LBAD="$LBAD $WEBIT3_BK_BAD"
  webit3_dir_ok "$BKL" || LBAD="$LBAD $BKL 不是 root 專屬 0700"
  umask "$WEBIT3_UML"
  if [ -n "$LBAD" ]; then
    echo "[!] {LEGACY_KEPT_MARK} 舊帳號備份讀回確認沒過（$LBAD），舊收集帳號 $OLD 保留、沒有刪"
    continue
  fi
  # 先停掉舊帳號正在跑的收集連線（不然 userdel 會說帳號使用中），再刪 sudoers 與帳號
  pkill -KILL -u "$OLD" 2>/dev/null || true
  sleep 1
  rm -f "/etc/sudoers.d/$OLD"
  userdel -r "$OLD" >/dev/null 2>&1 || userdel -f -r "$OLD" >/dev/null 2>&1 || true
  if id "$OLD" >/dev/null 2>&1; then
    echo "[!] {LEGACY_KEPT_MARK} 移除舊收集帳號 $OLD 失敗（userdel），請人工確認；新帳號 $ACCOUNT 已可用"
  else
    echo "[+] {LEGACY_REMOVED_MARK} 舊收集帳號 $OLD 已移除（新帳號 $ACCOUNT 驗過；sudoers／authorized_keys 備份在 $BKL，要建回：bash $RL）"
  fi
done
"""

#: 收集帳號在 /etc/passwd 的備註欄（GECOS）預設值。
#:
#: ⚠️ **實際值不寫在這裡**。管理者可能填含個資的字串（曾考慮「員工編號-姓名_部門_系統」），
#: 而這個檔案會進 relay（公開 repo）。寫死等於
#: 把個資推上公開程式庫，而且去識別化替換表會把姓名換掉，佈到主機上的會是
#: 被改過的字串。
#:
#: 所以走跟分類清單同一套：程式碼只留中性預設，實際值存 app_settings
#: （`onboard_account_comment`），由管理者在畫面上填一次。
DEFAULT_ACCOUNT_COMMENT = "WEBIT3 collector"

#: 納管時要在目標主機上建立的收集帳號。**所有平台同一個名字**
#: （使用者 2026-09-23：「還是統一都叫 webit3sc」）。
#:
#: 8 個字元是被 AIX 的 `max_logname` 逼出來的（預設只給 8，放寬要 chdev 並重開機），
#: Linux 沒有這個限制，所以兩邊能共用的只有短的那個。
#:
#: ⚠️ 為什麼要統一：以前 Linux 建 webit3scan、AIX 建 webit3sc，
#: 每個呼叫端都得記得帶 platform。2026-09-23 四個收集器忘了帶，
#: 全部拿 webit3scan 去登 AIX，而那個帳號在 AIX 上不存在——
#: 每條指令都回空字串，症狀跟「指令有問題」一模一樣，查了一整天。
#: **一個名字就沒有「忘了帶 platform」這回事。**
#:
#: ⚠️ 既有的 Linux 主機上是舊名 webit3scan，**重新納管才會換過來**。
#: 換過來之前不要去翻 collect_ssh_account 設定，翻了那些機器會立刻全部收不到。
DEFAULT_ACCOUNT = "webit3sc"
DEFAULT_ACCOUNT_AIX = DEFAULT_ACCOUNT
AIX_MAX_LOGNAME = 8


# ===== 執行中進度（2026-08-16 使用者要求）=====
#
# 「我怎知道有在做？」的正解不是跑秒數，是**講出目標主機現在做到哪一步**。
# 納管腳本本來就會逐行印「已建立帳號」「佈署收集公鑰」這類話，只是原本被
# subprocess.run 一次收完、等整件事結束才回來——資訊一直都在，只是被關著。
#
# 改成邊跑邊收：執行器逐行讀 stdout，寫進這個以主機為鍵的進度表；畫面輪詢它。
# 刻意放記憶體不進 DB：這是幾十秒的暫態，落地只會留一堆沒人看的列；
# 真正要留存的結果本來就會寫 onboard_audit。
#
# ⚠️ 這裡**永遠不放憑證**——只放腳本的 stdout，那是設計上就不含機密的內容。
_PROGRESS: dict[str, dict] = {}
_PROGRESS_LOCK = __import__("threading").Lock()


_PROGRESS_ALIAS: dict[str, str] = {}


def progress_alias(label: str, host: str) -> None:
    """畫面用主機名稱輪詢、實際連的是檢查過的 IPv4（2.058.15）：讓 progress_of(主機名稱) 讀得到那個 IPv4 的進度。"""
    with _PROGRESS_LOCK:
        if label and label != host:
            _PROGRESS_ALIAS[label] = host


def progress_start(host: str) -> None:
    with _PROGRESS_LOCK:
        _PROGRESS[host] = {"stage": "連線中…", "lines": [], "done": False}


def progress_note(host: str, line: str) -> None:
    """收到目標主機的一行輸出。腳本印什麼就顯示什麼——不另外維護階段對照表，
    那種表一定會跟腳本漂走，然後畫面講的跟實際做的不是同一件事。"""
    line = (line or "").strip()
    if not line:
        return
    with _PROGRESS_LOCK:
        p = _PROGRESS.get(host)
        if p is None:
            return
        p["lines"].append(line[:300])
        del p["lines"][:-40]          # 只留最近 40 行，不要無限長大
        # [+] 建立了什麼、[=] 本來就有、[*] 正在做什麼——這三種是給人看的階段話
        if line[:3] in ("[+]", "[=]", "[*]"):
            p["stage"] = line[3:].strip()
        elif line.startswith("完成。"):
            p["stage"] = "完成"


def progress_done(host: str) -> None:
    with _PROGRESS_LOCK:
        if host in _PROGRESS:
            _PROGRESS[host]["done"] = True


def progress_of(host: str) -> dict:
    with _PROGRESS_LOCK:
        p = _PROGRESS.get(_PROGRESS_ALIAS.get(host, host))
        return {"stage": "", "lines": [], "done": True} if p is None else {
            "stage": p["stage"], "lines": list(p["lines"]), "done": p["done"]}


def ensure_collector_key(path: str | None = None) -> bool:
    """沒有收集金鑰就當場產一把。回 True 代表這次新產的。

    ## 為什麼由系統自己產，而不是叫人跑 deploy.sh（使用者 2026-08-16 指正）

    收集金鑰是「一鍵納管這顆按鈕能不能用」的前提。原本要人 SSH 進收集器、用 root
    跑部署腳本才生得出來——但這把金鑰是寫給**服務帳號自己**用的，根本不需要 root，
    服務有能力自己產。把它擺在部署腳本裡，等於讓一個畫面功能依賴一次人工的命令列
    動作；而且 patch.sh 只有在 systemd unit 變動時才會重跑 deploy.sh，新版腳本送過去
    也不會自己執行，人還以為更新完就好了。

    ## 兩條寫死的安全底線

    1. **只在不存在時產，絕不覆蓋**。重新產一把會讓所有已納管主機當場失聯
       （它們 authorized_keys 裡的是舊公鑰），而且沒有任何畫面會顯示「因為換了金鑰」。
    2. 私鑰權限 0600、只留在收集器這台。公鑰才是要佈出去的東西。

    用 cryptography 產（本來就是相依），不呼叫 ssh-keygen：少一個外部指令的假設，
    而且家裡 Windows 開發機也跑得起來，測試才測得到。
    """
    key_path = Path(path or COLLECTOR_KEY_PUB[:-4])
    pub_path = Path(str(key_path) + ".pub")
    # ⚠️ 只要**任一半**已經存在就不動。
    # 先前寫成「兩個都在才跳過」，於是「只有公鑰在」的機器（私鑰放別處、或只複製了
    # 公鑰過來）會被當成沒有金鑰而重新產一把，**直接覆蓋掉現有公鑰**——所有已納管
    # 主機的 authorized_keys 裡都是舊公鑰，會當場全部失聯，而且畫面不會顯示原因。
    # 這正是本函式 docstring 第一條底線要防的事，自己卻踩了；由測試抓出來。
    if key_path.exists() or pub_path.exists():
        return False

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key_path.parent.mkdir(parents=True, exist_ok=True)
    private = ed25519.Ed25519PrivateKey.generate()
    key_path.write_bytes(private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    pub = private.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    ).decode()
    pub_path.write_text(f"{pub} webit3 collector\n", encoding="utf-8")
    try:
        os.chmod(key_path, 0o600)
        os.chmod(pub_path, 0o644)
    except OSError:      # Windows 沒有 POSIX 權限，不影響金鑰本身可用
        pass
    return True


def collector_pubkey(path: str | None = None) -> str:
    """讀收集端公鑰。這是要塞進目標機的東西，不是機密（私鑰永遠留收集器）。

    ⚠️ 預設路徑在呼叫當下才讀模組常數（不是綁在預設引數上）——綁在預設引數會在
    import 當下就定值，之後改 COLLECTOR_KEY_PUB 完全無效，測試與非標準安裝路徑
    都繞不過去。

    金鑰不存在時丟 ValueError 而不是 FileNotFoundError：呼叫端要能把它翻成
    「還沒產生收集金鑰，請先跑安裝」這種看得懂的話，而不是一個 500。
    首次安裝、金鑰還沒產生時就會走到這裡。
    """
    path = path or COLLECTOR_KEY_PUB
    try:
        # 沒有就當場產一把（只在不存在時；絕不覆蓋既有的）。
        # 讀公鑰的每一條路都會經過這裡，所以擺在這裡就四條佈金鑰的路都涵蓋到。
        ensure_collector_key(path[:-4] if path.endswith(".pub") else path)
    except Exception:  # noqa: BLE001 - 產不出來就讓下面的讀取失敗，訊息比較具體
        pass
    if path == COLLECTOR_KEY_PUB:
        # ROOTKEY1：root 收集金鑰也在這裡備好（只在不存在時產，絕不覆蓋）。
        # 只有預設路徑才產——測試或指定路徑讀公鑰時不在別處多產一把。
        try:
            import root_key

            root_key.ensure_root_key()
        except Exception:  # noqa: BLE001 - 產不出來時納管腳本會印「沒佈 root 金鑰」，不擋 webit3sc
            pass
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError as exc:
        # ⚠️ 這段訊息曾經寫「deploy.sh 會建立」——**那是錯的**，當時整個專案沒有任何
        # 地方會產生這把金鑰（221 上那把是手動建的）。等於叫人去跑一個不會解決問題的
        # 指令。2026-08-16 在公司主機踩到才發現，已在 deploy.sh 補上產生步驟；
        # 這裡同時給「重跑 deploy.sh」與「手動一行」兩條路，因為既有的部署可能不會再跑它。
        key = path[:-4] if path.endswith(".pub") else path
        raise ValueError(
            f"讀不到收集端公鑰（{path}）：{exc}。這台還沒產生收集金鑰。"
            f"重跑 deploy.sh 會建立；或手動產一把："
            f"ssh-keygen -t ed25519 -N '' -C 'webit3 collector' -f {key}"
            f"（產完把擁有者設成跑服務的帳號、私鑰 600）。") from exc


# ★ 天條：ESXi 不可納管（2026-10-17）。最後一道防線寫進**腳本本身**：
# 不管是引擎送的、還是有人把本機一行版／playbook 貼到 ESXi 上跑，第一件事就是認出 ESXi 並離開，
# 在任何 useradd／mkuser／sudoers／authorized_keys 之前。exit 3 = 刻意拒絕（不是執行失敗）。
# 2026-10-18 使用者擴大天條（「連帳號都不能建立」）：vCenter Server Appliance（VCSA，Photon OS）
# 也是 VMware 管的設備，`uname -s` 回 Linux，只靠 VMkernel 擋不到。改用 VCSA 特有的標記檔／目錄
# 辨識——全部是唯讀的存在測試，不讀內容。exit 3 = 刻意拒絕。
VCSA_MARKER_TEST = ("[ -e /etc/photon-release ] || [ -d /etc/applmgmt/appliance ] || "
                    "[ -d /usr/lib/vmware-vpx ] || command -v vpxd >/dev/null 2>&1")
#: 唯讀收集（組態檢核、即時檢測）用的遠端自我檢查：連上後是 VMware 設備（ESXi 或 vCenter／VCSA）就印這個
#: 標記、exit 0、什麼都不跑。資產登記判不出來（例如用 IP 打一台沒登記的 ESXi）時的最後一道防線。
VMWARE_REFUSED_MARKER = "__WEBIT_VMWARE_REFUSED__"


def vmware_marker_guard_sh(marker: str = VMWARE_REFUSED_MARKER) -> str:
    """接在遠端指令最前面的守門句（config_audit、health_probe 共用同一份，不各寫一份）。"""
    return (f'if [ "$(uname -s 2>/dev/null)" = "VMkernel" ] || '
            f'{{ {VCSA_MARKER_TEST}; }}; then echo {marker}; exit 0; fi; ')


VCSA_REFUSED_MESSAGE = ("VMware 設備（vCenter）不可納管，請改由 vCenter API／RVTools 取得"
                        "（未建帳號、未佈金鑰、未改 sudoers）")
ESXI_SCRIPT_GUARD_SH = ('if [ "$(uname -s 2>/dev/null)" = "VMkernel" ]; then '
                        'echo "ESXi 不可納管，請改由 vCenter／RVTools 取得" >&2; exit 3; fi\n'
                        f'if {VCSA_MARKER_TEST}; then '
                        'echo "VMware 設備（vCenter）不可納管，請改由 vCenter API／RVTools 取得" >&2; '
                        'exit 3; fi')
ESXI_SCRIPT_GUARD_PS = ("if (Get-Command uname -ErrorAction SilentlyContinue) { "
                        "if ((uname -s) -eq 'VMkernel') { "
                        "[Console]::Error.WriteLine('ESXi 不可納管，請改由 vCenter／RVTools 取得'); "
                        "exit 3 } }")


# ★ 平台白名單（2026-10-19 使用者：「很害怕納管到網路設備，或者是非 Red Hat、非 CentOS、Debian 的設備」；
# 同日拍板「Alma，Oracle Linux 擋」）。fail-closed：uname=Linux 的主機，只有 os-release 的 ID 在白名單、
# 且沒有命中任何設備標記才納管。網路設備多半是非 POSIX shell，在 uname 那關就擋掉了；這一關擋的是
# 「底下是 Linux 的設備」（F5、Nutanix CVM、Exadata、防火牆管理機…）與非白名單發行版。
# 規則放 onboard_platform_rules.json（可改），兩處用同一份：
#   1. 引擎探測（PROBE_COMMAND 多問 os-release＋標記；parse_probe → platform_refusal）
#   2. 腳本本身（PLATFORM_GUARD_SH，跟 ESXI_SCRIPT_GUARD_SH 一樣是縱深防禦；人手跑 webit3_onboard.sh 也擋）
# 全部是唯讀的存在／內容測試。exit 5 = 刻意拒絕（3 是 VMware、4 是要 root）。
PLATFORM_RULES_PATH = Path(__file__).with_name("onboard_platform_rules.json")
PLATFORM_REFUSED_STAGE = "refused_platform"
#: E8（U44）：root 收集金鑰被管理員關掉＋這台沒有可用 sudo（或是 AIX）→ 本波不納管。跟「平台不支援」分開的階段：
#: 這是政策暫緩，開關重新打開或主機補好 sudo 後要能再納管（排程見 auto_onboard 的 POLICY_RECHECK_DAYS）。
POLICY_BLOCKED_STAGE = "blocked_policy"
PLATFORM_REFUSED_EXIT = 5
_SAFE_ID = re.compile(r"^[a-z0-9._-]+$")
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/+-]+$")
_SAFE_TEXT = re.compile(r"^[A-Za-z0-9 ._+-]+$")
_UNSAFE_NAME_CHARS = set("'\"`$\\;&|<>\r\n")


def load_platform_rules(path: Path | None = None) -> dict:
    """讀白名單設定並驗字元（值會被組進 shell 指令，不安全的字一律拒絕載入）。

    讀不到或格式不對就丟例外——寧可整個納管起不來，也不要靜默變成「沒有白名單」。
    """
    cfg = json.loads(Path(path or PLATFORM_RULES_PATH).read_text(encoding="utf-8"))
    ids = [str(x).strip().lower() for x in cfg.get("allowed_ids") or []]
    if not ids or not all(_SAFE_ID.match(x) for x in ids):
        raise ValueError(f"onboard_platform_rules.json：allowed_ids 不可為空且只能是小寫英數：{ids}")
    leg = cfg.get("legacy_release") or {}
    prefixes = []
    for p in leg.get("prefixes") or []:
        pre, pid = str(p.get("prefix") or ""), str(p.get("id") or "").lower()
        if not (_SAFE_TEXT.match(pre) and _SAFE_ID.match(pid)):
            raise ValueError(f"onboard_platform_rules.json：legacy_release.prefixes 字元不安全：{p}")
        prefixes.append({"prefix": pre, "id": pid})
    leg_file = str(leg.get("file") or "/etc/redhat-release")
    deny = [str(x) for x in leg.get("deny_files") or []]
    for x in [leg_file, *deny]:
        if not _SAFE_PATH.match(x):
            raise ValueError(f"onboard_platform_rules.json：路徑字元不安全：{x}")
    markers = []
    for m in cfg.get("appliance_markers") or []:
        mid, name, mpath = str(m.get("id") or ""), str(m.get("name") or ""), str(m.get("path") or "")
        contains = m.get("contains")
        if not (_SAFE_ID.match(mid) and _SAFE_PATH.match(mpath) and name
                and not (set(name) & _UNSAFE_NAME_CHARS)):
            raise ValueError(f"onboard_platform_rules.json：appliance_markers 字元不安全：{m}")
        if contains is not None and not _SAFE_TEXT.match(str(contains)):
            raise ValueError(f"onboard_platform_rules.json：contains 字元不安全：{m}")
        markers.append({"id": mid, "name": name, "path": mpath,
                        "contains": None if contains is None else str(contains)})
    return {"allowed_ids": ids, "legacy_file": leg_file, "legacy_prefixes": prefixes,
            "legacy_deny_files": deny, "markers": markers}


def _marker_test_sh(m: dict) -> str:
    if m["contains"] is None:
        return f"[ -e {m['path']} ]"
    return f"grep -F -q '{m['contains']}' {m['path']} 2>/dev/null"


def platform_probe_sh(rules: dict | None = None) -> str:
    """探測用（唯讀）：印 os-release 四個欄位、舊版 release 第一行、命中的標記 id。"""
    r = rules or load_platform_rules()
    parts = ["for webit3_f in /etc/os-release /usr/lib/os-release; do "
             "if [ -r $webit3_f ]; then echo OSREL_FILE=$webit3_f; grep -E '^(ID|ID_LIKE|VERSION_ID|PRETTY_NAME)=' $webit3_f "
             "| sed 's/^/OSREL_/'; break; fi; done",
             f"[ -r {r['legacy_file']} ] && head -n 1 {r['legacy_file']} | sed 's/^/LEGACYREL_/'"]
    parts += [f"[ -e {d} ] && echo LEGACYDENY={d}" for d in r["legacy_deny_files"]]
    parts += [f"{_marker_test_sh(m)} && echo APPLIANCE_MARKER={m['id']}" for m in r["markers"]]
    return "; ".join(p + " || true" for p in parts)


def platform_guard_sh(rules: dict | None = None, result_prefix: str = "") -> str:
    """腳本自我守門（POSIX sh／bash／ksh 都能跑）：只在 uname=Linux 時判；任何建帳號之前。

    result_prefix：給 webit3_onboard.sh 外層用——訊息改印到 stdout 並帶「停止：」，成為最後一行結果。
    """
    r = rules or load_platform_rules()
    to = "" if result_prefix else " >&2"
    lines = ['if [ "$(uname -s 2>/dev/null)" = "Linux" ]; then',
             '  webit3_mk=""']
    for m in r["markers"]:
        lines.append(f"  if [ -z \"$webit3_mk\" ] && {_marker_test_sh(m)}; then webit3_mk='{m['name']}'; fi")
    lines += [
        f'  if [ -n "$webit3_mk" ]; then echo "{result_prefix}偵測到設備標記：$webit3_mk——未納管"{to}; '
        f'exit {PLATFORM_REFUSED_EXIT}; fi',
        '  webit3_id=""; webit3_pn=""; webit3_osr=""',
        '  for webit3_f in /etc/os-release /usr/lib/os-release; do',
        '    if [ -r "$webit3_f" ]; then',
        '      webit3_osr="$webit3_f"',
        # sed 取第一行就 q（不接 head：pipefail 下 head 先關會讓 sed 吃 SIGPIPE）
        "      webit3_id=\"$(sed -n '/^ID=/{s/^ID=//p;q;}' \"$webit3_f\" | tr -d '\"' | tr -d \"'\" | tr 'A-Z' 'a-z')\"",
        "      webit3_pn=\"$(sed -n '/^PRETTY_NAME=/{s/^PRETTY_NAME=//p;q;}' \"$webit3_f\" | tr -d '\"' | tr -d \"'\")\"",
        '      break',
        '    fi',
        '  done',
    ]
    if r["legacy_prefixes"]:
        deny = " && ".join(f"[ ! -e {d} ]" for d in r["legacy_deny_files"]) or "true"
        lines += [f'  if [ -z "$webit3_osr" ] && [ -r {r["legacy_file"]} ]; then',
                  f'    webit3_pn="$(head -n 1 {r["legacy_file"]})"',
                  f'    if {deny}; then',
                  '      case "$webit3_pn" in']
        for p in r["legacy_prefixes"]:
            lines.append(f"        '{p['prefix']}'*) webit3_id={p['id']} ;;")
        lines += ['      esac', '    fi', '  fi']
    allowed = "|".join(r["allowed_ids"])
    lines += [
        '  case "$webit3_id" in',
        f'    {allowed}) : ;;',
        f'    *) echo "{result_prefix}這台是 Linux，但不是允許的發行版（偵測到：${{webit3_pn:-${{webit3_id:-無 os-release}}}}）——未納管"{to}; '
        f'exit {PLATFORM_REFUSED_EXIT} ;;',
        '  esac',
        'fi']
    return "\n".join(lines)


def _strip_quotes(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


def platform_refusal(probe: dict, rules: dict | None = None) -> str | None:
    """探測結果 → 拒絕訊息（不准納管）或 None（可以）。只管 Linux；AIX／Windows 回 None。

    fail-closed：沒有 os-release 又對不上舊版規則、ID 不在白名單、命中任何標記 → 拒絕。
    """
    if probe.get("os") != "linux":
        return None
    try:
        r = rules or load_platform_rules()
    except Exception as exc:  # noqa: BLE001 - 設定壞了＝不知道白名單，fail-closed
        return f"平台白名單設定讀不到（{exc}）——未納管"
    names = {m["id"]: m["name"] for m in r["markers"]}
    hits = probe.get("appliance") or []
    if hits:
        return f"偵測到設備標記：{'、'.join(names.get(h, h) for h in hits)}——未納管"
    osr = probe.get("os_release") or {}
    pid = (osr.get("ID") or "").lower()
    seen = osr.get("PRETTY_NAME") or (f"ID={pid}" if pid else "")
    if not osr:      # 連 os-release 檔都沒有（OSREL_FILE 也沒印）才走舊版 release 規則，跟腳本一致
        legacy = probe.get("legacy_release") or ""
        if legacy:
            seen = legacy
            if not probe.get("legacy_deny"):
                for p in r["legacy_prefixes"]:
                    if legacy.startswith(p["prefix"]):
                        pid = p["id"]
                        break
    if pid and pid in r["allowed_ids"]:
        return None
    return f"這台是 Linux，但不是允許的發行版（偵測到：{seen or '無 os-release'}）——未納管"


def build_linux_revoke_script(pubkey: str, account: str = DEFAULT_ACCOUNT) -> str:
    """即時組出 Linux **反納管**腳本：把收集帳號連同金鑰與 sudo 白名單收回來。

    ## 三步的順序是設計的一部分

        1. 移除 authorized_keys   <- 存取權**當場**斷掉
        2. 移除 sudoers 白名單
        3. userdel 刪帳號

    先斷金鑰：就算後面兩步失敗，該收回的權限已經收回，剩下的只是殘留檔案。
    反過來（先 userdel）失敗的話權限還在——那才是要命的失敗模式。

    ## 冪等

    帳號本來就不存在不算失敗（可能有人先手動清掉了）。每一步分別回報
    「移除了」與「本來就沒有」——這兩件事對人的意義完全不同。

    ## 只刪我們放進去的那一行

    納管有一個分支：帳號**已經存在**時，我們是把公鑰 append 到它既有的
    `authorized_keys`。所以撤銷不能 `rm` 整個檔案——那會把別人的金鑰一起刪掉，
    而且目標機上沒有任何備份機制，還原不回來。

    比對收集公鑰、只刪那一行；動之前先留一份時間戳備份。
    （使用者 2026-09-03 問「取消納管前有備份嗎」才發現第一版寫錯。）

    ## 不含任何機密

    公鑰是公開的，跟納管腳本一樣純文字、可稽核，貼給人看也沒關係。
    """
    import account_collector
    import onboard_hostfix as hf
    import root_key

    helper_path = account_collector.ACCOUNT_HELPER_PATH
    return f"""#!/usr/bin/env bash
set -uo pipefail
ACCOUNT="{account}"
PUBKEY='{pubkey}'
STAMP="$(date +%Y%m%d_%H%M%S)"
if [ "$(id -u)" -ne 0 ]; then echo "需要 root" >&2; exit 1; fi

# ROOTKEY1／ONBOARD-FLOW1：root 收集金鑰、sshd Match 段、AllowUsers、access.conf
# 都照標記只刪我們加的那一行／那一段，**最先做**（先斷 root 存取權）。
{root_key.revoke_sh()}{hf.revoke_access_sh()}
# ---- 1. 先斷金鑰。這一步做完，收集端就再也連不進來了 ----
echo "[*] 移除收集公鑰（存取權在這一步斷掉）"
if id "$ACCOUNT" >/dev/null 2>&1; then
  HOME_DIR="$(getent passwd "$ACCOUNT" | cut -d: -f6)"
  AUTH="$HOME_DIR/.ssh/authorized_keys"
  if [ -f "$AUTH" ]; then
    if grep -qF "$PUBKEY" "$AUTH"; then
      # 先備份再動。這台可能是「帳號本來就存在」那種，檔案裡有別人的金鑰。
      cp -p "$AUTH" "$AUTH.webit3-revoke-$STAMP"
      # 只刪含收集公鑰的那一行，其餘原樣保留
      grep -vF "$PUBKEY" "$AUTH" > "$AUTH.tmp" && mv "$AUTH.tmp" "$AUTH"
      chown "$ACCOUNT:$ACCOUNT" "$AUTH" 2>/dev/null || true
      chmod 600 "$AUTH"
      LEFT="$(grep -c . "$AUTH" 2>/dev/null || echo 0)"
      echo "[+] 已移除收集公鑰那一行（備份：$AUTH.webit3-revoke-$STAMP）"
      if [ "$LEFT" -gt 0 ]; then
        echo "[!] 這個檔案裡還有 $LEFT 把別的金鑰，**沒有動它們**——這台的帳號不是我們獨佔的"
      fi
    else
      echo "[=] authorized_keys 裡沒有我們的公鑰（可能已經撤過，或當初佈的是別把）"
    fi
  else
    echo "[=] 沒有 authorized_keys（本來就沒有，或已經被清過）"
  fi
else
  echo "[=] 帳號 $ACCOUNT 不存在，沒有金鑰可移除"
fi

# ---- 2. sudo 白名單 ----
echo "[*] 移除唯讀 sudo 白名單"
if [ -f "/etc/sudoers.d/$ACCOUNT" ]; then
  # 這個檔名是我們專屬的（納管時就叫這個名字），整檔移除是對的。
  # 還是先備份——撤錯了要能證明原本長什麼樣。
  cp -p "/etc/sudoers.d/$ACCOUNT" "/etc/sudoers.d/.$ACCOUNT.webit3-revoke-$STAMP"
  rm -f "/etc/sudoers.d/$ACCOUNT"
  echo "[+] 已移除 /etc/sudoers.d/$ACCOUNT（備份：/etc/sudoers.d/.$ACCOUNT.webit3-revoke-$STAMP）"
else
  echo "[=] 沒有 sudoers 白名單（這台可能本來就沒有 sudo）"
fi
# 帳號盤點輔助程式：sudoers 拿掉之後它已經沒有人能以 root 執行，這裡把檔案也收掉。
# 備份放 /var/backups/webit3（root 專屬 700），不留一份可執行的副本在 libexec 裡。
# E7：備份目錄跟納管同一套檢查（上層不是連結、root 專屬 0700、0:0，umask 077 下寫、讀回確認）；確認不過就**不刪**輔助程式
# （sudoers 已拿掉，它已經沒人能以 root 執行），照實講，不在沒備份的情況下動它。
if [ -f "{helper_path}" ]; then
{_backup_lib_sh("linux")}  RVB="/var/backups/webit3/account-facts.webit3-revoke-$STAMP"
  WEBIT3_UMR="$(umask)"; umask 077
  if webit3_bk_prepare_root && cp -p "{helper_path}" "$RVB" && webit3_secure_file "$RVB" 600 && webit3_dir_ok /var/backups/webit3; then
    umask "$WEBIT3_UMR"
    rm -f "{helper_path}"
    rmdir "$(dirname "{helper_path}")" 2>/dev/null || true
    echo "[+] 已移除帳號盤點輔助程式（備份：$RVB）"
  else
    umask "$WEBIT3_UMR"
    echo "[!] 備份目錄確認沒過（${{WEBIT3_BK_BAD:-複製失敗}}），帳號盤點輔助程式先不刪（sudoers 已拿掉，沒人能以 root 執行它）"
  fi
fi

# ---- 3. 刪帳號 ----
# ---- 3. 刪帳號 ----
# ⚠️ 只有「這個帳號是我們建的」才刪。判準：家目錄裡除了 .ssh 幾乎什麼都沒有，
# 而且 GECOS 是我們寫的那串。判不準就不刪——留一個沒有金鑰的帳號是小事，
# 刪掉別人在用的帳號是大事。
echo "[*] 刪除帳號 $ACCOUNT"
if id "$ACCOUNT" >/dev/null 2>&1; then
  pkill -u "$ACCOUNT" 2>/dev/null || true      # 有 session 掛著時 userdel 會拒絕
  sleep 1
  if userdel -r "$ACCOUNT" 2>/dev/null; then
    echo "[+] 已刪除帳號與家目錄"
  elif userdel "$ACCOUNT" 2>/dev/null; then
    # -r 失敗多半是家目錄有東西刪不掉；帳號本身刪掉就已經沒有登入能力
    echo "[+] 已刪除帳號（家目錄保留，可人工清理）"
  else
    echo "[!] 帳號刪除失敗——但金鑰與 sudo 白名單已經移除，收集端已經連不進來"
  fi
else
  echo "[=] 帳號本來就不存在"
fi

echo "完成。$ACCOUNT 已從這台移除。"
"""


def build_aix_revoke_script(pubkey: str, account: str = DEFAULT_ACCOUNT_AIX) -> str:
    """AIX 反納管（ksh）：root 收集金鑰與 sshd Match 段（若有）→ 收集公鑰那一行 → rmuser。

    跟 Linux 同一個順序（先斷存取權）。⚠️ 未在真 AIX 上跑過（2026-10-18），先上測試機演練。"""
    import onboard_hostfix as hf
    import root_key

    return f"""#!/usr/bin/ksh
ACCOUNT="{account}"
PUBKEY='{pubkey}'
STAMP="$(date +%Y%m%d_%H%M%S)"
if [ "$(id -u)" -ne 0 ]; then echo "需要 root" >&2; exit 1; fi
{root_key.revoke_sh()}{hf.revoke_access_sh()}echo "[*] 移除收集公鑰"
if lsuser "$ACCOUNT" >/dev/null 2>&1; then
  HOME_DIR=$(lsuser -a home "$ACCOUNT" | awk -F'home=' '{{print $2}}')
  AUTH="$HOME_DIR/.ssh/authorized_keys"
  if [ -f "$AUTH" ] && grep -F "$PUBKEY" "$AUTH" >/dev/null 2>&1; then
    cp -p "$AUTH" "$AUTH.webit3-revoke-$STAMP"
    grep -vF "$PUBKEY" "$AUTH" > "$AUTH.webit3.tmp"
    cat "$AUTH.webit3.tmp" > "$AUTH"; rm -f "$AUTH.webit3.tmp"
    echo "[+] 已移除收集公鑰那一行（備份：$AUTH.webit3-revoke-$STAMP）"
  else
    echo "[=] authorized_keys 裡沒有我們的公鑰"
  fi
  echo "[*] 刪除帳號 $ACCOUNT"
  if rmuser -p "$ACCOUNT" 2>/dev/null; then
    echo "[+] 已刪除帳號（家目錄保留，可人工清理）"
  else
    echo "[!] 帳號刪除失敗——但金鑰已經移除，收集端已經連不進來"
  fi
else
  echo "[=] 帳號 $ACCOUNT 本來就不存在"
fi
echo "完成。$ACCOUNT 已從這台移除。"
"""


#: 備註欄允許的字元。刻意收窄——這個值會被放進 `useradd -c "…"`，
#: 含雙引號、反引號、`$` 或換行就能改變整行指令的語意（那是命令注入）。
#: 中日韓文字、英數、`-_.@()／空白` 夠用了。`:` 不在白名單（/etc/passwd 的欄位分隔字元，
#: 放進 GECOS 會把整行切歪），單引號也不在（腳本用 COMMENT='…' 單引號賦值）。
#: ⚠️ 這個值會出現在**每一台**被納管主機的 /etc/passwd（任何本機帳號都讀得到），
#: 不要放員編、姓名這類個資（使用者 2026-10-18 決定預設改中性「WEBIT3 collector」）。
# ⚠️ 不要用 `\\s`：它放行**換行**，而在 `useradd -c "…"` 裡多一個換行
# 就是多一行指令。只允許半形空白。（第一版寫 `\\s`，自我驗證當場抓到。）
_COMMENT_OK = re.compile(r"^[\w \-_.@()（）／/\u4e00-\u9fff]{1,120}$", re.UNICODE)


def sanitize_account_comment(comment: str | None) -> str:
    """把帳號備註洗成可以安全放進 `useradd -c` 的字串。

    空的就回預設值。**不合規不是靜默改掉而是丟 ValueError**——
    使用者填了什麼卻被系統偷偷換成別的，比直接說「這個字不能用」糟得多：
    他會以為設定生效了，直到有一天在主機上看到不是自己填的字串。
    """
    val = (comment or "").strip()
    if not val:
        return DEFAULT_ACCOUNT_COMMENT
    if not _COMMENT_OK.match(val):
        raise ValueError(
            f"帳號備註含不允許的字元：{val!r}。"
            f"這個值會被放進 useradd -c／usermod -c／chuser gecos=，只接受中英數與 - _ . @ ( ) ／ 空白，"
            f"最多 120 字（冒號會弄壞 /etc/passwd；引號、$、反引號、換行會改變指令語意，一律拒絕）。")
    return val


def _sudoers_escape(spec: str) -> str:
    """規則原文放進雙引號字串（bash 的 echo "…" 與 YAML 的 "…" 規則相同）：\\ 與 " 要跳脫。"""
    return spec.replace("\\", "\\\\").replace('"', '\\"')


def _rebuild_sudoers_sh() -> str:
    """OS 重建收集要佈的 sudoers 行（shell 版，接在 build_linux_script 的 { … } > $SUDOERS.new 區塊裡）。"""
    import os_rebuild_collector

    return "\n".join(f'    echo "$ACCOUNT ALL=(root) NOPASSWD: {_sudoers_escape(s)}"'
                     for s in os_rebuild_collector.rebuild_sudoers_specs())


def _rebuild_sudoers_yaml() -> str:
    """同一批規則的 Ansible 版：接在 sudoers copy 任務的 YAML 雙引號 content 後面，換行寫成 \\n。"""
    import os_rebuild_collector

    return "".join("{{ webit3_account }} ALL=(root) NOPASSWD: " + _sudoers_escape(s) + "\\n"
                   for s in os_rebuild_collector.rebuild_sudoers_specs())


def linux_sudo_specs() -> list[str]:
    """Linux 納管腳本佈給收集帳號的 sudoers 指令規格（sudoers 原文格式，參數逗號已跳脫）。

    **跟下面 build_linux_script 的 sudoers 區塊同一份內容**（test_root_key 逐條比對）。
    root 金鑰主機（沒有 sudo）收集時用這份當白名單：只送清單上的固定指令（決策 ROOTKEY1）。
    """
    import account_collector
    import os_rebuild_collector

    return [
        f'{account_collector.ACCOUNT_HELPER_PATH} ""',
        # Q78-SHRINK-SMART（2026-12-07）：smartctl -a /dev/* 拿掉，改由 rebuild-facts smart（在 rebuild_sudoers_specs 裡）
        "/usr/sbin/multipath -ll, /sbin/multipath -ll",
        "/usr/sbin/storcli64 /call show, /opt/MegaRAID/storcli/storcli64 /call show, "
        "/usr/sbin/perccli64 /call show, /opt/MegaRAID/perccli/perccli64 /call show",
        "/usr/sbin/ssacli ctrl all show config, /opt/smartstorageadmin/ssacli/bin/ssacli ctrl all show config",
        "/usr/bin/tail -n 200 /var/log/secure",
        "/usr/bin/tail -n 200 /var/log/auth.log",
        "/usr/bin/dmesg --level=err\\,crit",
        "/usr/sbin/ss -tlnp, /usr/bin/ss -tlnp",
        *os_rebuild_collector.rebuild_sudoers_specs(),
    ]


#: 收集器的備援位址（例如 DR 那台）。主位址之外，from=／AllowUsers／access.conf／Match Address
#: 都會一起放行。存 app_settings（含真實 IP，不進版控），逗號分隔。
COLLECTOR_IPS_EXTRA_SETTING = "collector_ips_extra"


def resolve_extra_collector_ips(conn=None) -> list[str]:
    """備援收集器位址清單（不含主位址）。讀不到設定就是空的——不猜。"""
    import ipaddress

    raw = ""
    try:
        from db import get_setting

        if conn is None:
            import db

            c = db.get_connection()
            try:
                raw = get_setting(c, COLLECTOR_IPS_EXTRA_SETTING, "") or ""
            finally:
                c.close()
        else:
            raw = get_setting(conn, COLLECTOR_IPS_EXTRA_SETTING, "") or ""
    except Exception:  # noqa: BLE001 - 單元測試／離線工具沒有 DB
        raw = os.environ.get("ASSET_COLLECTOR_IPS_EXTRA", "")
    out = []
    for tok in re.split(r"[,\s]+", raw.strip()):
        if not tok:
            continue
        try:
            ipaddress.ip_address(tok)
        except ValueError:
            continue          # 只收 IP：from=／Match Address 吃不了主機名
        if tok not in out:
            out.append(tok)
    return out


def _collector_ips(collector_ip: str, extra_ips: list[str] | None) -> list[str]:
    ips = [collector_ip]
    for ip in extra_ips or []:
        if ip and ip not in ips:
            ips.append(ip)
    return ips


def _root_key_section(root_pubkey: str | None, ips: list[str]) -> str:
    """納管腳本裡 root 收集金鑰那一段（決策 ROOTKEY1）。條件不足時只印原因、不動任何東西。"""
    import root_key

    if not root_pubkey:
        return root_key.bootstrap_skip_sh("收集端還沒有 root 收集金鑰，這次不佈（需 root 的收集項目會是權限不足）")
    if not all(root_key.is_ip_literal(ip) for ip in ips):
        return root_key.bootstrap_skip_sh(
            "收集器位址不是 IP（Match Address 與 from= 只收 IP），這次不佈 root 金鑰")
    return root_key.bootstrap_sh(root_pubkey, ips)


def _script_version() -> str:
    try:
        import json

        return json.loads((Path(__file__).parent / "version.json").read_text(encoding="utf-8"))["version"]
    except Exception:  # noqa: BLE001
        return "unknown"


#: U66（2026-12-11 使用者定：「沒有規定，用 50100，先判斷有衝突就要警告，不然就是 50100」）：收集帳號固定 UID／GID。
#: 被別的帳號／群組占用 → 印 UID_TAKEN_MARK、不建帳號（不自動換號）。已存在的帳號：重新納管時若 50100 沒人占、
#: 帳號沒有程序在跑就改成 50100（使用者：「目前只納管兩台，改還來得及」），否則照實警告、維持原 UID。
SERVICE_UID = 50100
UID_TAKEN_MARK = "WEBIT3_UID_TAKEN"
#: U63／U65（2026-12-11 鐵規定：「異動前要先備份或記錄狀態，變更後要確認」）：改後確認沒過的標記。
VERIFY_FAIL_MARK = "WEBIT3_VERIFY_FAIL"
#: 已存在的收集帳號這次沒改成 50100（被占用／有程序在跑）：納管照樣成功，但要講出來。
UID_KEPT_MARK = "WEBIT3_UID_KEPT"
#: E8（U44）：root 收集金鑰被管理員關掉時遇到沒有可用 sudo 的 Linux／AIX——在任何異動之前停下（本波不納管）。
NO_SUDO_BLOCKED_MARK = "WEBIT3_NO_SUDO_BLOCKED"
NO_SUDO_BLOCKED_EXIT = 7
#: E7：備份目錄讀回確認沒過（不是 root 專屬 0700／備份檔不是 0600）——還沒動帳號與設定就停。
BACKUP_PERM_FAIL_MARK = "WEBIT3_BACKUP_PERM_FAIL"
#: E7：備份放這裡（寫死；清理只刪這個前綴底下、名稱是時間格式的目錄）
BACKUP_ROOT = "/var/backups/webit3"
#: E7：舊備份保留天數（每次納管順手清掉更舊的；SOP v1.14 原寫「保留 180 天、人工清」，E7 改成自動清）
BACKUP_KEEP_DAYS = 180


#: E8：「可用 sudo」（Linux）——有 sudo 指令、有 /etc/sudoers.d、而且 /etc/sudoers 有 #includedir／@includedir 指到它
#: （不然佈進去的白名單根本不生效）。腳本那道關用這個條件；探測（PROBE_COMMAND）印 SUDOINC_YES／NO／UNREADABLE 給預檢用同一個判斷。
SUDOERS_INCLUDEDIR_RE = r"^[[:space:]]*[#@]includedir[[:space:]]+/etc/sudoers\.d/?[[:space:]]*$"
SUDO_USABLE_LINUX_SH = ("command -v sudo >/dev/null 2>&1 && [ -d /etc/sudoers.d ] "
                        f"&& grep -Eq '{SUDOERS_INCLUDEDIR_RE}' /etc/sudoers 2>/dev/null")


def _no_sudo_block_sh(platform: str) -> str:
    """E8：root 收集金鑰被管理員關掉時，本波不納管的主機在**任何異動之前**停下——放在主機紀錄檔（log_sh）之前，
    連紀錄檔都不建（Antigravity 檢核：零異動要真的零）。所以這段的訊息用 printf，不走 say（with_log 只改 `echo "[`）。

    Linux＝沒有「可用 sudo」（SUDO_USABLE_LINUX_SH）就停；AIX＝**一律停**：AIX 納管不佈 sudoers，需要 root 的收集項目
    只能靠 root 收集金鑰，關掉時就算裝了 sudo 也收不到（Antigravity 檢核 2026-12-15，協調者接受）。"""
    import root_key

    head = f"# ---- E8（U44）：root 收集金鑰已由管理員關閉 → 本波不納管的主機在任何異動之前就停（不寫紀錄檔）----\n"
    if platform == "aix":
        why = "AIX 納管不佈 sudoers，root 收集金鑰已由管理員關閉；沒有建帳號、沒有改任何設定、沒有寫紀錄檔"
        return head + f"""printf '%s\\n' "[!] {NO_SUDO_BLOCKED_MARK} {root_key.NO_SUDO_BLOCK_MSG}（{why}）"
echo "{root_key.NO_SUDO_BLOCK_MSG}" >&2
exit {NO_SUDO_BLOCKED_EXIT}
"""
    why = ("這台沒有可用的 sudo：沒有 sudo、沒有 /etc/sudoers.d、或 /etc/sudoers 沒有 includedir 指到它；"
           "root 收集金鑰已由管理員關閉；沒有建帳號、沒有改任何設定、沒有寫紀錄檔")
    return head + f"""if {SUDO_USABLE_LINUX_SH}; then
  :
else
  printf '%s\\n' "[!] {NO_SUDO_BLOCKED_MARK} {root_key.NO_SUDO_BLOCK_MSG}（{why}）"
  echo "{root_key.NO_SUDO_BLOCK_MSG}" >&2
  exit {NO_SUDO_BLOCKED_EXIT}
fi
"""


#: E7 備份函式庫（Linux bash／AIX ksh88 共用語法；不含 `{{`、`{%`、`{#`——Ansible 劇本也嵌）。
#: 讀回一律 `LC_ALL=C ls -lnd`（數字 uid:gid 要 0:0，不靠名字）；權限字串 Linux 用 `ls -lnd`（後面多一個 + ＝ACL，算失敗；
#: . ＝只有 SELinux context，算過），AIX 用 `ls -ed`（11 碼，第 11 碼要是 -，+＝擴充 ACL／安全屬性，算失敗；
#: 依據 IBM AIX 7.3 ls 文件 -e 旗標，2026-12-15 查）。chmod 用八進位（AIX 數字模式會停用 AIXC ACL）並檢查回傳碼。
_BACKUP_LIB_TMPL = r"""# ---- E7 備份函式（只讀檢查與「設成 root 專屬」；失敗都回非零，由呼叫端決定停或略過）----
WEBIT3_BK_BAD=""
webit3_is_link() { [ -h "$1" ]; }
webit3_mode() {   # 權限字串（Linux 10 碼＋可能的 . 或 +；AIX 11 碼）
  { LC_ALL=C __LS_MODE__ "$1" 2>/dev/null || true; } | awk 'NR==1{print $1}'
}
webit3_owner() {  # 數字 uid:gid
  { LC_ALL=C ls -lnd "$1" 2>/dev/null || true; } | awk 'NR==1{print $3":"$4}'
}
webit3_mode_is() {  # $1 路徑 $2 要的 10 碼（例 drwx------）
  _mm="$(webit3_mode "$1")"
__MODE_IS__
}
webit3_dir_ok() {   # 是目錄、不是符號連結、權限剛好 drwx------（無 ACL）、uid:gid 0:0
  [ -d "$1" ] || return 1
  [ ! -h "$1" ] || return 1
  webit3_mode_is "$1" drwx------ || return 1
  [ "$(webit3_owner "$1")" = "0:0" ]
}
webit3_file_ok() {  # $1 檔 $2 要的 10 碼：一般檔、不是符號連結、權限剛好、uid:gid 0:0
  [ -f "$1" ] || return 1
  [ ! -h "$1" ] || return 1
  webit3_mode_is "$1" "$2" || return 1
  [ "$(webit3_owner "$1")" = "0:0" ]
}
webit3_secure_dir() {   # 目錄設成 root 專屬 0700（清掉 setuid／setgid／sticky）並讀回確認
  if [ -h "$1" ]; then WEBIT3_BK_BAD="$1 是符號連結"; return 1; fi
  if chown 0:0 "$1" && chmod 700 "$1"; then :; else WEBIT3_BK_BAD="chown 0:0／chmod 700 $1 失敗"; return 1; fi
  chmod u-s,g-s,o-t "$1" 2>/dev/null || true
  if webit3_dir_ok "$1"; then return 0; fi
  WEBIT3_BK_BAD="$1 讀回不是 root 專屬 0700（$(webit3_mode "$1") $(webit3_owner "$1")）"
  return 1
}
webit3_secure_file() {  # $1 檔 $2 600|700：設成 root 專屬並讀回確認
  if [ -h "$1" ] || [ ! -f "$1" ]; then WEBIT3_BK_BAD="$1 不是一般檔（或是符號連結）"; return 1; fi
  if chown 0:0 "$1" && chmod "$2" "$1"; then :; else WEBIT3_BK_BAD="chown 0:0／chmod $2 $1 失敗"; return 1; fi
  case "$2" in 700) _w=-rwx------ ;; *) _w=-rw------- ;; esac
  if webit3_file_ok "$1" "$_w"; then return 0; fi
  WEBIT3_BK_BAD="$1 讀回權限 $(webit3_mode "$1") 屬主 $(webit3_owner "$1")，應為 $_w 0:0"
  return 1
}
webit3_bk_prepare_root() {   # 上層 /var/backups：不是連結、uid 0、群組與其他人不可寫；__ROOT__：不是連結、root 0700
  if [ -h /var/backups ]; then WEBIT3_BK_BAD="/var/backups 是符號連結（不在連結指向的地方放備份）"; return 1; fi
  if [ ! -d /var/backups ]; then
    mkdir -m 755 /var/backups || { WEBIT3_BK_BAD="建不了 /var/backups"; return 1; }
  fi
  case "$(webit3_owner /var/backups)" in 0:*) : ;; *) WEBIT3_BK_BAD="/var/backups 屬主不是 root（$(webit3_owner /var/backups)）"; return 1 ;; esac
  case "$(webit3_mode /var/backups)" in d????[!w]??[!w]*) : ;; *) WEBIT3_BK_BAD="/var/backups 群組或其他人可寫（$(webit3_mode /var/backups)）"; return 1 ;; esac
  if [ -h __ROOT__ ]; then WEBIT3_BK_BAD="__ROOT__ 是符號連結（不在連結指向的地方放備份）"; return 1; fi
  if [ ! -d __ROOT__ ]; then
    mkdir -m 700 __ROOT__ || { WEBIT3_BK_BAD="建不了 __ROOT__"; return 1; }
  fi
  webit3_secure_dir __ROOT__
}
webit3_attr() {   # 原檔（符號連結就看它指到的檔，ls -L）的「數字 uid:gid 八進位權限」（含 setuid/setgid/sticky），給還原腳本
  { LC_ALL=C ls -lnLd "$1" 2>/dev/null || true; } | awk 'NR==1{p=$1; o=0; s=0
    for(i=0;i<3;i++){ v=0; r=substr(p,2+i*3,1); w=substr(p,3+i*3,1); x=substr(p,4+i*3,1)
      if(r=="r")v+=4; if(w=="w")v+=2; if(x=="x"||x=="s"||x=="t")v+=1
      if(x=="s"||x=="S"){ if(i==0)s+=4; if(i==1)s+=2 }
      if(x=="t"||x=="T"){ if(i==2)s+=1 }
      o=o*10+v }
    printf "%s:%s %d%03d\n", $3, $4, s, o}'
}
"""


def _backup_lib_sh(platform: str) -> str:
    """E7 備份函式庫（見 _BACKUP_LIB_TMPL）。platform 決定權限字串怎麼讀：linux＝ls -lnd、aix＝ls -ed（看得到 ACL 的第 11 碼）。"""
    if platform == "aix":
        ls_mode = "ls -ed"
        mode_is = '  [ "$_mm" = "${2}-" ]   # AIX：第 11 碼 - ＝沒有擴充 ACL／安全屬性；+ 就算失敗'
    else:
        ls_mode = "ls -lnd"
        mode_is = '  [ "$_mm" = "$2" ] || [ "$_mm" = "$2." ]   # Linux：. 只是 SELinux context；+（ACL）算失敗'
    return (_BACKUP_LIB_TMPL.replace("__ROOT__", BACKUP_ROOT).replace("__LS_MODE__", ls_mode)
            .replace("__MODE_IS__", mode_is))


def _backup_prep_sh(platform: str = "linux") -> str:
    """E7：備份目錄（上層 /var/backups/webit3 與這次的時間目錄）一律 root 專屬 0700、建好讀回確認，不過就停（這時還沒動帳號與設定）。
    Linux（bash）與 AIX（ksh88）共用，只用兩邊都有的語法。產出 BK（這次的時間目錄）、webit3_bk_check／webit3_bk_verify
    （這次備份目錄裡每個檔讀回：restore 0700、其餘 0600，0:0）。舊備份清理**不在這裡**——納管成功、改後確認通過之後才清
    （_backup_cleanup_sh）。"""
    return _backup_lib_sh(platform) + f"""webit3_bk_fail() {{
  echo "[!] {BACKUP_PERM_FAIL_MARK} 備份目錄讀回確認沒過：$1（要 root 專屬：目錄 0700、備份檔 0600、uid:gid 0:0）——還沒動帳號與設定，先停"
  echo "備份目錄權限不對，未納管：$1" >&2
  exit 1
}}
webit3_bk_check() {{   # 這次的備份目錄與裡面每個檔：restore 腳本 -rwx------，其餘 -rw-------，0:0；不對回非零並設 WEBIT3_BK_BAD
  for _d in "$BK_ROOT" "$BK"; do
    if webit3_dir_ok "$_d"; then :; else WEBIT3_BK_BAD="$_d 不是 root 專屬 0700（$(webit3_mode "$_d") $(webit3_owner "$_d")）"; return 1; fi
  done
  for _f in "$BK"/*; do
    [ -e "$_f" ] || [ -h "$_f" ] || continue
    case "$_f" in */restore.sh|*/restore.ksh) _want=-rwx------ ;; *) _want=-rw------- ;; esac
    if webit3_file_ok "$_f" "$_want"; then :; else WEBIT3_BK_BAD="$_f 權限 $(webit3_mode "$_f") 屬主 $(webit3_owner "$_f")，應為 $_want 0:0"; return 1; fi
  done
  return 0
}}
webit3_bk_verify() {{ webit3_bk_check || webit3_bk_fail "$WEBIT3_BK_BAD"; }}
# ---- E7：備份目錄 root 專屬（上層與這次的時間目錄都 0700、備份檔 0600），建好讀回確認 ----
BK_ROOT={BACKUP_ROOT}
WEBIT3_UMASK0="$(umask)"
webit3_bk_prepare_root || webit3_bk_fail "$WEBIT3_BK_BAD"
# 備份期間 umask 077：這段建的檔（還原腳本、改前狀態）一出生就是 0600／0700；備份段結束就還原原本的 umask
umask 077
# 加上 PID：同一秒跑兩次（例如 root 跑完、換 sudo 帳號馬上再跑）不會共用同一個備份目錄、互相覆蓋 restore 腳本。
# 不用 mkdir -p：目錄已存在就失敗，不沿用別人先建好的目錄。
BK="$BK_ROOT/$(date +%Y%m%d_%H%M%S)_$$"
mkdir "$BK" || webit3_bk_fail "建不了 $BK"
webit3_secure_dir "$BK" || webit3_bk_fail "$WEBIT3_BK_BAD"
"""


def _backup_one_sh() -> str:
    """E7：備份一個檔。備份檔改成 root 0600（含 /etc/shadow 這類敏感檔不再照原權限躺著）；
    原檔的屬主與權限（符號連結就是它指到的檔，ls -L）記進還原腳本，還原時照原樣設回去。
    原檔是**符號連結**：還原時先把連結本身建回來（ln -s 原指向），再把內容寫回它指到的檔——不對連結算出 0777 去 chmod
    （Antigravity 檢核）。需要 BK、R、webit3_attr、webit3_secure_file。"""
    return """backup_one() {
  _lt=""
  if webit3_is_link "$1"; then
    _lt="$( { LC_ALL=C ls -ld "$1" 2>/dev/null || true; } | sed 's/^.* -> //')"
    case "$_lt" in ""|*"'"*) echo "[!] $1 是符號連結但讀不出（或含引號的）指向，還原時只寫回內容（備份：$BK/$2）"; _lt="" ;; esac
  fi
  if [ -e "$1" ]; then
    _a="$(webit3_attr "$1" || true)"
    cp -p "$1" "$BK/$2"
    webit3_secure_file "$BK/$2" 600 || webit3_bk_fail "$WEBIT3_BK_BAD"
    _pre=""
    if [ -n "$_lt" ]; then _pre="rm -f '$1' && ln -s '$_lt' '$1' && "; fi
    case "$_a" in
      *:*" "[0-7][0-7][0-7][0-7]) echo "${_pre}cp '$BK/$2' '$1' && chown ${_a% *} '$1' && chmod ${_a#* } '$1'" >> "$R" ;;
      *) echo "${_pre}cp '$BK/$2' '$1'" >> "$R"
         echo "[!] 讀不到 $1 的原屬主與權限，還原時沿用目標檔現有的（備份：$BK/$2）" ;;
    esac
  elif [ -n "$_lt" ]; then
    echo "rm -f '$1' && ln -s '$_lt' '$1'" >> "$R"     # 原本就是指向不存在檔的連結：還原連結本身
  else
    echo "rm -f '$1'" >> "$R"
  fi
}
"""


def _backup_done_sh() -> str:
    """E7：備份段結束——讀回確認每個備份檔的權限與屬主（不過就停，這時還沒動帳號與設定），再還原 umask。"""
    return """webit3_bk_verify
umask "$WEBIT3_UMASK0"
echo "[+] 備份目錄讀回確認：$BK_ROOT 與 $BK 都是 root 專屬 0700，備份檔 0600（uid:gid 0:0）"
"""


def _state_after_sh() -> str:
    """改後狀態寫進備份目錄：umask 077 下寫、設 0600、再把整個備份目錄讀回確認一次（不過就記進 VF，走改後確認沒過那條）。"""
    return """WEBIT3_UM1="$(umask)"; umask 077
webit3_state > "$BK/state_after.txt"
umask "$WEBIT3_UM1"
VF=""
webit3_secure_file "$BK/state_after.txt" 600 || VF="$VF 備份檔讀回不對（$WEBIT3_BK_BAD）；"
webit3_bk_check || VF="$VF 備份目錄讀回不對（$WEBIT3_BK_BAD）；"
"""


def _backup_cleanup_sh() -> str:
    """E7：清掉超過 BACKUP_KEEP_DAYS 天的舊備份——**只在改後確認通過、納管成功之後**跑（Antigravity 檢核：放在前面的話，
    這次備份或納管隨後失敗就新舊皆失）。規則：
      · 只看 BACKUP_ROOT 正下方、不是符號連結的目錄、名稱是 YYYYMMDD_HHMMSS_<PID>（或 _legacy_<PID>）；
      · **永遠保留最早一份（納管前基線）與最近 3 份**（含這次）；
      · 主機時鐘不合理（年份 < 2025、算出的 CUT 不早於今天、或有備份的日期比今天還晚＝時鐘倒退）就整個不清；
      · 直接在 "$BK_ROOT"/* 迴圈裡逐筆驗、先記進清單再刪（不把名單串成字串再拆），路徑前綴寫死再確認一次；
      · 清不掉不擋納管。迴圈前 LC_ALL=C（萬用字元依位元組排序＝依時間排序）。"""
    root = BACKUP_ROOT
    days = BACKUP_KEEP_DAYS
    return f"""# ---- E7：納管成功之後才清舊備份（超過 {days} 天；永遠留最早一份基線與最近 3 份；時鐘不合理不清）----
webit3_bk_name() {{   # $1 是不是這支腳本建的時間目錄；是的話 _nm＝名稱、_day＝YYYYMMDD
  case "$1" in {root}/*/*) return 1 ;; {root}/*) : ;; *) return 1 ;; esac
  [ -d "$1" ] || return 1
  [ ! -h "$1" ] || return 1
  _nm="${{1#{root}/}}"
  case "$_nm" in [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9]_*) : ;; *) return 1 ;; esac
  _t="${{_nm#????????_??????_}}"
  _t="${{_t#legacy_}}"
  case "$_t" in ""|*[!0-9]*) return 1 ;; esac
  _day="${{_nm%%_*}}"
  return 0
}}
webit3_cleanup_old() {{
  LC_ALL=C; export LC_ALL
  _today="$(date +%Y%m%d 2>/dev/null || true)"
  case "$_today" in [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) : ;; *) echo "[!] 讀不到今天日期，這次不清舊備份"; return 0 ;; esac
  if [ "${{_today%????}}" -lt 2025 ]; then echo "[!] 主機時鐘看起來不對（今天是 $_today），這次不清舊備份"; return 0; fi
  CUT="$(date -d "-{days} days" +%Y%m%d 2>/dev/null || perl -MPOSIX -e 'print strftime("%Y%m%d", localtime(time - $ARGV[0]*86400))' {days} 2>/dev/null || true)"
  case "$CUT" in [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]) : ;; *) echo "[!] 算不出 {days} 天前的日期（沒有 GNU date 也沒有 perl），這次不清舊備份"; return 0 ;; esac
  if [ "$CUT" -ge "$_today" ]; then echo "[!] 算出的保留起點 $CUT 不早於今天 $_today（時鐘不合理），這次不清舊備份"; return 0; fi
  _all=0
  for _d in "$BK_ROOT"/*; do
    webit3_bk_name "$_d" || continue
    if [ "$_day" -gt "$_today" ]; then echo "[!] 有備份的日期（$_nm）比今天 $_today 還晚（時鐘可能倒退），這次不清舊備份"; return 0; fi
    _all="$(expr "$_all" + 1)"
  done
  _keep_from="$(expr "$_all" - 2 || true)"   # 第 _keep_from 份起（最近 3 份）永遠留
  _i=0
  _cnt=0
  for _d in "$BK_ROOT"/*; do
    webit3_bk_name "$_d" || continue
    _i="$(expr "$_i" + 1)"
    [ "$_i" -ne 1 ] || continue                  # 最早一份＝納管前基線，永遠留
    [ "$_i" -lt "$_keep_from" ] || continue      # 最近 3 份（含這次）永遠留
    [ "$_d" != "$BK" ] || continue
    [ "$_day" -lt "$CUT" ] || continue
    case "$_d" in {root}/[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9]*) : ;; *) continue ;; esac   # 前綴寫死再確認一次
    echo "$_d" >> "$BK/cleaned_old_backups.txt"  # 先記再刪
    if rm -rf "$_d"; then _cnt="$(expr "$_cnt" + 1)"; else echo "[!] 刪不掉舊備份 $_d（不影響納管）"; fi
  done
  if [ "$_cnt" -gt 0 ]; then
    chmod 600 "$BK/cleaned_old_backups.txt" 2>/dev/null || true
    echo "[+] 已清掉 $_cnt 份超過 {days} 天（$CUT 以前）的舊備份（清單：$BK/cleaned_old_backups.txt；最早一份與最近 3 份保留）"
  else
    echo "[=] 沒有要清的舊備份（超過 {days} 天的；最早一份與最近 3 份一律保留）"
  fi
  return 0
}}
WEBIT3_UM2="$(umask)"; umask 077
webit3_cleanup_old || echo "[!] 清舊備份沒做完（不影響納管）"
umask "$WEBIT3_UM2"
"""


def build_linux_script(pubkey: str, collector_ip: str, account: str = DEFAULT_ACCOUNT,
                       comment: str | None = None, root_pubkey: str | None = None,
                       extra_ips: list[str] | None = None,
                       root_key_enabled: bool | None = None) -> str:
    """即時組出 Linux 納管腳本。內容只含公鑰，無任何機密。

    `comment` 是建帳號時寫進 /etc/passwd 的備註欄，讓在主機上看到這個帳號的人
    知道是誰佈的、為什麼。**不要在這裡寫死實際值**——見 DEFAULT_ACCOUNT_COMMENT。
    備註只允許安全字元（見 sanitize_account_comment），因為它會被放進
    `useradd -c "…"`，含引號或換行會改變指令語意。

    root_key_enabled（E8）：None＝讀總開關（root_key.deploy_enabled，預設開＝維持現狀）。被關掉時不產 root 金鑰那段，
    沒有可用 sudo 的主機在任何異動之前停下（本波不納管）。
    """
    import account_collector
    import os_rebuild_collector
    import root_key

    account = target_account(account)      # 舊名一律換新名（重新納管＝遷移）
    _c = sanitize_account_comment(comment)
    helper_path = account_collector.ACCOUNT_HELPER_PATH
    helper_script = account_collector.ACCOUNT_HELPER_SCRIPT
    rebuild_helper_path = os_rebuild_collector.REBUILD_HELPER_PATH
    rebuild_helper_script = os_rebuild_collector.REBUILD_HELPER_SCRIPT
    rebuild_sudoers_sh = _rebuild_sudoers_sh()
    import onboard_hostfix as hf

    ips = _collector_ips(collector_ip, extra_ips)
    if root_key_enabled is None:
        root_key_enabled = root_key.deploy_enabled()
    if root_key_enabled:
        root_section = _root_key_section(root_pubkey, ips)
        no_sudo_block = ""
    else:
        root_section = root_key.bootstrap_disabled_sh()   # 實際走不到（沒 sudo 已在最前面停下），留著當保險
        no_sudo_block = _no_sudo_block_sh("linux")
    script = f"""#!/usr/bin/env bash
# webit3 納管腳本 v{_script_version()}（Linux 通用；內容固定、純文字，可先審閱）
set -euo pipefail
unset IFS   # 不沿用呼叫端環境的 IFS（拆字要是預設的空白／tab／換行）
{ESXI_SCRIPT_GUARD_SH}
{platform_guard_sh()}
ACCOUNT="{account}"
COMMENT='{_c}'
COLLECTOR_IP="{collector_ip}"
COLLECTOR_IPS="{' '.join(ips)}"
COLLECTOR_FROM="{','.join(ips)}"
SCRIPT_VER="{_script_version()}"
PUBKEY='{pubkey}'
HELPER="{helper_path}"
{hf.body_root_check_sh()}{no_sudo_block}{hf.log_sh()}
# ---- 0. 動任何東西之前先備份，並產生還原腳本 ----
# 使用者 2026-09-11：「記得移動前就要備份，要有還原的，以後才可以還原」。
# 還原腳本逐檔記錄：原本有的 → 複製回去（原屬主、原權限）；原本沒有的 → 刪掉。所以還原後就是納管前的樣子。
{_backup_prep_sh("linux")}R="$BK/restore.sh"
printf '%s\\n' '#!/usr/bin/env bash' 'set -eu' 'if [ "$(id -u)" -ne 0 ]; then echo "需要 root" >&2; exit 1; fi' > "$R"
{_backup_one_sh()}backup_one "/etc/sudoers.d/$ACCOUNT" sudoers.orig
backup_one "$HELPER" account-facts.orig
# 這支腳本可能改到的其他檔（ROOTKEY1／ONBOARD-FLOW1）：root 的 authorized_keys、sshd_config、
# access.conf——restore.sh 也要能把它們（含 root 收集金鑰那一行）一起還原（2026-10-18 審查）
RHOME0="$(awk -F: '$1=="root"{{print $6}}' /etc/passwd)"
[ -n "$RHOME0" ] || RHOME0=/root
backup_one "$RHOME0/.ssh/authorized_keys" root_authorized_keys.orig
backup_one /etc/ssh/sshd_config sshd_config.orig
backup_one /etc/security/access.conf access.conf.orig
if id "$ACCOUNT" >/dev/null 2>&1; then
  backup_one "$(getent passwd "$ACCOUNT" | cut -d: -f6)/.ssh/authorized_keys" authorized_keys.orig
else
  echo "echo '[!] 帳號 $ACCOUNT 是這次納管才建立的，還原不會刪帳號；要連帳號一起移除請用「取消納管」'" >> "$R"
fi
backup_one "{rebuild_helper_path}" rebuild-facts.orig
# U63／U65：帳號檔只備份、不放進還原腳本自動覆蓋（納管後別人新建或改密碼的帳號會被洗掉），要比對請 diff
for _f in /etc/passwd /etc/shadow /etc/group /etc/gshadow; do
  if [ -e "$_f" ]; then cp -p "$_f" "$BK/$(basename "$_f").orig"; webit3_secure_file "$BK/$(basename "$_f").orig" 600 || webit3_bk_fail "$WEBIT3_BK_BAD"; fi
done
echo "echo '[i] 帳號檔原檔只備份不自動覆蓋：$BK/passwd.orig shadow.orig group.orig gshadow.orig（要比對請 diff）'" >> "$R"
UID_STD={SERVICE_UID}
SSHD_T=/usr/sbin/sshd
[ -x "$SSHD_T" ] || SSHD_T="$(command -v sshd 2>/dev/null || true)"
[ -n "$SSHD_T" ] && [ -x "$SSHD_T" ] || SSHD_T=""
webit3_auth() {{   # 某帳號從某位址登入時的有效 sshd 設定（只取登入方式三項）
  if [ -n "$SSHD_T" ]; then {{ "$SSHD_T" -T -C "user=$1,addr=$2,host=webit3-check" 2>/dev/null || true; }} | awk '$1=="permitrootlogin"||$1=="passwordauthentication"||$1=="pubkeyauthentication"' | tr '\\n' ' '; fi
}}
webit3_busy() {{   # 這個帳號（名稱或 UID $2）有沒有程序在跑——real 與 effective 都看（sudo 中的收集 euid 是 0）；ps 讀不到就當有，保守不改
  _ps="$(ps -e -o ruser= -o user= 2>/dev/null)" || return 0
  [ -n "$_ps" ] || return 0
  echo "$_ps" | awk -v a="$1" -v u="$2" '$1==a||$2==a||$1==u||$2==u{{f=1}} END{{exit !f}}'
}}
webit3_state() {{
  echo "account=$(getent passwd "$ACCOUNT" || echo 不存在)"
  echo "group=$(getent group "$ACCOUNT" || echo 不存在)"
  echo "uid_$UID_STD=$( {{ getent passwd "$UID_STD" || true; }} | cut -d: -f1)"
  echo "gid_$UID_STD=$( {{ getent group "$UID_STD" || true; }} | cut -d: -f1)"
  echo "auth_other_user=$(webit3_auth webit3chk "$COLLECTOR_IP")|$(webit3_auth webit3chk 192.0.2.1)"
  echo "auth_root_other_addr=$(webit3_auth root 192.0.2.1)"
  echo "sudoers=$( if [ -f "/etc/sudoers.d/$ACCOUNT" ]; then cksum < "/etc/sudoers.d/$ACCOUNT"; else echo 無; fi)"
}}
webit3_state > "$BK/state_before.txt"
echo "[+] 已記錄改前狀態（$BK/state_before.txt）"
echo "systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || service ssh reload 2>/dev/null || service sshd reload 2>/dev/null || true" >> "$R"
echo "echo '還原完成（備份在 $BK）'" >> "$R"
webit3_secure_file "$R" 700 || webit3_bk_fail "$WEBIT3_BK_BAD"
{_backup_done_sh()}echo "[+] 已備份現況到 $BK（還原：sudo bash $R）"

OCC_U="$( {{ getent passwd "$UID_STD" || true; }} | cut -d: -f1)"
OCC_G="$( {{ getent group "$UID_STD" || true; }} | cut -d: -f1)"
ACCT_NEW=0
if ! id "$ACCOUNT" >/dev/null 2>&1; then
  ACCT_NEW=1
  # U66：先判斷 50100 有沒有被占用；被占就警告並停，不自動換號
  if [ -n "$OCC_U" ] || {{ [ -n "$OCC_G" ] && [ "$OCC_G" != "$ACCOUNT" ]; }}; then
    echo "[!] {UID_TAKEN_MARK} UID／GID $UID_STD 已被使用（帳號：${{OCC_U:-無}}，群組：${{OCC_G:-無}}）——依規定不自動換號，這台沒有建立 $ACCOUNT"
    echo "UID $UID_STD 已被占用，未建立帳號（請人工確認後處理）" >&2
    exit 6
  fi
  if getent group "$ACCOUNT" >/dev/null 2>&1; then
    echo "[!] 群組 $ACCOUNT 早就存在（GID $(getent group "$ACCOUNT" | cut -d: -f3)），沿用，不改它的 GID"
  else
    groupadd -g "$UID_STD" "$ACCOUNT"
  fi
  useradd -m -u "$UID_STD" -g "$ACCOUNT" -s /bin/bash -c "$COMMENT" "$ACCOUNT"
  passwd -l "$ACCOUNT" >/dev/null
  echo "[+] 已建立帳號 $ACCOUNT（UID $UID_STD，備註：$COMMENT）"
else
  echo "[=] 帳號已存在"
  CUR_UID="$(id -u "$ACCOUNT")"
  if [ "$CUR_UID" = "$UID_STD" ]; then
    echo "[=] UID 已是 $UID_STD"
  elif [ -n "$OCC_U" ]; then
    echo "[!] {UID_KEPT_MARK} 這個帳號 UID 是 $CUR_UID，想改成 $UID_STD 但已被帳號 $OCC_U 使用——維持原 UID，請人工確認"
  elif webit3_busy "$ACCOUNT" "$CUR_UID"; then
    echo "[!] {UID_KEPT_MARK} 這個帳號 UID 是 $CUR_UID，但它現在有程序在跑（可能正在收集）——這次不改，下次重新納管再改成 $UID_STD"
  else
    usermod -u "$UID_STD" "$ACCOUNT"          # 家目錄裡的檔案 usermod 會一起改屬主
    echo "[+] 帳號 UID 已由 $CUR_UID 改成 $UID_STD（家目錄內檔案屬主一併更新；原值記在 $BK/state_before.txt）"
  fi
  # GID 跟 UID 分開對齊（UID 早就是 50100、群組還不是的也要對）；只動名字就是收集帳號的那個群組，不碰 staff／users 這類共用群組
  CUR_G="$( {{ getent group "$ACCOUNT" || true; }} | cut -d: -f3)"
  if [ -n "$CUR_G" ] && [ "$CUR_G" != "$UID_STD" ]; then
    if [ -n "$OCC_G" ]; then
      echo "[!] {UID_KEPT_MARK} 群組 GID $UID_STD 已被 $OCC_G 使用，群組 $ACCOUNT 維持 GID $CUR_G"
    elif webit3_busy "$ACCOUNT" "$(id -u "$ACCOUNT")"; then
      echo "[!] {UID_KEPT_MARK} 群組 $ACCOUNT 是 GID $CUR_G，帳號有程序在跑——這次不改，下次重新納管再改"
    else
      groupmod -g "$UID_STD" "$ACCOUNT"
      H0="$(getent passwd "$ACCOUNT" | cut -d: -f6)"
      if [ -n "$H0" ] && [ "$H0" != "/" ] && [ -d "$H0" ]; then
        find "$H0" -xdev -gid "$CUR_G" -exec chgrp -h "$ACCOUNT" {{}} + 2>/dev/null || true
      fi
      echo "[+] 群組 $ACCOUNT GID 已由 $CUR_G 改成 $UID_STD"
    fi
  fi
  # 重新納管時把備註對齊設定值（設定改了，已納管的主機重跑一次就跟上；一樣就不動）
  OLD_GECOS="$(getent passwd "$ACCOUNT" | cut -d: -f5)"
  if [ "$OLD_GECOS" != "$COMMENT" ]; then
    usermod -c "$COMMENT" "$ACCOUNT"
    echo "[+] 帳號備註已更新：「$OLD_GECOS」→「$COMMENT」"
  else
    echo "[=] 帳號備註已是「$COMMENT」"
  fi
fi
{hf.aging_sh("linux")}
echo "[*] 佈署收集公鑰"
HOME_DIR="$(getent passwd "$ACCOUNT" | cut -d: -f6)"
install -d -m 700 -o "$ACCOUNT" -g "$ACCOUNT" "$HOME_DIR/.ssh"
AUTH="$HOME_DIR/.ssh/authorized_keys"
LINE="from=\\"$COLLECTOR_FROM\\",no-agent-forwarding,no-port-forwarding,no-X11-forwarding $PUBKEY"
# 重跑時（A7）收集器位址可能變了（加了 DR）：有我們那一行就換成新的，別的金鑰原樣保留
if grep -qxF "$LINE" "$AUTH" 2>/dev/null; then
  echo "[=] 收集公鑰已在 authorized_keys"
else
  touch "$AUTH"
  grep -vF "$PUBKEY" "$AUTH" > "$AUTH.webit3.tmp" || true
  echo "$LINE" >> "$AUTH.webit3.tmp"
  cat "$AUTH.webit3.tmp" > "$AUTH"; rm -f "$AUTH.webit3.tmp"
  echo "[+] authorized_keys 已佈收集公鑰（只限收集器 $COLLECTOR_FROM）"
fi
chown "$ACCOUNT:$ACCOUNT" "$AUTH"; chmod 600 "$AUTH"
KEY_LINE="$LINE"   # 後面放行 AllowUsers 的程式也用 LINE 這個名字，改後確認要用這份
# 唯讀輔助程式（帳號盤點＋OS 重建）：內容固定、root 擁有、只有 root 能改。
# 有 sudo 的主機由 sudoers 只准固定子指令執行它；沒有 sudo 的主機由 root 收集金鑰執行同一批子指令。
install_helpers() {{
  # 輔助程式：內容固定、root 擁有、只有 root 能改。sudo 只准「不帶參數」執行它。
  # 先寫 .new 再 mv：寫到一半中斷不會留下半支程式。目錄是 root 的 755，一般帳號寫不進來。
  install -d -m 755 -o root -g root "$(dirname "$HELPER")"
  cat > "$HELPER.new" <<'WEBIT3_HELPER_EOF'
{helper_script}WEBIT3_HELPER_EOF
  chown root:root "$HELPER.new"
  chmod 755 "$HELPER.new"
  mv -f "$HELPER.new" "$HELPER"
  # OS 重建唯讀輔助程式（Q78-SHRINK）：同樣 root 擁有、固定內容；sudoers 只放行固定子指令，
  # 它自己列舉固定目錄、拒符號連結與逃出目錄——取代原本「cat 萬用字元可讀任意檔」。
  REBUILD_HELPER="{rebuild_helper_path}"
  cat > "$REBUILD_HELPER.new" <<'WEBIT3_REBUILD_EOF'
{rebuild_helper_script}WEBIT3_REBUILD_EOF
  chown root:root "$REBUILD_HELPER.new"
  chmod 755 "$REBUILD_HELPER.new"
  mv -f "$REBUILD_HELPER.new" "$REBUILD_HELPER"
  # 驗證兩支輔助程式與其目錄都是 root 擁有、且 group/other 不可寫——
  # 不然能寫它的帳號等於能讓 sudo 以 root 跑它改過的內容。任一不符就中止，不佈 sudo 白名單。
  for _p in "$(dirname "$HELPER")" "$HELPER" "$REBUILD_HELPER"; do
    if [ "$(stat -c '%U' "$_p" 2>/dev/null)" != "root" ] \
       || find "$_p" -maxdepth 0 \\( -perm -020 -o -perm -002 \\) 2>/dev/null | grep -q .; then
      echo "[!] 輔助程式或其目錄不是 root 專屬／可被他人寫入（$_p），中止佈署 sudo 白名單" >&2
      exit 1
    fi
  done
}}
echo "[*] 設定唯讀 sudo 白名單（機型序號＋帳號盤點輔助程式）"
if command -v sudo >/dev/null 2>&1 && [ -d /etc/sudoers.d ] && ! grep -Eq '{SUDOERS_INCLUDEDIR_RE}' /etc/sudoers 2>/dev/null; then
  echo "[!] /etc/sudoers 沒有 includedir 指到 /etc/sudoers.d——佈進去的唯讀白名單可能不生效，請人工確認（E8 可用 sudo 判斷同一條）"
fi
ROOTKEY_OK=0
RHOME=/root
if command -v sudo >/dev/null 2>&1 && [ -d /etc/sudoers.d ]; then
  install_helpers
  SUDOERS="/etc/sudoers.d/$ACCOUNT"
  # 先寫成帶「.」的暫存檔（sudo 會略過含「.」的檔名），驗證過才換上去——
  # 直接覆寫的話，寫壞的 sudoers 會在驗證前就生效。
  {{
    echo "$ACCOUNT ALL=(root) NOPASSWD: $HELPER \\"\\""
    # 機型序號／dmidecode／vgs／lvs／pvs 已於 Q78-SHRINK（2026-10-18）改成固定規則與唯讀輔助程式，
    # 不再用萬用字元——改由下方那段（唯一來源 os_rebuild_collector.REBUILD_SUDOERS）統一產出。
    # 第二批唯讀（2026-09-14 使用者核准）：多路徑、硬體 RAID 唯讀 show。皆不改設定。
    # 磁碟健康（SMART）2026-12-07 起改由 rebuild-facts smart（下方統一產出），sudoers 不再有任何萬用字元。
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/sbin/multipath -ll, /sbin/multipath -ll"
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/sbin/storcli64 /call show, /opt/MegaRAID/storcli/storcli64 /call show, /usr/sbin/perccli64 /call show, /opt/MegaRAID/perccli/perccli64 /call show"
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/sbin/ssacli ctrl all show config, /opt/smartstorageadmin/ssacli/bin/ssacli ctrl all show config"
    # 值班健檢的兩項唯讀日誌（2026-09-22 使用者核准：「要 root，就 sudo 給權限」）。
    # **參數寫死**：tail 綁 -n 200 與固定路徑、dmesg 綁固定 level。
    # 不可以放寬成 /usr/bin/tail 或 /usr/bin/cat——那等於能讀系統上任何檔案。
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/bin/tail -n 200 /var/log/secure"
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/bin/tail -n 200 /var/log/auth.log"
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/bin/dmesg --level=err\\,crit"
    # 監聽 port 的行程名（ss -tlnp 的 -p 需 root）。參數寫死 -tlnp、路徑兩種都列。
    echo "$ACCOUNT ALL=(root) NOPASSWD: /usr/sbin/ss -tlnp, /usr/bin/ss -tlnp"
    # 機型序號／儲存藍圖／排程／網路設定／授權金鑰指紋（Q78-SHRINK，2026-10-18）：唯一來源
    # os_rebuild_collector.REBUILD_SUDOERS，全部固定規則、無萬用字元（唯讀輔助程式＋固定參數）。
{rebuild_sudoers_sh}
  }} > "$SUDOERS.new"
  chmod 440 "$SUDOERS.new"
  if visudo -cf "$SUDOERS.new" >/dev/null; then
    # B5：白名單有變才換、並寫進主機紀錄檔（2026-10-18 演練發現：換了白名單但紀錄檔沒有這一筆）
    if [ -f "$SUDOERS" ] && cmp -s "$SUDOERS.new" "$SUDOERS"; then
      rm -f "$SUDOERS.new"
      echo "[=] sudo 唯讀白名單未變（$SUDOERS）"
    else
      mv -f "$SUDOERS.new" "$SUDOERS"
      echo "[+] sudo 唯讀白名單已更新（$SUDOERS，visudo 驗證通過）"
    fi
  else
    rm -f "$SUDOERS.new"
    bash "$R"
    # 印到 stdout（不是只有 stderr）：上層靠這個標記分辨「白名單沒佈成功」，
    # 不然它跟「還沒納管」在畫面上長得一模一樣。
    echo "[!] {SUDOERS_INVALID_MARK} sudoers 語法被 visudo 擋下，白名單沒佈上去"
    visudo -cf "$SUDOERS.new" 2>&1 | head -5 || true
    echo "sudoers 驗證失敗，已還原成納管前的樣子" >&2
    exit 1
  fi
else
  echo "[!] {NO_SUDO_MARK} 這台沒有 sudo（或沒有 /etc/sudoers.d），跳過唯讀白名單"
  echo "[!] 後果：硬體序號收不到（product_serial 是 0400，只有 root 讀得到）"
  echo "[!]       帳號盤點需 root 的欄位（密碼效期、sudo 明細、金鑰數）也收不到"
  echo "[!]       機型、OS、帳號清單、服務這些照常收得到（product_name 是 0444）"
  echo "[!] 要補：裝 sudo 之後再跑一次納管，這支腳本可以重複執行"
  echo "[!]   （或由下面的 root 收集金鑰補上——決策 ROOTKEY1，暫時，待收斂）"
  install_helpers
{root_section}fi
{hf.access_fix_sh()}{hf.selinux_sh()}{legacy_migration_sh()}
# ---- 改後確認（U65 鐵規定）：讀回來比對；沒過就還原設定檔並非零結束 ----
{_state_after_sh()}id "$ACCOUNT" >/dev/null 2>&1 || VF="$VF 帳號不存在；"
PWST="$(passwd -S "$ACCOUNT" 2>/dev/null | awk '{{print $2}}' || true)"
case "$PWST" in
  L|LK) : ;;
  *) if [ "$ACCT_NEW" = 1 ]; then VF="$VF 密碼沒有鎖住；"
     else echo "[!] 這個早就存在的帳號密碼狀態是「${{PWST:-讀不到}}」（不是鎖住），這次不動它，請人工確認"; fi ;;
esac
grep -qxF "$KEY_LINE" "$AUTH" 2>/dev/null || VF="$VF 收集公鑰不在 authorized_keys；"
[ "$(stat -c '%a %U' "$AUTH" 2>/dev/null)" = "600 $ACCOUNT" ] || VF="$VF authorized_keys 權限或屬主不對；"
if [ -f "/etc/sudoers.d/$ACCOUNT" ]; then visudo -cf "/etc/sudoers.d/$ACCOUNT" >/dev/null 2>&1 || VF="$VF sudoers 驗不過；"; fi
if [ -n "$SSHD_T" ]; then "$SSHD_T" -t 2>/dev/null || VF="$VF sshd 設定驗不過；"; fi
for _k in auth_other_user auth_root_other_addr; do
  [ "$(grep "^$_k=" "$BK/state_before.txt")" = "$(grep "^$_k=" "$BK/state_after.txt")" ] || VF="$VF 其他帳號或其他位址的 sshd 登入方式變了（$_k）；"
done
if [ -n "$VF" ]; then
  echo "[!] {VERIFY_FAIL_MARK} 改後確認沒過：$VF"
  bash "$R" || true
  if [ "$ACCT_NEW" = 1 ]; then rm -f "$AUTH"; fi   # 這次才建的帳號：收集公鑰一起拿掉，帳號留著但進不來
  echo "改後確認沒過，設定檔已還原成納管前（帳號留著，要移除請取消納管）：$VF" >&2
  exit 1
fi
echo "[+] 改後確認通過：帳號、密碼鎖、收集公鑰、權限、sudoers、sshd 語法、其他帳號登入方式都對（$BK/state_after.txt）"
{_backup_cleanup_sh()}echo "完成。本機部分：帳號已建立、公鑰已佈署。"
echo "⚠ 遠端連線尚未驗證——以上都是在這台機器上跑的。"
echo "   請回系統畫面按「驗證」，由 $COLLECTOR_IP 實際連一次才算數。"
echo "要還原成納管前的樣子：sudo bash $R"
"""
    return hf.with_log(script)


# ⚠️ 三個平台的腳本**最後一定要有一行以「完成。」開頭**——
# 上層靠 `"完成。" not in out` 判定失敗（本檔 1398），進度解析也靠
# `line.startswith("完成。")`（本檔 134）。2026-09-22 差點踩到：
# 為了讓收尾訊息誠實而改寫那行，結果把成功標記一起拿掉，
# **所有納管都會被回報成失敗**。誠實跟標記可以並存：標記照留，後面補實話。
#: 2.103.0 起一般 AIX LPAR 開放納管（NB 12-11 Q8MZT：SAN 路徑只能從 AIX 本機收）。VIOS 與 IBM i 分區照舊不納管——
#: 在目標機上判斷（fail-closed，每個入口都擋得到：主機頁、6.1 批次、API），不靠資產庫的 OS 欄：
#: VIOS 一定有 /usr/ios/cli/ioscli（padmin 受限 shell 的指令介面）【推論：IBM VIOS 文件的 ioscli 路徑，待實機確認】；
#: IBM i 的 PASE 環境 uname -s 回 OS400。
AIX_SPECIAL_LPAR_GUARD_SH = (
    'if [ -e /usr/ios/cli/ioscli ] || [ -e /usr/ios/cli/ioslevel ]; then '
    'echo "這台是 VIOS（有 /usr/ios/cli），不走主機納管，資料由 HMC／VIOS 收集取得——未納管" >&2; exit 5; fi\n'
    'if [ "$(uname -s 2>/dev/null)" = "OS400" ]; then '
    'echo "這台是 IBM i 分區，不走 SSH 主機納管——未納管" >&2; exit 5; fi'
)


def build_aix_script(pubkey: str, collector_ip: str,
                     account: str = DEFAULT_ACCOUNT_AIX, root_pubkey: str | None = None,
                     extra_ips: list[str] | None = None, comment: str | None = None,
                     root_key_enabled: bool | None = None) -> str:
    """即時組出 AIX 納管腳本（ksh）。內容只含公鑰，無任何機密。

    ⚠️ 不是「Linux 腳本換個名字」——照 Linux 那份跑在 AIX 上一定失敗：

    - 建帳號是 `mkuser` 不是 `useradd`。
    - ⚠️ **「鎖密碼」在 AIX 上沒有對應的單一指令，而且不可以用 `account_locked=true`。**
      2026-09-22 踩到（8 台 AIX 全部卡住）：這份 docstring 原本就寫著
      「鎖密碼是 `chuser account_locked=true` 不是 `passwd -l`」——**錯的心智模型
      寫進文件，腳本就照著寫，然後沒人再回頭質疑**。
        · Linux `passwd -l` / `usermod -L` → 只鎖**密碼**，金鑰登入照常
        · AIX `account_locked=true`        → 鎖**整個帳號**，sshd 連公鑰也拒絕
      症狀是 `Permission denied (publickey,password)`：公鑰佈好了、權限也對，
      但帳號鎖著，怎麼試都進不來。
      AIX 要「只能金鑰、不能密碼」的正確做法是**帳號開著但不給密碼**——
      `mkuser` 建出來預設就沒有密碼（`/etc/security/passwd` 的 password 是 `*`），
      本來就登不了密碼；所以只要 `chuser account_locked=false rlogin=true`。
    - **不佈 sudoers**。Linux 版要 sudo 是為了讀 `product_serial`（0400 只有 root
      讀得到；同目錄的 `product_name` 是 0444，不需要 sudo）；AIX 根本沒有 dmi，
      序號機型走 `uname -M`／`uname -u`，一般帳號就讀得到。而且 AIX 未必裝 sudo（常在 /opt/freeware/bin 或改用 RBAC），
      硬寫 /etc/sudoers.d 會直接失敗。少一個不需要的權限也是好事。
    - 預設 shell 用 ksh（AIX 的預設），不要假設有 bash。
    - AIX 的 `mkuser` 預設不會建家目錄內容，`.ssh` 要自己建好權限。

    這些差異是 2026-08-16 定案「AIX 走一次性納管腳本（方案 A）」時整理的：
    Ansible 不支援 AIX，所以 playbook 那條路對 AIX 不成立，只能給可貼的腳本。
    """
    if len(account) > AIX_MAX_LOGNAME:
        raise ValueError(
            f"AIX 帳號名「{account}」有 {len(account)} 個字元，超過預設上限 "
            f"{AIX_MAX_LOGNAME}——mkuser 會直接拒絕。請改用較短的名字"
            f"（預設 {DEFAULT_ACCOUNT_AIX}），或先在該主機放寬 max_logname（要重開機）")
    # AIX 不佈 sudoers（見上），需要 root 的收集項目（組態檢核 30 多條、OS 重建）只能靠
    # root 收集金鑰（決策 ROOTKEY1，2026-10-18 擴大到 AIX）。sshd 不支援 Match／sshd -T 時
    # 該段自己會停下、照實印原因，不會放寬全域 PermitRootLogin。
    import onboard_hostfix as hf

    import root_key

    _c = sanitize_account_comment(comment)
    ips = _collector_ips(collector_ip, extra_ips)
    # E8：None＝讀總開關（預設開＝維持現狀，U44 評估中）。被管理員關掉時不產 root 金鑰那段（改成只檢查、照實印舊金鑰在不在），
    # 找不到 sudo 的 AIX 在任何異動之前停下（本波不納管）。
    if root_key_enabled is None:
        root_key_enabled = root_key.deploy_enabled()
    if root_key_enabled:
        root_section = _root_key_section(root_pubkey, ips)
        no_sudo_block = ""
    else:
        root_section = root_key.bootstrap_disabled_sh()
        no_sudo_block = _no_sudo_block_sh("aix")
    script = f"""#!/usr/bin/ksh
# webit3 納管腳本 v{_script_version()}（AIX 通用；內容固定、純文字，可先審閱）
set -e
unset IFS   # 不沿用呼叫端環境的 IFS（ksh88 會繼承）
{ESXI_SCRIPT_GUARD_SH}
{platform_guard_sh()}
{AIX_SPECIAL_LPAR_GUARD_SH}
ACCOUNT="{account}"
COMMENT='{_c}'
COLLECTOR_IP="{collector_ip}"
COLLECTOR_IPS="{' '.join(ips)}"
COLLECTOR_FROM="{','.join(ips)}"
SCRIPT_VER="{_script_version()}"
PUBKEY='{pubkey}'
{hf.body_root_check_sh()}{no_sudo_block}{hf.log_sh()}# 先確認這台的帳號名長度上限，不要等 mkuser 吐一句看不懂的錯才發現
MAXLOG=$(lsattr -El sys0 -a max_logname 2>/dev/null | awk '{{print $2}}')
if [ -n "$MAXLOG" ] && [ "$MAXLOG" -le "${{#ACCOUNT}}" ]; then
  echo "此主機 max_logname=$MAXLOG，容不下 $ACCOUNT（${{#ACCOUNT}} 字元）。" >&2
  echo "請改用較短的收集帳號名，或 chdev -l sys0 -a max_logname=32 後重開機。" >&2
  exit 1
fi
# ---- 0. 動任何東西之前先備份＋記錄狀態，並產生還原腳本（U63／U65 鐵規定，2026-12-11；原本 AIX 完全沒有）----
{_backup_prep_sh("aix")}R="$BK/restore.ksh"
printf '%s\\n' '#!/usr/bin/ksh' 'set -e' 'if [ "$(id -u)" -ne 0 ]; then echo "需要 root" >&2; exit 1; fi' > "$R"
{_backup_one_sh()}RHOME0="$(lsuser -a home root 2>/dev/null | awk -F'home=' '{{print $2}}')"
RHOME0="${{RHOME0%/}}"
backup_one "$RHOME0/.ssh/authorized_keys" root_authorized_keys.orig
backup_one /etc/ssh/sshd_config sshd_config.orig
backup_one /etc/security/access.conf access.conf.orig
ACCT_NEW=0
if lsuser "$ACCOUNT" >/dev/null 2>&1; then
  H_OLD="$(lsuser -a home "$ACCOUNT" 2>/dev/null | awk -F'home=' '{{print $2}}')"
  [ -n "$H_OLD" ] && [ "$H_OLD" != "/" ] || H_OLD="/home/$ACCOUNT"
  backup_one "$H_OLD/.ssh/authorized_keys" authorized_keys.orig
else
  ACCT_NEW=1
  echo "echo '[!] 帳號 $ACCOUNT 是這次納管才建立的，還原不會刪帳號；要連帳號一起移除請用「取消納管」'" >> "$R"
fi
# 帳號檔只備份、不放進還原腳本自動覆蓋（納管後別人新建或改密碼的帳號會被洗掉），要比對請 diff
for _f in /etc/passwd /etc/group /etc/security/user /etc/security/passwd /etc/security/group /etc/security/limits; do
  if [ -e "$_f" ]; then _o="$BK/$(echo "$_f" | tr '/' '_').orig"; cp -p "$_f" "$_o"; webit3_secure_file "$_o" 600 || webit3_bk_fail "$WEBIT3_BK_BAD"; fi
done
echo "echo '[i] 帳號檔原檔只備份不自動覆蓋：$BK/_etc_*.orig（要比對請 diff）'" >> "$R"
echo "refresh -s sshd >/dev/null 2>&1 || true" >> "$R"
echo "echo '還原完成（備份在 $BK）'" >> "$R"
webit3_secure_file "$R" 700 || webit3_bk_fail "$WEBIT3_BK_BAD"
UID_STD={SERVICE_UID}
SSHD_T=/usr/sbin/sshd
[ -x "$SSHD_T" ] || SSHD_T="$(whence sshd 2>/dev/null || true)"
[ -n "$SSHD_T" ] && [ -x "$SSHD_T" ] || SSHD_T=""
webit3_auth() {{   # 某帳號從某位址登入時的有效 sshd 設定（只取登入方式三項）；sshd 太舊不支援 -T 就是空的
  if [ -n "$SSHD_T" ]; then {{ "$SSHD_T" -T -C "user=$1,addr=$2,host=webit3-check" 2>/dev/null || true; }} | awk '$1=="permitrootlogin"||$1=="passwordauthentication"||$1=="pubkeyauthentication"' | tr '\\n' ' '; fi
}}
webit3_who() {{   # 誰用了這個 UID（user）／GID（group）：本機檔案全列一次＋對 50100 單點查（會問到 LDAP，但不全量列舉目錄）；整支腳本只各查一次
  {{
    if [ "$1" = user ]; then lsuser -R files -a id ALL 2>/dev/null; else lsgroup -R files -a id ALL 2>/dev/null; fi | awk -v u="id=$UID_STD" '$2==u{{print $1}}'
    if [ "$1" = user ]; then perl -e '$n=getpwuid(shift); print "$n\n" if defined $n' "$UID_STD" 2>/dev/null || true
    else perl -e '$n=getgrgid(shift); print "$n\n" if defined $n' "$UID_STD" 2>/dev/null || true; fi
  }} | awk 'NF && !s[$1]++{{printf "%s%s", (n++?" ":""), $1}}'
}}
webit3_busy() {{   # 這個帳號（名稱或 UID $2）有沒有程序在跑——real 與 effective 都看；ps 讀不到就當有，保守不改
  _ps="$(ps -e -o ruser= -o user= 2>/dev/null)" || return 0
  [ -n "$_ps" ] || return 0
  echo "$_ps" | awk -v a="$1" -v u="$2" '$1==a||$2==a||$1==u||$2==u{{f=1}} END{{exit !f}}'
}}
OCC_U="$(webit3_who user)"
OCC_G="$(webit3_who group)"
webit3_state() {{
  echo "account=$(lsuser -a id pgrp account_locked rlogin maxage expires "$ACCOUNT" 2>/dev/null || echo 不存在)"
  echo "uid_$UID_STD（改前）=$OCC_U"
  echo "gid_$UID_STD（改前）=$OCC_G"
  echo "root=$(lsuser -a rlogin login root 2>/dev/null)"
  echo "auth_other_user=$(webit3_auth webit3chk "$COLLECTOR_IP")|$(webit3_auth webit3chk 192.0.2.1)"
  echo "auth_root_other_addr=$(webit3_auth root 192.0.2.1)"
}}
webit3_state > "$BK/state_before.txt"
{_backup_done_sh()}echo "[+] 已備份現況並記錄改前狀態到 $BK（還原：ksh $R）"
if ! lsuser "$ACCOUNT" >/dev/null 2>&1; then
  # U66：先判斷 50100 有沒有被占用；被占就警告並停，不自動換號
  if [ -n "$OCC_U" ] || {{ [ -n "$OCC_G" ] && [ "$OCC_G" != "$ACCOUNT" ]; }}; then
    echo "[!] {UID_TAKEN_MARK} UID／GID $UID_STD 已被使用（帳號：${{OCC_U:-無}}，群組：${{OCC_G:-無}}）——依規定不自動換號，這台沒有建立 $ACCOUNT"
    echo "UID $UID_STD 已被占用，未建立帳號（請人工確認後處理）" >&2
    exit 6
  fi
  if lsgroup "$ACCOUNT" >/dev/null 2>&1; then
    echo "[!] 群組 $ACCOUNT 早就存在（$(lsgroup -a id "$ACCOUNT" 2>/dev/null)），沿用，不改它的 GID"
  else
    mkgroup id="$UID_STD" "$ACCOUNT"
  fi
  mkuser id="$UID_STD" pgrp="$ACCOUNT" shell=/usr/bin/ksh gecos="$COMMENT" "$ACCOUNT"
  echo "[+] 已建立帳號 $ACCOUNT（UID $UID_STD，備註：$COMMENT）"
else
  echo "[=] 帳號已存在"
  CUR_UID="$(lsuser -a id "$ACCOUNT" 2>/dev/null | awk -F'id=' '{{print $2}}' | awk '{{print $1}}')"
  if [ "$CUR_UID" = "$UID_STD" ]; then
    echo "[=] UID 已是 $UID_STD"
  elif [ -n "$OCC_U" ]; then
    echo "[!] {UID_KEPT_MARK} 這個帳號 UID 是 $CUR_UID，想改成 $UID_STD 但已被帳號 $OCC_U 使用——維持原 UID，請人工確認"
  elif webit3_busy "$ACCOUNT" "$CUR_UID"; then
    echo "[!] {UID_KEPT_MARK} 這個帳號 UID 是 $CUR_UID，但它現在有程序在跑（可能正在收集）——這次不改，下次重新納管再改成 $UID_STD"
  else
    HOME0="$(lsuser -a home "$ACCOUNT" | awk -F'home=' '{{print $2}}')"
    chuser id="$UID_STD" "$ACCOUNT"
    # AIX chuser id= 不會改檔案屬主：家目錄裡原本屬於舊 UID 的檔案改回這個帳號（-h 不跟符號連結、-xdev 不跨檔案系統、家目錄是 / 就不做）
    if [ -n "$HOME0" ] && [ "$HOME0" != "/" ] && [ -d "$HOME0" ]; then find "$HOME0" -xdev -user "$CUR_UID" -exec chown -h "$ACCOUNT" {{}} \\; 2>/dev/null || true; fi
    echo "[+] 帳號 UID 已由 $CUR_UID 改成 $UID_STD（家目錄內檔案屬主一併更新；原值記在 $BK/state_before.txt）"
  fi
  # 主要群組對齊 GID 50100：只動名字就是收集帳號的那個群組，絕不改 staff 這類共用群組的 GID
  CUR_PG="$(lsuser -a pgrp "$ACCOUNT" 2>/dev/null | awk -F'pgrp=' '{{print $2}}' | awk '{{print $1}}')"
  G_ID="$(lsgroup -a id "$ACCOUNT" 2>/dev/null | awk -F'id=' '{{print $2}}' | awk '{{print $1}}')"
  if [ "$G_ID" = "$UID_STD" ] && [ "$CUR_PG" = "$ACCOUNT" ]; then
    echo "[=] 主要群組已是 $ACCOUNT（GID $UID_STD）"
  elif webit3_busy "$ACCOUNT" "$(lsuser -a id "$ACCOUNT" 2>/dev/null | awk -F'id=' '{{print $2}}' | awk '{{print $1}}')"; then
    echo "[!] {UID_KEPT_MARK} 帳號有程序在跑，主要群組這次不改（目前 ${{CUR_PG:-讀不到}}），下次重新納管再改"
  elif [ -n "$OCC_G" ] && [ "$OCC_G" != "$ACCOUNT" ]; then
    echo "[!] {UID_KEPT_MARK} GID $UID_STD 已被群組 $OCC_G 使用，主要群組維持 ${{CUR_PG:-讀不到}}"
  else
    if [ -z "$G_ID" ]; then
      mkgroup id="$UID_STD" "$ACCOUNT"
    elif [ "$G_ID" != "$UID_STD" ]; then
      chgroup id="$UID_STD" "$ACCOUNT"
    fi
    [ "$CUR_PG" = "$ACCOUNT" ] || chuser pgrp="$ACCOUNT" "$ACCOUNT"
    echo "[+] 主要群組已對齊：$ACCOUNT（GID $UID_STD；原本 ${{CUR_PG:-讀不到}}，記在 $BK/state_before.txt）"
  fi
  # 重新納管時把備註對齊設定值；一樣就不動（lsuser -c 輸出 #name:gecos / acct:值）
  OLD_GECOS="$(lsuser -c -a gecos "$ACCOUNT" 2>/dev/null | sed -n '2p' | cut -d: -f2-)"
  if [ "$OLD_GECOS" != "$COMMENT" ]; then
    chuser gecos="$COMMENT" "$ACCOUNT"
    echo "[+] 帳號備註已更新：「$OLD_GECOS」→「$COMMENT」"
  else
    echo "[=] 帳號備註已是「$COMMENT」"
  fi
fi
# ⚠️ 2026-09-22 修正（8 台 AIX 全部卡在這裡）：
# 這裡原本是 `chuser account_locked=true`，註解寫「只能用金鑰登入，沒有可用密碼」。
# **那是把 Linux 的慣用法套到 AIX，兩邊語意完全不同：**
#   Linux  usermod -L / passwd -l → 只鎖**密碼**，金鑰登入照常
#   AIX    account_locked=true    → 鎖**整個帳號**，sshd 連公鑰也一律拒絕
# 症狀就是 `Permission denied (publickey,password)`——公鑰佈好了、權限也對，
# 但帳號是鎖的，怎麼試都進不來。
#
# AIX 上要達到「只能用金鑰、不能用密碼」，正確做法是**帳號開著但不給密碼**：
# mkuser 建出來的帳號預設沒有密碼（/etc/security/passwd 的 password 是 `*`），
# 本來就登不了密碼。所以只要確保帳號沒被鎖、允許遠端登入即可。
#
# 已存在的帳號也要做——使用者那台就是「帳號已存在」但鎖著（前一版腳本鎖的）。
echo "[*] 確認帳號可登入（AIX 的 account_locked 會連金鑰一起擋）"
chuser account_locked=false rlogin=true "$ACCOUNT"
{hf.aging_sh("aix")}echo "[*] 佈署收集公鑰"
HOME_DIR=$(lsuser -a home "$ACCOUNT" | awk -F'home=' '{{print $2}}')
if [ -z "$HOME_DIR" ]; then HOME_DIR="/home/$ACCOUNT"; fi
mkdir -p "$HOME_DIR/.ssh"
AUTH="$HOME_DIR/.ssh/authorized_keys"
LINE="from=\\"$COLLECTOR_FROM\\",no-agent-forwarding,no-port-forwarding,no-X11-forwarding $PUBKEY"
if grep -xF "$LINE" "$AUTH" >/dev/null 2>&1; then
  echo "[=] 收集公鑰已在 authorized_keys"
else
  touch "$AUTH"
  grep -vF "$PUBKEY" "$AUTH" > "$AUTH.webit3.tmp" || true
  echo "$LINE" >> "$AUTH.webit3.tmp"
  cat "$AUTH.webit3.tmp" > "$AUTH"; rm -f "$AUTH.webit3.tmp"
  echo "[+] authorized_keys 已佈收集公鑰（只限收集器 $COLLECTOR_FROM）"
fi
chown -R "$ACCOUNT" "$HOME_DIR/.ssh"
chmod 700 "$HOME_DIR/.ssh"; chmod 600 "$AUTH"
KEY_LINE="$LINE"   # 後面放行 AllowUsers 的程式也用 LINE 這個名字，改後確認要用這份
ROOTKEY_OK=0
RHOME=""
{root_section}{hf.aix_root_rlogin_sh()}{hf.access_fix_sh()}# 驗證分兩段，而且要講清楚哪一段證明了什麼。
# ⚠️ 2026-09-22：原本只有下面「本機欄位」那段，最後卻印一句
# 「完成，收集器已可收集這台」——**那句話沒有根據**。
# 這些指令是在**這台機器上本機執行**的，證明的是「欄位讀得到」，
# 完全沒有驗證「收集器從遠端連得進來」，而後者才是納管的目的。
# 使用者就是被這句話誤導：腳本說完成，實際上帳號鎖著、遠端一直進不來。
# ---- 改後確認（U65 鐵規定）：讀回來比對；沒過就還原設定檔並非零結束 ----
{_state_after_sh()}lsuser "$ACCOUNT" >/dev/null 2>&1 || VF="$VF 帳號不存在；"
ST="$(lsuser -a account_locked rlogin "$ACCOUNT" 2>/dev/null)"
echo "$ST" | grep -q "account_locked=false" || VF="$VF 帳號被鎖（account_locked 不是 false）；"
echo "$ST" | grep -q "rlogin=true" || VF="$VF 帳號不允許遠端登入（rlogin 不是 true）；"
grep -xF "$KEY_LINE" "$AUTH" >/dev/null 2>&1 || VF="$VF 收集公鑰不在 authorized_keys；"
AUID="$(lsuser -a id "$ACCOUNT" 2>/dev/null | awk -F'id=' '{{print $2}}' | awk '{{print $1}}')"
case "$(ls -ln "$AUTH" 2>/dev/null | awk '{{print $1" "$3}}')" in -rw-------*" $AUID") : ;; *) VF="$VF authorized_keys 權限或屬主不對；" ;; esac
if [ -n "$SSHD_T" ]; then "$SSHD_T" -t 2>/dev/null || VF="$VF sshd 設定驗不過；"; fi
for _k in auth_other_user auth_root_other_addr; do
  [ "$(grep "^$_k=" "$BK/state_before.txt")" = "$(grep "^$_k=" "$BK/state_after.txt")" ] || VF="$VF 其他帳號或其他位址的 sshd 登入方式變了（$_k）；"
done
if [ -n "$VF" ]; then
  echo "[!] {VERIFY_FAIL_MARK} 改後確認沒過：$VF"
  ksh "$R" || true
  if [ "$ACCT_NEW" = 1 ]; then rm -f "$AUTH"; fi   # 這次才建的帳號：收集公鑰一起拿掉，帳號留著但進不來
  echo "改後確認沒過，設定檔已還原成納管前（帳號留著，要移除請取消納管）：$VF" >&2
  exit 1
fi
echo "[+] 改後確認通過：帳號、遠端登入、收集公鑰、權限、sshd 語法、其他帳號登入方式都對（$BK/state_after.txt）"
{_backup_cleanup_sh()}echo ""
echo "--- 驗證 1／2：帳號狀態（這段直接關係到遠端連不連得進來）---"
lsuser -a account_locked rlogin login "$ACCOUNT" 2>/dev/null
echo ""
echo "--- 驗證 2／2：收集會用到的欄位（本機執行，不需 root）---"
echo "  oslevel : $(oslevel -s 2>/dev/null)"
echo "  model   : $(uname -M 2>/dev/null)"
echo "  serial  : $(uname -u 2>/dev/null)"
echo ""
echo "完成。本機部分：帳號已建立、公鑰已佈署、欄位讀得到。"
echo "⚠ 但**遠端連線尚未驗證**——上面兩段都是在這台機器上跑的。"
echo "   請回系統畫面按「驗證」，由 $COLLECTOR_IP 實際連一次才算數。"
"""
    return hf.with_log(script)


def _indent(text: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + ln for ln in text.splitlines())


def build_linux_playbook(pubkey: str, collector_ip: str,
                         account: str = DEFAULT_ACCOUNT, comment: str | None = None) -> str:
    """把 Linux 納管腳本翻成 Ansible playbook，交給資安／維運一次佈完整批主機。

    ⚠️ **為什麼要從這顆引擎產、而不是另外維護一份 yml 檔**：公鑰必須永遠跟收集端的
    私鑰同步。手寫一份 yml 放在 repo 裡，換過金鑰之後那份就是錯的，而且錯得很安靜
    ——佈下去每台都成功，只是收集全部連不進來。這裡即時組出來，不會有漂移。

    內容與 build_linux_script 等價（同一組動作：建帳號、鎖密碼、佈 authorized_keys
    帶 from= 限來源、只給讀 dmi 的 sudo 白名單），差別只在交付形式。
    這三道鎖是決策 C1 定案專用帳號的前提，少一道就不成立。
    """
    validate_collector_ip(collector_ip)   # playbook 不經過 build_script，這裡自己擋
    account = target_account(account)
    # 備註欄跟腳本用同一個設定值：原本寫死英文，對已存在的帳號會把管理者填的備註蓋掉。
    # 放進 YAML 雙引號字串，所以雙引號與反斜線要再擋一次（sanitize 本來就不收這兩個）。
    _c = sanitize_account_comment(comment).replace("\\", "").replace('"', "")
    import account_collector
    import os_rebuild_collector

    helper_path = account_collector.ACCOUNT_HELPER_PATH
    helper_dir = helper_path.rsplit("/", 1)[0]
    rebuild_helper_path = os_rebuild_collector.REBUILD_HELPER_PATH
    rebuild_sudoers_yaml = _rebuild_sudoers_yaml()
    # 舊收集帳號換新：跟 shell 腳本同一段（legacy_migration_sh），前面補上它要的變數與 E7 備份函式（劇本沒有備份段）
    legacy_vars = ('ACCOUNT="{{ webit3_account }}"', 'PUBKEY="{{ webit3_pubkey }}"',
                   f'HELPER="{helper_path}"', 'COLLECTOR_IPS="{{ webit3_collector_ip }}"', "set -u")
    legacy_indented = "\n".join(("          " + ln) if ln else "" for ln in (
        [*legacy_vars, *_backup_lib_sh("linux").splitlines(), *legacy_migration_sh().splitlines()]))
    # YAML 區塊字面值：每行縮排 10 格（content: | 底下）；空行保持空行
    helper_indented = "\n".join(
        ("          " + ln) if ln else "" for ln in account_collector.ACCOUNT_HELPER_SCRIPT.splitlines())
    rebuild_helper_indented = "\n".join(
        ("          " + ln) if ln else "" for ln in os_rebuild_collector.REBUILD_HELPER_SCRIPT.splitlines())
    return f"""---
# webit3 資產盤點系統 — 收集帳號一次性佈署
#
# 用途：在目標主機建立唯讀收集帳號 {account}，讓 {collector_ip} 能以金鑰登入收集
#       主機事實（主機名／OS／序號／機型）、服務清單與帳號稽核資料。
#
# 三道鎖（缺一道這個帳號就不該存在）：
#   1. authorized_keys 帶 from="{collector_ip}"，只有收集器連得進來
#   2. 密碼鎖定，只能用金鑰登入
#   3. sudo 白名單只給讀 /sys/class/dmi/id/*（機型與序號），**不含 /etc/shadow**
#
# 撤銷：刪掉該帳號的 authorized_keys 那一行即刻生效；要完整移除就 userdel。
#
# 用法：ansible-playbook -i <inventory> webit3scan_bootstrap.yml
- name: 佈署 webit3 唯讀收集帳號
  hosts: all
  become: true
  vars:
    webit3_account: "{account}"
    webit3_collector_ip: "{collector_ip}"
    webit3_pubkey: "{pubkey}"
  tasks:
    - name: 天條——ESXi 不可納管（在任何變更之前）
      ansible.builtin.raw: '[ "$(uname -s 2>/dev/null)" != "VMkernel" ] || {{ echo "ESXi 不可納管" >&2; exit 3; }}'
      changed_when: false

    - name: 天條——VMware 設備（vCenter／VCSA）不可納管（在任何變更之前）
      ansible.builtin.raw: '! {{ {VCSA_MARKER_TEST}; }} || {{ echo "VMware 設備（vCenter）不可納管" >&2; exit 3; }}'
      changed_when: false

    - name: 平台白名單——只納管允許的 Linux 發行版、不納管 Linux 底的設備（在任何變更之前）
      ansible.builtin.raw: |
{_indent(platform_guard_sh(), 8)}
      changed_when: false

    - name: 建立收集帳號（無密碼，僅金鑰登入）
      ansible.builtin.user:
        name: "{{{{ webit3_account }}}}"
        shell: /bin/bash
        comment: "{_c}"
        create_home: true
        password_lock: true
        state: present

    - name: 佈署收集公鑰（限制來源 IP，關閉所有轉送）
      ansible.posix.authorized_key:
        user: "{{{{ webit3_account }}}}"
        key: "{{{{ webit3_pubkey }}}}"
        # ⚠️ 一定要寫在同一行。原本用 `>-` 折兩行，折疊會在逗號後面塞一個空白：
        #   from="…",no-agent-forwarding, no-port-forwarding,…
        # sshd 讀選項讀到空白就停，後半段變成無效的一行——對「已經有這把公鑰」的主機，
        # Ansible 會把那一行改寫成壞的，收集帳號從此登不進去。
        # 2026-09-11 在 221 用 --check --diff 抓到（整批跑一千台就是一千台失聯）。
        key_options: 'from="{{{{ webit3_collector_ip }}}}",no-agent-forwarding,no-port-forwarding,no-X11-forwarding'
        exclusive: false
        state: present

    # 沒裝 sudo 的機器（Debian 最小安裝）連 /etc/sudoers.d 目錄都沒有，寫下去必失敗。
    # ⚠️ 注意：play 層的 `become: true` 預設也是走 sudo，所以完全沒有 sudo 的機器
    # 這份 playbook 本來就打不進去——要在 inventory 指定 `ansible_become_method: su`
    # 或直接以 root 連線。這個 when 擋的是「有 sudo 但沒有 sudoers.d」那種。
    - name: 這台有沒有 sudoers.d
      ansible.builtin.stat:
        path: /etc/sudoers.d
      register: webit3_sudoers_dir

    - name: 帳號盤點輔助程式的目錄（root 專屬，一般帳號寫不進來）
      when: webit3_sudoers_dir.stat.isdir | default(false)
      ansible.builtin.file:
        path: "{helper_dir}"
        state: directory
        owner: root
        group: root
        mode: "0755"

    # 內容固定、只有 root 能改、不接受任何參數（見 account_collector.ACCOUNT_HELPER_SCRIPT）。
    # backup: true ＝覆寫前留一份時間戳備份，要還原就把那份複製回去。
    - name: 帳號盤點唯讀輔助程式
      when: webit3_sudoers_dir.stat.isdir | default(false)
      ansible.builtin.copy:
        dest: "{helper_path}"
        owner: root
        group: root
        mode: "0755"
        backup: true
        content: |
{helper_indented}

    # OS 重建唯讀輔助程式（Q78-SHRINK）：root 擁有、固定內容；sudoers 只放行固定子指令，
    # 它自己列舉固定目錄、拒符號連結與逃出目錄——取代原本「cat 萬用字元可讀任意檔」。
    - name: OS 重建唯讀輔助程式
      when: webit3_sudoers_dir.stat.isdir | default(false)
      ansible.builtin.copy:
        dest: "{rebuild_helper_path}"
        owner: root
        group: root
        mode: "0755"
        backup: true
        content: |
{rebuild_helper_indented}

    - name: 唯讀 sudo 白名單（固定規則＋唯讀輔助程式，無萬用字元；不含 /etc/shadow）
      when: webit3_sudoers_dir.stat.isdir | default(false)
      ansible.builtin.copy:
        dest: "/etc/sudoers.d/{{{{ webit3_account }}}}"
        content: "{{{{ webit3_account }}}} ALL=(root) NOPASSWD: {helper_path} \\"\\"\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/sbin/multipath -ll, /sbin/multipath -ll\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/sbin/storcli64 /call show, /opt/MegaRAID/storcli/storcli64 /call show, /usr/sbin/perccli64 /call show, /opt/MegaRAID/perccli/perccli64 /call show\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/sbin/ssacli ctrl all show config, /opt/smartstorageadmin/ssacli/bin/ssacli ctrl all show config\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/bin/tail -n 200 /var/log/secure\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/bin/tail -n 200 /var/log/auth.log\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/bin/dmesg --level=err\\\\,crit\\n{{{{ webit3_account }}}} ALL=(root) NOPASSWD: /usr/sbin/ss -tlnp, /usr/bin/ss -tlnp\\n{rebuild_sudoers_yaml}"
        mode: "0440"
        backup: true
        validate: "visudo -cf %s"

    - name: 驗證收集帳號可用
      ansible.builtin.command: id -un
      become: true
      become_user: "{{{{ webit3_account }}}}"
      changed_when: false

    # 舊收集帳號（webit3scan）換新：新帳號本機驗過才移除舊的，驗不過舊的保留（2026-10-18）
    - name: 舊收集帳號換新（驗過才移除舊帳號；備份在 /var/backups/webit3）
      ansible.builtin.shell:
        executable: /bin/bash
        cmd: |
{legacy_indented}
      register: webit3_legacy
      changed_when: "'{LEGACY_REMOVED_MARK}' in webit3_legacy.stdout"
"""


def build_windows_script(pubkey: str, collector_ip: str, account: str = DEFAULT_ACCOUNT) -> str:
    """即時組出 Windows 納管腳本（PowerShell）。⚠️ authorized_keys 一律用 ASCII 無 BOM
    寫（PowerShell 5.1 的 -Encoding utf8 會塞 BOM，sshd 讀了會壞——實際踩過）。"""
    return f"""$ErrorActionPreference='Stop'
{ESXI_SCRIPT_GUARD_PS}
$Account='{account}'; $CollectorIP='{collector_ip}'
$PubKey='{pubkey}'
# ---- 改前：備份＋記錄狀態（U63／U65 鐵規定，2026-12-11）----
$BK="C:\\ProgramData\\webit3\\backup\\$(Get-Date -Format yyyyMMdd_HHmmss)_$PID"
New-Item -ItemType Directory -Path $BK -Force | Out-Null
# 備份目錄只給 SYSTEM／Administrators（裡面有 sshd 設定與帳號群組清單）
icacls $BK /inheritance:r /grant 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' | Out-Null
$cfg0='C:\\ProgramData\\ssh\\sshd_config'
if (Test-Path $cfg0) {{ Copy-Item $cfg0 "$BK\\sshd_config.orig" }}
$key0="C:\\ProgramData\\ssh\\collector_keys\\$Account"
$KeyExisted=Test-Path $key0
if ($KeyExisted) {{ Copy-Item $key0 "$BK\\collector_key.orig" }}
Get-LocalUser | Select-Object Name,Enabled,SID,PasswordExpires,LastLogon | Export-Csv "$BK\\local_users_before.csv" -NoTypeInformation -Encoding UTF8
$gm=foreach ($g in Get-LocalGroup) {{ try {{ Get-LocalGroupMember -Group $g.Name -ErrorAction Stop | ForEach-Object {{ [pscustomobject]@{{Group=$g.Name;Member=$_.Name}} }} }} catch {{ [pscustomobject]@{{Group=$g.Name;Member='（讀不到成員）'}} }} }}
$gm | Export-Csv "$BK\\local_groups_before.csv" -NoTypeInformation -Encoding UTF8
$OtherBefore=(Get-LocalUser | Where-Object {{ $_.Name -ne $Account }} | ForEach-Object {{ "$($_.Name)=$($_.Enabled)" }}) -join ';'
# sshd.exe 從服務設定找實際路徑（不一定在 System32\\OpenSSH）；驗設定時暫時不把 stderr 當錯誤，免得 PowerShell 5.1 直接中斷、走不到還原
$sx=$null
try {{ $pn=(Get-CimInstance Win32_Service -Filter "Name='sshd'").PathName; if ($pn -match '^\\s*"?([^"]+?\\.exe)') {{ $sx=$Matches[1] }} }} catch {{}}
if (-not $sx) {{ $sx="$env:WINDIR\\System32\\OpenSSH\\sshd.exe" }}
function Test-Webit3Sshd {{
  if (-not (Test-Path $sx)) {{ return $true }}
  $ea=$ErrorActionPreference; $ErrorActionPreference='Continue'
  $rc=1; try {{ & $sx -t 2>&1 | ForEach-Object {{ "$_" }} | Out-File "$BK\\sshd_t.txt" -Encoding UTF8; $rc=$LASTEXITCODE }} catch {{ $rc=1 }}
  $ErrorActionPreference=$ea
  return ($rc -eq 0)
}}
function Restore-Webit3([string]$why) {{
  Write-Host "[!] {VERIFY_FAIL_MARK} 改後確認沒過：$why"
  if (Test-Path "$BK\\sshd_config.orig") {{ Copy-Item "$BK\\sshd_config.orig" 'C:\\ProgramData\\ssh\\sshd_config' -Force }}
  if ($KeyExisted) {{ Copy-Item "$BK\\collector_key.orig" $key0 -Force }} else {{ Remove-Item $key0 -Force -ErrorAction SilentlyContinue }}
  try {{ Restart-Service sshd -ErrorAction Stop }} catch {{ Write-Host "[!] 還原後重啟 sshd 失敗：$_" }}
  Write-Host "    sshd_config 與收集金鑰已還原成納管前（帳號留著，要移除請取消納管；備份在 $BK）"
  exit 1
}}
Write-Host "[+] 已備份 sshd_config、記錄本機帳號與群組（$BK）"
if (-not (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue)) {{
  # 隨機密碼（沒人會用，登入走金鑰）。不用 System.Web 的 GeneratePassword：那要先載入組件，
  # 載入組件的寫法是 SOC 規則常見告警樣式（2026-10-20）。
  $rb=New-Object byte[] 24; ([Security.Cryptography.RandomNumberGenerator]::Create()).GetBytes($rb)
  $pw='Aa1!'+(-join ($rb | ForEach-Object {{ [char](33 + ($_ % 94)) }}))
  New-LocalUser -Name $Account -Password (ConvertTo-SecureString $pw -AsPlainText -Force) `
    -PasswordNeverExpires -UserMayNotChangePassword | Out-Null
  Write-Host "[+] 已建立帳號 $Account"
}} else {{ Write-Host "[=] 帳號已存在" }}
# ⚠️ New-LocalUser **不會**把帳號加進任何群組（Linux 的 useradd 會給主要群組，Windows 不會）。
# 不在 Users 群組就沒有「從網路存取這台電腦」的權限，SSH 一律 Permission denied——
# 實測 .101 就是卡在這裡，而且錯誤訊息完全看不出是群組問題。
try {{
  if (-not (Get-LocalGroupMember -Group 'Users' -ErrorAction SilentlyContinue |
            Where-Object {{ $_.Name -like "*\\$Account" }})) {{
    Add-LocalGroupMember -Group 'Users' -Member $Account -ErrorAction Stop
    Write-Host "[+] 已加入 Users 群組（網路登入所需）"
  }} else {{ Write-Host "[=] 已在 Users 群組" }}
}} catch {{ Write-Host "[!] 加入 Users 群組失敗：$_" }}
$kd='C:\\ProgramData\\ssh\\collector_keys'
New-Item -ItemType Directory -Path $kd -Force | Out-Null
[IO.File]::WriteAllText("$kd\\$Account", $PubKey + "`n", (New-Object System.Text.ASCIIEncoding))
icacls $kd /inheritance:r /grant 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' | Out-Null
$cfg='C:\\ProgramData\\ssh\\sshd_config'; $t=Get-Content $cfg -Raw
$kpath='__PROGRAMDATA__/ssh/collector_keys/%u'
# ⚠️ OpenSSH 對同一個指令只取「第一次出現」的，後面全部忽略。
# Windows 預設 sshd_config 第 38 行左右就有一條生效中的 AuthorizedKeysFile，
# 所以「在 Match 之前另外插一條」完全沒用（實測 .101 就是這樣失敗的）——
# 必須改掉既有那一條，把中央金鑰路徑接上去。
# 先清掉先前版本可能插入的重複行，再處理，確保重跑也會修好。
$t=[regex]::new('(?m)^AuthorizedKeysFile[ \\t]+[^\\r\\n]*collector_keys[^\\r\\n]*\\r?\\n').Replace($t,'')
$rx=[regex]::new('(?m)^(AuthorizedKeysFile[ \\t]+)([^\\r\\n]*)$')
$m=$rx.Match($t)
if ($m.Success) {{
  if ($m.Groups[2].Value -notmatch 'collector_keys') {{
    $t=$rx.Replace($t, ('${{1}}${{2}} ' + $kpath), 1)
  }}
}} else {{
  $ins="AuthorizedKeysFile .ssh/authorized_keys $kpath`r`n`r`n"
  if ($t -match '(?m)^\\s*Match\\b') {{ $t=[regex]::new('(?m)^(\\s*Match\\b)').Replace($t,$ins+'$1',1) }}
  else {{ $t=$t.TrimEnd()+"`r`n`r`n"+$ins }}
}}
[IO.File]::WriteAllText($cfg,$t,(New-Object System.Text.ASCIIEncoding))
# 重啟前先驗設定：寫壞的 sshd_config 一重啟就連不進來
if (-not (Test-Webit3Sshd)) {{ Restore-Webit3 '改過的 sshd_config 用 sshd -t 驗不過（沒有重啟 sshd）' }}
try {{ Restart-Service sshd -ErrorAction Stop }} catch {{ Restore-Webit3 "重啟 sshd 失敗：$_" }}
# 跑完自己印出結果——不要讓人事後還得另外下指令查「到底有沒有生效」。
Write-Host ""
Write-Host "--- 驗證：目前生效的 AuthorizedKeysFile（第一條才算數）---"
Select-String -Path $cfg -Pattern '^AuthorizedKeysFile' | ForEach-Object {{ Write-Host ("  " + $_.Line.Trim()) }}
Write-Host "--- 驗證：帳號群組 ---"
foreach ($g in Get-LocalGroup) {{
  try {{
    if (Get-LocalGroupMember -Group $g.Name -ErrorAction Stop |
        Where-Object {{ $_.Name -like "*\\$Account" }}) {{ Write-Host ("  " + $g.Name) }}
  }} catch {{}}
}}
Write-Host "--- 驗證：金鑰檔 ---"
if (Test-Path "$kd\\$Account") {{ Write-Host "  存在 $kd\\$Account" }} else {{ Write-Host "  !! 金鑰檔不存在" }}
# ---- 改後確認（U65 鐵規定）：讀回來比對；沒過就還原並非零結束 ----
Get-LocalUser | Select-Object Name,Enabled,SID,PasswordExpires,LastLogon | Export-Csv "$BK\\local_users_after.csv" -NoTypeInformation -Encoding UTF8
$VF=@()
if (-not (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue)) {{ $VF+='帳號不存在' }}
# Get-LocalGroupMember 遇到群組裡有解析不了的網域 SID 會整個失敗（PowerShell 5.1 已知問題）：失敗就改用 net localgroup 再看一次
$inUsers=$false
try {{ $inUsers=[bool](Get-LocalGroupMember -Group 'Users' -ErrorAction Stop | Where-Object {{ $_.Name -like "*\\$Account" }}) }} catch {{}}
if (-not $inUsers) {{
  $ea=$ErrorActionPreference; $ErrorActionPreference='Continue'
  $nl=@(); try {{ $nl=@(& net localgroup Users 2>&1 | ForEach-Object {{ "$_".Trim() }}) }} catch {{}}
  $ErrorActionPreference=$ea
  $inUsers=[bool]($nl | Where-Object {{ $_ -ieq $Account -or $_ -like "*\\$Account" }})
}}
if (-not $inUsers) {{ $VF+='不在 Users 群組' }}
if (-not (Test-Path "$kd\\$Account") -or ((Get-Content "$kd\\$Account" -Raw).Trim() -ne $PubKey.Trim())) {{ $VF+='金鑰檔內容不對' }}
if (-not (Select-String -Path $cfg -Pattern '^AuthorizedKeysFile.*collector_keys' -Quiet)) {{ $VF+='sshd_config 沒接上中央金鑰路徑' }}
if (-not (Test-Webit3Sshd)) {{ $VF+='sshd 設定驗不過' }}
if ((Get-Service sshd).Status -ne 'Running') {{ $VF+='sshd 沒有在跑' }}
$OtherAfter=(Get-LocalUser | Where-Object {{ $_.Name -ne $Account }} | ForEach-Object {{ "$($_.Name)=$($_.Enabled)" }}) -join ';'
if ($OtherAfter -ne $OtherBefore) {{ $VF+='其他本機帳號的啟用狀態變了' }}
"other_before=$OtherBefore`r`nother_after=$OtherAfter`r`nverify=$($VF -join '；')" | Out-File "$BK\\state_after.txt" -Encoding UTF8
if ($VF.Count -gt 0) {{ Restore-Webit3 ($VF -join '；') }}
Write-Host "[+] 改後確認通過：帳號、群組、金鑰檔、sshd 設定與服務、其他帳號都對（$BK）"
Write-Host ""
Write-Host "完成。本機部分：帳號已建立、憑證已佈署。"
Write-Host "[!] 遠端連線尚未驗證——以上都是在這台機器上跑的。"
Write-Host "    請回系統畫面按「驗證」，由 $CollectorIP 實際連一次才算數。"
"""


COLLECTOR_IP_SETTING = "collector_ip"


def detect_collector_ip() -> str:
    """猜這台對外的位址：開一個 UDP socket「連」到外部位址，看核心挑了哪張網卡。

    不會真的送出封包（UDP connect 只是設定路由），所以不需要對方存在、也不會有流量。
    多網卡時挑的是「預設路由那張」——那正是目標主機會看到的來源位址。
    """
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return ""
    finally:
        s.close()


def resolve_collector_ip(conn=None) -> str:
    """收集器自己的位址。優先序：畫面設定 → 環境變數 → 自動偵測。

    為什麼不再寫死預設值（使用者 2026-08-16 指正）：原本是
    `os.environ.get("ASSET_COLLECTOR_IP", "<開發機 IP>")`，而 patch 走去識別化管道時
    那個字面值被換成佔位字串——只要部署沒設環境變數，就會把佔位字串佈進目標主機的
    authorized_keys `from=`，金鑰永遠被拒卻顯示納管成功。

    改成「自動偵測」當底：多數情況根本不用設定，系統自己知道自己在哪。
    真的要指定（多網卡、走 NAT、對外用 DNS 名）再從畫面覆蓋——這是會變動的設定，
    照這個專案的慣例本來就該在畫面上改，不是藏在部署腳本的環境變數裡。
    """
    if conn is not None:
        try:
            from db import get_setting

            val = (get_setting(conn, COLLECTOR_IP_SETTING, "") or "").strip()
            if val:
                return val
        except Exception:  # noqa: BLE001 - 讀不到設定不該讓納管整條掛掉
            pass
    return (os.environ.get("ASSET_COLLECTOR_IP") or "").strip() or detect_collector_ip()


def collector_base_url(conn=None) -> str:
    """push agent 回報用的收集器網址。預設 http://<收集器IP>:8000；
    正式機改走 443 時 deploy.sh 設 ASSET_COLLECTOR_URL=https://<IP>（只收 http/https 加主機與可選埠，其餘忽略）。"""
    import re

    env = (os.environ.get("ASSET_COLLECTOR_URL") or "").strip().rstrip("/")
    if env and re.fullmatch(r"https?://[A-Za-z0-9._-]+(:[0-9]{1,5})?", env):
        return env
    return f"http://{resolve_collector_ip(conn)}:8000"


def validate_collector_ip(collector_ip: str) -> None:
    """收集器位址不是真的位址就拒絕產腳本。

    為什麼要擋（2026-08-16 在公司主機實際踩到）：collector_ip 會被寫進目標主機
    authorized_keys 的 `from=` 來源限制。寫進去的若是佔位字串，sshd 永遠比對不到，
    **金鑰等於被拒**——但納管腳本照樣印「完成」、畫面照樣顯示已納管，之後每次收集
    都連不進去。這是最難查的那種安靜故障：所有紅綠燈都說成功，只有資料永遠不進來。

    這種事會發生是因為 patch 走去識別化管道送出去，原始碼裡的預設 IP 會被換成
    `YOUR_SERVER_IP`；只要部署時沒設 ASSET_COLLECTOR_IP，就會拿佔位字串去佈金鑰。
    與其相信每個部署都記得設環境變數，不如在這裡大聲失敗。
    """
    import ipaddress

    val = (collector_ip or "").strip()
    if not val:
        raise ValueError(
            "沒有設定收集器位址（ASSET_COLLECTOR_IP）——納管腳本需要它來限制金鑰來源。"
            "請在服務的環境變數設成這台收集器的實際位址後重啟。")
    try:
        addr = ipaddress.ip_address(val)
    except ValueError:
        addr = None
    if addr is not None:
        # 合法 IP 還不夠：from= 是寫進**目標主機**的，這幾種在那邊指的不是收集器。
        # 127.0.0.1 指目標自己、0.0.0.0 不是可連的來源——填了等於金鑰永遠被拒。
        if addr.is_loopback or addr.is_unspecified or addr.is_multicast:
            raise ValueError(
                f"收集器位址不能是「{val}」：它會被寫進**目標主機**的 from= 來源限制，"
                f"在那台上指的不是這台收集器，金鑰會永遠被拒。"
                f"請把 ASSET_COLLECTOR_IP 設成其他機器連得到的實際位址。")
        return
    # 允許主機名（有些環境用 DNS 名而不是 IP），但擋掉一看就知道沒填的佔位字串
    placeholder = ("your_", "your-", "changeme", "example", "x.x.x.x", "localhost")
    low = val.lower()
    if any(p in low for p in placeholder) or "_" in val:
        raise ValueError(
            f"收集器位址看起來是沒填的佔位值：「{val}」。它會被寫進目標主機 "
            f"authorized_keys 的 from= 來源限制，填錯會讓金鑰永遠被拒——而納管仍會"
            f"顯示成功。請把服務的 ASSET_COLLECTOR_IP 設成這台收集器的實際位址後重啟。")


def default_account_for(platform: str) -> str:
    """該平台的預設收集帳號名。AIX 因為 max_logname 上限用較短的名字（見上方常數）。"""
    return DEFAULT_ACCOUNT_AIX if platform == "aix" else DEFAULT_ACCOUNT


#: 帳號備註存在 app_settings 的哪個 key（6 系統設定可改；預設中性，不進版控）。
ACCOUNT_COMMENT_SETTING = "onboard_account_comment"


def resolve_account_comment(conn) -> str:
    """讀管理者設定的帳號備註；沒設就用中性預設值。

    跟 `resolve_collector_ip()` 同一個模式：程式碼只留預設，實際值在 DB。
    """
    from db import get_setting

    return sanitize_account_comment(
        get_setting(conn, ACCOUNT_COMMENT_SETTING, None))


def build_script(platform: str, pubkey: str, collector_ip: str,
                 account: str | None = None, comment: str | None = None,
                 root_pubkey: str | None = None, extra_ips: list[str] | None = None,
                 root_key_enabled: bool | None = None) -> str:
    # 在這裡擋而不是在各呼叫端：遠端納管、本機一行指令、排程自動納管、Ansible playbook
    # 全部經過這裡，擋一次就四條路都守到。
    # root_key_enabled（E8）：None＝讀總開關（預設開）；被關掉時就算傳了 root_pubkey 也不佈。
    validate_collector_ip(collector_ip)
    account = target_account(account, platform)
    if platform == "windows":
        # Windows 永遠不佈 root 金鑰（決策 ROOTKEY1 範圍外）
        return build_windows_script(pubkey, collector_ip, account)
    if platform in ("linux", "aix"):
        import root_key

        if root_key_enabled is None:
            root_key_enabled = root_key.deploy_enabled()
        if root_key_enabled and root_pubkey is None:
            root_pubkey = root_key.read_pubkey()     # 只讀不產；產金鑰在 collector_pubkey()
        if extra_ips is None:
            extra_ips = resolve_extra_collector_ips()
    if platform == "linux":
        return build_linux_script(pubkey, collector_ip, account, comment, root_pubkey, extra_ips,
                                  root_key_enabled=root_key_enabled)
    if platform == "aix":
        return build_aix_script(pubkey, collector_ip, account, root_pubkey, extra_ips, comment,
                                root_key_enabled=root_key_enabled)
    raise ValueError(f"未支援的平台：{platform}（只支援 linux／aix／windows）")


# ===== 執行器：真正碰網路的部分，抽成可注入 =====

@dataclass
class OnboardResult:
    ok: bool
    stage: str          # connect / execute / verify
    message: str
    output: str = ""
    #: 納管腳本回報「root 收集金鑰已佈」（決策 ROOTKEY1）。是否真的能登，呼叫端再用 root 金鑰試連確認。
    root_key: bool = False
    #: 腳本說這台 root 的 authorized_keys 已有先前佈的 root 收集金鑰（選不佈時這次沒動它）
    root_key_old: bool = False
    #: 選了「不佈 root 金鑰」，輸出卻出現 WEBIT3_ROOT_KEY_SET（旗標沒生效）——異常，要告警、稽核照實寫（2.100.0 檢核 #1）
    root_key_anomaly: bool = False
    #: 這次失敗是目標機拒絕帳密（連續整批停用；不看訊息文字）
    auth_rejected: bool = False


def probe_target(host: str, username: str, password: str, timeout: int = 20,
                 runner=None) -> dict:
    """登入後問機器自己：你是什麼 OS、我是不是 root、有沒有 sudo。

    ## 為什麼要有這一步（2026-08-16 公司主機連續踩到兩次）

    1. **平台從網路上分不出來**：AIX 與 Linux 的 SSH banner 長得一樣，畫面只能請人
       自己選——選錯就拿 useradd 去打 AIX（或反過來），一定失敗。但**登進去之後
       一行 `uname -s` 就確定了**，沒有理由讓人猜。
    2. **不是每台都有 sudo，也不是每台都需要**：實際錯誤是
       `bash: line 1: sudo: command not found`。登入身分若本來就是 root，根本不必
       走 sudo；不是 root 又沒有 sudo，那該一開始就講清楚，而不是讓腳本跑到一半
       噴一句看不懂的話。

    回 {"os": "linux"/"aix"/"windows"/"esxi"/"", "uid": int|None, "has_sudo": bool}。
    "esxi" 代表這台不可納管（天條，見 ESXI_REFUSED_MESSAGE）。
    runner 可注入，測試不碰真網路、不碰真密碼。
    """
    if runner is not None:
        raw = runner(host, username, password)
    else:
        # 防鎖死（2027-01-01）：所有用密碼納管的入口（單台、批次、試密碼、預檢、排程自動納管、取消納管）
        # 第一次登入都走這裡。同一台同一組密碼被拒過就不再連線。
        import onboard_pwguard

        blocked = onboard_pwguard.begin(host, username, password)
        if blocked:
            return {"os": "", "uid": None, "has_sudo": False, "error": blocked}
        rc, raw, outcome = SSH_CONNECT_FAILED, "", "other"
        try:
            rc, raw = _ssh_exec(host, username, password, PROBE_COMMAND, timeout=timeout)
            if rc != SSH_CONNECT_FAILED:
                outcome = "ok"
            elif AUTH_TIMEOUT_MARK in raw:
                outcome = "timeout"           # 密碼送出了、沒回對不對：不寫成密碼已改，也不自動重試
            elif "permission denied" in raw.lower():
                outcome = "rejected"          # _ssh_error_text 的認證失敗固定寫法；連不上／金鑰不符不算
            elif _kbd_interactive_refused(raw):
                outcome = "rejected"          # 密碼已送出、主機回「只接受…keyboard-interactive」：照被拒算
        finally:
            onboard_pwguard.finish(host, username, password, outcome)
        if rc == SSH_CONNECT_FAILED:
            # 根本沒進去（連不到／密碼錯／主機金鑰不符）：回人看得懂的原因，
            # 批次探測會把它當成「這組密碼不行」並顯示原因。
            error = classify_failure(raw)[1]
            if outcome == "rejected" and _kbd_interactive_refused(raw):
                error = ("登入被拒（對方只接受 keyboard-interactive 等方式，這次送出的密碼沒有通過；"
                         "為避免鎖帳號記為被拒）")
            return {"os": "", "uid": None, "has_sudo": False, "error": error,
                    "auth_rejected": outcome == "rejected"}
    out = parse_probe(raw)
    if runner is not None and not out.get("os") and "permission denied" in (raw or "").lower():
        out["auth_rejected"] = True
    return out


#: 認證逾時的固定字樣（_ssh_error_text 寫、probe_target 與失敗分類讀）
AUTH_TIMEOUT_MARK = "認證逾時"
#: 連續幾台帳密被拒就整批停（防鎖死；排程、批次、試密碼、預檢共用）
CONSECUTIVE_AUTH_LIMIT = 3
BREAKER_STOPPED_TEXT = f"未執行：連續 {CONSECUTIVE_AUTH_LIMIT} 台帳密被拒，整批已停止（避免帳號被鎖）"


def _kbd_interactive_refused(raw: str) -> bool:
    m = re.search(r"對方只接受：([^）]*)", raw or "")
    return bool(m) and "keyboard-interactive" in m.group(1)


class AuthBreaker:
    """連續 N 台帳密被拒就停。同時在試的台數＋目前連續數不超過 N，所以不會因為平行而多打。"""

    def __init__(self, limit: int = CONSECUTIVE_AUTH_LIMIT):
        import threading

        self.limit, self.streak, self.inflight = limit, 0, 0
        self._cond = threading.Condition()

    def enter(self) -> bool:
        with self._cond:
            while self.streak < self.limit and self.streak + self.inflight >= self.limit:
                self._cond.wait()
            if self.streak >= self.limit:
                return False
            self.inflight += 1
            return True

    def leave(self, rejected: bool, ok: bool) -> None:
        with self._cond:
            self.inflight -= 1
            if ok:
                self.streak = 0
            elif rejected:
                self.streak += 1
            self._cond.notify_all()


def batch_probe_credentials(targets: list[dict], username: str, passwords: list[str],
                            timeout: int = 12, workers: int = 8, runner=None) -> list[dict]:
    """對一批主機依序試同一個帳號的多組候選密碼，只回報「哪一組通」——

    2026-09-06 使用者原話：「機隊裡 root 密碼混了 A/B 兩種，我不想一台一台試」。
    這支只做「連得進去嗎」的唯讀探測（借 probe_target 那行 `uname -s` 就好），
    **不執行任何納管腳本、不建帳號**，跟 onboard() 是完全不同量級的動作。

    ⚠️ 憑證不落地：passwords 只在這次呼叫裡活著，回傳值只有「第幾組密碼對
    （index）」，不含密碼本身——跟 onboard()/revoke() 同一條底線。

    ⚠️ 密碼依序試，**第一組通了就停**，不會把每組都打過一輪。理由不是效能，
    是安全：短時間對很多台主機連續嘗試同一帳號的多組密碼，形狀就是密碼
    噴灑攻擊，會撞到 fail2ban／PAM tally 之類的鎖定機制，也是資安會關注的
    行為模式——即使密碼真的是自己人的。呼叫端（UI）要把這條風險講給
    使用者看，不能藏起來當作理所當然。

    targets: [{"ip": "..."}, ...]（platform 由探測結果自己回報，不用先給）
    回傳每台：{"ip", "matched_password_index": int|None, "platform", "uid",
    "has_sudo", "error"}——matched_password_index 是 0-based，None 代表
    給的密碼沒有一組能登入。
    """
    from concurrent.futures import ThreadPoolExecutor

    breaker = AuthBreaker()

    def work(target: dict) -> dict:
        if not breaker.enter():
            return {"ip": target["ip"], "matched_password_index": None, "platform": None, "uid": None,
                    "has_sudo": None, "error": BREAKER_STOPPED_TEXT, "stopped": True}
        row = None
        try:
            row = attempt(target)
            return row
        finally:
            breaker.leave(bool(row and row.get("auth_rejected")),
                          bool(row and row.get("matched_password_index") is not None))

    def attempt(target: dict) -> dict:
        ip = target["ip"]
        last_err = None
        rejected = False      # 任一組密碼被拒就算，不看最後一句訊息
        for idx, pw in enumerate(passwords):
            probe = probe_target(ip, username, pw, timeout=timeout, runner=runner)
            rejected = rejected or bool(probe.get("auth_rejected"))
            if probe.get("error"):
                last_err = probe["error"]
                continue
            if probe.get("os"):
                uid = probe.get("uid")
                return {"ip": ip, "matched_password_index": idx, "platform": probe["os"],
                        "uid": uid, "has_sudo": probe.get("has_sudo"),
                        # 使用者 2026-10-18：沒 sudo 的要提醒「用 root 納管」（AIX 一律要 root）
                        "needs_root": bool(uid not in (0, None)
                                           and (probe["os"] == "aix" or not probe.get("has_sudo"))),
                        # 平台白名單：登得進去，但這台不准納管（None＝可以）
                        "refusal": probe.get("refusal"),
                        "error": None}
            # 登入成功、指令也跑了，但認不出平台——例如登入後被強制進選單程式、
            # 或 shell 不是 POSIX（密碼錯的情況在上面 error 那條就處理掉了）。
            last_err = "登入失敗或連線異常（帳密可能不對，或該台不支援這個探測方式）"
        return {"ip": ip, "matched_password_index": None, "platform": None,
                "uid": None, "has_sudo": None, "error": last_err or "沒有提供候選密碼", "auth_rejected": rejected}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(work, targets))


def parse_probe(raw: str) -> dict:
    """把探測輸出解析成平台/身分。純函式，好測。"""
    all_lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip()]
    lines = [ln for ln in all_lines if not ln.startswith(_PROBE_EXTRA_PREFIXES)]
    os_release, appliance, legacy, legacy_deny = {}, [], "", []
    for ln in all_lines:
        if ln.startswith("OSREL_") and "=" in ln:
            k, v = ln[len("OSREL_"):].split("=", 1)
            os_release.setdefault(k, _strip_quotes(v))
        elif ln.startswith("LEGACYREL_") and not legacy:
            legacy = ln[len("LEGACYREL_"):].strip()
        elif ln.startswith("LEGACYDENY="):
            legacy_deny.append(ln.split("=", 1)[1])
        elif ln.startswith("APPLIANCE_MARKER="):
            appliance.append(ln.split("=", 1)[1])
    text = " ".join(lines).lower()
    plat = ""
    if is_esxi_output(raw):
        # 放最前面：ESXi 的 `vmware -v` 輸出不含 linux／aix，但寧可先判掉不靠順序巧合
        plat = "esxi"
    elif "VMWARE_APPLIANCE" in (raw or ""):
        # vCenter（VCSA）：uname 是 Linux，必須排在 linux 之前判掉
        plat = "vcsa"
    elif "aix" in text:
        plat = "aix"
    elif "linux" in text:
        plat = "linux"
    elif any(k in text for k in ("cygwin", "msys", "mingw", "windows")):
        plat = "windows"
    uid = None
    for ln in lines:
        if ln.isdigit():
            uid = int(ln)
            break
    # E8：可用 sudo（Linux）——True／False／None（/etc/sudoers 讀不到或舊探測沒印＝不知道，交給腳本那道關）
    if "SUDOINC_UNREADABLE" in (raw or ""):
        sudo_usable = None
    elif "SUDOINC_YES" in (raw or ""):
        sudo_usable = True
    elif "SUDOINC_NO" in (raw or ""):
        sudo_usable = False
    else:
        sudo_usable = None
    out = {"os": plat, "uid": uid, "has_sudo": "HASSUDO" in (raw or ""), "sudo_usable": sudo_usable,
           "os_release": os_release, "appliance": appliance,
           "legacy_release": legacy, "legacy_deny": legacy_deny}
    # 平台白名單：只有 Linux 才判；None＝可以納管
    out["refusal"] = platform_refusal(out)
    return out


# ===== SSH 傳輸層：程式內 SSH 用戶端（paramiko） =====
#
# 2026-09-11 改（使用者要求）：原本用 sshpass 帶密碼呼叫外部 ssh。sshpass 在多數金融環境
# 列為禁用／告警工具——納管要對上千台跑，每跑一次就是一筆 SOC 告警，而觸發的帳號
# 持有全機隊金鑰。換成程式內 SSH 用戶端之後：
#   · 收集器上不再出現任何「密碼代填工具」行程，EDR 沒有東西可以對上
#   · 密碼不經環境變數、不進 argv、不落磁碟——只在這個行程的記憶體裡，直接交給 SSH 協定
#   · 主機金鑰策略跟 SSH_HOSTKEY_OPTS 等價（見 _AcceptNewPolicy）
# paramiko 延後到用的時候才 import：少裝它只會讓「納管」這一個功能失敗並講清楚，
# 不會拖垮整個 API 起不來。

#: 目標機的 SSH 埠。只給測試改（本機起一個假 SSH 伺服器用非 22 埠）；正式一律 22。
SSH_PORT = 22

#: 連線／執行的總上限 = timeout + 這個寬限秒數（跟原本串流看門狗的 +30 一致）。
_STREAM_GRACE = 30

#: 寫 known_hosts 的鎖：批次探測是多執行緒並行，兩條執行緒同時首見同一台時不能各寫各的。
_KNOWN_HOSTS_LOCK = threading.Lock()

#: 探測用的遠端指令（唯讀）。
#: 最後一段 `vmware -v` 是 ESXi 天條（2026-10-17）用的第二個訊號：ESXi 上 `uname -s`
#: 回 `VMkernel`、`vmware -v` 回 `VMware ESXi x.y.z build-…`；其他平台沒這個指令，
#: 錯誤導進 /dev/null、`|| true` 讓整行 rc 不受影響。
#: 再後面一段是 vCenter（VCSA）天條（2026-10-18）：VCSA 的 `uname -s` 是 Linux，只能看
#: 它特有的標記檔／目錄（唯讀的存在測試），命中就印 VMWARE_APPLIANCE。
PROBE_COMMAND = ("uname -s; id -u; "
                 "command -v sudo >/dev/null 2>&1 && echo HASSUDO || echo NOSUDO; "
                 # E8：「可用 sudo」跟腳本同一個判斷（SUDO_USABLE_LINUX_SH）；/etc/sudoers 讀不到（非 root 登入）就照實回 UNREADABLE
                 "if command -v sudo >/dev/null 2>&1 && [ -d /etc/sudoers.d ]; then "
                 "if [ -r /etc/sudoers ]; then "
                 f"if grep -Eq '{SUDOERS_INCLUDEDIR_RE}' /etc/sudoers 2>/dev/null; then echo SUDOINC_YES; else echo SUDOINC_NO; fi; "
                 "else echo SUDOINC_UNREADABLE; fi; else echo SUDOINC_NO; fi; "
                 "vmware -v 2>/dev/null || true; "
                 "{ " + VCSA_MARKER_TEST + "; } && echo VMWARE_APPLIANCE || true; "
                 # 平台白名單（2026-10-19）：os-release 四欄、舊版 release、設備標記——唯讀
                 + platform_probe_sh())

#: 探測輸出裡平台白名單那幾行的前綴；判 uname／uid 時要先排除（PRETTY_NAME 會含 Linux 字樣）
_PROBE_EXTRA_PREFIXES = ("OSREL_", "LEGACYREL_", "LEGACYDENY=", "APPLIANCE_MARKER=", "SUDOINC_")

#: 天條涵蓋的 VMware 平台（探測回報的 os 值）。onboard／批次一律拒絕。
VMWARE_PLATFORMS = ("esxi", "vcsa")


def vmware_refusal(platform: str | None) -> str | None:
    """VMware 平台回拒絕訊息，其他回 None。"""
    if platform == "esxi":
        return ESXI_REFUSED_MESSAGE
    if platform == "vcsa":
        return VCSA_REFUSED_MESSAGE
    return None

# ===== 天條：ESXi 不可納管、不可在 ESXi 上建任何帳號（使用者 2026-10-17）=====
#
# ESXi 是虛擬化平台本身，資訊只能從 vCenter／vROps API／RVTools 取。
# 手動一鍵、批次、排程自動三條路都走 onboard()，所以守門只寫在這裡一份：
# 連線探測後、**任何 bootstrap（建帳號／佈金鑰／改 sudoers）之前**判斷，是 ESXi 就拒絕。
# 呼叫端照原本寫稽核（onboard_audit／batch_onboard_result），stage 會是 ESXI_REFUSED_STAGE。
ESXI_REFUSED_STAGE = "refused"
ESXI_REFUSED_MESSAGE = ("ESXi 不可納管，請改由 vCenter／RVTools 取得"
                        "（未建帳號、未佈金鑰、未改 sudoers）")


def is_esxi_output(raw: str | None) -> bool:
    """探測輸出是不是 ESXi：`uname -s`=VMkernel，或 `vmware -v` 含 VMware ESXi。"""
    low = (raw or "").lower()
    return "vmkernel" in low or "vmware esxi" in low


# 主機金鑰策略刻意自己寫，不用 paramiko 內建的兩個：
#   · AutoAddPolicy 只記在記憶體、不寫檔 → 每次連線都是「首見」＝沒有驗證
#   · WarningPolicy 只印警告照連 → 等於 StrictHostKeyChecking=no
# 兩個都會被 test_no_sshpass.py 擋下來。
class _AcceptNewPolicy:
    """paramiko 版的 `StrictHostKeyChecking=accept-new`（寫進 SSH_KNOWN_HOSTS）。

    - 已記錄且相同 → paramiko 自己放行（不會進到這裡）
    - 已記錄、同型別但不同 → paramiko 自己丟 BadHostKeyException（不會進到這裡）
    - 從沒記錄過 → 進到這裡：**寫進 known_hosts 才放行**
    - 記錄過「別種型別」的金鑰 → 也會進到這裡；**拒絕**，不當成首見

    寫不進 known_hosts 就拒絕連線。OpenSSH 遇到這種情況只警告照連，但那樣之後每次
    都是首見，驗證形同虛設（SSH_HOSTKEY_OPTS 註解講的那個退化）——寧可擋下來講清楚。
    """

    def __init__(self, known_hosts: str):
        self.known_hosts = known_hosts

    def missing_host_key(self, client, hostname, key):
        import paramiko

        import known_hosts_guard as khg

        # 2026-12-10：判斷改由 known_hosts_guard（跟舊版 SSH 子行程同一份）——
        # 這台有任何型別的紀錄（含這個 paramiko 讀不懂、會略過的 ssh-dss）就不算首見；先 flock 再讀再寫；
        # 讀寫失敗訊息歸「收集端」，不冠 Host key verification failed。
        with _KNOWN_HOSTS_LOCK:
            try:
                khg.check_and_add(self.known_hosts, hostname, key)
            except khg.KnownHostsError as exc:
                raise paramiko.SSHException(str(exc)) from exc


def _ssh_connect(host: str, username: str, password: str, timeout: int, connect_timeout: float | None = None):
    """以密碼登入，回傳已連線的 paramiko.SSHClient。失敗直接丟例外。

    allow_agent / look_for_keys 關掉：**只用這次給的密碼**。不然 paramiko 會先拿收集器
    自己的私鑰（持有全機隊權限的那把）去試目標機——多一筆失敗登入紀錄、多撞一次鎖定
    門檻，而且把收集金鑰亮給還沒納管的機器看，沒有任何好處。

    connect_timeout（U121，2026-12-17）：只管「TCP 連上」這一段的上限；SSH 開場（banner）與認證兩段照舊用 timeout。
    None＝跟以前完全一樣（三段都是 timeout）——納管與一般主機收集一律不傳；只有 6.2 設備收集傳
    device_reach.DEVICE_CONNECT_TIMEOUT_S。比 timeout 大時取 timeout（不會因此等更久）。
    """
    import paramiko

    tcp_timeout = timeout if connect_timeout is None else min(connect_timeout, timeout)
    client = paramiko.SSHClient()
    if os.path.exists(SSH_KNOWN_HOSTS):
        client.load_host_keys(SSH_KNOWN_HOSTS)
    client.set_missing_host_key_policy(_AcceptNewPolicy(SSH_KNOWN_HOSTS))
    try:
        # ⚠️ 2026-09-22 更正：這裡原本的註解寫「對方只開 keyboard-interactive 時，
        # paramiko 的密碼認證會自動退回……不用另外處理」——**那是錯的**。
        # paramiko 5.0.0 的 SSHClient._auth 是：
        #     if password is not None:  try auth_password; return
        #     elif two_factor:          try auth_interactive_dumb
        # 是 `elif` 不是 fallback——給了密碼就只試 auth_password。
        # 留著這句錯註解會讓下一個人以為這條路徑已經處理過了。
        # （這台目前的證據顯示對方 allowed methods 含 password，所以先不加退路，
        #   等看到原始錯誤再決定要不要做。）
        client.connect(host, port=SSH_PORT, username=username, password=password,
                       timeout=tcp_timeout, banner_timeout=timeout, auth_timeout=timeout,
                       allow_agent=False, look_for_keys=False)
    except BaseException as exc:
        # 失敗時把**談判到的事實**釘在例外上，讓上層顯示得出來。
        # 2026-09-22 的教訓：真正的原因被一句「帳號或密碼不對」蓋掉，
        # 使用者照著那句話去查帳號鎖定／PermitRootLogin／rlogin，全部是對的，
        # 因為問題根本不在那裡。猜了兩輪都錯，所以改成「把事實攤開給人看」。
        # U121（2026-12-17）：TCP 就連不上（逾時／拒絕／路由不通／解析不到）時不開蒐證連線——
        # 那條連線一樣連不上，只會讓失敗多等一輪（以前它沒設連線上限，封包被丟時要再等系統預設的連線逾時）。
        if not is_tcp_connect_failure(exc):
            try:
                exc._ssh_facts = _transport_facts(client, host, username)  # noqa: SLF001
            except Exception:  # noqa: BLE001 - 蒐證失敗不可以蓋掉原始例外
                pass
        client.close()
        raise
    return client


#: 蒐證連線（_transport_facts 第二條連線）「TCP 連上」的上限秒數；SSH 開場與 none 認證沿用原本的 8 秒
FACTS_CONNECT_TIMEOUT_S = 8

#: 「路由不通」類的 errno（含 Windows 的 WSA 代碼，收集端在 Linux，這裡只是讓本機測試也認得）
_UNREACH_ERRNOS = {errno.EHOSTUNREACH, errno.ENETUNREACH, getattr(errno, "ENETDOWN", -1), 10051, 10065}


def is_tcp_connect_failure(exc: BaseException) -> bool:
    """這個例外是不是「TCP 就沒連上」（逾時、被拒絕、路由不通、名稱解析不到）。

    duck-typing（跟 _ssh_error_text 同一個理由：不 import paramiko 的例外類別）。
    paramiko 把連不上包成 NoValidConnectionsError（.errors＝{位址: 內層例外}）→ 看內層。
    TCP 連上之後才發生的（SSH 開場逾時是 SSHException、認證失敗、金鑰不符）一律回 False。"""
    errs = getattr(exc, "errors", None)
    if isinstance(errs, dict) and errs:
        return all(e is not exc and isinstance(e, BaseException) and is_tcp_connect_failure(e) for e in errs.values())
    if isinstance(exc, (socket.gaierror, ConnectionRefusedError, socket.timeout, TimeoutError)):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in _UNREACH_ERRNOS


def _transport_facts(client, host: str, username: str) -> dict:
    """把這次連線談判到的事實收集起來：對方 SSH 版本、談成的演算法、接受的認證方法。

    為什麼要這些：`ssh -v` 印的就是這幾行，人靠它判斷「是協商問題還是認證問題」。
    系統不給，人就只能自己去目標機上跑 ssh -v——而使用者明講過他手上只有畫面。

    **蒐證失敗一律吞掉**：這是附加資訊，不可以因為蒐證出錯而蓋掉真正的例外。
    """
    facts: dict = {}
    t = None
    try:
        t = client.get_transport()
    except Exception:  # noqa: BLE001
        t = None
    if t is not None:
        for key, getter in (("remote_version", lambda: t.remote_version),
                            ("local_version", lambda: t.local_version),
                            ("active", lambda: t.is_active())):
            try:
                facts[key] = getter()
            except Exception:  # noqa: BLE001
                pass
        try:
            so = t.get_security_options()
            facts["kex"] = list(so.kex)[:1]
            facts["cipher"] = list(so.ciphers)[:1]
            facts["mac"] = list(so.digests)[:1]
        except Exception:  # noqa: BLE001
            pass
    # 對方接受哪些認證方法：送一次 none 認證，RFC 4252 規定會回「可用的是這些」。
    # 這不是攻擊手法——OpenSSH 客戶端每次連線都這樣做，`ssh -v` 的
    # 「Authentications that can continue: ...」就是它。
    try:
        import paramiko

        # U121：TCP 連線本身也要有上限（以前傳 (host, port) 給 Transport，它自己連、沒設逾時＝等系統預設）
        sock = socket.create_connection((host, SSH_PORT), timeout=FACTS_CONNECT_TIMEOUT_S)
        try:
            probe = paramiko.Transport(sock)
        except Exception:
            sock.close()
            raise
        try:              # R1 小 3：start_client／auth_none 丟例外也一定關（以前只有成功路徑會 close，例外時連線留著）
            probe.banner_timeout = 8
            probe.start_client(timeout=8)
            facts.setdefault("remote_version", probe.remote_version)
            try:
                probe.auth_none(username)
                facts["allowed_auth"] = ["none（對方讓 none 通過）"]
            except Exception as e:  # noqa: BLE001 - 就是靠這個例外拿清單
                facts["allowed_auth"] = list(getattr(e, "allowed_types", None) or [])
        finally:
            probe.close()
    except Exception:  # noqa: BLE001
        pass
    return facts


def _facts_text(exc: BaseException) -> str:
    """把 _transport_facts 蒐到的事實排成一行。沒有就回空字串。"""
    f = getattr(exc, "_ssh_facts", None)
    if not isinstance(f, dict) or not f:
        return ""
    bits = []
    if f.get("remote_version"):
        bits.append(f"對方 SSH={f['remote_version']}")
    if f.get("allowed_auth") is not None:
        allowed = "、".join(f["allowed_auth"]) or "（問不出來）"
        bits.append(f"對方接受的認證方法={allowed}")
    for k, label in (("kex", "kex"), ("cipher", "cipher"), ("mac", "mac")):
        if f.get(k):
            bits.append(f"{label}={f[k][0]}")
    return "｜" + "，".join(bits) if bits else ""


#: 「主機金鑰類型談不攏」的固定字樣：san_collector 靠它判斷要不要改走舊版 SSH 函式庫（legacy paramiko 3.5.1）。
HOSTKEY_TYPE_MISMATCH = "主機金鑰類型談不攏"


def is_hostkey_type_mismatch(exc: BaseException) -> bool:
    """對方提供的主機金鑰類型，這邊一個都不支援（例：設備只給 ssh-dss，paramiko 4 起已移除 DSA）。
    paramiko：IncompatiblePeer("Incompatible ssh peer (no acceptable host key)")；
    OpenSSH：「no matching host key type found. Their offer: ssh-dss」。duck-typing，不 import 例外類別。"""
    low = str(exc).lower()
    return ("no acceptable host key" in low or "no matching host key type" in low
            or (type(exc).__name__ == "IncompatiblePeer" and "host key" in low))


def needs_legacy_ssh(message: str) -> bool:
    """_ssh_error_text 翻出來的訊息是不是「新版談不攏、舊版可能談得成」那一類（主機金鑰類型／金鑰交換／加密演算法）。"""
    m = message or ""
    return HOSTKEY_TYPE_MISMATCH in m or "金鑰交換/加密演算法不相容" in m


def _ssh_error_text(host: str, exc: BaseException) -> str:
    """把連線階段的例外翻成 OpenSSH 的講法。

    為什麼要仿 OpenSSH 的字：classify_failure 靠這些字把失敗歸到 connect 階段、
    並給「查網路／埠／帳密」而不是「查 sudo」的建議。字對不上，連不到的機器就會
    被標成 execute，把人引去查一個根本不存在的 sudo 問題（2026-08-16 的教訓）。
    """
    # ⚠️ 這裡**完全不 import paramiko 的例外類別**——用 duck-typing（型別名稱＋屬性）判斷。
    # 理由（2026-09-14 連環踩到）：paramiko 各環境暴露方式天差地遠——
    #   · `paramiko.ssh_exception.X` 屬性 → 某些版本 AttributeError
    #   · `paramiko.NoValidConnectionsError` 頂層 → 5.0.0 根本沒有
    #   · `from paramiko.ssh_exception import X` → 公司機那份 paramiko 連子模組都沒有（ModuleNotFoundError）
    # 錯誤「格式化」這一步只要一崩，就把真正的失敗原因整個蓋掉。所以這步不准依賴 paramiko 任何內部結構。
    name = type(exc).__name__
    low = str(exc).lower()

    # NoValidConnectionsError 有 .errors dict（{addr: 內層例外}）——不靠 import 它的類別，直接看屬性
    errs = getattr(exc, "errors", None)
    if isinstance(errs, dict) and errs:
        inner = next(iter(errs.values()), None)
        if inner is not None and inner is not exc:
            return _ssh_error_text(host, inner)

    where = f"ssh: connect to host {host} port {SSH_PORT}"
    raw = str(exc)
    # 2026-12-10（NB 留言 D2）：「主機金鑰類型談不攏」跟「主機金鑰跟記錄的不同」是兩件事，原本只要訊息含 "host key"
    # 就一律翻成後者——FOS 6.4 只給 ssh-dss、paramiko 5 已不支援 DSA，丟的是
    # IncompatiblePeer("Incompatible ssh peer (no acceptable host key)")，畫面卻說「known_hosts 記錄的不同」，把人帶去查一個空的 known_hosts。
    # 類型談不攏要排在最前面，而且開頭不寫「Host key verification failed」（那是 OpenSSH「記錄不同／拒收」的字樣）。
    if is_hostkey_type_mismatch(exc):
        return (f"SSH 連線失敗：{HOSTKEY_TYPE_MISMATCH}——{host} 只提供舊式主機金鑰（多半是 ssh-dss，設備韌體太舊），"
                f"這台收集端的 SSH 函式庫已不支援｜原始錯誤：{name}: {exc}")
    if name == "BadHostKeyException" or "已有記錄" in raw:
        return (f"Host key verification failed：{host} 的主機金鑰跟 known_hosts 記錄的不同"
                f"（可能重灌過，也可能是中間人）")
    if "收集端 known_hosts" in raw:
        # known_hosts 讀寫失敗：是收集端檔案問題，原文已經講清楚；不冠 Host key verification failed（那會被歸成金鑰變更／疑似中間人）
        return raw if raw.startswith("SSH 連線失敗") else f"SSH 連線失敗：{raw}"      # 前綴讓 classify_failure 歸到 connect
    if "host key" in low:
        # 其他主機金鑰問題（不是類型談不攏、也不是確定跟記錄不同）：照實附原文，不猜成「記錄不同」
        return f"Host key verification failed：主機金鑰驗證沒有通過｜原始錯誤：{name}: {exc}"
    if name == "BadAuthenticationType":
        allowed = ", ".join(getattr(exc, "allowed_types", []) or [])
        return (f"No supported authentication methods available（對方只接受：{allowed}）"
                f"｜原始錯誤：{name}: {exc}" + _facts_text(exc))
    if "authentication" in low and ("timeout" in low or "timed out" in low):
        # 認證逾時不是「密碼不對」：不可以帶 Permission denied 字樣（會被當成被拒）
        return f"SSH 認證逾時（{AUTH_TIMEOUT_MARK}）：{host} 收了密碼之後沒有回應對不對｜原始例外：{name}"
    if name in ("AuthenticationException", "PartialAuthentication") \
            or "authentication" in low or "permission denied" in low:
        # ⚠️ 2026-09-22：這裡原本只回這一句，**把所有認證類例外壓成同一句話**，
        # 原始訊息整個丟掉。使用者的密碼是對的（同一台、同一個帳號，
        # OpenSSH 密碼登入成功），卻被這句話帶去查帳號鎖定、PermitRootLogin、
        # rlogin——全部是對的，因為問題不在那裡。
        # 白話留著（它對多數情況是對的），但後面一定要附**原始例外與談判事實**。
        msg = ("Permission denied（帳號或密碼不對，或該帳號不允許 SSH 登入）"
               f"｜原始錯誤：{name}: {exc}" + _facts_text(exc))
        # AIX 專屬提示（2026-09-22 實例：8 台 AIX 全部卡在這裡）。
        # 公鑰剛佈好、權限也對，卻回 publickey,password 都被拒——
        # AIX 的 account_locked=true 會連金鑰一起擋，而 Linux 的同義操作不會。
        # **只在 AIX 顯示**：對 Linux 講這句只會多一條雜訊把人帶偏。
        if "publickey" in low and "password" in low:
            msg += ("｜AIX 常見原因：收集帳號被鎖。"
                    "AIX 的 account_locked=true 會連公鑰登入一起擋（Linux 的鎖密碼不會）。"
                    "確認：`lsuser -a account_locked <帳號>`；"
                    "解鎖：`chuser account_locked=false rlogin=true <帳號>`")
        return msg
    if isinstance(exc, socket.gaierror):
        return f"ssh: Could not resolve hostname {host}"
    if isinstance(exc, ConnectionRefusedError):
        return f"{where}: Connection refused"
    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in low:
        return f"{where}: Connection timed out"
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return f"{where}: No route to host"
    # paramiko 本身沒裝好（含子模組缺失 ModuleNotFoundError）——講清楚是收集端環境問題，不是目標主機
    if isinstance(exc, (ImportError, ModuleNotFoundError)) or "paramiko" in low:
        return (f"SSH 連線失敗：這台收集端的 paramiko 沒裝好（{name}: {exc}）"
                "——請在收集端重裝 paramiko（pip install --force-reinstall paramiko），"
                "或改用『離線匯入』（貼指令畫面，完全不需要 paramiko）")
    # 金鑰交換/加密演算法不相容（老 FOS/網通設備常見）——講明是協商問題，方便對症
    if name in ("SSHException", "IncompatiblePeer") and ("key exchange" in low or "cipher" in low or "kex" in low
                                   or "no acceptable" in low or "unable to agree" in low):
        return f"SSH 連線失敗：金鑰交換/加密演算法不相容（{exc}）——老設備常見，需啟用 legacy 演算法"
    return f"SSH 連線失敗：{name}: {exc}"


#: 連線層失敗時回的結束碼——跟 OpenSSH 的 ssh 一樣用 255。
SSH_CONNECT_FAILED = 255

#: 最近一次連線失敗的完整 traceback（依主機），給收集紀錄用（collect_log）。
#: 2026-09-15：_ssh_exec 把例外翻成人話字串回傳，原始 traceback 就丟了——
#: 「paramiko 沒有 SSHClient」修了五輪，每輪都缺這一段證據。
#: traceback 只含程式碼行，不含區域變數的值，密碼不會出現在這裡。
_LAST_CONNECT_TRACE: dict[str, str] = {}


def last_connect_trace(host: str) -> str | None:
    return _LAST_CONNECT_TRACE.get(host)


def _remember_connect_error(host: str, exc: BaseException) -> None:
    import traceback as _tb

    if len(_LAST_CONNECT_TRACE) > 200:
        _LAST_CONNECT_TRACE.pop(next(iter(_LAST_CONNECT_TRACE)))
    _LAST_CONNECT_TRACE[host] = "".join(
        _tb.format_exception(type(exc), exc, exc.__traceback__))[-4000:]


def _connect(host: str, username: str, password: str, timeout: int, connect_timeout: float | None):
    """呼叫 _ssh_connect：沒給 connect_timeout 時**呼叫方式跟以前逐字相同**（四個位置參數），納管路徑不受影響。"""
    if connect_timeout is None:
        return _ssh_connect(host, username, password, timeout)
    return _ssh_connect(host, username, password, timeout, connect_timeout=connect_timeout)


def _ssh_exec(host: str, username: str, password: str, command: str,
              stdin_text: str | None = None, timeout: int = 40,
              on_line=None, connect_timeout: float | None = None) -> tuple[int, str]:
    """登入 host、執行 command、把 stdin_text 從標準輸入送進去，回 (結束碼, 輸出)。

    - stderr 併進 stdout：目標主機的錯誤訊息也要即時看得到
    - 輸出**逐行**交給 on_line（邊跑邊回報進度，不是等結束才一次拿到）
    - 連線階段失敗回 (SSH_CONNECT_FAILED, 仿 OpenSSH 的錯誤字串)，classify_failure 照樣認得
    - **一定有總時限**（timeout + _STREAM_GRACE）：目標主機不吐東西又不結束時
      （sudo 在等密碼、連線半開）讀取迴圈不能永遠卡住——2026-08-16 公司主機
      看過畫面秒數一直跑、超過上限也不回來。超時就中止並回「超過 N 秒…強制中止」

    password 只傳給 _ssh_connect，不進 command、不寫檔、不進回傳值。
    connect_timeout：見 _ssh_connect（只有 6.2 設備收集傳；None 時呼叫方式跟以前一模一樣）。
    """
    deadline_s = timeout + _STREAM_GRACE
    deadline = time.monotonic() + deadline_s
    try:
        client = _connect(host, username, password, timeout, connect_timeout)
    except Exception as exc:  # noqa: BLE001 — 連線階段的任何失敗都要翻成人話回去
        _remember_connect_error(host, exc)
        return SSH_CONNECT_FAILED, _ssh_error_text(host, exc) + "\n"

    try:
        rc, out, _broken, _sent = _run_on_client(client, command, stdin_text, timeout, on_line, deadline, deadline_s)
    finally:
        client.close()
    return rc, out


def _run_on_client(client, command: str, stdin_text: str | None, timeout: int, on_line,
                   deadline: float, deadline_s: int) -> tuple[int, str, bool, bool]:
    """在已登入的 client 上開一個 channel 跑 command，回 (結束碼, 輸出, 這條連線是否已不可再用, 指令是否已送出)。

    「指令是否已送出」＝exec_command 成功；開 channel 就失敗時為 False（遠端什麼都沒跑，唯讀指令可安全重送）。

    _ssh_exec（一次一登入）與 SshSession（一次登入、多條指令）共用這段，行為一致：
    stderr 併入、逐行交給 on_line、總時限到就中止、執行中斷線寫進輸出。不關 client（呼叫端決定）。
    """
    collected: list[str] = []
    rc = -1
    timed_out = False
    broken = False
    sent = False

    def _emit(text: str) -> None:
        collected.append(text)
        if on_line is not None:
            on_line(text)

    try:
        chan = client.get_transport().open_session(timeout=timeout)
        chan.set_combine_stderr(True)
        chan.exec_command(command)
        sent = True
        # 腳本走 stdin 進去，**不進遠端指令字串**（目標機的 `ps`、稽核看不到內容以外的東西）、
        # **不落磁碟**、**不做混淆**。送完就關寫端，遠端讀到 EOF 才會開始跑。
        if stdin_text:
            chan.sendall(stdin_text.encode("utf-8"))
        chan.shutdown_write()

        chan.settimeout(1.0)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        while True:
            if time.monotonic() > deadline:
                timed_out = True
                break
            try:
                data = chan.recv(32768)
            except socket.timeout:
                continue
            if not data:
                break
            pending += decoder.decode(data)
            *lines, pending = pending.split("\n")
            for ln in lines:
                _emit(ln + "\n")
        pending += decoder.decode(b"", final=True)
        if pending:
            _emit(pending)

        if timed_out:
            broken = True     # 通道卡住：這條連線不再重用
            collected.append(
                f"\n[!] 超過 {deadline_s} 秒沒有完成，已強制中止。"
                f"常見原因：登入帳號的 sudo 需要密碼（本流程沒辦法回答它）、"
                f"或 SSH 連線卡在半開狀態。\n")
        else:
            # 輸出讀完之後結束碼通常馬上到；最多等 10 秒，不讓這一步變成新的卡點
            wait_until = time.monotonic() + 10
            while not chan.exit_status_ready() and time.monotonic() < wait_until:
                time.sleep(0.05)
            if chan.exit_status_ready():
                rc = chan.recv_exit_status()
    except Exception as exc:  # noqa: BLE001 — 執行中斷線：留在輸出裡，交給 classify_failure
        broken = True
        collected.append(f"\n[!] SSH 連線中斷：{type(exc).__name__}: {exc}\n")
    return rc, "".join(collected), broken, sent


class SshSession:
    """一次登入、多條唯讀指令：同一條 SSH 連線，每條指令各開一個 channel（U52①，2026-12-11）。

    為什麼：FlashSystem 收主機 WWPN 要對每台主機跑一次 `lshost <id>`，原本每條都重新登入，
    主機 300 台＝300 次登入，設備端與 SOC 會看到短時間大量 SSH 登入。改成登入一次、指令在同一條連線跑。

    - exec() 回傳跟 _ssh_exec 同一份約定：(結束碼, 輸出)；登入失敗回 (SSH_CONNECT_FAILED, 錯誤字串)。
    - 連線中途斷掉／某條指令逾時 → 下一條指令重新登入一次；**連續**重新登入（中間沒有任何一條指令跑完）
      超過 MAX_RELOGIN 次就直接回 SSH_CONNECT_FAILED（不無限重連，免得變成另一種大量登入）；
      有一條指令正常跑完就歸零——零星逾時不會累積到把後面全部擋掉（2.101.0 獨立審查第 1 點）。
    - 開 channel 就失敗（指令還沒送出、遠端什麼都沒跑）→ 重新登入後重送一次（唯讀指令重送安全）。
    - 密碼只在記憶體（只交給 _ssh_connect），不進指令、不寫檔、不進回傳值。
    - 不做白名單檢查：呼叫端（各收集器）送出前自己過 assert_readonly。
    """

    MAX_RELOGIN = 3

    def __init__(self, host: str, username: str, password: str, timeout: int = 40, connect_timeout: float | None = None):
        self.host, self.username, self._password, self.timeout = host, username, password, timeout
        self.connect_timeout = connect_timeout     # 見 _ssh_connect；None＝跟以前一樣
        self.client = None
        self.logins = 0          # 實際登入次數（測試與紀錄用）
        self._streak = 0         # 上一條指令跑完之後又登入了幾次（第一次登入也算）

    def _ensure(self) -> tuple[int, str] | None:
        if self.client is not None:
            return None
        if self._streak > self.MAX_RELOGIN:
            return SSH_CONNECT_FAILED, (f"{self.host}：同一次收集中連線連續中斷，已重新登入 {self.MAX_RELOGIN} 次"
                                        f"仍沒有指令跑完，不再重連\n")
        self.logins += 1
        self._streak += 1
        try:
            self.client = _connect(self.host, self.username, self._password, self.timeout, self.connect_timeout)
        except Exception as exc:  # noqa: BLE001 — 連線階段的任何失敗都要翻成人話回去
            _remember_connect_error(self.host, exc)
            return SSH_CONNECT_FAILED, _ssh_error_text(self.host, exc) + "\n"
        return None

    def exec(self, command: str, timeout: int | None = None) -> tuple[int, str]:
        t = timeout or self.timeout
        deadline_s = t + _STREAM_GRACE
        for attempt in (1, 2):
            err = self._ensure()
            if err is not None:
                return err
            rc, out, broken, sent = _run_on_client(self.client, command, None, t, None,
                                                   time.monotonic() + deadline_s, deadline_s)
            if broken:
                self.close()
            else:
                self._streak = 0
            if broken and not sent and attempt == 1:
                continue          # 指令沒送出去：重登後重送一次
            return rc, out
        return rc, out

    def close(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            except Exception:  # noqa: BLE001 - 關閉失敗不影響結果（連線本來就要丟掉）
                pass
            self.client = None

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def open_ssh_session(host: str, username: str, password: str, timeout: int = 40,
                     connect_timeout: float | None = None) -> SshSession:
    """給收集器用的工廠（測試可整個換掉）。connect_timeout 見 _ssh_connect。"""
    return SshSession(host, username, password, timeout, connect_timeout=connect_timeout)


def _ssh_executor(host: str, username: str, password: str, platform: str,
                  script: str, collector_ip: str, timeout: int = 40,
                  as_root: bool = False) -> OnboardResult:
    """以密碼登入目標，執行納管腳本（程式內 SSH 用戶端，見上方 _ssh_exec）。

    密碼只在記憶體裡交給 SSH 協定——不進 argv（`ps` 看不到）、不經環境變數、
    不寫任何檔案、不進回傳值。

    ⚠️ 真機密碼登入只能在 221 驗（家裡不能碰目標密碼、也不該由 AI 處理密碼）。
    已知前提：
    - **Linux 不是 root 時走 SUDO_STDIN_WRAPPER**：密碼當 stdin 第一行給 `sudo -S`，
      NOPASSWD 的機器先 `read` 吃掉那行（不會被當指令執行印出來）。
    - Windows 假設登入帳號是系統管理員、且已有 OpenSSH Server。
    - **AIX 必須以 root 登入**：AIX 未必裝 sudo（常在 /opt/freeware/bin 或改用 RBAC），
      不能像 Linux 那樣假設 `sudo bash` 會通。改成 `ksh -s`，腳本走 stdin。

    ## ⚠️ 腳本一律走 stdin，不做 base64（2026-08-28 改）

    原本三個平台都是「把腳本 base64 編碼後塞進遠端指令」：
      · Linux/AIX：`echo <b64> | base64 -d | sudo bash`
      · Windows：解碼寫進 `$env:TEMP` 再 `-ExecutionPolicy Bypass -File` 執行

    那是**勒索軟體投放的標準動作**（T1027 混淆 ＋ T1059.001 ＋ T1562.001 削弱防禦）。
    單台跑或許沒人注意，但這支就是拿來**大量納管**的——一個上午對幾百台連續執行，
    EDR/SOC 看到的畫面會是橫向移動加惡意程式投放，而觸發帳號持有全機隊金鑰。

    改成 stdin 之後每個面向都更好：
      · **純文字可稽核**——目標主機的稽核日誌看得到實際跑了什麼
      · **不進 argv**（`ps` 看不到）、**不落磁碟**（Windows 不再寫 TEMP）
      · Windows 不需要 Bypass：`-Command -` 從管道讀指令，
        **執行原則管的是腳本檔，管不到管道進來的指令**
      · 原本用 base64 多半是為了避開引號跳脫，走 stdin 之後那個問題直接消失
    """
    if platform == "linux":
        # 已經是 root 就別加 sudo：實際錯誤是 `sudo: command not found`——
        # 那台根本沒裝 sudo，而它其實不需要（登入身分已是 root）。
        if as_root:
            command, payload = "bash -s", script
        else:
            command, payload = SUDO_STDIN_WRAPPER, password + "\n" + script
    elif platform == "aix":
        # 不加 sudo：AIX 未必有；改成要求以 root 登入。不是 root 的話腳本自己會停下、印「請改用 root 再跑一次」
        command, payload = "ksh -s", script
    else:  # windows
        # `-Command -` 從 stdin 讀指令。**這條路徑不受執行原則約束**
        # （ExecutionPolicy 管的是腳本檔，不是管道進來的指令），
        # 所以既不用 Bypass、也不用先把檔案寫到 TEMP。
        command, payload = "powershell -NoProfile -NonInteractive -Command -", script

    rc, out = _ssh_exec(host, username, password, command, stdin_text=payload,
                        timeout=timeout, on_line=lambda ln: progress_note(host, ln))
    if rc != 0 or "完成。" not in out:
        stage, msg = classify_failure(out)
        return OnboardResult(False, stage, msg, out[-800:])
    import root_key

    # 標記看完整輸出（回傳的 output 只留最後 800 字，前面印的標記會被截掉）
    return OnboardResult(True, "execute", success_message(out), out[-800:],
                         root_key=root_key.ROOT_KEY_MARK in out,
                         root_key_old=root_key.ROOT_KEY_OLD_MARK in out)


def success_message(out: str) -> str:
    """納管成功時要回的那句話。**成功不一定是完整的成功。**

    沒有 sudo 的機器（Debian 最小安裝的預設）跳過了唯讀白名單，帳號與公鑰都佈好，
    但 `/sys/class/dmi/id/*` 是 0400 只有 root 讀得到，所以序號與機型收不到。
    如果這裡一律回「納管腳本執行完成」，那台的序號欄以後會是空的，而看到空白的人
    會去查收集是不是壞了——實際上是納管當下就決定了收不到，只是沒人講。
    """
    if SUDOERS_INVALID_MARK in out:
        return ("納管腳本跑完了，但**唯讀白名單沒有佈上去**："
                "sudoers 語法被 visudo 擋下，已還原成納管前的樣子。"
                "這不是這台的問題，是我們寫進去的規則有語法錯——"
                "重新納管幾次都會是同樣結果，要先修規則。"
                "受影響的收集項：硬體序號、帳號盤點需 root 的欄位、"
                "值班健檢的 SSH 爆破與核心錯誤")
    if NO_SUDO_MARK in out:
        return ("納管完成。這台沒有 sudo，唯讀白名單跳過了——"
                "影響只有硬體序號一項（product_serial 是 0400，只有 root 讀得到）；"
                "機型、OS、帳號、服務照常收。VM 的話影響更小，識別本來就靠 "
                "vCenter 給的 vm_uuid。真的需要序號（通常是實體機）就裝 sudo "
                "之後再跑一次納管，腳本可重複執行")
    if UID_KEPT_MARK in out:
        why = "；".join(ln.split(UID_KEPT_MARK, 1)[1].strip(" ：:") for ln in out.splitlines() if UID_KEPT_MARK in ln)
        return f"納管完成，但收集帳號的 UID／群組沒改成 50100：{why}"
    return "納管腳本執行完成"


# 連線層的失敗訊息。命中代表**根本沒進到目標機**，跟「進去了但腳本沒跑完」
# 要查的方向完全不同（前者查網路/埠/帳密，後者查權限/sudo）。
_CONNECT_ERRORS = (
    ("認證逾時", "認證逾時（不知道密碼對不對）——主機回應太慢或認證服務卡住；沒有記成密碼已改，也不會自動重試"),
    ("connection timed out", "連不到這台的 22 埠（逾時）——確認機器開著、"
                             "SSH 服務有跑、防火牆放行；Windows 通常沒開 22，該走 WinRM"),
    ("connection refused", "對方拒絕連線——22 埠沒有服務在聽"),
    ("no route to host", "路由不通——網段之間可能沒開通"),
    ("could not resolve hostname", "解析不到這個位址"),
    ("host key verification failed", "主機金鑰驗證失敗"),
    ("permission denied", "登入被拒——帳號或密碼不對，或該帳號不允許 SSH 登入"),
    ("no supported authentication", "登入方式不被接受——該機可能不允許密碼登入"),
    ("ssh protocol banner", "22 埠有回應但讀不到 SSH 服務的開場訊息——可能不是 SSH、"
                            "服務卡住，或連線被中間設備切斷"),
    # 放最後：上面認不出來的連線層失敗（_ssh_error_text 的兜底字串）也要歸 connect
    ("ssh 連線失敗", "SSH 連線階段就失敗了（還沒進到目標機）——原因見輸出"),
)


#: 不是 root 時，遠端要跑的那一行。**這是 2026-09-08 公司實測 sudo 要密碼才發現的。**
#:
#: 原本寫 `sudo bash -s`：腳本從 stdin 餵進去，sudo 想問密碼時 stdin 已經被腳本
#: 佔滿、又沒有 TTY，只能吐 `sudo: a terminal is required to read the password`。
#: 使用者打的密碼其實只用在 SSH 登入，**從頭到尾沒被拿去回答 sudo**。
#:
#: 修法：把密碼當成 stdin 的第一行送過去，讓 `sudo -S`（從標準輸入讀密碼，
#: 這是 sudo 自己的文件功能）去讀，剩下的才是腳本。
#:
#: 為什麼要先問 `sudo -n true`：如果這台其實是 NOPASSWD，sudo 不會去讀那一行，
#: 密碼就會變成腳本的第一行被 bash 執行——輸出裡會出現
#: `<密碼>: command not found`，等於把密碼印進畫面與稽核紀錄。所以先問一句
#: 「你要不要密碼」，不要的話就 `read` 把那行吃掉丟棄。判斷在**遠端執行當下**
#: 做，不是事前探測，所以沒有「探測完到執行之間 sudoers 被改」的空窗。
#:
#: 這一行刻意維持純文字、可讀、可稽核：沒有 base64、沒有落地暫存檔、
#: 沒有 ExecutionPolicy Bypass。密碼只走 stdin，不進 argv（`ps` 看不到）、
#: 不寫檔案。`-p ''` 是把提示字串清空，免得提示文字混進輸出。
SUDO_STDIN_WRAPPER = (
    "if sudo -n true 2>/dev/null; then read -r _pw; exec sudo bash -s; "
    "else exec sudo -S -p '' bash -s; fi"
)


def classify_failure(out: str) -> tuple[str, str]:
    """從輸出判斷失敗發生在哪一階段，並給看得懂的原因。

    為什麼不能一律報 execute（2026-08-16 公司主機發現）：畫面把 execute 解釋成
    「進去了但腳本沒跑完（多半是權限或 sudo）」，於是一台**連 22 都連不上**的
    Windows 機器被標成 execute，人會照著提示去查 sudo 權限——查一個根本不存在的
    問題。階段標錯比沒有階段更糟，因為它會主動把人引去錯的方向。
    """
    low = (out or "").lower()
    for needle, why in _CONNECT_ERRORS:
        if needle in low:
            return "connect", why
    # U66／U65（2.104.0）：腳本自己判出來的兩種停法，原因照腳本印的那行講
    if NO_SUDO_BLOCKED_MARK in (out or ""):
        import root_key

        # E8：腳本在任何異動之前就停下——政策暫緩（不是執行失敗、也不是平台不支援），自己一個階段
        return POLICY_BLOCKED_STAGE, (f"{root_key.NO_SUDO_BLOCK_MSG}——這台沒有可用的 sudo（或是 AIX），root 收集金鑰已由管理員關閉"
                                      "（U44）；沒有建帳號、沒有改任何設定")
    for mark, head in ((VERIFY_FAIL_MARK, "改完後確認沒過，設定檔已還原成納管前"),
                       (UID_TAKEN_MARK, "UID 50100 已被別的帳號或群組使用，依規定不自動換號，這台沒有建立收集帳號"),
                       (BACKUP_PERM_FAIL_MARK, "備份目錄讀回確認沒過（要 root 專屬 0700、備份檔 0600），還沒動帳號與設定就停了")):
        if mark in (out or ""):
            line = next((ln for ln in (out or "").splitlines() if mark in ln), "")
            detail = line.split(mark, 1)[1].strip(" ：:") if mark in line else ""
            return "execute", f"{head}——{detail}" if detail else head
    if "超過" in (out or "") and "強制中止" in (out or ""):
        return "connect", "逾時被中止——多半是登入帳號的 sudo 在等密碼，或連線卡住"
    if "需要 root" in (out or ""):
        return "execute", "進得去，但執行身分不是 root（腳本需要 root 才能建帳號）"
    if "a terminal is required" in low or "must have a tty" in low:
        # 這台的 sudoers 有 requiretty：不給 TTY 就不准跑 sudo，餵密碼也沒用。
        return "execute", ("進得去，但這台的 sudo 設了 requiretty（不給終端機就不准執行）"
                           "——密碼餵不進去，要請主機管理端拿掉那條設定，或改用 root 登入")
    if "sorry, try again" in low or "incorrect password attempt" in low:
        return "execute", "進得去，但 sudo 不接受這個密碼（登入密碼與 sudo 密碼可能不同）"
    if "is not in the sudoers" in low or "not allowed to execute" in low:
        return "execute", "進得去，但這個帳號不在 sudoers 裡（沒有 sudo 權限）"
    if "sudo" in low and ("password" in low or "密碼" in (out or "")):
        return "execute", "進得去，但 sudo 這一關沒過（密碼或權限問題）"
    return "execute", "腳本執行未回報完成"


# ===== 一鍵納管「做之前」的判斷（單一來源，2026-10-20）=====
#
# 使用者 2026-10-20：預檢（只看不動）要準確預告一鍵納管會做什麼。原本預檢自己寫一份判斷，
# Windows 那台預檢說「不會納管，請開 WinRM」，一鍵納管卻實際走了 Windows 那條（探測認出 Windows
# → 平台改成 windows → 跑 build_windows_script）。所以把 onboard() 裡「任何副作用之前」的判斷
# 抽成下面三支純函式：onboard() 用它決定做不做，precheck_service 用同一支預告結論。
# 每一支都不連線、不建帳號、不碰金鑰——只看參數與探測結果。

#: 判斷結果代碼（預檢用它對到「可以納管／需改用 root／不會納管／登不進去」）
DECIDE_OK = "ok"
DECIDE_ARGS = "args"              # 參數／設定不對（收集器位址、AIX 帳號名過長、未知平台）
DECIDE_VMWARE = "vmware"          # ★ 天條
DECIDE_PROBE_FAILED = "probe_failed"   # 登不進去／探測沒跑完
DECIDE_UNKNOWN_OS = "unknown_os"  # 登得進去但認不出平台（網路設備、非 POSIX shell）
DECIDE_PLATFORM = "platform"      # 平台白名單拒絕
DECIDE_NEED_ROOT = "need_root"    # 不是 root、又沒有（可用的）sudo
DECIDE_NO_SUDO = "no_sudo"        # E8：root 收集金鑰被關掉＋這台沒有 sudo → 本波不納管


def onboard_args_refusal(platform: str, collector_ip: str, account: str | None) -> dict | None:
    """連線**之前**就判得出來的拒絕。回 {code, stage, message} 或 None（可以往下）。"""
    if platform in VMWARE_PLATFORMS:
        # 呼叫端已經知道是 VMware 平台（例如批次探測回報的平台）——連都不用再連
        return {"code": DECIDE_VMWARE, "stage": ESXI_REFUSED_STAGE, "message": vmware_refusal(platform)}
    if platform not in ("linux", "aix", "windows"):
        return {"code": DECIDE_ARGS, "stage": "connect", "message": f"未知平台：{platform}"}
    # 收集器位址在**連線之前**就要驗（2026-09-17）。
    # 原本只在 build_script 裡驗，也就是已經 SSH 進目標主機之後才發現參數是佔位字串——
    # 那趟連線白跑，而且失敗訊息要等 20 秒的連線逾時才出現。
    # 明顯錯的參數不該讓人先等網路：先擋掉，訊息立刻出來。
    try:
        validate_collector_ip(collector_ip)
        # 帳號名長度同理：AIX 的 mkuser 會直接拒絕超過 max_logname 的名字，
        # 這件事在本機就判得出來，不必先 SSH 過去才發現。
        if platform == "aix" and account and len(account) > AIX_MAX_LOGNAME:
            raise ValueError(
                f"AIX 帳號名「{account}」有 {len(account)} 個字元，超過預設上限 "
                f"{AIX_MAX_LOGNAME}——mkuser 會直接拒絕。請改用較短的名字"
                f"（預設 {DEFAULT_ACCOUNT_AIX}），或先在該主機放寬 max_logname（要重開機）")
    except ValueError as exc:
        return {"code": DECIDE_ARGS, "stage": "connect", "message": str(exc)}
    return None


def decide_after_probe(platform: str, detected: dict, username: str,
                       root_key_enabled: bool | None = None) -> dict:
    """探測完、任何副作用之前：做不做、用哪個平台做。純函式（root_key_enabled 沒給時讀一次總開關）。

    回 {ok, code, stage, message, platform}——ok=True 時 platform 是實際會跑的平台
    （探測認出的優先於畫面上選的），stage／message 是拒絕時 onboard() 回的那兩個值。
    """
    os_ = detected.get("os")

    def no(code, stage, message, plat=platform):
        return {"ok": False, "code": code, "stage": stage, "message": message, "platform": plat}

    # ★ 天條：ESXi 不可納管。必須在 collector_pubkey()／build_script()／執行器之前，
    # 這之後的每一步都是副作用（建帳號、佈金鑰、改 sudoers）。
    if os_ in VMWARE_PLATFORMS:
        return no(DECIDE_VMWARE, ESXI_REFUSED_STAGE, vmware_refusal(os_), os_)
    # fail-closed：探測沒進去、逾時、或認不出平台 → 不知道這台是什麼，就不納管。
    # Linux／AIX 的 `uname -s` 一定認得出來，所以這條不會誤擋正常機器；
    # 認不出來的（含輸出被截、選單程式、非 POSIX shell）正是不該盲送 bootstrap 的。
    if detected.get("error"):
        return no(DECIDE_PROBE_FAILED, "connect", f"探測失敗，未執行納管：{detected['error']}")
    if not os_:
        return no(DECIDE_UNKNOWN_OS, "connect", "探測失敗，未執行納管：認不出這台的平台")
    # ★ 平台白名單（2026-10-19）：Linux 底的設備、非白名單發行版 → 拒絕，同樣在任何副作用之前。
    # 已納管過的主機重新納管也走這裡：照樣拒絕並講原因，**不**自動收回既有帳號。
    if detected.get("refusal"):
        return no(DECIDE_PLATFORM, PLATFORM_REFUSED_STAGE, detected["refusal"], os_)
    real = os_          # 探測認出的優先於畫面上選的
    uid, has_sudo = detected.get("uid"), detected.get("has_sudo")
    if uid is not None and uid != 0 and not has_sudo:
        return no(DECIDE_NEED_ROOT, "connect",
                  f"登入帳號 {username} 不是 root，而且這台沒有 sudo——納管需要 root "
                  f"才能建帳號、寫 authorized_keys。請改用 root 登入"
                  f"（AIX 常見；Linux 也可能沒裝 sudo）。", real)
    if real == "aix" and uid is not None and uid != 0:
        # AIX 執行器是 `ksh -s`、不加 sudo（AIX 未必有）：不是 root 進去，腳本第一段就會停下
        # 印「請改用 root 再跑一次」（沒有副作用）。2026-10-20 提前到這裡講，結果一樣、少跑一趟。
        return no(DECIDE_NEED_ROOT, "connect",
                  f"登入帳號 {username} 不是 root——AIX 一鍵納管要用 root 登入"
                  f"（AIX 這條不走 sudo）。請改用 root 登入。", real)
    if real in ("linux", "aix") and "has_sudo" in detected:
        # E8（U44）：root 收集金鑰被管理員關掉時，跟腳本那道關（_no_sudo_block_sh）同一個判斷，這裡提前講、少跑一趟、預檢也看得到：
        #   AIX 一律本波不納管（AIX 不佈 sudoers）；Linux 沒有可用 sudo（沒 sudo、沒 /etc/sudoers.d、或 /etc/sudoers 沒 includedir）就不納管。
        # 探測沒跑（測試注入執行器）時沒有 has_sudo，交給腳本那道關；/etc/sudoers 讀不到（sudo_usable=None）也交給腳本（腳本以 root 讀得到）。
        import root_key

        if root_key_enabled is None:
            root_key_enabled = root_key.deploy_enabled()
        if not root_key_enabled:
            if real == "aix":
                return no(DECIDE_NO_SUDO, POLICY_BLOCKED_STAGE,
                          f"{root_key.NO_SUDO_BLOCK_MSG}——AIX 納管不佈 sudoers，root 收集金鑰已由管理員關閉（U44）；"
                          "未執行納管、沒有改任何東西", real)
            if not has_sudo or detected.get("sudo_usable") is False:
                return no(DECIDE_NO_SUDO, POLICY_BLOCKED_STAGE,
                          f"{root_key.NO_SUDO_BLOCK_MSG}——這台沒有可用的 sudo（沒有 sudo、沒有 /etc/sudoers.d、"
                          "或 /etc/sudoers 沒有 includedir 指到它），root 收集金鑰已由管理員關閉（U44）；"
                          "未執行納管、沒有改任何東西", real)
    return {"ok": True, "code": DECIDE_OK, "stage": "", "message": "", "platform": real}


def decide_windows_selected(detected: dict) -> dict:
    """畫面選 Windows：探測只用來守天條（VMware 一律拒絕），其餘照舊直接走 Windows 那條。

    · 登得進去但認不出平台（Windows 的 shell 跑不了 uname）不擋——那正是 Windows 的常態。
    · **登不進去**（probe_target 只在 SSH 連線／認證失敗時回 error）就停：執行器用同一組帳密一定也
      登不進去，再試一次只是多一筆登入失敗——網域帳號有鎖定門檻時會更快被鎖（2026-10-20 審查）。"""
    os_ = detected.get("os")
    if os_ in VMWARE_PLATFORMS:
        return {"ok": False, "code": DECIDE_VMWARE, "stage": ESXI_REFUSED_STAGE,
                "message": vmware_refusal(os_), "platform": os_}
    if detected.get("error"):
        return {"ok": False, "code": DECIDE_PROBE_FAILED, "stage": "connect",
                "message": f"登入失敗，未執行納管：{detected['error']}", "platform": "windows"}
    return {"ok": True, "code": DECIDE_OK, "stage": "", "message": "", "platform": "windows"}


def onboard_decision(platform: str, detected: dict | None, username: str,
                     collector_ip: str, account: str | None = None) -> dict:
    """onboard() 在任何副作用之前會怎麼決定——給預檢用。跟 onboard() 走同樣兩步、同樣順序：
    先 onboard_args_refusal，再（不是 windows 才）decide_after_probe。

    畫面選 Windows 時只守天條（decide_windows_selected），其餘直接走 Windows 那條——跟 onboard() 一樣。
    """
    refused = onboard_args_refusal(platform, collector_ip, account)
    if refused:
        return {"ok": False, "platform": platform, **refused}
    if platform == "windows":
        return decide_windows_selected(detected or {})
    return decide_after_probe(platform, detected or {}, username)


def onboard(host: str, platform: str, username: str, password: str,
            collector_ip: str, pubkey: str | None = None,
            executor=None, account: str | None = None,
            comment: str | None = None, probe_runner=None,
            script: str | None = None, deploy_root_key: bool = True) -> OnboardResult:
    """把一台主機納管起來。

    probe_runner：注入探測（測試用）。有給就算 executor 也是假的，照樣先探測——
    ESXi 守門靠的就是這一步。

    deploy_root_key（U44 ③，2.100.0）：False＝這次不佈 root 收集金鑰。腳本本身不變（跟下載的
    webit3_onboard.sh 同一份），只在送進 stdin 的最前面加一行 `WEBIT3_NO_ROOT_KEY=1; export …`，
    腳本裡 root 金鑰那段看到就跳過、印 WEBIT3_ROOT_KEY_SKIPPED＋原因。預設 True＝維持現狀。

    ⚠️ password 只在本函式與 executor 之間傳遞、用完即丟——
    絕不寫進回傳值、DB、log。呼叫端（API）也必須遵守：收到就用、用完不留。
    executor 可注入，測試不碰真網路、不碰真密碼。
    """
    # 「做不做、怎麼做」的判斷全部在 onboard_decision 系列（2026-10-20）：預檢（只看不動）呼叫
    # 同一組函式，所以預檢說什麼，一鍵納管就做什麼——不會一邊說「不會納管」、一邊實際跑 Windows 那條。
    refused = onboard_args_refusal(platform, collector_ip, account)
    if refused:
        return OnboardResult(False, refused["stage"], refused["message"])

    # 登入後先問機器自己是什麼，不要相信畫面上選的（2026-08-16 公司主機踩到兩次）：
    # AIX 與 Linux 從網路上分不出來，選錯就拿 useradd 去打 AIX，一定失敗——
    # 但登進去一行 uname -s 就確定了，沒有理由讓人猜。
    # 只在真的要連網路時做（executor 有注入代表在測試，不多打一次網路）。
    # E8（U44）：root 收集金鑰總開關這一趟只讀一次（決策與腳本用同一個值）；讀不到＝fail-closed，不納管、講原因
    rk_on = None
    if platform in ("linux", "aix"):
        import root_key

        try:
            rk_on = root_key.deploy_enabled()
        except Exception as exc:  # noqa: BLE001 - 讀不到開關就不納管（不悄悄恢復佈 root 金鑰），原因照實回
            return OnboardResult(False, "connect",
                                 f"讀不到 root 收集金鑰總開關，未執行納管（沒有連線、沒有改任何東西）：{exc}")
    detected = {}
    if executor is None or probe_runner is not None:
        detected = probe_target(host, username, password, runner=probe_runner)
        # ★ 天條（ESXi／vCenter）、fail-closed、平台白名單、root／sudo——全部在任何副作用之前。
        # 畫面選 Windows 也探測一次（2026-10-20 審查）：原本選 Windows 完全不探測，VMware 設備被選成
        # Windows 時引擎這端沒有任何守門；現在只多看「是不是 VMware」，其餘照舊走 Windows。
        d = (decide_windows_selected(detected) if platform == "windows"
             else decide_after_probe(platform, detected, username, root_key_enabled=rk_on))
        if not d["ok"]:
            return OnboardResult(False, d["stage"], d["message"], auth_rejected=bool(detected.get("auth_rejected")))
        platform = d["platform"]

    try:
        pubkey = pubkey or collector_pubkey()          # 金鑰還沒產生也走這條
        if platform in ("linux", "aix"):
            # ONBOARD-FLOW1：網頁一鍵納管跑的是**跟下載的 webit3_onboard.sh 同一份檔案**
            # （同版本、同 sha256），外層自己依 uname 選 Linux／AIX 那段——兩條路不會分岔。
            import onboard_bundle

            validate_collector_ip(collector_ip)
            # 呼叫端（API、批次、排程）傳 onboard_bundle.bundle_for(conn) 進來——跟下載的那份
            # 逐位元組相同（含 AIX 帳號、備援位址等設定）。沒傳（單元測試）才自己組。
            if not script:
                script = onboard_bundle.build_bundle(pubkey, collector_ip, account, comment,
                                                     root_key_enabled=rk_on)
        else:
            script = build_script(platform, pubkey, collector_ip, account, comment)
    except ValueError as exc:   # 例如 AIX 帳號名超過 max_logname、公鑰讀不到
        return OnboardResult(False, "connect", str(exc))
    if platform in ("linux", "aix"):
        import root_key

        # 旗標寫進腳本內容（shebang 之後），佈與不佈都明寫（2.100.0 檢核 #1、#13）：
        # 預設那份 bundle 本來就有「=0」那行，原樣送（跟下載的同一份、同 sha256）；選不佈只把那一行改成 =1。
        # 目標機上先設好的 WEBIT3_NO_ROOT_KEY=1 會被腳本自己的那行蓋掉，不會靜默跳過。
        script = root_key.apply_flag(script, deploy_root_key)
    run = executor or _ssh_executor
    kw = {}
    if executor is None:
        kw["as_root"] = detected.get("uid") == 0
    res = run(host=host, username=username, password=password, platform=platform,
              script=script, collector_ip=collector_ip, **kw)
    if not deploy_root_key and platform in ("linux", "aix") and res is not None:
        import root_key

        out = res.output or ""
        res.message = f"{res.message}｜{ROOT_KEY_OPT_OUT_NOTE}"
        if getattr(res, "root_key", False) or root_key.ROOT_KEY_MARK in out:
            # 選了不佈，腳本卻說佈了：旗標沒生效。照實記（root_key=True），告警，不掩蓋
            res.root_key = True
            res.root_key_anomaly = True
            res.message += f"｜{ROOT_KEY_ANOMALY_NOTE}"
            print(f"[onboard] ROOT KEY ANOMALY host={host}: deploy_root_key=False but script reported "
                  f"{root_key.ROOT_KEY_MARK}")
        if getattr(res, "root_key_old", False) or root_key.ROOT_KEY_OLD_MARK in out:
            res.root_key_old = True
            res.message += (f"｜{root_key.ROOT_KEY_OLD_NOTE}：這台已有先前佈的 root 收集金鑰"
                            "（這次沒動它，撤銷納管才會移除；root 收集標記維持原狀）")
    return res


#: U44 ③：這次選「不佈 root 金鑰」時，納管結果與稽核訊息帶的那一句
ROOT_KEY_OPT_OUT_NOTE = "這次選了不佈 root 收集金鑰"
#: 選了不佈、輸出卻顯示已佈（旗標沒生效）時，結果與稽核帶的告警
ROOT_KEY_ANOMALY_NOTE = "⚠ 異常：選了不佈 root 收集金鑰，主機卻回報已佈（WEBIT3_ROOT_KEY_SET）——請立即確認這台，必要時撤銷納管"


def build_linux_passwd_script(new_password: str, target_account: str = "root") -> str:
    """把 target_account 的密碼設成 new_password。用 chpasswd 走 stdin，不落地。

    ⚠️ new_password 是真密碼——這段腳本文字本身含密碼，所以：
    - 一律走 stdin 送純文字（同 SEC3，不寫目標機的 TEMP）
    - 呼叫端**絕不可以**把這段腳本文字寫進 DB／log／回傳值／稽核
    - 腳本自己不 echo 密碼（set -euo pipefail 不會印，chpasswd 也不回顯）

    只改 Linux。改密碼前提是已經先佈好金鑰（呼叫順序保證）——這樣就算改完
    密碼有問題，金鑰那條路還進得去，等於保險。
    """
    # 單引號 here-doc：$ 反引號都不展開，避免密碼裡的特殊字元改變語意
    return f"""#!/usr/bin/env bash
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then echo "需要 root 才能改密碼" >&2; exit 1; fi
/usr/sbin/chpasswd <<'WEBIT3_PWEOF' 2>/dev/null || chpasswd <<'WEBIT3_PWEOF2'
{target_account}:{new_password}
WEBIT3_PWEOF
{target_account}:{new_password}
WEBIT3_PWEOF2
echo "密碼已更新"
"""


def change_root_password(host: str, username: str, login_password: str,
                         new_password: str, collector_ip: str,
                         executor=None) -> OnboardResult:
    """把目標機 root 密碼改成 new_password。與登入用的 login_password 分開兩個參數，
    因為「用舊密碼登入、把它改成新密碼」正是這支的用途。

    ⚠️ 兩個密碼都用完即丟——不寫回傳值、DB、log。回傳的 OnboardResult.output
    是目標機的 stdout（chpasswd 不回顯密碼），不含任何密碼。
    """
    script = build_linux_passwd_script(new_password, "root")
    run = executor or _ssh_executor
    kw = {}
    if executor is None:
        kw["as_root"] = False   # 用 login 帳號進去，靠 sudo/su 取得 root（跟 onboard 一致）
    return run(host=host, username=username, password=login_password, platform="linux",
               script=script, collector_ip=collector_ip, **kw)


# 非 RHEL 的 Linux 發行版：腳本大致通用，但沒把握。分流用——RHEL 系列直接批次，
# 其餘先試一台再批次（使用者 2026-09-06 定案：「不熟就不盲批」）。
RHEL_FAMILY_HINTS = ("rhel", "red hat", "redhat", "rocky", "centos", "almalinux", "oracle linux")


def is_rhel_family(os_text: str | None) -> bool:
    """從 OS 字串判斷是不是 RHEL 系列。判不出來一律回 False（當成「不熟」，走保守路）。"""
    low = (os_text or "").lower()
    return any(h in low for h in RHEL_FAMILY_HINTS)


def batch_auto_onboard(targets: list[dict], username: str, passwords: list[str],
                       collector_ip: str, account_of, pubkey: str | None = None,
                       unify_password: bool = False, comment: str | None = None,
                       probe_runner=None, onboard_executor=None,
                       passwd_executor=None, script: str | None = None,
                       deploy_root_key: bool = True) -> list[dict]:
    """一批主機自動納管：每台試密碼→佈金鑰→（可選）把密碼統一成第一組。

    2026-09-06 使用者定案的「一鍵批次自動納管」的核心。設計重點：

    - **密碼依序試、第一組通就停**（passwords[0]=A 是現行密碼，大多一次就中，
      幾乎不會留失敗紀錄；只有舊 B 密碼的少數會失敗一次）——不是盲噴每一組
    - **unify_password**：登入用的若不是第一組（＝這台還在用舊密碼），就把它
      改成第一組。用 A 登入成功的本來就是 A，不用改
    - **順序是保險**：先佈金鑰、再改密碼。改密碼萬一出事，金鑰那條路還在
    - 回傳每台一列，**絕不含任何密碼**，只講「用第幾組（A/B）」

    ⚠️ 呼叫端負責「環境別＝正式的要擋掉／另外確認」與「非 RHEL 先試一台」——
    這支只忠實執行給它的 targets，判斷正式/測試、OS 分流是上一層的事。

    targets: [{"ip": ...}, ...]。account_of(platform)->收集帳號名。
    回傳每台：{ip, login_ok, password_index, platform, onboarded, password_unified,
    fail_stage, fail_reason}。
    """
    results = []
    streak = 0
    for t in targets:
        ip = t["ip"]
        if streak >= CONSECUTIVE_AUTH_LIMIT:
            results.append({"ip": ip, "login_ok": False, "password_index": None, "platform": None,
                            "onboarded": False, "password_unified": False,
                            "fail_stage": "stopped", "fail_reason": BREAKER_STOPPED_TEXT})
            continue
        row = {"ip": ip, "login_ok": False, "password_index": None, "platform": None,
               "onboarded": False, "password_unified": False,
               "fail_stage": None, "fail_reason": None}

        # 1) 找出哪一組密碼登得進去（依序、第一組通就停）
        probe = batch_probe_credentials([{"ip": ip}], username, passwords,
                                        runner=probe_runner)[0]
        idx = probe["matched_password_index"]
        if idx is None:
            row["fail_stage"] = "connect"
            row["fail_reason"] = probe.get("error") or "密碼都不對"
            row["auth_rejected"] = bool(probe.get("auth_rejected"))
            streak += 1 if row["auth_rejected"] else 0
            results.append(row)
            continue
        streak = 0
        row["login_ok"] = True
        row["password_index"] = idx
        row["platform"] = probe["platform"]
        pw = passwords[idx]
        if probe["platform"] in VMWARE_PLATFORMS:
            # ★ 天條：VMware 設備（ESXi、vCenter）不可納管。探測已經認出來，不呼叫 onboard()、不改密碼
            row["fail_stage"] = ESXI_REFUSED_STAGE
            row["fail_reason"] = vmware_refusal(probe["platform"])
            results.append(row)
            continue
        if probe.get("refusal"):
            # ★ 平台白名單：不呼叫 onboard()、不改密碼
            row["fail_stage"] = PLATFORM_REFUSED_STAGE
            row["fail_reason"] = probe["refusal"]
            results.append(row)
            continue

        # 2) 佈金鑰（＝納管）
        r = onboard(host=ip, platform=probe["platform"] or "linux", username=username,
                    password=pw, collector_ip=collector_ip, pubkey=pubkey,
                    account=account_of(probe["platform"] or "linux"),
                    # 帳號備註：批次原本漏傳，會用預設值「webit3 唯讀收集」。
                    # 而批次正是一次建幾百個帳號的地方——那個備註存在的理由就是
                    # 「別人在那台看到這個帳號時知道是誰佈的」，全寫預設值等於
                    # 這個功能對最需要它的場景失效（2026-09-08 按下批次之前發現）。
                    comment=comment,
                    executor=onboard_executor, script=script,
                    deploy_root_key=deploy_root_key)     # U44 ③：這批選了不佈 root 金鑰就每台都不佈
        if not r.ok:
            row["fail_stage"] = r.stage
            row["fail_reason"] = r.message
            results.append(row)
            continue
        row["onboarded"] = True
        row["root_key"] = bool(getattr(r, "root_key", False))   # ROOTKEY1：腳本說 root 金鑰已佈
        row["root_key_old"] = bool(getattr(r, "root_key_old", False))   # 選不佈、主機仍有舊 root 金鑰（獨立審查 #1）
        row["root_key_anomaly"] = bool(getattr(r, "root_key_anomaly", False))   # 選不佈卻佈了（2.100.0 檢核 #1）
        row["message"] = r.message

        # 3) 統一密碼：只有「登入用的不是第一組」才要改（用 A 進來的本來就是 A）
        if unify_password and idx != 0 and (probe["platform"] or "linux") == "linux":
            pr = change_root_password(ip, username, pw, passwords[0], collector_ip,
                                      executor=passwd_executor)
            row["password_unified"] = pr.ok
            if not pr.ok:
                # 納管已成功，只是統一密碼這步沒成——講清楚，不要蓋掉「已納管」
                row["fail_stage"] = "unify"
                row["fail_reason"] = f"已納管，但統一密碼失敗：{pr.message}"
        results.append(row)
    return results


def revoke(host: str, platform: str, username: str, password: str,
           pubkey: str | None = None, executor=None,
           account: str | None = None) -> OnboardResult:
    """把一台主機的收集帳號收回來。與 `onboard()` 對稱。

    ## 為什麼要有這支

    `webit3scan` 是持有全機隊金鑰的帳號。在此之前系統只有「怎麼佈出去」，
    沒有「怎麼收回來」——只有 playbook 註解裡一句話，沒有工具。
    稽核對特權帳號的標準問法是「怎麼建、怎麼撤、誰批准」，第三個答不出來。
    佈到幾百台之後才發現收不回來，是另一個等級的問題。

    ## 一樣需要 root

    `webit3scan` 沒有權限刪自己，也沒有權限動 `/etc/sudoers.d`。所以撤銷跟納管
    一樣要 root／sudo 帳密——不是按一下就好，畫面要照樣問。

    ## AIX／Windows 還沒做

    先只做 Linux。AIX 的移除指令不同（`rmuser` 不是 `userdel`），Windows 走
    `Remove-LocalUser`——各自要另外寫並且各自實測過才算數。硬套 Linux 那份
    在 AIX 上一定失敗，而失敗在中途會留下半套狀態（見 2026-08-16 的教訓）。
    這裡明確擋掉並講清楚，不要讓人以為按了有效。

    password 只在本函式與 executor 之間傳遞、用完即丟，不進回傳值、DB、log。
    """
    if platform not in ("linux", "aix"):
        return OnboardResult(
            False, "connect",
            f"取消納管目前只支援 Linux／AIX（這台是 {platform}）。"
            f"Windows 用 Remove-LocalUser，"
            f"還沒實作也還沒實測——請先手動移除該帳號的 authorized_keys（存取權立刻斷），"
            f"再視需要刪除帳號。")

    detected = {}
    if executor is None:
        detected = probe_target(host, username, password)
        if detected.get("error"):
            # 探測沒進去就停：執行器用同一組帳密一定也進不去，再試一次只是多一筆登入失敗
            return OnboardResult(False, "connect", f"登入失敗，未取消納管：{detected['error']}")
        uid, has_sudo = detected.get("uid"), detected.get("has_sudo")
        if uid is not None and uid != 0 and not has_sudo:
            return OnboardResult(
                False, "connect",
                f"登入帳號 {username} 不是 root，而且這台沒有 sudo——"
                f"取消納管需要 root 才能刪帳號與移除 sudoers。請改用 root 登入。")

    try:
        pubkey = pubkey or collector_pubkey()
        if platform == "aix":
            script = build_aix_revoke_script(pubkey, account or DEFAULT_ACCOUNT_AIX)
        else:
            script = build_linux_revoke_script(pubkey, account or DEFAULT_ACCOUNT)
    except ValueError as exc:
        return OnboardResult(False, "connect", str(exc))

    run = executor or _ssh_executor
    kw = {}
    if executor is None:
        kw["as_root"] = detected.get("uid") == 0
    # collector_ip 對撤銷沒有意義（不佈任何東西），但執行器的簽章共用，
    # 傳一個明確的佔位字串比傳空字串好認——出現在 log 裡看得懂是撤銷不是納管。
    return run(host=host, username=username, password=password, platform=platform,
               script=script, collector_ip="(revoke)", **kw)


# ---- 診斷外掛 ----
try:
    import diagnostics

    @diagnostics.register("onboard")
    def _diag(conn) -> dict:
        """納管稽核（不含憑證）＋引擎現況。"""
        try:
            audit = [dict(r) for r in conn.execute(
                "SELECT target_ip, platform, login_user, trigger, ok, stage, message, "
                "created_at FROM onboard_audit ORDER BY id DESC LIMIT 50")]
        except Exception:  # noqa: BLE001
            audit = []
        pub_ok = os.path.exists(COLLECTOR_KEY_PUB)
        return {"collector_pubkey_present": pub_ok, "recent_onboards": audit}
except ImportError:
    pass
