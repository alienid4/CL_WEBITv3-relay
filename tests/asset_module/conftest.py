"""資產模組測試共用。

2026-12-14 起收集分派只對「已納管」的主機試 SSH 登入（collect_dispatch._ssh_onboarded）。
既有的分派測試驗的是登入「之後」的判定（banner 自報、寫回已納管、排六樣收集…），
它們的假主機沒有納管紀錄；這裡預設把閘門打開，讓那些測試照原本的情境跑。
要驗閘門本身的測試在模組裡寫 `REAL_SSH_GATE = True`（見 test_ssh_only_onboarded.py）。
"""
import ipaddress
import os
import socket

import pytest

_REAL_GAI = socket.getaddrinfo
_REAL_GHBA = socket.gethostbyaddr
_LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}
#: WEBIT_DNS_REPORT=<檔案>：把「這支測試有問到假 DNS」的測試名稱寫進檔案（盤點哪些測試會走到名稱解析用）
_DNS_HITS: dict[str, int] = {}


def _is_literal(host) -> bool:
    try:
        ipaddress.ip_address(str(host).split("%")[0])
        return True
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _no_real_dns_by_default(request, monkeypatch):
    """W-B122-BE-R7（測試速度）：測試一律不問真的 DNS——名稱正解、IP 反解立刻回「查不到」（像 NXDOMAIN），不等逾時。

    起因：R6 起連線前判斷（onboard_eligibility.vmware_connect_refusal／vmware_targets(reverse=True)）會做名稱正反解，
    沒有自己蓋掉解析的測試每次判斷都在等真的 DNS（_RESOLVE_TIMEOUT_S＝2 秒，正解＋反解，一支測試 16～25 秒）。
    蓋在 socket 這一層（不是蓋 onboard_eligibility._resolve_ips）：解析的程式邏輯照跑（含逾時、查無紀錄的分辨），
    只是底下的 DNS 換成假的；測試自己 monkeypatch socket 或 onboard_eligibility 的函式會蓋過這裡。
    位址字面值、localhost 照走真的（本機 HTTP 測試要連 127.0.0.1）。
    要真的 DNS：模組裡寫 `REAL_DNS = True`，或環境變數 WEBIT_TEST_REAL_DNS=1（量修前修後秒數用）。"""
    if getattr(request.module, "REAL_DNS", False) or os.environ.get("WEBIT_TEST_REAL_DNS") == "1":
        yield
        return
    nodeid = request.node.nodeid

    def _hit():
        _DNS_HITS[nodeid] = _DNS_HITS.get(nodeid, 0) + 1

    def fake_gai(host, *a, **k):
        if host is None or _is_literal(host) or str(host).lower().rstrip(".") in _LOCAL_NAMES:
            return _REAL_GAI(host, *a, **k)
        _hit()
        raise socket.gaierror(socket.EAI_NONAME, "測試環境不問真的 DNS（conftest._no_real_dns_by_default）")

    def fake_ghba(ip):
        if str(ip).startswith("127.") or str(ip) in ("::1",):
            return _REAL_GHBA(ip)
        _hit()
        raise socket.herror(1, "測試環境不問真的 DNS（查無 PTR）")

    monkeypatch.setattr(socket, "getaddrinfo", fake_gai)
    monkeypatch.setattr(socket, "gethostbyaddr", fake_ghba)
    yield


_SSH_BINS = {"ssh", "scp", "sftp", "ssh.exe", "scp.exe", "sftp.exe"}
#: 被這裡擋下的 ssh 子行程（測試名稱 → 次數）；WEBIT_DNS_REPORT 有設時一起寫出（盤點哪些測試原本會真的連）
_SSH_HITS: dict[str, int] = {}
#: W-B122-BE-R8（M5）：這支測試裡每一次「對目標機的連線嘗試」（測試名稱 → [(種類, 對象)]）。
#: 記錄來源：ssh／scp／sftp 子行程（下面的假 ssh）、paramiko.SSHClient.connect、paramiko.Transport 建立。
#: 測試用 ``connect_calls`` fixture 讀（驗「VMware／判不出來 → 不連線」的測試斷言它是空的）。
_CONNECTS: dict[str, list] = {}


@pytest.fixture
def connect_calls(request):
    """這支測試到目前為止的連線嘗試清單（[(種類, 對象)]）。不連線的測試斷言 ``connect_calls == []``。"""
    return _CONNECTS.setdefault(request.node.nodeid, [])


@pytest.fixture(autouse=True)
def _record_paramiko_connects(request, monkeypatch):
    """R8（M5）：paramiko 的連線只記錄、照原本行為走（不改任何測試的結果）；測試自己蓋掉 paramiko 會蓋過這裡。"""
    log = _CONNECTS.setdefault(request.node.nodeid, [])
    try:
        import paramiko
    except Exception:  # noqa: BLE001 - 沒裝 paramiko 的環境：沒有這種連線可記
        yield
        return
    real_connect = paramiko.SSHClient.connect
    real_transport_init = paramiko.Transport.__init__

    def connect(self, hostname, *a, **k):
        log.append(("paramiko", str(hostname)))
        return real_connect(self, hostname, *a, **k)

    def transport_init(self, sock, *a, **k):
        log.append(("paramiko-transport", str(sock[0] if isinstance(sock, tuple) and sock else sock)))
        return real_transport_init(self, sock, *a, **k)

    monkeypatch.setattr(paramiko.SSHClient, "connect", connect)
    monkeypatch.setattr(paramiko.Transport, "__init__", transport_init)
    yield


