"""新機上線按 A 第二批：正式執行器。SSH 全部是假物件（不連任何主機），假 IP 一律 10.99.x。

守的事：身分不符不放檔、設定檔一定被刪（含例外、逾時、斷線）、計時器排不起來不放設定檔、結果檔解析與結束碼對照、
報告雜湊不符不存、重開機只看 22 埠、密碼與設定檔秘密值不出現在命令列／傳送的檔案／回傳值／資料庫。
另含 Antigravity 檢核 15 點（2026-12-10）每一點的測試（標「檢核 N」）。
"""
import datetime as dt
import hashlib
import io
import json
import re
import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import golive_executor as ge  # noqa: E402
import golive_run as gr  # noqa: E402
import golive_toolkit as gt  # noqa: E402

NOW = dt.datetime(2026, 12, 10, 19, 0, 0)
LOGIN_PW = "L0gin-Fake-Pw!"      # 測試用假密碼
PROD_PW, TEST_PW = "Prod-R00t-Fake", "Uat-R00t-Fake"
CONF_PROD = f"ROOT_PASSWD='{PROD_PW}'\nSITE=\"prod\"\n".encode()
CONF_TEST = f"ROOT_PASSWD='{TEST_PW}'\nSITE=\"uat\"\n".encode()
MENU_NAME, MAIN_NAME = "LINUX_init_menu_v1.4.8.sh", "golive_check_linux_v1.6.23.sh"
IP = "10.99.31.11"
TGZ = b"\x1f\x8b fake tarball bytes"
OUT_DIR = "/root/golive/out"
TGZ_PATH = f"{OUT_DIR}/report_host.tar.gz"
SUPPORTED = {"rhel": [8, 9, 10], "debian": [12], "ubuntu": [22, 24]}
CONF = "/root/golive/golive_site.conf"
G_EDR = "/root/golive/edr_install.sh"
AV8, AV9 = "Agent-PGPCore-3.1-1.el8.x86_64.rpm", "Agent-PGPCore-3.1-1.el9.x86_64.rpm"
RPM8, RPM9 = b"\xed\xab\xee\xdb rpm-el8", b"\xed\xab\xee\xdb rpm-el9"
FCB_P, SAT_P, SAT_T = b"\x1f\x8b fcb-prod", b"\x1f\x8b sat-key-prod", b"\x1f\x8b sat-key-uat"


# ================================================================== 假主機
class FakeHost:
    def __init__(self, **kw):
        self.files: dict[str, bytes] = {TGZ_PATH: TGZ}
        self.modes: dict[str, str] = {}
        self.cmds: list[str] = []           # 外層命令列（含 sudo 包裝）
        self.inner: list[str] = []          # 以 root（或登入帳號）跑的那一行
        self.stdins: list[bytes] = []
        self.hostname = kw.get("hostname", "localhost.localdomain")
        self.addrs = kw.get("addrs", [IP])
        self.osrel = kw.get("osrel", {"ID": "rhel", "VERSION_ID": "9.4", "PRETTY_NAME": "Red Hat Enterprise Linux 9.4"})
        self.uname = kw.get("uname", "Linux")
        self.vcsa = kw.get("vcsa", False)
        self.boot = "b-1"
        self.last = kw.get("last", "")
        self.pid_alive = kw.get("pid_alive", False)
        self.timer_rc = kw.get("timer_rc", 0)
        self.exit = kw.get("exit", 0)
        self.verdict = kw.get("verdict", "GO")
        self.reboot = kw.get("reboot", "no")
        self.pw_state = kw.get("pw_state", "set_by_golive")
        self.tgz_sha = kw.get("tgz_sha")
        self.out_dir = kw.get("out_dir", OUT_DIR)
        self.tgz_path = kw.get("tgz_path", TGZ_PATH)
        self.symlink = kw.get("symlink", False)
        self.dir_symlink = kw.get("dir_symlink", False)
        self.dir_type = kw.get("dir_type", "directory")             # stat 看到的報告資料夾：型態／擁有者／權限
        self.dir_uid = kw.get("dir_uid", 0)
        self.dir_mode = kw.get("dir_mode", "700")
        self.tgz_uid = kw.get("tgz_uid", 0)
        self.tgz_size = kw.get("tgz_size", len(TGZ))
        self.tmp_type = kw.get("tmp_type", "directory")             # stat 看到的 /tmp 本身
        self.tmp_uid = kw.get("tmp_uid", 0)
        self.tmp_mode = kw.get("tmp_mode", "1777")
        self.dir_target = kw.get("dir_target")                      # 報告資料夾是連結時指向哪（名稱可以帶換行）
        self.seg_out: dict[int, str] = kw.get("seg_out", {})        # 查報告那串指令：第 n 個的 stdout／結束碼蓋掉
        self.seg_rc: dict[int, int] = kw.get("seg_rc", {})
        self.cp_makes = kw.get("cp_makes", "file")                  # sudo 分支複製出來的是 file／symlink／other
        self.cp_actions: list[str] = []                             # 實際「會被執行」的 chown／chmod
        self.opt:dict[str, bytes] = dict(kw.get("opt", {}))         # /opt 底下現有的套件
        self.tool_copies_to_opt = kw.get("tool_copies_to_opt", True)
        self.opt_snapshot_fail = kw.get("opt_snapshot_fail", False)
        self.opt_rm_fail = kw.get("opt_rm_fail", False)
        self.opt_snapshots = 0
        self.opt_removed: list[str] = []
        self.run_hook = kw.get("run_hook")      # 執行選单時呼叫：可丟例外（斷線）、回 'timeout'／'closed'
        self.put_fail = kw.get("put_fail", ())
        self.dup_key = kw.get("dup_key", False)
        self.wrong_runid = kw.get("wrong_runid", False)
        self.last_result_rc = kw.get("last_result_rc", 0)
        self.unit_state = kw.get("unit_state", "inactive")
        self.stderr_noise = kw.get("stderr_noise", b"")
        self.seen_conf_during_run: bytes | None = None
        self.order: list[str] = []
        self.connects = 0
        self.connect_error = None               # 之後每次連線都丟這個
        self.stage_n = 0
        self.timers: set[str] = set()
        self.run_id = None

    def result_text(self, run_id):
        lines = ["RESULT_SCHEMA=1", "MENU_VER=1.4.8", f"RUN_ID={'other' if self.wrong_runid else run_id}", "MODE=API",
                 "STATUS=done", f"EXIT={self.exit}", f"REBOOT={self.reboot}", "REBOOT_REASON=ok", "BOOT_ID=b-1",
                 f"TGZ_SHA256={self.tgz_sha or hashlib.sha256(TGZ).hexdigest()}", "MAIN_RC=0",
                 f"MAIN_VERDICT={self.verdict}", f"MAIN_ROOT_PW_STATE={self.pw_state}",
                 f"MAIN_OUT_DIR={self.out_dir}", f"MAIN_TGZ={self.tgz_path}", "MAIN_FAIL=2",
                 "MAIN_WARN=3", "MAIN_PASS=40", "MAIN_INFO=1", "MAIN_NA=0", "MAIN_FIXFAIL=0", "MAIN_ENV=PROD",
                 "MAIN_HOST=newhost01", "MAIN_GL_VER=1.6.23"]
        if self.dup_key:
            lines.append("EXIT=0")
        return "\n".join(lines) + "\n"


