"""新機上線按 A 的「正式執行器」（第二批，2026-12-10）：真的連進主機，放工具、跑選單 --api、收報告、清設定檔。

依據：AI/設計_新機上線按A_第二批_2026-12-10.md 第三節、AI/NB留言_2026-12-07_按A介面規格v1.md（交接碼 F6VHU）。
執行器只管「連線做事、照實回報」；能不能按、鎖定、排隊、存紀錄都在 golive_run（run_job／_finish）。
Antigravity 檢核 15 點（2026-12-10）已逐條改進來，對應處標「檢核 N」。

KNOWN（2026-12-10，NB 留言 BTUHY）：
  · 工具新版是選單 v1.4.9／主程式 v1.6.25。選單檔頭寫 --api 與結果檔格式沿用 v1.4.8（介面規格 v1），這裡的解析沒改；
    **v1.4.9 的 --api 尚未在真機驗**（NB 只在 008T RHEL 8.10 用互動選單 A 跑過）。上 221 前要用 v1.4.9 實跑一次 --api 核對欄位。
  · v1.6.25 會自己把 /root/golive 裡的 fcb*.tgz、register_satellite*.tgz 驗過內容後複製到 /opt（不覆蓋）；WEBIT 只放 /root/golive，不碰 /opt。
  · 防毒 rpm 選單只挑跟本機 EL 版本相符的那支；這裡也只送相符的那支，沒有就不送並列警告。

流程（每一步失敗都停，不往下做）：
  0. 只檢查還沒接上（主程式呼叫參數待工具端確認）→ 直接回錯誤，不連線。參數（工單、備註、主機名）先驗。
  1. 核對工具包：這次要用的每一樣檔案，磁碟上的檢查碼再驗一次。
  2. 連線：程式內 SSH 用戶端（paramiko，同 onboard_engine._ssh_connect：只用這次的密碼、主機金鑰 accept-new）。
     帳號不是 root 用 sudo：密碼當 stdin 第一行**只給 sudo 讀**，以 root 跑的那一行一開始就把 stdin 換成 /dev/null；
     檔案內容一律走 SFTP，不跟密碼共用同一條 stdin（檢核 8）。不支援 su。
  3. 核對身分（唯讀）：ESXi／vCenter 與平台白名單（onboard_engine.parse_probe，同納管天條）；這台網卡真的有登記的 IP；
     主機名讀得到、而且不是別台的名字；/etc/os-release 在支援清單；上一次的結果檔是 running 且 PID 還活著 → 忙碌、不跑。
  4. 放檔：/root/golive（root 700，不可是連結）；停掉上一輪留下的自動刪除計時器、清掉舊的選單／主程式。
     每個檔案先 SFTP 傳到登入帳號自己 mktemp -d 建的私有暫存目錄（700）→ 以 root `install` 到位 → 主機上重算 SHA256。
     **任何檔案上傳之前**先排自動刪除計時器（涵蓋暫存目錄與這次會放的全部檔，檢核三輪 2）→ 腳本 → EDR／防毒／附加檔（大檔）→
     設定檔最後。FCB／Satellite 依主機環境挑正式或測試槽；工具複製到 /opt 的套件，跑完只刪「這次新出現、雜湊等於我們送的」（檢核三輪 3、4）。
  5. 執行：systemd-run --wait --pipe 跑選單 --api（stdin 接 /dev/null，逾時 45 分鐘）。輸出超過上限只丟中間、照樣讀到底，
     不中途關通道（檢核 1）。通道沒給結束碼就收掉＝斷線（檢核 2）→ 重連看這次的 systemd 單元與結果檔（要是這次的 RUN_ID，
     檢核 6）：還在跑就繼續等；重新登入被拒就不再試（免得鎖帳號）；先只測 22 埠、通了才登入，登入最多 RECONNECT_LOGIN_MAX 次。
  6. 指令一回來（不管結束碼、逾時、例外）立刻刪設定檔、EDR／防毒檔、暫存目錄，確認都不在了才記「已清除」並停掉計時器；
     沒刪掉就照實寫「設定檔可能還在主機上，請手動刪」。
  7. 讀結果檔（--last-result，看結束碼與逾時）：同一個 KEY 出現兩次＝壞檔；RUN_ID 要是這次的；STATUS 要是 done。
  8. 收報告整包：路徑要在 MAIN_OUT_DIR 底下、MAIN_OUT_DIR 要在 REPORT_ROOTS 底下（或下面的 /tmp 格式）、兩者都不是
     符號連結（realpath 一致）、是一般檔案、大小在上限內；用 SFTP 下載（root 登入直接拿；sudo 帳號先由 root 複製到私有
     暫存目錄（cp -T --remove-destination：不寫穿預放的連結）、確認複製出來是一般檔才改擁有者與權限，再拿；
     仍殘留的時間差風險寫在 _fetch_report 該處），本機重算 SHA256 跟 TGZ_SHA256 一樣才存（檢核 3、7）。
     /tmp 格式＝工具固定的 /tmp/golive_<主機>_<8 碼日期>_<6 碼時分秒>_<4 碼>（整個路徑比對、只在 /tmp 第一層；
     工具端 12-29 回覆、交接碼 F3LJG，未在真機驗）。這條另外用 && 串指令、輸出行數與欄位數要恰好，任一不對就不收、寫明原因：
     ① /tmp 本身是目錄、擁有者 root（uid 0）、有黏著位元；② 資料夾是目錄、擁有者 root、權限恰好 700
     （/tmp 帶 setgid 時底下資料夾會繼承成 2700，只有這種情況也收）；③ 整包擁有者 root；④ 資料夾與整包都不是符號連結。
  9. 密碼清掉、連線關掉。REBOOT=scheduled 才等重開：不再登入，只看 22 埠先斷再回來；超過設定分鐘數 →
     「重開後連不上，請到 vCenter 主控台看」，不算失敗、不重跑。
  結果有任何「沒做完整」（設定檔沒確認刪掉、報告沒收到或檢查碼不符、要手動重開）都記在 summary.warnings，
  畫面不會顯示成單純的完成／通過（檢核 9）。結束碼 11 的裁定是 gated（已交 PAM：只檢查、沒改設定）。

密碼與設定檔的秘密值：不進命令列、不進紀錄；任何輸出、錯誤訊息回傳前先遮罩（長的先遮，檢核 14）。
"""
from __future__ import annotations

import hashlib
import ipaddress
import posixpath
import re
import secrets as _secrets
import shlex
import socket
import stat as _stat
import time
from pathlib import Path

import golive_toolkit as gt

GOLIVE_DIR = "/root/golive"
CONF_REMOTE = f"{GOLIVE_DIR}/golive_site.conf"
RESULT_FILE = "/var/lib/golive/last_result.env"
# 報告資料夾放行兩種：① 這兩個根目錄底下（規格沒寫死位置；工具放在 /root/golive、結果檔在 /var/lib/golive，【推論】）；
# ② 下面 TMP_REPORT_DIR_RE 的固定格式。都不是就不收、寫明原因。真機跑過後依實際位置調整這裡。
REPORT_ROOTS = ("/root/golive/", "/var/lib/golive/")
# 另外放行工具自己的報告資料夾（工具端 12-29 回覆，交接碼 F3LJG：固定在 /tmp/golive_<主機>_<日期>_<時分秒>_<4 碼>/；
# 【未在真機驗】依據是工具端讀原始碼＋非 RHEL 容器實跑）。只認「整個路徑」完全符合、而且就在 /tmp 第一層的資料夾，
# 不是放行整個 /tmp。/tmp 人人可寫，所以走這條時下載前由 _check_tmp_report 多驗（指令用 && 串、輸出行數恰好）：
# /tmp 本身是目錄、root 擁有、有黏著位元；資料夾是目錄、root 擁有、權限恰好 700（/tmp 帶 setgid 時也收 2700）；
# 整包 root 擁有；資料夾與整包都不是符號連結。上面兩個根目錄不加這些檢查。
TMP_REPORT_DIR_RE = re.compile(r"/tmp/golive_[A-Za-z0-9._-]+_[0-9]{8}_[0-9]{6}_[A-Za-z0-9]{4}")   # 一律用 fullmatch
RUN_TIMEOUT_SEC = 45 * 60                 # 選單 --api 最多等 45 分鐘（設計第三節第 4 步）
# 放設定檔前一刻排自動刪除。這是 systemd 的暫態計時器（放在 /run），**重開機就沒了**——
# 所以它只擋「斷線／逾時、我們連不回去刪」那種情況；工具自己的重開機排在結束後 1 分鐘，我們在那之前就刪完了（檢核 5）。
# 長度＝執行逾時＋放設定檔的時間＋15 分鐘餘裕：一定比執行逾時晚到，不會在工具還在跑時把設定檔刪掉（檢核二輪 7）。
CLEAN_MARGIN_SEC = 15 * 60
CMD_TIMEOUT = 60
CONNECT_TIMEOUT = 20
OUT_KEEP = 256 * 1024                     # 指令輸出只留頭尾各一半（中間丟掉、照樣讀到底）
REPORT_MAX = 20 * 1024 * 1024             # 跟 golive_run.REPORT_MAX_FILE 一樣（單檔 20 MB）
RECONNECT_WAIT = 60                       # 斷線後隔多久看一次（先只測 22 埠，通了才登入）
RECONNECT_LOGIN_MAX = 15                  # 斷線後最多再登入幾次（不含認證被拒：被拒一次就停）
SFTP_OP_TIMEOUT = 60                      # SFTP 每次讀寫最多等幾秒