@pytest.fixture(autouse=True)
def _no_real_ssh_by_default(request, monkeypatch):
    """W-B122-BE-R7（測試速度＋不連線）：測試裡跑到真的 ``ssh``／``scp``／``sftp`` 子行程，立刻回「連不上」，不真的連。

    起因：實測最慢的測試（納管後收集佇列 24 秒、六樣收集 16 秒、收集分派 8.6 秒）不是在等 DNS，是 collect_dispatch._do_ssh →
    manage_state.collect_platform_of → probe_uname 真的對假位址（10.99.x）跑 ssh，等 ConnectTimeout（8 秒）逾時。
    回的跟真的 ssh 連不上一樣（returncode 255、stderr「Connection timed out」），呼叫端的分類照走。
    只攔 subprocess.run 而且第一個字是 ssh 類的；測試自己 monkeypatch subprocess.run／ssh_mux.run 會蓋過這裡。
    ping 非迴路位址也一樣立刻回「沒回應」（returncode 1、沒有輸出）。
    要真的跑：模組裡寫 `REAL_SSH = True`，或環境變數 WEBIT_TEST_REAL_SSH=1。"""
    if getattr(request.module, "REAL_SSH", False) or os.environ.get("WEBIT_TEST_REAL_SSH") == "1":
        yield
        return
    import subprocess

    real_run = subprocess.run
    nodeid = request.node.nodeid
    log = _CONNECTS.setdefault(nodeid, [])

    def fake_run(args, *a, **k):
        head = args[0] if isinstance(args, (list, tuple)) and args else None
        if isinstance(head, str) and os.path.basename(head).lower() in _SSH_BINS:
            _SSH_HITS[nodeid] = _SSH_HITS.get(nodeid, 0) + 1
            host = next((x for x in reversed(args[:-1]) if isinstance(x, str) and "@" in x), "?").split("@")[-1]
            log.append((os.path.basename(head).lower(), host))       # R8（M5）：記下來給 connect_calls
            text = k.get("text") or k.get("universal_newlines") or k.get("encoding")
            err = f"ssh: connect to host {host} port 22: Connection timed out\r\n"
            return subprocess.CompletedProcess(args, 255, "" if text else b"", err if text else err.encode())
        # ping 假位址（10.99.x）：真的跑要等到逾時（帳號遷移的 _host_alive 一支 4 秒）；迴路位址照真的跑
        if isinstance(head, str) and os.path.basename(head).lower() in ("ping", "ping.exe") and \
                not str(args[-1]).startswith("127.") and str(args[-1]) not in ("::1", "localhost"):
            _SSH_HITS[nodeid + " (ping)"] = _SSH_HITS.get(nodeid + " (ping)", 0) + 1
            text = k.get("text") or k.get("universal_newlines") or k.get("encoding")
            return subprocess.CompletedProcess(args, 1, "" if text else b"", "" if text else b"")
        return real_run(args, *a, **k)

    monkeypatch.setattr(subprocess, "run", fake_run)
    yield


def pytest_sessionfinish(session, exitstatus):
    out = os.environ.get("WEBIT_DNS_REPORT")
    if out and (_DNS_HITS or _SSH_HITS):
        with open(out, "a", encoding="utf-8") as f:
            for k, n in sorted(_DNS_HITS.items()):
                f.write(f"dns\t{n}\t{k}\n")
            for k, n in sorted(_SSH_HITS.items()):
                f.write(f"ssh\t{n}\t{k}\n")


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


@pytest.fixture(autouse=True)
def _windows_onboard_open(monkeypatch):
    """2.128.11：Windows 納管這版預設關閉（只分類）。既有的 Windows 納管流程測試照舊要跑，這裡打開；
    測「關閉時不連線」的測試自己 delenv。"""
    monkeypatch.setenv("WEBIT3_WINDOWS_ONBOARD", "1")


@pytest.fixture(autouse=True)
def _pwguard_store_isolated(monkeypatch, tmp_path_factory):
    """密碼嘗試紀錄（防鎖死）不可寫到專案的預設資料庫：上一個測試（或上一次整套）記下的「這組密碼被拒過」
    會讓下一次同位址、同密碼的測試變成「沒有連線」。沒指定測試資料庫時，改寫到這個測試自己的暫存庫。"""
    import db
    import onboard_pwguard

    default = db.DEFAULT_DB_PATH
    own: list = []

    def _path():
        p = db.get_db_path()
        if p != default:
            return p
        if not own:
            own.append(tmp_path_factory.mktemp("pwguard") / "guard.db")
        return own[0]

    def _open():
        conn = db.get_connection(_path())
        onboard_pwguard.ensure_table(conn)
        return conn

    monkeypatch.setattr(onboard_pwguard, "_open", _open)
    monkeypatch.setattr(onboard_pwguard, "_key_path", lambda: _path().with_name("onboard_pwguard.key"))