class FakeSess:
    def __init__(self, host: FakeHost):
        self.h = host
        self.closed = False

    def close(self):
        self.closed = True

    def sftp_put(self, chunks, remote, size=0):
        if self.closed:
            raise EOFError("連線已關")
        data = b"".join(bytes(c) for c in chunks)
        self.h.files[remote] = data
        self.h.order.append(f"sftp:{remote.rsplit('/', 1)[-1]}")
        return hashlib.sha256(data).hexdigest()

    def sftp_get(self, remote, max_bytes):
        # 不在這裡擋符號連結：要由執行器的 realpath 比對擋下（檢核二輪 8：拿掉 realpath 比對，測試要紅）
        return self.h.files[remote][: max_bytes + 1]

    def run(self, command, stdin=None, timeout=60, keep=1 << 20):
        h = self.h
        if self.closed:
            raise ge.Disconnected("連線已關")
        h.cmds.append(command)
        h.stdins.append(stdin or b"")
        if "-c" in command and ("/bin/sh -c" in command):
            lex = shlex.shlex(command, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            toks = list(lex)
            inner = toks[toks.index("-c") + 1]
            assert inner.startswith("exec </dev/null; "), inner          # 檢核 8：以 root 跑的那一行不讀 stdin
            inner = inner[len("exec </dev/null; "):]
        else:
            inner = command
        h.inner.append(inner)
        try:
            return self._do(inner, keep)
        except (ge.Disconnected, EOFError, RuntimeError):
            self.closed = True                                    # 斷線：這條連線之後都不能用
            raise

    def _do(self, c, keep):  # noqa: C901 —— 假主機：一個指令一個分支
        h = self.h
        R = ge.RunResult
        if c == "id -u":
            return R(0, b"0\n", h.stderr_noise)
        if c.startswith("umask 077; mktemp -d /tmp/golive-stage."):
            h.stage_n += 1
            return R(0, f"/tmp/golive-stage.Abc{h.stage_n:07d}\n".encode())
        if c.startswith("echo @@HOST"):
            plat = h.uname + "\n" + ("VMWARE_APPLIANCE\n" if h.vcsa else "") + "OSREL_FILE=/etc/os-release\n" + \
                "".join(f"OSREL_{k}={v}\n" for k, v in h.osrel.items())
            osrel = "".join(f'{k}="{v}"\n' for k, v in h.osrel.items())
            t = (f"@@HOST\n{h.hostname}\n@@ADDR\n" + "".join(f"2: eth0    inet {a}/24 brd 10.99.31.255 scope global eth0\n" for a in h.addrs)
                 + f"@@OSREL\n{osrel}@@PLAT\n{plat}@@BOOT\n{h.boot}\n@@LAST\n{h.last}@@END\n")
            return R(0, t.encode(), h.stderr_noise)
        if c.startswith("test -d /proc/"):
            return R(0, b"GOLIVE_ALIVE\n" if h.pid_alive else b"")
        if c.startswith("[ -L /root/golive ]"):
            assert "systemctl stop 'golive-clean-*.timer'" in c            # 檢核 5：先停掉上一輪留下的計時器
            h.order.append("prep")
            return R(0, b"GOLIVE_PREP_OK\n", h.stderr_noise)
        if c.startswith("install -o root -g root -m "):
            parts = shlex.split(c.split(";")[0])
            mode, src, dst = parts[parts.index("-m") + 1], parts[-2], parts[-1]
            data = h.files.pop(src, None)
            if dst.rsplit("/", 1)[-1] in h.put_fail or data is None:
                return R(1, b"", b"install: No space left on device\n")
            h.files[dst] = data
            h.modes[dst] = mode
            h.order.append(f"put:{dst.rsplit('/', 1)[-1]}")
            # sudo 的警告在 stderr；stdout 只有 sha256sum（檢核 3）
            return R(0, f"{hashlib.sha256(data).hexdigest()}  {dst}\n".encode(), h.stderr_noise + b"sudo: unable to resolve host x\n")
        if c.startswith("systemd-run --unit golive-clean-"):
            h.order.append("timer")
            h.timer_cmd = c
            if h.timer_rc == 0:
                h.timers.add(shlex.split(c)[2])
            return R(h.timer_rc, b"" if h.timer_rc == 0 else b"", b"Running timer\n" if h.timer_rc == 0 else b"Failed\n")
        if c.startswith("systemd-run --unit golive-a-"):
            argv = shlex.split(c.replace(" </dev/null", ""))
            h.run_argv = argv
            h.run_id = argv[argv.index("--run-id") + 1]
            h.seen_conf_during_run = h.files.get(CONF)
            h.seen_files_during_run = dict(h.files)
            h.order.append("run")
            if h.tool_copies_to_opt:                              # v1.6.25：從程式資料夾把套件複製到 /opt（不覆蓋）
                for k in [k for k in h.files if k.startswith("/root/golive/") and k.endswith(".tgz")]:
                    h.opt.setdefault("/opt/" + k.rsplit("/", 1)[-1], h.files[k])
            h.last = h.result_text(h.run_id)
            if h.run_hook:
                r = h.run_hook(h)
                if r == "timeout":
                    return R(-1, b"", timed_out=True)
                if r == "closed":
                    raise ge.Disconnected("通道收掉了但沒有結束碼")
            return R(h.exit, b"GOLIVE_RESULT_FILE=/var/lib/golive/last_result.env\n")
        if c.endswith("--last-result"):
            return R(h.last_result_rc, h.last.encode() if h.last_result_rc == 0 else b"", h.stderr_noise)
        if c.startswith("systemctl show -p ActiveState"):
            return R(0, (h.unit_state + "\n@@R\n" + h.last).encode())
        if c.startswith("realpath -e -- "):
            assert "LC_ALL=C stat -c" in c                       # 檢核二輪 11
            linked = h.dir_symlink or h.dir_target is not None
            real_dir = h.dir_target or ("/data/elsewhere" if linked else h.out_dir)
            real = "/etc/shadow" if h.symlink else h.tgz_path.replace(h.out_dir, real_dir)

            def stat_row(fmt, p):                                # 沒有 -L：符號連結本身回 symbolic link、權限 777
                if p == "/tmp":
                    kind, size, uid, mode = h.tmp_type, 4096, h.tmp_uid, h.tmp_mode
                elif p == h.out_dir:
                    kind, size, uid, mode = h.dir_type, 4096, h.dir_uid, h.dir_mode
                    if linked:
                        kind, mode = "symbolic link", "777"
                else:
                    assert p == h.tgz_path, p
                    kind, size, uid, mode = "regular file", h.tgz_size, h.tgz_uid, "600"
                    if h.symlink:
                        kind, mode = "symbolic link", "777"
                return fmt.replace("%F", kind).replace("%s", str(size)).replace("%u", str(uid)).replace("%a", mode) + "\n"

            # 照 shell 的規矩一個一個跑：; 一律往下、&& 前面失敗就不跑；整串結束碼是最後跑的那個
            parts = re.split(r"\s*(&&|;)\s+", c)
            status, out = 0, ""
            for n, (op, seg) in enumerate(zip([";", *parts[1::2]], parts[0::2])):
                if op == "&&" and status:
                    continue
                argv = shlex.split(seg)
                if argv[0] == "realpath":
                    text = (real_dir if argv[-1] == h.out_dir else real) + "\n"
                else:
                    assert argv[:3] == ["LC_ALL=C", "stat", "-c"] and argv[4] == "--", argv
                    text = "".join(stat_row(argv[3], p) for p in argv[5:])
                out += h.seg_out.get(n, text)
                status = h.seg_rc.get(n, 0)
            return R(status, out.encode())
        if c.startswith("cp -P -T --remove-destination -- "):
            for seg in c.split(" && "):
                argv = shlex.split(seg)
                ok = True
                if argv[0] == "cp":
                    h.files[argv[-1]] = h.files[argv[-2]]
                elif argv[:2] == ["[", "-f"]:
                    ok = h.cp_makes in ("file", "symlink")       # -f 會跟著連結走
                elif argv[:3] == ["[", "!", "-L"]:
                    ok = h.cp_makes != "symlink"
                else:
                    assert argv[0] in ("chown", "chmod"), c
                    h.cp_actions.append(seg)
                if not ok:
                    return R(1, b"")
            return R(0, b"")
        if c.startswith("for f in /opt/"):
            h.opt_snapshots += 1
            if h.opt_snapshot_fail:
                return R(1, b"", b"permission denied\n")
            body = "".join(f"{hashlib.sha256(v).hexdigest()}  {p}\n" for p, v in sorted(h.opt.items()))
            return R(0, (body + "GOLIVE_OPT_OK\n").encode())
        if "GOLIVE_OPT_CLEAN" in c:
            for p in shlex.split(c.split(";")[0])[3:]:
                if not h.opt_rm_fail:
                    h.opt.pop(p, None)
            h.opt_removed = shlex.split(c.split(";")[0])[3:]
            return R(0 if not h.opt_rm_fail else 9, b"" if h.opt_rm_fail else b"GOLIVE_OPT_CLEAN\n")
        if c.startswith("rm -rf -- ") or c.startswith("rm -f -- "):
            first = c.split(";")[0]
            paths = shlex.split(first)[2:]
            for p in paths:
                for f in [k for k in h.files if k == p or k.startswith(p.rstrip("/") + "/")]:
                    h.files.pop(f)
            if "GOLIVE_CLEAN_OK" in c:
                h.order.append("clean")
                h.clean_cmd = c
                for t in list(h.timers):
                    if f"systemctl stop {t}.timer" in c:
                        h.timers.discard(t)
                return R(0, b"GOLIVE_CLEAN_OK\n")
            return R(0, b"")
        raise AssertionError(f"假主機不認得這行：{c}")


@pytest.fixture(scope="module")
def _template_db(tmp_path_factory):
    p = tmp_path_factory.mktemp("tpl") / "t.db"
    db.init_db(p)                                   # 建庫很慢：整個檔案只建一次，每個測試複製一份
    return p


@pytest.fixture()
def kit(tmp_path, monkeypatch, _template_db):
    import shutil
    p = tmp_path / "t.db"
    shutil.copyfile(_template_db, p)
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    monkeypatch.setattr(gt, "KEY_PATH", str(tmp_path / "cred.key"))
    monkeypatch.setattr(ge, "_SLEEP", lambda s: None)
    monkeypatch.setattr(ge, "_PORT_OPEN", lambda *a: True)
    monkeypatch.setattr(gr, "report_root", lambda: tmp_path / "golive_reports")
    c = db.get_connection(p)
    files = (("menu", MENU_NAME, b"#!/bin/bash\nmenu\n"), ("main", MAIN_NAME, b"#!/bin/bash\nmain\n"),
             ("conf_prod", "prod.conf", CONF_PROD), ("conf_test", "uat.conf", CONF_TEST),
             ("edr", "edr_install.sh", b"#!/bin/sh\nedr\n"),
             ("av_el8", AV8, RPM8), ("av_el9", AV9, RPM9),
             ("vgcreate", "LINUX_init_vgcreate_v1.2.sh", b"#!/bin/bash\nvg\n"),
             ("fcb_prod", "fcb_v2.tgz", FCB_P), ("satellite_prod", "register_satellite_prod.tgz", SAT_P),
             ("satellite_test", "register_satellite_uat.tgz", SAT_T))
    # 測試用的腳本也要「在發布方規格表上」才准啟用（檢核三輪 1）：表隨 WEBIT 版本發布，這裡模擬表上有這幾版
    monkeypatch.setattr(gt, "PUBLISHED_SHA256", {n: hashlib.sha256(d).hexdigest() for k, n, d in files
                                                 if gt.KINDS[k].get("published")})
    for kind, name, data in files:
        f = gt.upload(c, kind, name, io.BytesIO(data), "boss", NOW)
        kw = {"sha256": hashlib.sha256(data).hexdigest()} if gt.KINDS[kind]["need_sha"] else {"confirm": True, "base_id": 0}
        gt.activate(c, f["id"], "boss2", now=NOW, **kw)

    class K:
        conn = c
        snap = gt.snapshot(c)
        cfg = {"supported_os": SUPPORTED, "reboot_wait_min": 15}
    yield K
    c.close()


def _job(**kw):
    j = {"id": 7, "mode": "a", "ip": IP, "hostname": "newhost01", "env_group": "正式", "ticket": "CHG-1", "note": None,
         "login_account": "root", "options": {"hostname": "newhost01", "edr": False, "reboot": False, "become": None}}
    opts = kw.pop("options", {})
    j.update(kw)
    j["options"].update(opts)
    return j


def _connector(host):
    def connect(h, u, p, t):
        host.connects += 1
        if host.connect_error is not None:
            raise host.connect_error
        return FakeSess(host)
    return connect


def _run(kit, host, monkeypatch, job=None, pw=LOGIN_PW, port=None):
    monkeypatch.setattr(ge, "_CONNECT", _connector(host))
    if port is not None:
        monkeypatch.setattr(ge, "_PORT_OPEN", port)
    phases = []
    secrets = {"password": pw}
    res = ge.real_executor(job or _job(), secrets, phases.append, toolkit=kit.snap, cfg=kit.cfg)
    return res, phases, secrets


def _no_secret(obj):
    blob = json.dumps(obj, ensure_ascii=False, default=lambda b: b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b))
    for s in (LOGIN_PW, PROD_PW, TEST_PW):
        assert s not in blob, f"{s} 出現在 {blob[:300]}"


