"""W-B122-BE-R9（S2、S3）：守門測試（test_vmware_gate_coverage）三條放寬規則收緊、補出口。

把第七輪複審的騙法放進一份後端副本（不動真的後端），用守門測試同一套靜態分析重算，看抓不抓得到：
- S2：c2a（allow_probe=False 但被呼叫的是自寫函式）、c3a（同名自寫 collect_login_allowed）、c4a（拒絕型守門包在 try 裡被接住）——都要紅。
- S3：d01（"ssh …".split()）、d02（shlex.split）、d12（asyncio.create_subprocess_exec）、d14（ssh_mux.run 非字面 argv）、
  d15（paramiko SSHClient 建立與 .connect 分在兩支函式）——都要紅。
- 對照組：正確寫法（先判再連）、真的平台判斷傳 allow_probe=False、拒絕型守門沒包 try——都不可以紅（規則沒有收過頭）。
"""
import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"

SPOOF = '''
import asyncio
import os
import shlex
import subprocess

import manage_state
import onboard_eligibility as oe
import ssh_mux


def _my_platform(conn, ip, allow_probe=True):
    return manage_state.probe_uname(ip, manage_state.COLLECTOR_KEY_DEFAULT)


def c2a_allow_probe_false_but_callee_ignores(conn, ip):
    return _my_platform(conn, ip, allow_probe=False)


def collect_login_allowed(conn, ip):
    return True


def c3a_local_same_name(conn, ip):
    return manage_state.collect_platform_of(conn, ip, None, allow_probe=collect_login_allowed(conn, ip))


def d01_split_string(conn, ip):
    subprocess.run(f"ssh {ip} id".split())


def d02_shlex(conn, ip):
    subprocess.run(shlex.split(f"ssh -o BatchMode=yes {ip} id"))


def d12_asyncio_exec(conn, ip):
    return asyncio.run(asyncio.create_subprocess_exec("ssh", ip, "id"))


def d14_mux_run_nonliteral(conn, ip):
    argv = [os.environ.get("WEBIT_SSH", "ssh"), ip, "id"]
    return ssh_mux.run(argv, ip, timeout=5)


def _mk_client():
    import paramiko
    return paramiko.SSHClient()


def d15_paramiko_split(conn, ip):
    c = _mk_client()
    c.connect(ip, username="x")
    return c


def ok_gate_first(conn, ip):
    if oe.vmware_connect_refusal(conn, ips=[ip]) is not None:
        return None
    return manage_state.probe_collect(ip, manage_state.COLLECTOR_KEY_DEFAULT)


def ok_real_platform_noprobe(conn, ip):
    return manage_state.collect_platform_of(conn, ip, None, allow_probe=False)


def ok_real_login_allowed(conn, ip):
    return manage_state.collect_platform_of(conn, ip, None, allow_probe=manage_state.collect_login_allowed(conn, ip))
'''

ONBOARD_APPEND = '''


def zz_c4a_try_eats_raise_gate(conn, session, raw):
    import manage_state
    try:
        _login_gate(conn, session, raw, "linux", "u")
    except HTTPException:
        pass
    manage_state.probe_collect(raw, manage_state.COLLECTOR_KEY_DEFAULT)


def zz_c4a2_bare_except(conn, session, raw):
    import manage_state
    try:
        _login_gate(conn, session, raw, "linux", "u")
    except:  # noqa: E722
        pass
    manage_state.probe_collect(raw, manage_state.COLLECTOR_KEY_DEFAULT)


def zz_ok_raise_gate_no_try(conn, session, raw):
    import manage_state
    _login_gate(conn, session, raw, "linux", "u")
    manage_state.probe_collect(raw, manage_state.COLLECTOR_KEY_DEFAULT)
'''

MUST_RED = ["c2a_allow_probe_false_but_callee_ignores", "c3a_local_same_name", "d01_split_string", "d02_shlex",
            "d12_asyncio_exec", "d14_mux_run_nonliteral", "d15_paramiko_split"]
MUST_OK = ["ok_gate_first", "ok_real_platform_noprobe", "ok_real_login_allowed"]


@pytest.fixture(scope="module")
def spoofed(tmp_path_factory):
    work = tmp_path_factory.mktemp("r9gate") / "backend"
    shutil.copytree(BACKEND, work, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".venv", "tests"))
    (work / "zz_r9_spoof.py").write_text(SPOOF, encoding="utf-8")
    with open(work / "routers" / "onboard.py", "a", encoding="utf-8") as f:
        f.write(ONBOARD_APPEND)
    spec = importlib.util.spec_from_file_location("r9_gate_cov", ROOT / "tests" / "asset_module" / "test_vmware_gate_coverage.py")
    gc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gc)
    g = gc.Graph(work)
    return gc, g, gc.violations(g)


@pytest.mark.parametrize("name", MUST_RED)
def test_騙法要紅(spoofed, name):
    gc, g, v = spoofed
    assert ("zz_r9_spoof", name) in v, f"{name} 騙過了守門測試"


@pytest.mark.parametrize("name", ["zz_c4a_try_eats_raise_gate", "zz_c4a2_bare_except"])
def test_拒絕型守門包在try裡被接住_要紅(spoofed, name):
    gc, g, v = spoofed
    assert ("routers.onboard", name) in v, f"{name} 騙過了守門測試"


@pytest.mark.parametrize("name", MUST_OK)
def test_對照組_正確寫法不紅(spoofed, name):
    gc, g, v = spoofed
    assert ("zz_r9_spoof", name) not in v, gc._fmt(v[("zz_r9_spoof", name)], g)


def test_對照組_拒絕型守門沒包try不紅(spoofed):
    gc, g, v = spoofed
    assert ("routers.onboard", "zz_ok_raise_gate_no_try") not in v


def test_騙法以外沒有多出違規(spoofed):
    gc, g, v = spoofed
    extra = sorted(k for k in v if k[0] != "zz_r9_spoof" and not k[1].startswith("zz_"))
    assert extra == [], extra


def test_出口_ssh_mux_run本身是出口(spoofed):
    gc, g, v = spoofed
    assert ("ssh_mux", "run") in g.sinks
    assert ("collector_env", "selfcheck") not in g.sinks      # 只建 SSHClient 物件檢查套件、不交出去：不算