def sftp_budget(size: int) -> int:
    """SFTP 傳一個檔的總時限：120 秒起跳，每 MB 加 4 秒（300 MB 約 21 分鐘）。"""
    return 120 + max(0, int(size or 0)) // (1024 * 1024) * 4


def clean_timer_sec(total_bytes: int) -> int:
    """計時器在任何檔案上傳之前就排（檢核三輪 2），所以長度要涵蓋：全部檔案的傳送時限＋執行逾時＋15 分鐘餘裕。"""
    return RUN_TIMEOUT_SEC + sftp_budget(total_bytes) + CLEAN_MARGIN_SEC
REBOOT_POLL = 5

# 測試換成假物件（不連任何主機）
_SLEEP = time.sleep
_MONO = time.monotonic

# 工具結束碼（規格第 2 節）
EXIT_TEXT = {
    0: "報告出了、自動設定全過", 10: "報告出了、有自動設定失敗", 11: "root 密碼已被改過或查不出來（當作已交 PAM），只檢查、沒改設定",
    12: "這台已有一個 A 在跑，或已經排了重開機（不自動重試）", 13: "報告出了、設定全過，但排重開機失敗（要人手動重開）",
    20: "工具異常：沒產出報告、報告整包或雜湊沒產生、主程式異常或被中斷", 2: "參數錯（工具不接受這次帶的參數）", 1: "不是 root 執行",
}
VERDICT_MAP = {"GO": "pass", "CHECK": "check", "NOGO": "fail"}
TICKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
# 備註（-m）字元白名單：字母數字（含中文）開頭，之後只能是字母數字、空白與少數標點；不可 - 開頭（不會被當成選項，檢核 13）。
# 不在選項後加 `--`：規格沒寫工具認得 `--`，加了可能被當成未知參數（結束碼 2）；改用白名單把風險擋在送出前。
NOTE_RE = re.compile(r"^[^\W_][\w .,:/()（）、，。+#@-]{1,199}$")
ACCOUNT_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
_KEY_RE = re.compile(r"^([A-Z][A-Z0-9_]{0,63})=(.*)$")
_PATH_RE = re.compile(r"^/(?:[A-Za-z0-9._+-]+/)*[A-Za-z0-9._+-]+$")
_TGZ_NAME_RE = re.compile(r"^[A-Za-z0-9._+-]+\.(?:tar\.gz|tgz)$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_STAGE_RE = re.compile(r"^/tmp/golive-stage\.[A-Za-z0-9]{8,16}$")
OS_FAMILY = {"rhel": "rhel", "rocky": "rhel", "almalinux": "rhel", "centos": "rhel", "ol": "rhel",
             "debian": "debian", "ubuntu": "ubuntu", "sles": "sles", "sled": "sles", "opensuse-leap": "sles"}


class Fail(Exception):
    """這一步不行：error_kind＋給人看的原因（回傳前會遮罩）。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


class Disconnected(Exception):
    """通道沒給結束碼就收掉了（傳輸斷線、被中間設備收掉）。跟「指令跑完回了某個結束碼」是兩回事（檢核 2）。"""


# ================================================================== SSH 傳輸（真的那一份；測試換掉 _CONNECT）
class _Keep:
    """收輸出：只留頭尾各一半，中間丟掉但照樣讀到底（不中途關通道，免得遠端寫輸出時收到 SIGPIPE，檢核 1）。"""

    def __init__(self, limit: int):
        self.half = max(1, limit // 2)
        self.head = bytearray()
        self.tail = bytearray()
        self.truncated = False

    def add(self, data: bytes) -> None:
        room = self.half - len(self.head)
        if room > 0:
            self.head += data[:room]
            data = data[room:]
        if data:
            self.tail += data
            if len(self.tail) > self.half:
                del self.tail[: len(self.tail) - self.half]
                self.truncated = True

    def value(self) -> bytes:
        return bytes(self.head) + (b"\n...[\xe4\xb8\xad\xe9\x96\x93\xe7\x9c\x81\xe7\x95\xa5]...\n" if self.truncated else b"") + bytes(self.tail)


class RunResult:
    def __init__(self, rc: int, out: bytes, err: bytes = b"", timed_out: bool = False, truncated: bool = False):
        self.rc, self.out, self.err, self.timed_out, self.truncated = rc, out, err, timed_out, truncated

    @property
    def text(self) -> str:
        """標準輸出（解析一律只吃這個；sudo 的提示與警告在 stderr，不會混進來，檢核 3）。"""
        return self.out.decode("utf-8", errors="replace")

    @property
    def etext(self) -> str:
        return self.err.decode("utf-8", errors="replace")


class _ParamikoSession:
    """一條已登入的 SSH 連線。run() 執行一行指令（stdout／stderr 分開）；sftp_put／sftp_get 傳檔（檢核 3、8）。"""

    def __init__(self, client):
        self.client = client
        self._sftp = None
        try:
            client.get_transport().set_keepalive(30)    # 45 分鐘不出聲的指令，中間的防火牆不要把連線收掉
        except Exception:  # noqa: BLE001 —— 設不了 keepalive 只是比較容易斷，斷了有重連讀結果
            pass

    def run(self, command: str, stdin: bytes | None = None, timeout: float = CMD_TIMEOUT, keep: int = OUT_KEEP) -> RunResult:
        t = self.client.get_transport()
        if t is None or not t.is_active():
            raise Disconnected("連線已斷")
        chan = t.open_session(timeout=CONNECT_TIMEOUT)
        try:
            chan.exec_command(command)
            if stdin:
                chan.sendall(stdin)                     # 只有 sudo 密碼那一行，很小；檔案一律走 SFTP
            chan.shutdown_write()
            deadline = _MONO() + timeout
            out, err = _Keep(keep), _Keep(min(keep, 64 * 1024))
            while True:
                if _MONO() > deadline:
                    return RunResult(-1, out.value(), err.value(), timed_out=True, truncated=out.truncated)
                got = False
                if chan.recv_ready():
                    out.add(chan.recv(65536))
                    got = True
                if chan.recv_stderr_ready():
                    err.add(chan.recv_stderr(65536))
                    got = True
                if got:
                    continue
                if chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready():
                    return RunResult(chan.recv_exit_status(), out.value(), err.value(), truncated=out.truncated)
                if chan.closed or not t.is_active():
                    raise Disconnected("通道收掉了但沒有結束碼")
                _SLEEP(0.05)
        finally:
            chan.close()

    def _sf(self):
        if self._sftp is None:
            self._sftp = self.client.open_sftp()
        return self._sftp

    def _sf_timed(self, size: int):
        """SFTP 通道設逾時：每次讀寫最多等 SFTP_OP_TIMEOUT 秒；整個傳送依大小給總時限（檢核二輪 1）。"""
        sf = self._sf()
        try:
            sf.get_channel().settimeout(SFTP_OP_TIMEOUT)
        except Exception:  # noqa: BLE001 —— 設不了逾時：總時限照樣在迴圈裡檢查
            pass
        return sf, _MONO() + sftp_budget(size)

    def sftp_put(self, chunks, remote: str, size: int = 0) -> str:
        """把位元組片段寫到遠端檔案（登入帳號身分），回傳送出內容的 SHA256。寫完改 600。卡住或超過總時限丟 Disconnected。"""
        sf, deadline = self._sf_timed(size)
        h = hashlib.sha256()
        try:
            with sf.open(remote, "wb") as f:
                f.set_pipelined(True)
                for b in chunks:
                    if _MONO() > deadline:
                        raise Disconnected("SFTP 傳檔超過時限")
                    h.update(b)
                    f.write(b)
            sf.chmod(remote, 0o600)
        except (socket.timeout, TimeoutError, EOFError, OSError) as exc:
            raise Disconnected(f"SFTP 傳檔中斷（{type(exc).__name__}）") from None
        return h.hexdigest()

    def sftp_get(self, remote: str, max_bytes: int) -> bytes:
        """下載一般檔案（lstat：符號連結、非一般檔、超過上限一律拒）。卡住或超過總時限丟 Disconnected。"""
        sf, deadline = self._sf_timed(max_bytes)
        try:
            st = sf.lstat(remote)
            if not _stat.S_ISREG(st.st_mode or 0):
                raise Fail("tool", "報告整包不是一般檔案（可能是符號連結），沒有收")
            if (st.st_size or 0) > max_bytes:
                raise Fail("tool", "報告整包太大，沒有收")
            buf = bytearray()
            with sf.open(remote, "rb") as f:
                while len(buf) <= max_bytes:
                    if _MONO() > deadline:
                        raise Disconnected("SFTP 下載超過時限")
                    b = f.read(min(1 << 20, max_bytes + 1 - len(buf)))
                    if not b:
                        break
                    buf += b
        except (socket.timeout, TimeoutError, EOFError, OSError) as exc:
            raise Disconnected(f"SFTP 下載中斷（{type(exc).__name__}）") from None
        if len(buf) > max_bytes:
            raise Fail("tool", "報告整包太大，沒有收")
        return bytes(buf)

    def close(self) -> None:
        for x in (self._sftp, self.client):
            try:
                x.close() if x is not None else None
            except Exception:  # noqa: BLE001 —— 關不掉也只是連線留著，對方會自己逾時
                pass


def _default_connect(host: str, username: str, password: str, timeout: int):
    import onboard_engine
    return _ParamikoSession(onboard_engine._ssh_connect(host, username, password, timeout))  # noqa: SLF001


def _default_port_open(host: str, port: int = 22, timeout: float = 3.0) -> bool:
    """只看 22 埠連不連得上（不登入、不送任何資料）。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


_CONNECT = _default_connect
_PORT_OPEN = _default_port_open


def _is_auth_error(exc: BaseException) -> bool:
    name = type(exc).__name__
    low = str(exc).lower()
    return name in ("AuthenticationException", "BadAuthenticationType", "PartialAuthentication") \
        or "authentication" in low or "permission denied" in low


# ================================================================== 以 root 執行
def root_command(cmd: str, login_is_root: bool) -> str:
    """把一行指令包成「以 root 執行」。不是 root 時用 sudo：密碼由呼叫端當 stdin 第一行送，只給 sudo -S 讀；
    NOPASSWD 的機器先 read 把那行吃掉。以 root 跑的那一行一開始就 `exec </dev/null`：就算 sudo 沒讀那一行
    （例：sudoers 只對 /bin/sh 免密），密碼也不會被指令讀到（檢核 8）。同 onboard_engine.SUDO_STDIN_WRAPPER 的做法。"""
    q = shlex.quote("exec </dev/null; " + cmd)
    if login_is_root:
        return f"/bin/sh -c {q}"
    return (f"if sudo -n true 2>/dev/null; then read -r _pw; exec sudo /bin/sh -c {q}; "
            f"else exec sudo -S -p '' /bin/sh -c {q}; fi")


class _Ctx:
    """這一次執行的連線狀態。密碼只在這裡的記憶體，用完 forget()。"""

    def __init__(self, host: str, user: str, password: str, run_id: str):
        self.host, self.user, self.run_id = host, user, run_id
        self.is_root = user == "root"
        self._pw = password
        self.sess = None
        self.auth_dead = False                          # 重新登入被拒過：之後一律不再登入（免得鎖帳號，檢核 6）
        self.stage: str | None = None

    def connect(self):
        if self.auth_dead:
            raise Fail("login", "重新登入被拒，不再試（免得鎖帳號）")
        try:
            s = _CONNECT(self.host, self.user, self._pw, CONNECT_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            if _is_auth_error(exc):
                self.auth_dead = True
                raise Fail("login", "登入被拒（帳號或密碼不對，或工具已改掉密碼／停用這個帳號登入），不再重試") from None
            raise
        old, self.sess = self.sess, s
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        return s

    def root(self, cmd: str, timeout: float = CMD_TIMEOUT, keep: int = OUT_KEEP) -> RunResult:
        stdin = None if self.is_root else (self._pw + "\n").encode("utf-8")
        return self.sess.run(root_command(cmd, self.is_root), stdin, timeout, keep)

    def user_run(self, cmd: str, timeout: float = CMD_TIMEOUT) -> RunResult:
        """以登入帳號本身跑（建私有暫存目錄用）。"""
        return self.sess.run(cmd, None, timeout, 16 * 1024)

    def forget(self) -> None:
        self._pw = ""

    def close(self) -> None:
        if self.sess is not None:
            try:
                self.sess.close()
            except Exception:  # noqa: BLE001
                pass


# ================================================================== 結果檔
def parse_result(text: str) -> dict:
    """KEY=VALUE 一行一個。同一個 KEY 出現兩次＝壞檔（丟 Fail）。不是 KEY=VALUE 的行（例：空行）略過。"""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        m = _KEY_RE.match(line)
        if not m:
            continue
        k, v = m.group(1), m.group(2)
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if k in out:
            raise Fail("tool", f"結果檔壞了：{k} 出現兩次")
        out[k] = v
    return out


def _int(v, default=None):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def map_result(fields: dict, run_id: str) -> dict:
    """結果檔 → run_job 要的欄位（ok、verdict、root_pw_state、summary）。不連線、純判斷。
    結束碼 11＝gated（已交 PAM：只檢查、沒改設定，不可顯示成通過）；13＝要手動重開（列進 warnings，檢核 9）。"""
    if not fields:
        raise Fail("tool", "讀不到結果檔（工具沒有寫結果，或權限不對）")
    if fields.get("RUN_ID") != run_id:
        raise Fail("tool", "結果檔不是這一次的（RUN_ID 對不上）；可能有別人同時在這台跑過")
    status = fields.get("STATUS")
    if status == "running":
        raise Fail("tool", "工具結束了，但結果檔還是「執行中」（被中斷）")
    if status != "done":
        raise Fail("tool", f"結果檔狀態不對（STATUS={status or '空'}）")
    code = _int(fields.get("EXIT"))
    summary = {
        "exit": code, "exit_text": EXIT_TEXT.get(code, "工具回了不認得的結束碼"),
        "counts": {k: _int(fields.get(f"MAIN_{k.upper()}"), 0) for k in ("pass", "fail", "warn", "info", "na")},
        "sop": {k: _int(fields.get(f"MAIN_SOP_{k.upper()}"), 0) for k in ("fail", "warn", "notrun")},
        "req": {k: _int(fields.get(f"MAIN_REQ_{k.upper()}"), 0) for k in ("fail", "warn")},
        "fixfail": _int(fields.get("MAIN_FIXFAIL"), 0), "manual": _int(fields.get("MAIN_MANUAL"), 0),
        "a_notes": _int(fields.get("MAIN_A_NOTES"), 0), "gated": fields.get("MAIN_GATED") == "1",
        "env": fields.get("MAIN_ENV") or None, "env_guessed": fields.get("MAIN_ENV_GUESSED") == "1",
        "host": fields.get("MAIN_HOST") or None, "ticket": fields.get("MAIN_TICKET") or None,
        "main_ver": fields.get("MAIN_GL_VER") or None, "menu_ver": fields.get("MENU_VER") or None,
        "reboot": fields.get("REBOOT") or None, "reboot_reason": fields.get("REBOOT_REASON") or None,
        "reboot_at": fields.get("REBOOT_AT") or None, "started": fields.get("STARTED") or None,
        "finished": fields.get("FINISHED") or None, "run_id": run_id, "verdict_raw": fields.get("MAIN_VERDICT") or None,
        "warnings": [],
    }
    if code == 12:
        raise Fail("busy", EXIT_TEXT[12])
    if code in (0, 10, 11, 13):
        verdict = VERDICT_MAP.get((fields.get("MAIN_VERDICT") or "").upper(), "unknown")
        gated = code == 11 or fields.get("MAIN_GATED") == "1"
        # NOGO 一律「不可上線」，結束碼 10／11 不可以把它蓋成黃色（檢核二輪 4）；那兩個資訊改放 warnings
        if code == 10:
            summary["warnings"].append("有自動設定失敗（看報告最上面）")
            if verdict != "fail":
                verdict = "autofix_failed"
        if gated:
            summary["warnings"].append("已交 PAM：這次只檢查、沒改任何設定")
            if verdict != "fail":
                verdict = "gated"
        if code == 13:
            summary["manual_reboot"] = True
            summary["warnings"].append("工具排重開機失敗：要人手動重開這台")
        return {"ok": True, "verdict": verdict, "root_pw_state": fields.get("MAIN_ROOT_PW_STATE") or None,
                "summary": summary}
    raise Fail("tool", f"結束碼 {code if code is not None else '空'}：{EXIT_TEXT.get(code, '工具回了不認得的結束碼')}")


# ================================================================== 身分核對
def _identity_cmd() -> str:
    import onboard_engine
    return ("echo @@HOST; hostname 2>/dev/null; "
            "echo @@ADDR; ip -o addr show 2>/dev/null; hostname -I 2>/dev/null; "
            "echo @@OSREL; cat /etc/os-release 2>/dev/null; "
            "echo @@PLAT; uname -s 2>/dev/null; vmware -v 2>/dev/null; "
            "{ " + onboard_engine.VCSA_MARKER_TEST + "; } && echo VMWARE_APPLIANCE; "
            + onboard_engine.platform_probe_sh() + "; "
            "echo @@BOOT; cat /proc/sys/kernel/random/boot_id 2>/dev/null; "
            f"echo @@LAST; cat {RESULT_FILE} 2>/dev/null; echo @@END")


def _sections(text: str) -> dict:
    out, cur = {}, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("@@") and s[2:].isalpha():
            cur = s[2:]
            out[cur] = []
            continue
        if cur:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def _addrs(text: str) -> set[str]:
    """網卡上的位址：只認 `ip -o addr` 的 inet／inet6 那一欄，與 `hostname -I` 那一行（整行都是位址）；
    不收 brd（廣播位址）之類的其他欄位，免得登記的位址剛好等於別段的廣播位址也被當成「網卡上有」。"""
    out = set()

    def _add(tok):
        try:
            out.add(str(ipaddress.ip_address(tok.split("/")[0])))
        except ValueError:
            pass  # 不是位址的字樣（介面名稱等）略過
    for line in (text or "").splitlines():
        if re.search(r"\binet6?\s", line):
            for tok in re.findall(r"\binet6?\s+([0-9A-Fa-f:.]+(?:/\d+)?)", line):
                _add(tok)
            continue
        toks = line.split()
        if toks and all(re.fullmatch(r"[0-9A-Fa-f:.]+", t) and (":" in t or t.count(".") == 3) for t in toks):
            for t in toks:
                _add(t)
    return out


def _os_release(text: str) -> dict:
    kv = {}
    for line in (text or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip().strip('"').strip("'")
    return kv


def check_identity(text: str, *, ip: str, hostnames: list[str], supported: dict) -> dict:
    """唯讀身分核對。回 {boot_id, last, os}；不符丟 Fail('identity')。"""
    import machine_identity
    import onboard_engine
    sec = _sections(text)
    if "END" not in sec:
        raise Fail("identity", "讀主機資訊沒有讀完整，沒有改任何東西")
    probe = onboard_engine.parse_probe(sec.get("PLAT", ""))
    if probe.get("os") in onboard_engine.VMWARE_PLATFORMS:
        raise Fail("identity", "這台是 VMware 設備（ESXi／vCenter），一律不連線執行；沒有改任何東西")
    if probe.get("os") != "linux":
        raise Fail("identity", "這台不是 Linux，沒有改任何東西")
    if probe.get("refusal"):                            # 平台白名單（設備標記、非允許發行版），同納管天條（檢核 15）
        raise Fail("identity", f"{probe['refusal']}；沒有改任何東西")
    try:
        want_ip = str(ipaddress.ip_address(ip))
    except ValueError:
        raise Fail("identity", "登記的位址不是單一 IP，沒有改任何東西") from None
    if want_ip not in _addrs(sec.get("ADDR", "")):
        raise Fail("identity", f"這台的網卡上沒有登記的位址 {want_ip}（可能連到別台），沒有改任何東西")
    raw_host = (sec.get("HOST", "").strip().splitlines() or [""])[0].strip()
    cur = machine_identity.norm_name(raw_host)
    if not cur:
        raise Fail("identity", "讀不到這台的主機名，沒有改任何東西")
    allowed = {machine_identity.norm_name(h) for h in hostnames if h}
    if not machine_identity.is_generic(cur) and cur not in allowed:
        raise Fail("identity", f"主機名是 {cur}，跟資產登記／要設定的主機名都不一樣（可能是別台），沒有改任何東西")
    rel = _os_release(sec.get("OSREL", ""))
    fam = OS_FAMILY.get((rel.get("ID") or "").lower())
    if fam is None:
        for like in (rel.get("ID_LIKE") or "").lower().split():
            fam = OS_FAMILY.get(like) or fam
    major = _int((rel.get("VERSION_ID") or "").split(".")[0])
    if fam is None or major is None or major not in (supported or {}).get(fam, []):
        raise Fail("identity", f"主機上的作業系統（{rel.get('PRETTY_NAME') or rel.get('ID') or '讀不到'}）"
                               "不在上線工具支援的清單，沒有改任何東西")
    boot = sec.get("BOOT", "").strip()
    try:
        last = parse_result(sec.get("LAST", ""))
    except Fail:
        last = {}                                        # 舊結果檔壞了不擋這次（工具自己會用 pid 檔鎖）
    return {"boot_id": boot, "last": last, "os": f"{fam} {major}", "family": fam, "major": major}


# ================================================================== 執行器本體
def _mask(text, values: list[str]) -> str:
    t = str(text or "")
    for v in sorted({x for x in values if x}, key=len, reverse=True):     # 長的先遮（檢核 14）
        t = t.replace(v, "＊＊＊")
    return t


def _mask_obj(obj, values):
    if isinstance(obj, dict):
        return {k: _mask_obj(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask_obj(v, values) for v in obj]
    if isinstance(obj, str):
        return _mask(obj, values)
    return obj


TAIL_MAX = 2048
_SENSITIVE_LINE = re.compile(r"(?i)(activation.?key|--?activationkey|private key|BEGIN [A-Z ]*KEY|passw|secret|token|"
                             r"community|credential|org(?:anization)?.?id|subscription)")


def _tail(text: str, n: int = 600) -> str:
    """工具／指令輸出只留尾巴（最多 2 KB），而且整行含金鑰、密碼、Satellite 啟用碼字樣的先換掉（檢核三輪 6）；
    回傳前還會再遮一次密碼與設定檔秘密值。資料庫只存結構化欄位＋這段尾巴，不存原始輸出。"""
    lines = [("［含敏感字樣的一行已略去］" if _SENSITIVE_LINE.search(ln) else ln) for ln in (text or "").strip().splitlines()]
    return "\n".join(lines)[-min(int(n), TAIL_MAX):]


def _sha_line(text: str) -> str | None:
    """sha256sum 的標準輸出：只認「64 碼小寫 hex＋兩個空白＋路徑」那一行（檢核 3）。"""
    for line in (text or "").splitlines():
        m = re.match(r"^([0-9a-f]{64})  \S", line)
        if m:
            return m.group(1)
    return None


def build_command(menu: str, job: dict, run_id: str) -> str:
    """組 systemd-run 那一行（規格第 1 節）。參數全部先驗格式再 shlex.quote；密碼不在這一行。"""
    opts = job.get("options") or {}
    ticket = (job.get("ticket") or "").strip()
    note = (job.get("note") or "").strip()
    args = ["systemd-run", "--unit", f"golive-a-{run_id}", "--collect", "--wait", "--pipe", "--",
            "bash", f"{GOLIVE_DIR}/{menu}", "--api"]
    if ticket:
        if not TICKET_RE.match(ticket):
            raise Fail("args", "工單號格式工具不接受（英數字開頭，只能英數字與 . _ -，最多 40 字）")
        args += ["-t", ticket]
    else:
        if not NOTE_RE.match(note):
            raise Fail("args", "備註要 2～200 字、字母數字開頭，只能有字母數字、空白與 . , : / ( ) 、，。+ # @ -")
        args += ["-m", note]
    hn = (opts.get("hostname") or "").strip()
    if hn:
        if not HOSTNAME_RE.match(hn):
            raise Fail("args", "主機名工具只接受小寫英數字與減號")
        args += ["--hostname", hn]
    if not opts.get("edr"):
        args.append("--no-edr")
    if not opts.get("reboot"):
        args.append("--no-reboot")
    args += ["--run-id", run_id]
    return " ".join(shlex.quote(a) for a in args) + " </dev/null"


def _make_stage(ctx: _Ctx) -> str:
    """登入帳號自己建一個私有暫存目錄（mktemp -d，700），檔案先 SFTP 到這裡再由 root install 到位（檢核 8）。"""
    r = ctx.user_run("umask 077; mktemp -d /tmp/golive-stage.XXXXXXXXXX")
    path = (r.text.strip().splitlines() or [""])[-1].strip()
    if r.rc != 0 or not _STAGE_RE.match(path):
        raise Fail("tool", f"建不了私有暫存目錄：{_tail(r.etext or r.text, 200)}")
    return path


def _put(ctx: _Ctx, entry: dict, remote: str, mode: str, seq: int) -> None:
    """把工具包裡的一個檔案放到主機：SFTP 到私有暫存目錄（送出時邊送邊算 SHA256）→ root install 到位 →
    主機上重算 SHA256 跟登記的一樣才算放好。暫存檔一定刪掉。"""
    src = f"{ctx.stage}/f{seq:02d}"
    name = remote.rsplit("/", 1)[-1]
    sent = ctx.sess.sftp_put(gt.iter_plain(Path(entry["path"]), bool(entry.get("encrypted"))), src, int(entry.get("size") or 0))
    if sent != entry["sha256"]:
        ctx.root(f"rm -f -- {shlex.quote(src)}")
        raise Fail("toolkit", f"{entry['filename']} 讀出來的檢查碼跟啟用時不一樣，沒有執行")
    q_src, q_dst = shlex.quote(src), shlex.quote(remote)
    r = ctx.root(f"install -o root -g root -m {mode} -- {q_src} {q_dst}; rc=$?; rm -f -- {q_src}; "
                 f"[ $rc -eq 0 ] && sha256sum -- {q_dst}", timeout=max(120, int(entry.get("size") or 0) // (1024 * 1024) * 2 + 120))
    if r.rc != 0 or r.timed_out:
        raise Fail("tool", f"放 {name} 失敗：{_tail(r.etext or r.text, 200)}")
    if _sha_line(r.text) != entry["sha256"]:
        raise Fail("tool", f"{name} 放到主機後檢查碼不對（傳輸中被改或磁碟問題），沒有執行")


def _cleanup(ctx: _Ctx, remotes: list[str], with_timer: bool) -> bool:
    """刪設定檔、EDR／防毒檔、私有暫存目錄、舊的 .part-*；確認都不在了才回 True，並停掉這一輪的自動刪除計時器。"""
    paths = [p for p in remotes if p]
    qs = " ".join(shlex.quote(p) for p in paths)
    stop = f" systemctl stop {shlex.quote(f'golive-clean-{ctx.run_id}.timer')} >/dev/null 2>&1;" if with_timer else ""
    r = ctx.root(f"rm -rf -- {qs}; rm -f -- {GOLIVE_DIR}/.part-*; "
                 f"for f in {qs}; do [ -e \"$f\" ] && exit 9; done;{stop} echo GOLIVE_CLEAN_OK")
    return r.rc == 0 and "GOLIVE_CLEAN_OK" in r.text


_OPT_GLOBS = tuple(sorted({f"/opt/{v['opt_copy']}" for v in gt.KINDS.values() if v.get("opt_copy")}))
_OPT_LINE = re.compile(r"^([0-9a-f]{64})  (/opt/[A-Za-z0-9._-]+)$")


def _opt_snapshot(ctx: _Ctx) -> dict | None:
    """/opt 底下工具可能複製過去的套件（fcb*.tgz、register_satellite*.tgz）現在有哪些、各自的雜湊。讀不到回 None。"""
    globs = " ".join(_OPT_GLOBS)
    r = ctx.root(f"for f in {globs}; do [ -f \"$f\" ] && [ ! -L \"$f\" ] && sha256sum -- \"$f\"; done; echo GOLIVE_OPT_OK")
    if r.rc != 0 or r.timed_out or "GOLIVE_OPT_OK" not in r.text:
        return None
    out = {}
    for line in r.text.splitlines():
        m = _OPT_LINE.match(line.strip())
        if m:
            out[m.group(2)] = m.group(1)
    return out


def _opt_cleanup(ctx: _Ctx, before: dict | None, sent: dict) -> tuple[bool, list[str]]:
    """檢核三輪 3：工具會把 fcb*.tgz、register_satellite*.tgz 複製到 /opt。只刪「這次才出現、而且雜湊等於我們送的」那幾個；
    原本就有的不動。回 (清乾淨了沒, 可能還留著的 /opt 路徑)。執行前沒記到（before=None）就不刪，照實列出請人確認。"""
    if not sent:
        return True, []
    after = _opt_snapshot(ctx)
    if after is None:
        return False, list(_OPT_GLOBS)
    ours = {p for p, h in after.items() if h in sent.values()}
    if before is None:
        return (not ours), sorted(ours)
    new = sorted(p for p in ours if p not in before)
    if new:
        qs = " ".join(shlex.quote(p) for p in new)
        r = ctx.root(f"rm -f -- {qs}; for f in {qs}; do [ -e \"$f\" ] && exit 9; done; echo GOLIVE_OPT_CLEAN")
        if r.rc != 0 or "GOLIVE_OPT_CLEAN" not in r.text:
            return False, new
    return True, []


def _try_cleanup(ctx: _Ctx, remotes: list[str], with_timer: bool) -> bool:
    try:
        if ctx.sess is not None and _cleanup(ctx, remotes, with_timer):
            return True
    except Exception:  # noqa: BLE001 —— 這條連線壞了：重連一次再刪
        pass
    try:
        ctx.connect()
        return _cleanup(ctx, remotes, with_timer)
    except Exception:  # noqa: BLE001 —— 連不回去（或重新登入被拒）：照實記「沒有清掉」
        return False


def wait_reboot(host: str, wait_min: int, progress) -> tuple[bool, str | None]:
    """重開機後不登入，只看 22 埠先斷、再回來。回 (回來了沒, 給人看的說明)。"""
    deadline = _MONO() + max(1, int(wait_min)) * 60
    seen_down = False
    while _MONO() < deadline:
        up = _PORT_OPEN(host, 22, 3.0)
        if not seen_down and not up:
            seen_down = True
            progress("主機重開機中，等它開機回來")
        elif seen_down and up:
            return True, None
        _SLEEP(REBOOT_POLL)
    if not seen_down:
        return False, "沒看到主機重開（22 埠一直沒斷），請到 vCenter 主控台看"
    return False, "重開後連不上，請到 vCenter 主控台看"


def real_executor(job: dict, secrets: dict, progress, *, toolkit: dict, cfg: dict) -> dict:
    """run_job 呼叫的執行器。回傳 dict 一律已遮罩（密碼與設定檔秘密值，長的先遮）。"""
    masks: list[str] = []
    secrets = secrets if secrets is not None else {}
    pw = str(secrets.get("password") or "")
    if pw:
        masks.append(pw)
    res: dict = {"ok": False, "simulated": False}
    try:
        _run(job, secrets, progress, toolkit, cfg, masks, res)
    except Fail as f:
        res.update(ok=False, error_kind=f.kind, error=f.message)
    except Exception as exc:  # noqa: BLE001 —— 不認得的錯：照實回（遮罩後），不讓工作卡住
        res.update(ok=False, error_kind="tool", error=f"{type(exc).__name__}: {exc}")
    finally:
        pw = ""
        for k in list(secrets):
            secrets[k] = None
    residue = res.pop("_residue", None)
    if res.get("cleaned") is False:
        # 檢核三輪 11：列出全部可能殘留的敏感檔（設定檔、EDR、防毒、Satellite／FCB 套件、暫存目錄、/opt 複本）
        files = residue or [CONF_REMOTE, f"{GOLIVE_DIR}/edr_install.sh", f"{GOLIVE_DIR}/Agent-PGPCore-*.rpm",
                            f"{GOLIVE_DIR}/fcb*.tgz", f"{GOLIVE_DIR}/register_satellite*.tgz", "/tmp/golive-stage.*", *_OPT_GLOBS]
        msg = f"設定檔可能還在主機上，請手動刪 {CONF_REMOTE}；可能殘留的敏感檔：{'、'.join(files)}"
        res.setdefault("summary", {}).setdefault("warnings", []).append(msg)
        if not res.get("ok"):
            res["error"] = f"{res.get('error') or ''}；{msg}"
    out = _mask_obj(res, masks)
    masks.clear()
    return out


def _preflight(job, secrets, toolkit) -> dict:
    """不連線就能知道不行的，先擋（參數、工具包）。"""
    opts = job.get("options") or {}
    if job.get("mode") != "a":
        raise Fail("not_ready", "只檢查尚未接上（主程式的呼叫參數還沒跟工具端確認），這次沒有連線")
    user = (job.get("login_account") or "root").strip()
    if not ACCOUNT_RE.match(user):
        raise Fail("args", "登入帳號格式不對")
    if user != "root" and opts.get("become") != "sudo":
        raise Fail("args", "登入帳號不是 root 時只支援 sudo（不支援 su）")
    if not str(secrets.get("password") or ""):
        raise Fail("args", "沒有登入密碼")
    test_env = job.get("env_group") == "測試"
    conf_kind = "conf_test" if test_env else "conf_prod"
    for k in ("menu", "main", conf_kind):
        if not toolkit.get(k):
            raise Fail("toolkit", f"工具包還沒有啟用的{gt.KINDS[k]['label']}，沒有執行")
    if opts.get("edr") and not toolkit.get("edr"):
        raise Fail("args", "勾了「安裝 EDR」，但工具包還沒有啟用的 EDR 安裝檔；請管理員先上傳啟用，或這次選「不裝」")
    return {"opts": opts, "user": user, "test_env": test_env, "conf_kind": conf_kind}


def _run(job, secrets, progress, toolkit, cfg, masks, res) -> None:
    p = _preflight(job, secrets, toolkit)
    opts, user, test_env, conf_kind = p["opts"], p["user"], p["test_env"], p["conf_kind"]
    run_id = f"wr{int(job['id']):06d}-{_secrets.token_hex(4)}"
    menu_e, main_e, conf_e = toolkit["menu"], toolkit["main"], toolkit[conf_kind]
    command = build_command(menu_e["filename"], job, run_id)
    res.update(tool_version=f"選單 {menu_e['filename']}／主程式 {main_e['filename']}", tool_sha256=menu_e["sha256"])
    res["summary"] = {"toolkit": {"menu": menu_e["sha256"], "main": main_e["sha256"], "conf_id": conf_e["id"],
                                  "conf": "測試" if test_env else "正式"}, "run_id": run_id, "warnings": []}
    # ---- 1. 工具包檢查碼（放檔前再驗一次；設定檔順便解出秘密值拿來遮罩）
    progress("核對工具包檢查碼")
    big = []                                            # 大檔（EDR／防毒／附加檔）先放，設定檔最後（檢核 5）
    if opts.get("edr") and toolkit.get("edr"):
        big.append(("edr", toolkit["edr"], f"{GOLIVE_DIR}/edr_install.sh"))
    # 附加檔：不分環境的全放；FCB／Satellite 只放這台環境那一槽（判不出用正式，檢核三輪 4）；tgz 跑完就刪
    for k in gt.kinds_for_env(test_env):
        if toolkit.get(k):
            big.append((k, toolkit[k], f"{GOLIVE_DIR}/{toolkit[k]['filename']}"))
    for kind_word, ks in (("FCB 套件", ("fcb_prod", "fcb_test")), ("Satellite 註冊包", ("satellite_prod", "satellite_test"))):
        mine = ks[1] if test_env else ks[0]
        if not toolkit.get(mine) and any(toolkit.get(x) for x in ks):
            res["summary"]["warnings"].append(f"工具包沒有{'測試' if test_env else '正式'}環境的{kind_word}，這次沒送"
                                              "（不拿另一個環境的來用）；工具會跳過並列在報告")
    avs = {gt.KINDS[k]["el"]: (k, toolkit[k]) for k in gt.AV_KINDS if toolkit.get(k)}   # 連上、知道 EL 版本後才挑一支、只驗那一支
    for k, e in [("menu", menu_e), ("main", main_e)] + [(k, e) for k, e, _ in big]:
        if not gt.entry_ok(e):
            raise Fail("toolkit", f"{gt.KINDS[k]['label']}（{e['filename']}）磁碟上的檢查碼跟啟用時不一樣，沒有執行")
    try:
        conf_bytes = gt.read_plain(conf_e, gt.KINDS[conf_kind]["max"])
        masks.extend(gt.secret_values(gt.parse_conf(conf_bytes)))
    except gt.ToolkitDenied as e:
        raise Fail("toolkit", f"{gt.KINDS[conf_kind]['label']}：{e.message}，沒有執行") from None
    del conf_bytes
    # ---- 2. 連線
    host = str(job.get("ip") or "").strip()
    ctx = _Ctx(host, user, str(secrets.get("password") or ""), run_id)
    progress("連線中")
    try:
        ctx.connect()
    except Fail:
        raise
    except Exception as exc:  # noqa: BLE001
        import onboard_engine
        raise Fail("connect", onboard_engine._ssh_error_text(host, exc)) from None  # noqa: SLF001
    placed = False                                      # 從建私有暫存目錄開始，不管怎麼結束都要清
    timer_on = False
    remotes = [CONF_REMOTE]                             # 跑完要刪的（設定檔、EDR、防毒、tgz 附加檔、暫存目錄）
    scheduled = False
    try:
        # ---- 確認拿得到 root
        r = ctx.root("id -u")
        if r.rc != 0 or (r.text.strip().splitlines() or [""])[-1].strip() != "0":
            import onboard_engine
            raise Fail("login", "登入成功，但切不成 root（sudo）：" + onboard_engine.classify_failure(r.etext + r.text)[1])
        # ---- 3. 身分
        progress("核對主機身分")
        r = ctx.root(_identity_cmd())
        if r.timed_out or r.rc not in (0, 1):
            raise Fail("identity", "讀主機資訊失敗，沒有改任何東西")
        ident = check_identity(r.text, ip=host, hostnames=[job.get("hostname"), opts.get("hostname")],
                               supported=cfg.get("supported_os") or {})
        last = ident["last"]
        if last.get("STATUS") == "running" and re.fullmatch(r"[0-9]{1,9}", last.get("PID") or "") \
                and last.get("BOOT_ID") == ident["boot_id"]:
            alive = ctx.root(f"test -d /proc/{last['PID']} && echo GOLIVE_ALIVE")
            if "GOLIVE_ALIVE" in alive.text:
                raise Fail("busy", "這台已有一個 A 在跑（不自動重試）")
        # 防毒：只送（也只驗）跟這台 EL 大版本相符的那支；沒有相符、非 RHEL 系、或根本沒啟用防毒 → 不送、列警告，不拒跑
        hit = avs.get(ident.get("major")) if ident.get("family") == "rhel" else None
        if hit:
            if not gt.entry_ok(hit[1]):
                raise Fail("toolkit", f"{gt.KINDS[hit[0]]['label']}（{hit[1]['filename']}）磁碟上的檢查碼跟啟用時不一樣，沒有執行")
            big.append((hit[0], hit[1], f"{GOLIVE_DIR}/{hit[1]['filename']}"))
        elif not avs:
            res["summary"]["warnings"].append("工具包沒有啟用任何防毒 rpm，這次沒送；工具會跳過防毒並列在報告")
        elif ident.get("family") != "rhel":
            res["summary"]["warnings"].append(f"這台不是 RHEL 系（{ident.get('os')}），防毒 rpm 沒送；工具會跳過防毒並列在報告")
        else:
            res["summary"]["warnings"].append(
                f"工具包沒有跟這台（EL{ident.get('major')}）相符的防毒 rpm，這次沒送；工具會跳過防毒並列在報告")
        # 跑完要刪的：設定檔＋所有 attach_tmp（EDR、防毒、FCB／Satellite 套件）＋暫存目錄（檢核三輪 9：依旗標，不寫死種類）
        remotes += [r for k, _, r in big if gt.KINDS[k].get("attach_tmp")]
        placing = [f"{GOLIVE_DIR}/{menu_e['filename']}", f"{GOLIVE_DIR}/{main_e['filename']}"] + [r for _, _, r in big]
        res["_residue"] = sorted(set(remotes)) + ["/tmp/golive-stage.*"] + \
            ([f"/opt/{gt.KINDS[k]['opt_copy']}（這次新出現的複本）" for k, _, _ in big if gt.KINDS[k].get("opt_copy")])
        res["summary"]["toolkit"]["sent"] = [{"name": e["filename"], "sha256_12": e["sha256"][:12]}
                                             for e in [menu_e, main_e] + [e for _, e, _ in big] + [conf_e]]   # 檢核三輪 11
        # ---- 4. 放檔
        progress("放工具")
        # 檢核三輪 10：先刪前一次可能殘留的敏感檔，再停舊計時器（不讓「停了計時器、檔案還在」）
        prep = ctx.root(f"[ -L {GOLIVE_DIR} ] && exit 7; "
                        f"if [ -d {GOLIVE_DIR} ]; then rm -f -- {CONF_REMOTE} {GOLIVE_DIR}/edr_install.sh {GOLIVE_DIR}/.part-*; fi; "
                        f"rm -rf -- /tmp/golive-stage.*; systemctl stop 'golive-clean-*.timer' >/dev/null 2>&1; "
                        f"mkdir -p {GOLIVE_DIR} && chown root:root {GOLIVE_DIR} && chmod 700 {GOLIVE_DIR} && "
                        f"rm -f -- {GOLIVE_DIR}/LINUX_init_menu_v*.sh {GOLIVE_DIR}/golive_check_linux_v*.sh "
                        f"{GOLIVE_DIR}/LINUX_init_vgcreate_v*.sh {GOLIVE_DIR}/fcb*.tgz {GOLIVE_DIR}/register_satellite*.tgz "
                        f"{GOLIVE_DIR}/Agent-PGPCore-*.rpm && echo GOLIVE_PREP_OK")
        if prep.rc != 0 or "GOLIVE_PREP_OK" not in prep.text:
            raise Fail("tool", f"建立 {GOLIVE_DIR} 失敗（或它是連結）：{_tail(prep.etext or prep.text, 200)}")
        placed = True
        ctx.stage = _make_stage(ctx)
        remotes.append(ctx.stage)
        # 檢核三輪 2：任何檔案上傳之前就排好自動刪除，涵蓋暫存目錄與 /root/golive 這次會放的全部檔案
        progress("排定自動刪除計時器")
        rm_line = (f"rm -rf -- {' '.join(shlex.quote(x) for x in sorted(set(remotes + placing)))}; "
                   f"rm -f -- {GOLIVE_DIR}/.part-*")
        total = sum(int(e.get("size") or 0) for e in [menu_e, main_e, conf_e] + [e for _, e, _ in big])
        timer = ctx.root(f"systemd-run --unit {shlex.quote(f'golive-clean-{run_id}')} --on-active={clean_timer_sec(total)}s "
                         f"--collect /bin/sh -c {shlex.quote(rm_line)}")
        if timer.rc != 0:
            raise Fail("tool", f"排不了自動刪除計時器，沒有放任何檔、沒有執行：{_tail(timer.etext or timer.text, 200)}")
        timer_on = True
        _put(ctx, menu_e, f"{GOLIVE_DIR}/{menu_e['filename']}", "700", 1)
        _put(ctx, main_e, f"{GOLIVE_DIR}/{main_e['filename']}", "700", 2)
        for i, (k, e, remote) in enumerate(big):
            _put(ctx, e, remote, gt.KINDS[k]["mode"], 3 + i)
        _put(ctx, conf_e, CONF_REMOTE, "600", 99)
        sent_tgz = {e["filename"]: e["sha256"] for k, e, _ in big if gt.KINDS[k].get("opt_copy")}
        opt_before = _opt_snapshot(ctx) if sent_tgz else {}           # 檢核三輪 3：/opt 原本有哪些同類套件
        # ---- 5. 執行
        progress("執行上線工具（最多 45 分鐘）")
        started = _MONO()
        outcome, ex = "done", None
        res["tool_started"] = True                      # 從這裡起工具可能已經改了主機（含 root 密碼）：失敗也要鎖（檢核二輪 2）
        try:
            ex = ctx.root(command, timeout=RUN_TIMEOUT_SEC)
            if ex.timed_out:
                outcome = "timeout"
        except Fail:
            raise
        except Exception:  # noqa: BLE001 —— 斷線（含沒有結束碼就收掉）：重連看這次的單元與結果檔（工具由 systemd 跑，不會跟著斷）
            progress("連線中斷，重新連線讀結果")
            outcome = _wait_after_disconnect(ctx, started)
        # ---- 6. 立刻清檔
        progress("清除主機上的設定檔")
        res["cleaned"] = _try_cleanup(ctx, remotes, timer_on)
        placed = False
        try:
            opt_ok, opt_left = _opt_cleanup(ctx, opt_before, sent_tgz)
        except Exception:  # noqa: BLE001 —— 連線又斷：/opt 複本照實列成可能殘留
            opt_ok, opt_left = (not sent_tgz), [f"{g}（這次新出現的複本）" for g in _OPT_GLOBS] if sent_tgz else []
        if not opt_ok:
            res["cleaned"] = False
            res["summary"]["warnings"].append(f"工具複製到 /opt 的套件沒有確認刪掉，請手動確認：{'、'.join(opt_left)}")
        gone = "已刪掉設定檔" if res["cleaned"] else "設定檔沒有確認刪掉"
        if outcome == "timeout":
            raise Fail("timeout", f"超過 45 分鐘還沒結束，{gone}；主機上的工具可能還在跑，請到主機上看")
        if outcome == "unreachable":
            raise Fail("connect", f"執行中斷線後連不回主機，{gone}；請到主機上看結果")
        # ---- 7. 讀結果
        progress("讀取結果")
        rr = ctx.root(f"bash {shlex.quote(GOLIVE_DIR + '/' + menu_e['filename'])} --last-result")
        if rr.timed_out or rr.rc != 0:
            raise Fail("tool", f"讀不到結果檔（--last-result 結束碼 {rr.rc}{'、逾時' if rr.timed_out else ''}）")
        fields = parse_result(rr.text)
        if fields.get("RUN_ID") == run_id and _int(fields.get("EXIT")) in (1, 2, 12):
            res["tool_started"] = False                 # 工具自己說「不動」（不是 root、參數錯、已有 A 在跑）：沒改任何東西
        try:
            mapped = map_result(fields, run_id)
        except Fail as f:
            if ex is not None and f.kind == "tool" and ex.rc not in (0, 10, 11, 13):
                raise Fail("tool", f"{f.message}（執行指令結束碼 {ex.rc}：{_tail(ex.etext or ex.text, 300)}）") from None
            raise
        warns = res["summary"]["warnings"] + mapped["summary"].pop("warnings", [])
        res["summary"].update(mapped["summary"])
        res["summary"]["warnings"] = warns
        # ---- 8. 收報告
        reports = {"last_result.env": "\n".join(f"{k}={v}" for k, v in fields.items()).encode("utf-8")}
        note = _fetch_report(ctx, fields, reports)
        if note:
            res["summary"]["report_note"] = note
            res["summary"]["warnings"].append(note)
        res.update(ok=True, verdict=mapped["verdict"], root_pw_state=mapped["root_pw_state"])
        res["reports"] = {k: (_mask(v.decode("utf-8", "replace"), masks).encode("utf-8") if k.endswith(".env") else v)
                          for k, v in reports.items()}
        res["reboot_back"] = None
        scheduled = fields.get("REBOOT") == "scheduled"
    finally:
        if placed:
            res["cleaned"] = _try_cleanup(ctx, remotes, timer_on)
        ctx.forget()
        ctx.close()
    # ---- 9. 密碼清掉之後才等重開（不再登入）
    for k in list(secrets):
        secrets[k] = None
    if scheduled:
        progress("主機將在 1 分鐘內重開機，斷線是正常的")
        back, why = wait_reboot(host, int(cfg.get("reboot_wait_min") or 15), progress)
        res["reboot_back"] = back
        if why:
            res["summary"]["reboot_note"] = why


def _wait_after_disconnect(ctx: _Ctx, started: float) -> str:
    """執行中斷線：每 RECONNECT_WAIT 秒重連一次。回 done（工具這一輪結束了、或單元已不在＝交給讀結果判）／
    timeout（45 分鐘到了還在跑）／unreachable（連不回去）。重新登入被拒＝不再試（丟 Fail login，檢核 6）。"""
    # 檢核二輪 6：先只測 22 埠（不登入），通了才登入；登入總次數有上限；遠端指令每段都 `|| true`，先看 ActiveState 再看結束碼。
    logins = 0
    seen_active = False
    unit = shlex.quote(f"golive-a-{ctx.run_id}")
    while _MONO() - started < RUN_TIMEOUT_SEC:
        _SLEEP(RECONNECT_WAIT)
        if not _PORT_OPEN(ctx.host, 22, 3.0):
            continue                                     # 22 埠還不通：不登入（不累積失敗登入紀錄）
        if logins >= RECONNECT_LOGIN_MAX:
            return "unreachable"
        logins += 1
        try:
            ctx.connect()
        except Fail:
            raise                                        # 登入被拒：不再試
        except Exception:  # noqa: BLE001 —— 埠通了但連不上：下一輪再試（登入次數已算進上限）
            continue
        try:
            r = ctx.root(f"systemctl show -p ActiveState --value {unit} 2>/dev/null || true; echo @@R; "
                         f"cat {RESULT_FILE} 2>/dev/null || true")
        except Exception:  # noqa: BLE001 —— 又斷了：下一輪再試
            continue
        state, sep, body = r.text.partition("@@R")
        if state.strip() in ("active", "activating", "reloading", "deactivating"):
            seen_active = True
            continue                                     # 這一輪還在跑：繼續等
        if not sep or r.timed_out or r.rc != 0:
            continue                                     # 指令本身沒跑成（例：sudo 沒過）：下一輪再試
        # 單元已不在：不管結果檔是不是這輪的 done，都交給讀結果那步判（不是這輪的會判失敗、標工具已開始→鎖）
        return "done"
    return "timeout" if seen_active else "unreachable"


def _norm_dir(p: str) -> str | None:
    if not p or not _PATH_RE.match(p) or posixpath.normpath(p) != p or "/../" in p + "/" or "/./" in p + "/":
        return None
    return p


def _check_tmp_report(ctx: _Ctx, out_dir: str, path: str) -> tuple[str | None, int]:
    """/tmp 那一型下載前的檢查。回 (不收的原因, 整包大小)；原因是 None 才可以收。
    realpath 會把含換行的連結目標原樣印出來，所以輸出行數要「恰好」、不丟空行、不 strip（「至少幾行」擋不住假資料）。
    指令用 && 串：任何一個失敗整串就失敗。沒有要 pty、只看 stdout（sudo 的提示在 stderr），正常不會多行也不會帶 \\r；
    登入帳號的 shell 啟動檔若往 stdout 印字，這裡會拒收。"""
    q, qd = shlex.quote(path), shlex.quote(out_dir)
    st = ctx.root(f"realpath -e -- {qd} && realpath -e -- {q} && LC_ALL=C stat -c '%F|%s|%u|%a' -- {q} {qd} /tmp")
    if st.rc != 0 or st.timed_out:
        return "主機上找不到報告整包", 0
    bad = "主機回的報告資訊不是預期的格式，沒有收"
    lines = st.text.split("\n")
    if len(lines) != 6 or lines[5] != "":               # 2 行 realpath＋3 行 stat（整包、資料夾、/tmp），最後有換行
        return bad, 0
    rows = [x.split("|") for x in lines[2:5]]
    if any(len(r) != 4 for r in rows):
        return bad, 0
    (f_kind, f_size, f_uid, _), (d_kind, _, d_uid, d_mode), (t_kind, _, t_uid, t_mode) = rows
    # 先看 /tmp 本身：沒有黏著位元的話，一般帳號可以在檢查之後把 root 的資料夾改名換掉
    if t_kind != "directory":
        return "主機的 /tmp 不是目錄，沒有收", 0
    if t_uid != "0":
        return "主機的 /tmp 擁有者不是 root，沒有收", 0
    if not re.fullmatch(r"[1357][0-7]{3}", t_mode):
        return "主機的 /tmp 沒有黏著位元，沒有收", 0
    if lines[0] != out_dir:
        return "報告資料夾是符號連結，沒有收", 0
    if lines[1] != path:
        return "報告整包是符號連結，沒有收", 0
    if d_kind != "directory":
        return "報告資料夾不是目錄，沒有收", 0
    if d_uid != "0":
        return "報告資料夾的擁有者不是 root，沒有收", 0
    # /tmp 帶 setgid（3777 之類，t_mode 首位 3 或 7）時，底下新建的資料夾一律繼承成 2700（chmod 700 也清不掉）；
    # 群組沒有任何權限，2700 跟 700 能讀到的人一樣。其他 /tmp 設定下仍只認 700。
    if d_mode != "700" and not (d_mode == "2700" and t_mode[0] in "37"):
        return "報告資料夾的權限不是 700，沒有收", 0
    if f_uid != "0":
        return "報告整包的擁有者不是 root，沒有收", 0
    if f_kind != "regular file" or not re.fullmatch(r"[0-9]+", f_size):
        return "報告整包不是一般檔案，沒有收", 0
    return None, int(f_size)


def _fetch_report(ctx: _Ctx, fields: dict, reports: dict) -> str | None:
    """收報告整包（MAIN_TGZ）。路徑、符號連結、大小、雜湊任何一項不對 → 不存，回說明（檢核 3、7）。"""
    path, out_dir = fields.get("MAIN_TGZ") or "", fields.get("MAIN_OUT_DIR") or ""
    want = (fields.get("TGZ_SHA256") or "").lower()
    if not path:
        return "工具沒有回報告整包位置，沒有收到報告"
    out_dir = _norm_dir(out_dir.rstrip("/")) if out_dir else None
    in_tmp = bool(out_dir) and TMP_REPORT_DIR_RE.fullmatch(out_dir) is not None
    if not out_dir or not (in_tmp or any((out_dir + "/").startswith(r) for r in REPORT_ROOTS)):
        return "報告資料夾不在預期位置，沒有收報告"
    if _norm_dir(path) is None or posixpath.dirname(path) != out_dir or not _TGZ_NAME_RE.match(posixpath.basename(path)):
        return "報告整包不在報告資料夾裡（或檔名不對），沒有收"
    if not _HEX64.match(want):
        return "工具沒有回報告整包的檢查碼，沒有收"
    q, qd = shlex.quote(path), shlex.quote(out_dir)
    if in_tmp:
        note, size = _check_tmp_report(ctx, out_dir, path)
        if note:
            return note
    else:
        st = ctx.root(f"realpath -e -- {qd}; realpath -e -- {q}; LC_ALL=C stat -c '%F|%s' -- {q}")   # %F 要英文（檢核二輪 11）
        lines = [x.strip() for x in st.text.splitlines() if x.strip()]
        if st.rc != 0 or len(lines) < 3:
            return "主機上找不到報告整包"
        if lines[0] != out_dir or lines[1] != path:
            return "報告資料夾或整包是符號連結，沒有收"
        kind, _, size_s = lines[2].partition("|")
        size = _int(size_s)
        if kind != "regular file" or size is None:
            return "報告整包不是一般檔案，沒有收"
    if size > REPORT_MAX:
        return f"報告整包太大（{size // (1024 * 1024)} MB，上限 20 MB），沒有收"
    try:
        if ctx.is_root:
            data = ctx.sess.sftp_get(path, REPORT_MAX)
        else:
            stage = _make_stage(ctx)
            try:
                dst = shlex.quote(f"{stage}/report.tgz")
                # cp -P 會把符號連結原樣複製過來：確認複製出來的是一般檔才改擁有者與權限，免得改到連結指向的檔。
                # dst 在登入帳號自己的暫存目錄，他可以先放連結讓 root 的 cp 寫穿別的檔：--remove-destination 先移掉
                # 既有的再建，-T 讓「指向目錄的連結」不被當成目的地資料夾（支援清單都是 Linux／GNU coreutils）。
                # 仍殘留（U190 ⑥）：下面幾步是分開執行的，以該帳號身分跑的程式若抓準時間差，可以
                #   ① 在 [ ! -L ] 之後把 report.tgz 換成連結 → chmod 跟著連結，把別的檔改成 600（權限只會收緊，但可讓服務壞掉）；
                #   ② 把整個暫存目錄改名換成指向別處的連結 → root 在那個目錄蓋掉／新增名叫 report.tgz 的檔並改成他擁有。
                # 前提是攻擊者已控制這次執行用的登入帳號（本身有 sudo）且時間抓得準；可接受：不把「登入帳號已被入侵」
                # 當成這裡能擋的範圍。沒輸入密碼、只能以該帳號跑程式的人理論上也能利用，是刻意留下的窄風險。
                cp = ctx.root(f"cp -P -T --remove-destination -- {q} {dst} && [ -f {dst} ] && [ ! -L {dst} ] && "
                              f"chown -h -- {shlex.quote(ctx.user)} {dst} && chmod 600 -- {dst}")
                if cp.rc != 0:
                    return "複製報告整包失敗，沒有收"
                data = ctx.sess.sftp_get(f"{stage}/report.tgz", REPORT_MAX)
            finally:
                try:
                    ctx.root(f"rm -rf -- {shlex.quote(stage)}")
                except Exception:  # noqa: BLE001 —— 暫存目錄只有報告（不含秘密），刪不掉不影響結果
                    pass
    except Fail as f:
        return f.message
    except Exception as exc:  # noqa: BLE001
        return f"下載報告整包失敗（{type(exc).__name__}）"
    if hashlib.sha256(data).hexdigest() != want:
        return "報告整包的檢查碼跟工具回報的不一樣，沒有存"
    reports[posixpath.basename(path)] = data
    return None


def make(toolkit: dict, cfg: dict):
    """綁好這次用的工具包快照與設定，回 run_job 要的 executor(job, secrets, progress)。"""
    def executor(job, secrets, progress):
        return real_executor(job, secrets, progress, toolkit=toolkit, cfg=cfg)
    executor.mode = "real"
    executor.toolkit = toolkit
    return executor