class AuthenticationException(Exception):
    pass


# ================================================================== 純判斷
def test_結果檔_同KEY兩次是壞檔():
    with pytest.raises(ge.Fail):
        ge.parse_result("A=1\nA=2\n")


@pytest.mark.parametrize("verdict,exit_,want", [("GO", 0, "pass"), ("CHECK", 0, "check"), ("NOGO", 0, "fail"),
                                                ("GO", 10, "autofix_failed"), ("", 0, "unknown"), ("NOGO", 13, "fail"),
                                                ("GO", 11, "gated"), ("NOGO", 10, "fail"), ("NOGO", 11, "fail")])
def test_結束碼與裁定對照(verdict, exit_, want):
    r = ge.map_result({"RUN_ID": "r1", "STATUS": "done", "EXIT": str(exit_), "MAIN_VERDICT": verdict,
                       "MAIN_ROOT_PW_STATE": "changed_since" if exit_ == 11 else "set_by_golive"}, "r1")
    assert r["ok"] is True and r["verdict"] == want
    if exit_ == 11:
        assert r["root_pw_state"] == "changed_since"
    if exit_ == 13:
        assert r["summary"]["manual_reboot"] is True and "手動重開" in r["summary"]["warnings"][0]


@pytest.mark.parametrize("fields,kind", [({"RUN_ID": "r1", "STATUS": "done", "EXIT": "12"}, "busy"),
                                         ({"RUN_ID": "r1", "STATUS": "done", "EXIT": "20"}, "tool"),
                                         ({"RUN_ID": "r1", "STATUS": "done", "EXIT": "2"}, "tool"),
                                         ({"RUN_ID": "zz", "STATUS": "done", "EXIT": "0"}, "tool"),
                                         ({"RUN_ID": "r1", "STATUS": "running", "EXIT": "0"}, "tool"),
                                         ({}, "tool")])
def test_結果檔不對或工具異常_當失敗(fields, kind):
    with pytest.raises(ge.Fail) as e:
        ge.map_result(fields, "r1")
    assert e.value.kind == kind


def test_組命令列_參數照規格_沒有密碼():
    c = ge.build_command(MENU_NAME, _job(options={"edr": False, "reboot": False}), "wr000007-abcd")
    argv = shlex.split(c.replace(" </dev/null", ""))
    assert c.endswith(" </dev/null")
    assert argv[:7] == ["systemd-run", "--unit", "golive-a-wr000007-abcd", "--collect", "--wait", "--pipe", "--"]
    assert argv[7:10] == ["bash", f"/root/golive/{MENU_NAME}", "--api"]
    assert ["-t", "CHG-1"] == argv[10:12] and "--no-edr" in argv and "--no-reboot" in argv
    assert argv[-2:] == ["--run-id", "wr000007-abcd"]
    c2 = ge.build_command(MENU_NAME, _job(ticket=None, note="新範本 試跑 (第2次)", options={"edr": True, "reboot": True}), "r")
    a2 = shlex.split(c2.replace(" </dev/null", ""))
    assert a2[a2.index("-m") + 1] == "新範本 試跑 (第2次)" and "--no-edr" not in a2 and "--no-reboot" not in a2
    for bad in (dict(ticket="CHG 1;id"), dict(options={"hostname": "Bad_Host"})):
        with pytest.raises(ge.Fail):
            ge.build_command(MENU_NAME, _job(**bad), "r")


@pytest.mark.parametrize("note", ["--no-reboot", "-t X", "a; rm -rf /", "a$(id)", "a`id`", "x", "a'b", 'a"b', "a|b", "a\\b"])
def test_備註白名單_不可帶選項或指令字元(note):
    """檢核 13：-m 的備註不可 - 開頭、不可有指令字元。"""
    with pytest.raises(ge.Fail) as e:
        ge.build_command(MENU_NAME, _job(ticket=None, note=note), "r")
    assert e.value.kind == "args"


def test_sudo包裝_密碼走stdin_root那行不讀stdin():
    c = ge.root_command("id -u", False)
    assert "sudo -S -p ''" in c and "read -r _pw" in c and LOGIN_PW not in c and "exec </dev/null; id -u" in c
    assert ge.root_command("id -u", True) == "/bin/sh -c 'exec </dev/null; id -u'"


def test_網卡位址只認inet欄與hostname_I():
    t = ("2: eth0    inet 10.99.31.11/24 brd 10.99.31.255 scope global eth0\n"
         "2: eth0    inet6 fe80::1/64 scope link\n10.99.40.5 10.99.41.6\n")
    got = ge._addrs(t)
    assert {"10.99.31.11", "fe80::1", "10.99.40.5", "10.99.41.6"} <= got and "10.99.31.255" not in got


def _ident(**kw):
    return FakeSess(FakeHost(**kw))._do("echo @@HOST", 0).text


def test_身分核對():
    base = dict(ip=IP, hostnames=["newhost01", "newhost01"], supported=SUPPORTED)
    assert ge.check_identity(_ident(), **base)["os"] == "rhel 9"
    assert ge.check_identity(_ident(hostname="newhost01.corp.example"), **base)
    for kw, word in ((dict(addrs=["10.99.31.12"]), "網卡"), (dict(hostname="prod-db-07"), "主機名"),
                     (dict(hostname=""), "讀不到這台的主機名"),                                       # 檢核 15
                     (dict(osrel={"ID": "rhel", "VERSION_ID": "7.9"}), "作業系統"), (dict(uname="VMkernel"), "VMware"),
                     (dict(vcsa=True), "VMware"), (dict(osrel={"ID": "ubuntu", "VERSION_ID": "20.04"}), "允許的發行版"),
                     (dict(osrel={"ID": "almalinux", "ID_LIKE": "rhel centos", "VERSION_ID": "9.4"}), "允許的發行版")):  # 檢核 15
        with pytest.raises(ge.Fail) as e:
            ge.check_identity(_ident(**kw), **base)
        assert e.value.kind == "identity" and word in e.value.message, (kw, e.value.message)


def test_遮罩長的先遮():
    """檢核 14：短的秘密是長秘密的一部分時，不可以留下長秘密的尾巴。"""
    assert ge._mask("x Secret-Long-123 y", ["Secret", "Secret-Long-123"]) == "x ＊＊＊ y"
    assert gr._mask("x Secret-Long-123 y", ["Secret", "Secret-Long-123"]) == "x ＊＊＊ y"


def test_sha256sum只吃stdout格式嚴格():
    """檢核 3：sudo 的警告字樣不會被當成檢查碼。"""
    h = "a" * 64
    assert ge._sha_line(f"sudo: unable to resolve host x\n{h}  /root/golive/x\n") == h
    assert ge._sha_line("sudo: unable to resolve host x\n") is None
    assert ge._sha_line(f"{h[:-1]}  /x\n") is None


# ================================================================== 傳輸層（假 paramiko 通道）
class _Chan:
    def __init__(self, out=b"", err=b"", rc=0, closes_without_status=False):
        self._out, self._err, self.rc = bytearray(out), bytearray(err), rc
        self.closed = False
        self.no_status = closes_without_status
        self.sent = b""

    def exec_command(self, c):
        self.cmd = c

    def sendall(self, b):
        self.sent += b

    def shutdown_write(self):
        pass

    def recv_ready(self):
        return bool(self._out)

    def recv_stderr_ready(self):
        return bool(self._err)

    def recv(self, n):
        b = bytes(self._out[:n])
        del self._out[:n]
        return b

    def recv_stderr(self, n):
        b = bytes(self._err[:n])
        del self._err[:n]
        return b

    def exit_status_ready(self):
        if self.no_status and not self._out:
            self.closed = True
            return False
        return not self._out and not self._err

    def recv_exit_status(self):
        return self.rc

    def close(self):
        self.closed = True


class _Client:
    def __init__(self, chan):
        self.chan = chan

    def get_transport(self):
        outer = self

        class T:
            def is_active(self):
                return True

            def open_session(self, timeout=None):
                return outer.chan

            def set_keepalive(self, n):
                pass
        return T()

    def close(self):
        pass


def test_輸出超過上限_照樣讀到底_只留頭尾(monkeypatch):
    """檢核 1：不中途關通道。"""
    monkeypatch.setattr(ge, "_SLEEP", lambda s: None)
    ch = _Chan(out=b"A" * 100_000 + b"B" * 500_000 + b"END", rc=0)
    r = ge._ParamikoSession(_Client(ch)).run("x", keep=1000)
    assert r.rc == 0 and r.truncated and r.out.startswith(b"A" * 500) and r.out.endswith(b"END") and not ch._out


def test_通道沒結束碼就收掉_當斷線(monkeypatch):
    """檢核 2。"""
    monkeypatch.setattr(ge, "_SLEEP", lambda s: None)
    with pytest.raises(ge.Disconnected):
        ge._ParamikoSession(_Client(_Chan(out=b"partial", closes_without_status=True))).run("x")


def test_stdout與stderr分開(monkeypatch):
    """檢核 3。"""
    monkeypatch.setattr(ge, "_SLEEP", lambda s: None)
    r = ge._ParamikoSession(_Client(_Chan(out=b"0\n", err=b"sudo: unable to resolve host x\n"))).run("x")
    assert r.text == "0\n" and "unable" in r.etext


# ================================================================== 整段流程（假主機）
def test_正常流程_放檔順序_設定檔用完即刪_報告核對後存(kit, monkeypatch):
    h = FakeHost(stderr_noise=b"sudo: unable to resolve host newhost01\n")
    res, phases, secrets = _run(kit, h, monkeypatch, job=_job(options={"edr": True}))
    assert res["ok"] is True and res["verdict"] == "pass" and res["cleaned"] is True, res
    # 檢核 5：大檔（EDR）先放、放設定檔前一刻才排計時器；清完停掉計時器
    o = h.order
    first_sftp = min(i for i, x in enumerate(o) if x.startswith("sftp:"))
    assert o.index("timer") < first_sftp                               # 檢核三輪 2：任何檔案上傳之前就排好
    assert o.index("put:edr_install.sh") < o.index("put:golive_site.conf") < o.index("run") < o.index("clean")
    assert G_EDR not in h.files                                        # EDR 是 attach_tmp：跑完就刪
    assert h.timers == set() and f"golive-clean-{h.run_id}" in h.clean_cmd
    assert h.modes[f"/root/golive/{MENU_NAME}"] == "700" and h.modes[CONF] == "600"
    assert h.seen_conf_during_run == CONF_PROD                  # 正式機用正式那份
    assert CONF not in h.files and not [k for k in h.files if k.startswith("/tmp/golive-stage.")]   # 用完即刪、暫存也刪
    assert "/root/golive/.part-*" in h.clean_cmd                 # 檢核 4
    assert res["reports"]["report_host.tar.gz"] == TGZ and "last_result.env" in res["reports"]
    assert res["summary"]["counts"]["fail"] == 2 and res["summary"]["toolkit"]["conf"] == "正式"
    assert res["summary"]["warnings"] == []
    assert res["tool_sha256"] == kit.snap["menu"]["sha256"]
    assert all(v is None for v in secrets.values())             # 密碼用完清掉
    for c in h.cmds:
        assert LOGIN_PW not in c and PROD_PW not in c
    _no_secret(res)


def test_測試環境用測試設定檔_判不出用正式(kit, monkeypatch):
    h = FakeHost()
    _run(kit, h, monkeypatch, job=_job(env_group="測試"))
    assert h.seen_conf_during_run == CONF_TEST
    h2 = FakeHost()
    _run(kit, h2, monkeypatch, job=_job(env_group=""))
    assert h2.seen_conf_during_run == CONF_PROD


def test_sudo帳號_密碼只在sudo那行stdin_檔案走SFTP(kit, monkeypatch):
    """檢核 8：密碼不跟檔案內容共用 stdin；檔案經私有暫存目錄 install 到位。"""
    h = FakeHost()
    res, _, _ = _run(kit, h, monkeypatch, job=_job(login_account="sysop", options={"become": "sudo"}))
    assert res["ok"] is True, res
    for c, s in zip(h.cmds, h.stdins):
        if "sudo" in c:
            assert s == (LOGIN_PW + "\n").encode()
        else:
            assert s == b""                                      # 以登入帳號跑的（mktemp）不送密碼
        assert LOGIN_PW not in c
    assert any(c.startswith("cp -P ") for c in h.inner)          # 報告：root 先複製到私有暫存目錄再 SFTP 拿
    assert h.files.get(f"/root/golive/{MENU_NAME}") == b"#!/bin/bash\nmenu\n"
    assert all(LOGIN_PW.encode() not in v for v in h.files.values())


def test_不支援su_只檢查尚未接上_都不連線(kit, monkeypatch):
    h = FakeHost()
    res, _, _ = _run(kit, h, monkeypatch, job=_job(login_account="sysop", options={"become": "su"}))
    assert res["ok"] is False and res["error_kind"] == "args" and h.connects == 0
    res, _, _ = _run(kit, h, monkeypatch, job=_job(mode="check"))
    assert res["error_kind"] == "not_ready" and "只檢查尚未接上" in res["error"] and h.connects == 0


def test_工具包檢查碼不符_不連線(kit, monkeypatch):
    Path(kit.snap["main"]["path"]).write_bytes(b"#!/bin/bash\nevil\n")
    h = FakeHost()
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["error_kind"] == "toolkit" and h.connects == 0


@pytest.mark.parametrize("kw", [dict(addrs=["10.99.31.99"]), dict(hostname="other-prod-01"), dict(uname="VMkernel"),
                                dict(osrel={"ID": "rhel", "VERSION_ID": "7"}), dict(hostname="")])
def test_身分不符_什麼都不放(kit, monkeypatch, kw):
    h = FakeHost(**kw)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and res["error_kind"] == "identity"
    assert set(h.files) == {TGZ_PATH} and "prep" not in h.order


def test_這台已有A在跑_不放檔(kit, monkeypatch):
    h = FakeHost(last="RUN_ID=x\nSTATUS=running\nPID=4242\nBOOT_ID=b-1\n", pid_alive=True)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["error_kind"] == "busy" and set(h.files) == {TGZ_PATH}
    h2 = FakeHost(last="RUN_ID=x\nSTATUS=running\nPID=4242\nBOOT_ID=b-0\n", pid_alive=True)   # 開機過了：舊的不算忙
    assert _run(kit, h2, monkeypatch)[0]["ok"] is True


def test_計時器排不起來_不放設定檔(kit, monkeypatch):
    h = FakeHost(timer_rc=1)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and "計時器" in res["error"]
    assert CONF not in h.files and "put:golive_site.conf" not in h.order and "sftp:f99" not in h.order


def test_放檔中途失敗_設定檔暫存都清(kit, monkeypatch):
    """檢核 4：任何一步失敗，私有暫存目錄與設定檔都要清。"""
    h = FakeHost(put_fail=("golive_site.conf",))
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and res["cleaned"] is True
    assert CONF not in h.files and not [k for k in h.files if k.startswith("/tmp/golive-stage.")]
    assert "clean" in h.order and "/tmp/golive-stage." in h.clean_cmd
    _no_secret(res)


def test_執行逾時_設定檔照樣刪_訊息照實(kit, monkeypatch):
    h = FakeHost(run_hook=lambda h: "timeout")
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["error_kind"] == "timeout" and res["cleaned"] is True and "已刪掉設定檔" in res["error"]
    assert CONF not in h.files


@pytest.mark.parametrize("how", ["raise", "closed"])
def test_執行中斷線_重連看這輪_設定檔照樣刪(kit, monkeypatch, how):
    """檢核 2、6：通道沒結束碼也算斷線；重連後確認是這一輪的 done 才往下。"""
    def hook(h):
        if how == "raise":
            raise EOFError("connection reset")
        return "closed"
    h = FakeHost(run_hook=hook)
    res, phases, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and res["cleaned"] is True and h.connects >= 2, res
    assert CONF not in h.files and any("重新連線" in p for p in phases)


def test_斷線後看到舊輪結果_單元還在跑就繼續等(kit, monkeypatch):
    """檢核 6：結果檔是舊輪的 done（RUN_ID 不同）、這輪的單元還 active → 不可以提早刪設定檔。"""
    calls = {"n": 0}

    def hook(h):
        h.last = "RUN_ID=old\nSTATUS=done\nEXIT=0\n"
        h.unit_state = "active"
        return "closed"
    h = FakeHost(run_hook=hook)
    orig = FakeSess._do

    def do(self, c, keep):
        if c.startswith("systemctl show -p ActiveState"):
            calls["n"] += 1
            if calls["n"] == 3:                                   # 第三次看：這輪跑完了
                self.h.unit_state = "inactive"
                self.h.last = self.h.result_text(self.h.run_id)
            if calls["n"] < 3:
                assert CONF in self.h.files                       # 還在跑的時候設定檔沒被刪
        return orig(self, c, keep)
    monkeypatch.setattr(FakeSess, "_do", do)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and calls["n"] == 3 and res["cleaned"] is True


def test_斷線後重新登入被拒_不再試(kit, monkeypatch):
    """檢核 6：認證被拒只試一次就停（免得鎖帳號），標 login；設定檔沒清掉要照實寫。"""
    def hook(h):
        h.connect_error = AuthenticationException("Authentication failed.")
        return "closed"
    h = FakeHost(run_hook=hook)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and res["error_kind"] == "login" and res["cleaned"] is False
    assert h.connects == 2                                        # 第一次登入＋斷線後一次，之後不再登入
    assert "請手動刪 /root/golive/golive_site.conf" in res["error"]
    _no_secret(res)


def test_斷線後一直連不上_有上限(kit, monkeypatch):
    def hook(h):
        h.connect_error = ConnectionRefusedError("refused")
        return "closed"
    monkeypatch.setattr(ge, "RECONNECT_LOGIN_MAX", 4)
    h = FakeHost(run_hook=hook)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and res["error_kind"] == "connect" and res["cleaned"] is False
    assert h.connects == 1 + 4 + 1                                # 第一次＋重連上限＋清檔再試一次
    assert any("設定檔可能還在主機上" in w for w in res["summary"]["warnings"])


def test_執行器丟例外_設定檔照樣刪(kit, monkeypatch):
    def boom(h):
        raise RuntimeError(f"weird {PROD_PW} {LOGIN_PW}")
    h = FakeHost(run_hook=boom)
    monkeypatch.setattr(ge, "_wait_after_disconnect", lambda *a: (_ for _ in ()).throw(RuntimeError(f"x {LOGIN_PW} {PROD_PW}")))
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and res["cleaned"] is True and CONF not in h.files
    _no_secret(res)


def test_結果檔RUN_ID不對或壞檔或讀不到_失敗(kit, monkeypatch):
    for kw in (dict(wrong_runid=True), dict(dup_key=True), dict(last_result_rc=3)):     # 檢核 15：--last-result 看結束碼
        h = FakeHost(**kw)
        res, _, _ = _run(kit, h, monkeypatch)
        assert res["ok"] is False and res["error_kind"] == "tool" and res["cleaned"] is True, kw


def test_結束碼12不重試_10是自動設定失敗_11是gated(kit, monkeypatch):
    h = FakeHost(exit=12)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["error_kind"] == "busy" and h.order.count("run") == 1
    assert _run(kit, FakeHost(exit=10), monkeypatch)[0]["verdict"] == "autofix_failed"
    r11 = _run(kit, FakeHost(exit=11, pw_state="changed_since"), monkeypatch)[0]
    assert r11["verdict"] == "gated" and r11["root_pw_state"] == "changed_since"      # 檢核 9
    r13 = _run(kit, FakeHost(exit=13), monkeypatch)[0]
    assert any("手動重開" in w for w in r13["summary"]["warnings"])


@pytest.mark.parametrize("kw,word", [(dict(tgz_sha="0" * 64), "檢查碼"), (dict(symlink=True), "符號連結"),
                                     (dict(out_dir="/etc"), "預期位置"), (dict(dir_symlink=True), "符號連結"),
                                     (dict(tgz_path="/root/golive/other/x.tar.gz"), "報告資料夾裡")])
def test_報告不對_不存_列警告(kit, monkeypatch, kw, word):
    """檢核 3、7、9。"""
    h = FakeHost(**kw)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and "report_host.tar.gz" not in res["reports"] and "x.tar.gz" not in res["reports"]
    assert word in res["summary"]["report_note"] and res["summary"]["warnings"], res["summary"]


# ------------------------------------------------------------------ 報告資料夾在 /tmp（U190：工具端 12-29 回覆，未在真機驗）
TMP_OUT = "/tmp/golive_host01_20261229_101500_ab12"


def _report_host(out_dir, **kw):
    path = f"{out_dir}/report_host.tar.gz"
    h = FakeHost(out_dir=out_dir, tgz_path=path, **kw)
    h.files[path] = TGZ
    return h


def _sudo_job(sudo):
    return _job(login_account="sysop", options={"become": "sudo"}) if sudo else _job()


@pytest.mark.parametrize("sudo", [False, True])
@pytest.mark.parametrize("out_dir", [TMP_OUT, "/tmp/golive_host-01.example_a_20261229_000000_Zz09"])
def test_報告在tmp固定格式_root擁有700_收得到(kit, monkeypatch, out_dir, sudo):
    h = _report_host(out_dir)
    res, _, _ = _run(kit, h, monkeypatch, job=_sudo_job(sudo))
    assert res["ok"] is True and "report_note" not in res["summary"] and res["summary"]["warnings"] == [], res["summary"]
    assert res["reports"]["report_host.tar.gz"] == TGZ
    assert hashlib.sha256(res["reports"]["report_host.tar.gz"]).hexdigest() == hashlib.sha256(TGZ).hexdigest()
    checks = [c for c in h.inner if c.startswith("realpath -e -- ")]
    assert len(checks) == 1 and checks[0].count("stat -c") == 1          # 同一次指令看完，不多開連線
    _no_secret(res)


@pytest.mark.parametrize("out_dir", [
    "/tmp/golive_x",                                      # 缺段
    "/tmp/golive__20261229_101500_ab12",                  # 主機段是空的
    "/tmp/golive_20261229_101500_ab12",                   # 沒有主機段
    "/tmp/other_host01_20261229_101500_ab12",
    f"{TMP_OUT}/sub",                                     # 更深一層
    "/tmp/golive_../..",
    f"{TMP_OUT}x",                                        # 4 碼段變 5 碼
    f"{TMP_OUT}.bak",                                     # 結尾多字元
    f"{TMP_OUT}_",
    "/tmp/golive_host01_2026122_101500_ab12",             # 日期段 7 碼
    "/tmp/golive_host01_202612290_101500_ab12",           # 日期段 9 碼
    "/tmp/golive_host01_20261229_10150_ab12",             # 時間段 5 碼
    "/tmp/golive_host01_20261229_101500_ab1",             # 3 碼
    "/tmp/golive_host 01_20261229_101500_ab12",
    "/tmp/golive_host;id_20261229_101500_ab12",
    "/tmp/golive_$(id)_20261229_101500_ab12",
    "/tmp",
    "/tmp/evil",
    f"/tmp/evil/{TMP_OUT.rsplit('/', 1)[-1]}",
    f"/tmp/evil/../{TMP_OUT.rsplit('/', 1)[-1]}",
    f"/var{TMP_OUT}",
    "/tmp/golive_a/b_20261229_101500_ab12",               # 主機段含 /（其實是更深一層）
])
def test_tmp底下格式不符_一律不收_也不上主機查(kit, monkeypatch, out_dir):
    h = _report_host(out_dir)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and "report_host.tar.gz" not in res["reports"], out_dir
    assert "預期位置" in res["summary"]["report_note"], res["summary"]
    assert not [c for c in h.inner if c.startswith(("realpath ", "cp -P "))]


@pytest.mark.parametrize("sudo", [False, True])
@pytest.mark.parametrize("kw,note", [
    (dict(dir_symlink=True), "報告資料夾是符號連結，沒有收"),
    (dict(symlink=True), "報告整包是符號連結，沒有收"),
    (dict(dir_type="regular file"), "報告資料夾不是目錄，沒有收"),
    (dict(dir_uid=1000), "報告資料夾的擁有者不是 root，沒有收"),
    (dict(dir_mode="755"), "報告資料夾的權限不是 700，沒有收"),
    (dict(dir_mode="770"), "報告資料夾的權限不是 700，沒有收"),
    (dict(dir_mode="1700"), "報告資料夾的權限不是 700，沒有收"),
    (dict(tgz_uid=1000), "報告整包的擁有者不是 root，沒有收"),
])
def test_tmp格式對但擁有者權限或連結不對_不收_原因分得出來(kit, monkeypatch, kw, note, sudo):
    h = _report_host(TMP_OUT, **kw)
    res, _, _ = _run(kit, h, monkeypatch, job=_sudo_job(sudo))
    assert res["ok"] is True and "report_host.tar.gz" not in res["reports"]
    assert res["summary"]["report_note"] == note and note in res["summary"]["warnings"], res["summary"]
    assert not [c for c in h.inner if c.startswith("cp -P ")]


@pytest.mark.parametrize("out_dir", [OUT_DIR, "/var/lib/golive/out"])
def test_原本兩個根目錄_行為不變_不加擁有者與權限檢查(kit, monkeypatch, out_dir):
    h = _report_host(out_dir, dir_uid=1000, dir_mode="755", tgz_uid=1000)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["reports"]["report_host.tar.gz"] == TGZ and "report_note" not in res["summary"]
    checks = [c for c in h.inner if c.startswith("realpath -e -- ")]
    assert checks == [f"realpath -e -- {out_dir}; realpath -e -- {out_dir}/report_host.tar.gz; "
                      f"LC_ALL=C stat -c '%F|%s' -- {out_dir}/report_host.tar.gz"]


@pytest.mark.parametrize("sudo", [False, True])
def test_原本根目錄_查詢結束碼非0_輸出看起來對也不收(kit, monkeypatch, sudo):
    """U190 ⑧：舊路徑用 ; 串，整串結束碼是最後那個 stat 的。"""
    h = _report_host(OUT_DIR, seg_rc={2: 1})
    res, _, _ = _run(kit, h, monkeypatch, job=_sudo_job(sudo))
    assert res["ok"] is True and "report_host.tar.gz" not in res["reports"], res
    assert res["summary"]["report_note"] == "主機上找不到報告整包", res["summary"]
    assert not [c for c in h.inner if c.startswith("cp -P ")]


@pytest.mark.parametrize("tmp_mode", ["3777", "3770", "7777"])
def test_tmp有setgid_資料夾繼承成2700_收得到(kit, monkeypatch, tmp_mode):
    """U190 ⑦：/tmp 帶 setgid 時，底下新建的資料夾繼承 setgid，chmod 700 也清不掉，stat 看到 2700。"""
    h = _report_host(TMP_OUT, tmp_mode=tmp_mode, dir_mode="2700")
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["reports"].get("report_host.tar.gz") == TGZ and "report_note" not in res["summary"], res["summary"]


@pytest.mark.parametrize("tmp_mode,dir_mode", [("1777", "2700"), ("5777", "2700"), ("3777", "2750"), ("3777", "2770"),
                                               ("3777", "3700"), ("3777", "6700")])
def test_2700只在tmp帶setgid時放行(kit, monkeypatch, tmp_mode, dir_mode):
    _not_collected(kit, monkeypatch, _report_host(TMP_OUT, tmp_mode=tmp_mode, dir_mode=dir_mode),
                   "報告資料夾的權限不是 700，沒有收")


BAD_FORMAT = "主機回的報告資訊不是預期的格式，沒有收"
TMP_TGZ = f"{TMP_OUT}/report_host.tar.gz"
STAT_FILE = f"regular file|{len(TGZ)}|0|600\n"
STAT_DIR, STAT_TMP = "directory|4096|0|700\n", "directory|4096|0|1777\n"


def _not_collected(kit, monkeypatch, h, note, job=None):
    res, _, _ = _run(kit, h, monkeypatch, job=job)
    assert res["ok"] is True and "report_host.tar.gz" not in res["reports"], res
    assert res["summary"]["report_note"] == note and note in res["summary"]["warnings"], res["summary"]
    assert not [c for c in h.inner if c.startswith("cp -P ")]


@pytest.mark.parametrize("sudo", [False, True])
@pytest.mark.parametrize("forged", [
    [f"regular file|{len(TGZ)}", "directory|4096"],                       # 舊欄位數
    [f"regular file|{len(TGZ)}|0|600", "directory|4096|0|700"],           # 4 行
    [f"regular file|{len(TGZ)}|0|600", "directory|4096|0|700", "directory|4096|0|1777"],   # 5 行：跟正常輸出一樣多
])
def test_資料夾連結指向帶換行的名稱_偽造出全對的輸出_不收(kit, monkeypatch, forged, sudo):
    """審查 F1：realpath 原樣印出換行，前幾行看起來全對、真正的輸出排在後面。"""
    target = "\n".join([TMP_OUT, TMP_TGZ, *forged])
    h = _report_host(TMP_OUT, dir_target=target, dir_uid=1000, dir_mode="755", tgz_uid=1000)
    _not_collected(kit, monkeypatch, h, BAD_FORMAT, job=_sudo_job(sudo))


@pytest.mark.parametrize("seg_out", [
    {2: STAT_FILE + STAT_DIR},                                            # 少一行
    {2: STAT_FILE + STAT_DIR + STAT_TMP + "x\n"},                         # 多一行
    {2: STAT_FILE + STAT_DIR + STAT_TMP + "\n"},                          # 多一個空行
    {2: STAT_FILE + STAT_DIR + STAT_TMP + "x"},                           # 多一行且沒有結尾換行（行數剛好 6 段）
    {0: f"motd\n{TMP_OUT}\n"},                                            # 開頭混進雜訊
    {0: f"\n{TMP_OUT}\n"},                                                # 開頭多一個空行
    {2: STAT_FILE + STAT_DIR + STAT_TMP.rstrip("\n")},                    # 最後一行沒收尾（被截掉）
    {2: f"regular file|{len(TGZ)}|0\n" + STAT_DIR + STAT_TMP},            # 欄位少
    {2: f"regular file|{len(TGZ)}|0|600|x\n" + STAT_DIR + STAT_TMP},      # 欄位多
    {2: STAT_FILE + "directory|4096|0|700|x\n" + STAT_TMP},
    {2: STAT_FILE + STAT_DIR + "directory|4096|0\n"},
])
def test_tmp查詢輸出行數或欄位數不對_不收(kit, monkeypatch, seg_out):
    _not_collected(kit, monkeypatch, _report_host(TMP_OUT, seg_out=seg_out), BAD_FORMAT)


@pytest.mark.parametrize("n", [0, 1, 2])
def test_tmp查詢任一指令失敗_輸出看起來對也不收(kit, monkeypatch, n):
    _not_collected(kit, monkeypatch, _report_host(TMP_OUT, seg_rc={n: 1}), "主機上找不到報告整包")


@pytest.mark.parametrize("kw,note", [
    (dict(dir_uid=""), "報告資料夾的擁有者不是 root，沒有收"),
    (dict(dir_uid="00"), "報告資料夾的擁有者不是 root，沒有收"),
    (dict(tgz_uid=""), "報告整包的擁有者不是 root，沒有收"),
    (dict(tgz_uid="00"), "報告整包的擁有者不是 root，沒有收"),
    (dict(dir_mode="0700"), "報告資料夾的權限不是 700，沒有收"),
    (dict(tgz_size=""), "報告整包不是一般檔案，沒有收"),
    (dict(tgz_size="+5"), "報告整包不是一般檔案，沒有收"),
    (dict(tgz_size=" 5"), "報告整包不是一般檔案，沒有收"),
    (dict(tmp_uid=1000), "主機的 /tmp 擁有者不是 root，沒有收"),
    (dict(tmp_uid="00"), "主機的 /tmp 擁有者不是 root，沒有收"),
    (dict(tmp_mode="777"), "主機的 /tmp 沒有黏著位元，沒有收"),
    (dict(tmp_mode="2777"), "主機的 /tmp 沒有黏著位元，沒有收"),
    (dict(tmp_type="symbolic link"), "主機的 /tmp 不是目錄，沒有收"),
])
def test_tmp欄位值嚴格比對_tmp本身也要看(kit, monkeypatch, kw, note):
    _not_collected(kit, monkeypatch, _report_host(TMP_OUT, **kw), note)


@pytest.mark.parametrize("mode", ["1777", "1770", "3777"])
def test_tmp有黏著位元_收得到(kit, monkeypatch, mode):
    h = _report_host(TMP_OUT, tmp_mode=mode)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["reports"]["report_host.tar.gz"] == TGZ and "report_note" not in res["summary"], res["summary"]
    q = f"{TMP_OUT}/report_host.tar.gz"
    assert [c for c in h.inner if c.startswith("realpath ")] == [
        f"realpath -e -- {TMP_OUT} && realpath -e -- {q} && LC_ALL=C stat -c '%F|%s|%u|%a' -- {q} {TMP_OUT} /tmp"]


@pytest.mark.parametrize("out_dir", [OUT_DIR, TMP_OUT])
@pytest.mark.parametrize("makes", ["file", "symlink", "other"])
def test_sudo複製出來不是一般檔_不改擁有者與權限(kit, monkeypatch, out_dir, makes):
    """審查 F2：cp -P 把連結原樣複製過去，chown／chmod 不可以跟著改到別的檔。"""
    h = _report_host(out_dir, cp_makes=makes)
    res, _, _ = _run(kit, h, monkeypatch, job=_sudo_job(True))
    cps = [c for c in h.inner if c.startswith("cp -P ")]
    dst = shlex.split(cps[0].split(" && ")[0])[-1]
    # U190 ⑤：--remove-destination 不寫穿預放的連結，-T 讓指向目錄的連結不會被當成目的地資料夾
    assert cps == [f"cp -P -T --remove-destination -- {out_dir}/report_host.tar.gz {dst} && [ -f {dst} ] && [ ! -L {dst} ] && "
                   f"chown -h -- sysop {dst} && chmod 600 -- {dst}"]
    if makes == "file":
        assert h.cp_actions == [f"chown -h -- sysop {dst}", f"chmod 600 -- {dst}"]
        assert res["reports"]["report_host.tar.gz"] == TGZ
    else:
        assert h.cp_actions == [] and "report_host.tar.gz" not in res["reports"]
        assert res["summary"]["report_note"] == "複製報告整包失敗，沒有收"


def test_重開機_只看22埠先斷再回來(kit, monkeypatch):
    seq = iter([True, False, False, True])
    h = FakeHost(reboot="scheduled")
    res, phases, secrets = _run(kit, h, monkeypatch, job=_job(options={"reboot": True}), port=lambda *a: next(seq, True))
    assert res["ok"] is True and res["reboot_back"] is True and "reboot_note" not in res["summary"]
    assert any("重開機" in p for p in phases)
    n = len(h.cmds)
    assert n and not any("reboot" in c for c in h.inner)          # 重開後沒有再登入下指令


def test_重開後連不上_不算失敗_標vCenter(kit, monkeypatch):
    t = [0.0]
    monkeypatch.setattr(ge, "_MONO", lambda: t[0])
    monkeypatch.setattr(ge, "_SLEEP", lambda s: t.__setitem__(0, t[0] + s))
    state = {"n": 0}

    def port(host, p, to):
        state["n"] += 1
        return state["n"] == 1                                   # 斷了就沒再回來
    h = FakeHost(reboot="scheduled")
    res, _, _ = _run(kit, h, monkeypatch, job=_job(options={"reboot": True}), port=port)
    assert res["ok"] is True and res["reboot_back"] is False
    assert "vCenter" in res["summary"]["reboot_note"]


def test_重開前密碼已清(kit, monkeypatch):
    holder = {"secrets": {"password": LOGIN_PW}}

    def port(host, p, t):
        holder["pw_at_reboot"] = dict(holder["secrets"])
        return True
    h = FakeHost(reboot="scheduled")
    monkeypatch.setattr(ge, "_CONNECT", _connector(h))
    monkeypatch.setattr(ge, "_PORT_OPEN", port)
    monkeypatch.setattr(ge, "_MONO", iter(range(0, 10 ** 6, 100)).__next__)
    ge.real_executor(_job(options={"reboot": True}), holder["secrets"], lambda p: None, toolkit=kit.snap, cfg=kit.cfg)
    assert all(v is None for v in holder["pw_at_reboot"].values())


def test_登入失敗歸類login(kit, monkeypatch):
    def bad(*a):
        raise AuthenticationException("Authentication failed.")
    monkeypatch.setattr(ge, "_CONNECT", bad)
    res = ge.real_executor(_job(), {"password": LOGIN_PW}, lambda p: None, toolkit=kit.snap, cfg=kit.cfg)
    assert res["error_kind"] == "login"
    monkeypatch.setattr(ge, "_CONNECT", lambda *a: (_ for _ in ()).throw(TimeoutError("timed out")))
    assert ge.real_executor(_job(), {"password": LOGIN_PW}, lambda p: None, toolkit=kit.snap, cfg=kit.cfg)["error_kind"] == "connect"


# ================================================================== 接上 run_job：寫進資料庫的字串都不含秘密
def _all_db_text(conn) -> str:
    out = []
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for row in conn.execute(f'SELECT * FROM "{t}"').fetchall():
            out.append(" ".join(str(v) for v in tuple(row)))
    return "\n".join(out)


def _setup_real(c):
    c.execute("UPDATE feature_flags SET enabled = 1 WHERE module_key = 'golive_run'")
    gr.set_config(c, {"operators": ["sp1"], "executor_mode": "real"}, "boss", NOW)
    c.execute("INSERT INTO hardware (asset_serial, asset_status, environment, hostname, os, ip) VALUES (?,?,?,?,?,?)",
              ("N1", "待上線", "測試", "newhost01", "Red Hat Enterprise Linux 9.4", IP))
    c.commit()


def test_接上run_job_需確認裁定_資料庫沒有秘密(kit, monkeypatch):
    c = kit.conn
    _setup_real(c)
    h = FakeHost(verdict="CHECK")
    monkeypatch.setattr(ge, "_CONNECT", _connector(h))
    jid = gr.submit(c, "N1", "a", "sp1", ticket="CHG-1", options={"hostname": "newhost01", "edr": False, "reboot": False},
                    now=NOW, market_hours=False)
    j = gr.run_job(c, jid, gr.get_executor(c), {"password": LOGIN_PW}, now_fn=lambda: NOW)
    assert j["status"] == "ok" and j["verdict"] == "check" and j["simulated"] == 0 and j["cleaned"] == 1 and j["phase"].startswith("完成")
    assert h.seen_conf_during_run == CONF_TEST
    assert len(j["tool_version"]) > 40 and j["tool_version"].endswith(MAIN_NAME)            # 檢核 15：不截斷
    assert gr.lock_state(c, "N1")["tool_pw_state"] == "set_by_golive"
    # 再跑一次：工具出錯、訊息夾帶秘密 → 資料庫裡要被遮掉
    def boom(hh):
        raise RuntimeError(f"tool said {TEST_PW} / {LOGIN_PW}")
    h2 = FakeHost(run_hook=boom)
    monkeypatch.setattr(ge, "_CONNECT", _connector(h2))
    monkeypatch.setattr(ge, "_wait_after_disconnect", lambda *a: (_ for _ in ()).throw(RuntimeError(f"again {TEST_PW}")))
    jid2 = gr.submit(c, "N1", "a", "sp1", ticket="CHG-2", options={"reboot": False}, now=NOW, market_hours=False)
    j2 = gr.run_job(c, jid2, gr.get_executor(c), {"password": LOGIN_PW}, now_fn=lambda: NOW)
    assert j2["status"] == "failed"
    text = _all_db_text(c)
    for s in (LOGIN_PW, PROD_PW, TEST_PW):
        assert s not in text
    rep = (gr.report_root() / f"{jid:06d}" / "last_result.env").read_text(encoding="utf-8")
    assert "MAIN_VERDICT=CHECK" in rep


def test_有警告的完成_不顯示單純完成(kit, monkeypatch):
    """檢核 9：報告沒收到（雜湊不符）→ 工作 phase 寫「完成，但有警告」，summary.warnings 有原因。"""
    c = kit.conn
    _setup_real(c)
    h = FakeHost(tgz_sha="0" * 64)
    monkeypatch.setattr(ge, "_CONNECT", _connector(h))
    jid = gr.submit(c, "N1", "a", "sp1", ticket="CHG-1", options={"reboot": False}, now=NOW, market_hours=False)
    j = gr.run_job(c, jid, gr.get_executor(c), {"password": LOGIN_PW}, now_fn=lambda: NOW)
    assert j["status"] == "ok" and j["phase"] == "完成，但有警告" and j["summary"]["warnings"]


def test_正式模式_只檢查按鈕照實說尚未接上(kit):
    c = kit.conn
    _setup_real(c)
    b = gr.buttons(c, "N1", "sp1", now=NOW, market_hours=False)
    assert b["check"]["ok"] is False and b["check"]["code"] == "check_not_ready" and b["a"]["ok"] is True


# ================================================================== 獨立審查二輪（10＋1 點）
def test_SFTP通道有逾時_卡住當斷線(monkeypatch):
    """二輪 1：SFTP 每次讀寫有逾時、整個傳送有總時限，卡住丟 Disconnected。"""
    import socket as _socket

    class _F:
        def __init__(self, mode):
            self.mode = mode

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def set_pipelined(self, v):
            pass

        def write(self, b):
            raise _socket.timeout("timed out")

    class _Ch:
        t = None

        def settimeout(self, t):
            _Ch.t = t

    class _Sftp:
        def get_channel(self):
            return _Ch()

        def open(self, p, m):
            return _F(m)

    class _C:
        def get_transport(self):
            return None

        def open_sftp(self):
            return _Sftp()

    s = ge._ParamikoSession.__new__(ge._ParamikoSession)
    s.client, s._sftp = _C(), None
    with pytest.raises(ge.Disconnected):
        s.sftp_put([b"x"], "/tmp/golive-stage.Abc0000001/f01", 10)
    assert _Ch.t == ge.SFTP_OP_TIMEOUT
    t = [0.0]
    monkeypatch.setattr(ge, "_MONO", lambda: t.__setitem__(0, t[0] + 10_000) or t[0])

    class _F2(_F):
        def write(self, b):
            pass
    _Sftp.open = lambda self, p, m: _F2(m)
    with pytest.raises(ge.Disconnected):
        s.sftp_put([b"x", b"y"], "/tmp/golive-stage.Abc0000001/f01", 10)
    assert ge.sftp_budget(300 * 1024 * 1024) > ge.sftp_budget(0)


def _real_job(c, monkeypatch, host, **sub):
    if c.execute("SELECT 1 FROM hardware WHERE asset_serial = 'N1'").fetchone() is None:
        _setup_real(c)
    monkeypatch.setattr(ge, "_CONNECT", _connector(host))
    jid = gr.submit(c, "N1", "a", "sp1", ticket="CHG-1", options={"reboot": False, **sub}, now=NOW, market_hours=False)
    return gr.run_job(c, jid, gr.get_executor(c), {"password": LOGIN_PW}, now_fn=lambda: NOW)


def test_工具開始後才失敗_一律鎖(kit, monkeypatch):
    """二輪 2：逾時（工具可能已改 root 密碼）→ tool_pw_state＝unknown，A 鎖住。"""
    j = _real_job(kit.conn, monkeypatch, FakeHost(run_hook=lambda h: "timeout"))
    assert j["status"] == "failed" and j["error_kind"] == "timeout"
    st = gr.lock_state(kit.conn, "N1")
    assert st["locked"] and st["tool_pw_state"] == "unknown"


@pytest.mark.parametrize("kw", [dict(wrong_runid=True), dict(last_result_rc=3)])
def test_工具開始後結果不對_也鎖(kit, monkeypatch, kw):
    j = _real_job(kit.conn, monkeypatch, FakeHost(**kw))
    assert j["status"] == "failed" and gr.lock_state(kit.conn, "N1")["tool_pw_state"] == "unknown"


def test_還沒開始或工具說不動_不鎖(kit, monkeypatch):
    j = _real_job(kit.conn, monkeypatch, FakeHost(exit=12))                 # 工具說已有 A 在跑：沒動
    assert j["status"] == "failed" and j["error_kind"] == "busy"
    assert gr.lock_state(kit.conn, "N1")["tool_pw_state"] is None
    j2 = _real_job(kit.conn, monkeypatch, FakeHost(timer_rc=1))             # 放檔階段就失敗：工具沒跑
    assert j2["status"] == "failed" and gr.lock_state(kit.conn, "N1")["tool_pw_state"] is None


def test_勾了EDR但工具包沒有_不連線不偷改(kit, monkeypatch):
    """二輪 3。"""
    h = FakeHost()
    monkeypatch.setattr(ge, "_CONNECT", _connector(h))
    snap = {k: v for k, v in kit.snap.items() if k != "edr"}
    res = ge.real_executor(_job(options={"edr": True}), {"password": LOGIN_PW}, lambda p: None, toolkit=snap, cfg=kit.cfg)
    assert res["error_kind"] == "args" and "EDR" in res["error"] and h.connects == 0


def test_NOGO加結束碼10_不可上線_資訊放警告(kit, monkeypatch):
    """二輪 4。"""
    res, _, _ = _run(kit, FakeHost(exit=10, verdict="NOGO"), monkeypatch)
    assert res["verdict"] == "fail" and any("自動設定失敗" in w for w in res["summary"]["warnings"])
    res, _, _ = _run(kit, FakeHost(exit=11, verdict="NOGO", pw_state="changed_since"), monkeypatch)
    assert res["verdict"] == "fail" and any("已交 PAM" in w for w in res["summary"]["warnings"])


def test_斷線後22埠不通_不登入(kit, monkeypatch):
    """二輪 6：埠不通就不登入；時間到、從沒看到在跑 → 連不回。"""
    t = [0.0]
    monkeypatch.setattr(ge, "_MONO", lambda: t[0])
    monkeypatch.setattr(ge, "_SLEEP", lambda s: t.__setitem__(0, t[0] + s))
    h = FakeHost(run_hook=lambda h: "closed")
    monkeypatch.setattr(ge, "_PORT_OPEN", lambda *a: False)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["error_kind"] == "connect" and h.connects == 2       # 第一次登入＋清檔時一次；等的期間沒有登入
    assert ge.RECONNECT_WAIT >= 60 and ge.RECONNECT_LOGIN_MAX <= 15


def test_斷線後查狀態指令不看結束碼先看單元(kit, monkeypatch):
    """二輪 6：遠端指令每段 || true；結束碼不是 0 但單元還 active → 繼續等，不當結束。"""
    calls = {"n": 0}
    orig = FakeSess._do

    def do(self, c, keep):
        if c.startswith("systemctl show -p ActiveState"):
            assert c.count("|| true") == 2
            calls["n"] += 1
            if calls["n"] == 1:
                return ge.RunResult(1, b"active\n@@R\n")
            self.h.unit_state = "inactive"
        return orig(self, c, keep)
    monkeypatch.setattr(FakeSess, "_do", do)
    res, _, _ = _run(kit, FakeHost(run_hook=lambda h: "closed"), monkeypatch)
    assert res["ok"] is True and calls["n"] == 2


def test_自動刪除計時器_比執行逾時晚到(kit, monkeypatch):
    """二輪 7。"""
    h = FakeHost()
    _run(kit, h, monkeypatch)
    sec = int(h.timer_cmd.split("--on-active=")[1].split("s ")[0])
    assert sec >= ge.RUN_TIMEOUT_SEC + ge.CLEAN_MARGIN_SEC


def test_背景例外不印內容(kit, monkeypatch, capsys):
    """二輪 9：spawn 收到的例外訊息可能夾帶密碼 → 只印類型與工作編號。"""
    monkeypatch.setattr(gr, "SYNC", True)
    monkeypatch.setattr(gr, "run_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(f"boom {LOGIN_PW}")))
    gr.spawn(99, lambda *a: {}, {"password": LOGIN_PW}, db_path=Path(kit.conn.execute("PRAGMA database_list").fetchone()[2]))
    out = capsys.readouterr().out
    assert "99" in out and "RuntimeError" in out and LOGIN_PW not in out