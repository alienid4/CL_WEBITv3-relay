#!/usr/bin/env python3
"""舊版 SSH 收集子行程——SAN switch 只提供 ssh-dss、而且管理員**逐台允許**了舊版 SSH 時才用（2026-12-10，NB 留言 D1）。

## 為什麼要有

FOS 6.4 的 Brocade（IBM_2498_B24 等）只給 `ssh-dss` 主機金鑰。收集程式用的 paramiko 5.x 已移除 DSA，
握手就失敗；隔離安裝的 paramiko 3.5.1（`/opt/webit3/legacy_ssh/lib`）還支援。這支跟 `ssh_legacy_probe.py`
一樣在**子行程**跑（`PYTHONPATH` 只在這個子行程指向舊版），系統 venv 完全不受影響。

## 做什麼、不做什麼（2026-12-10 Antigravity 檢核後）

- 只跑 `san_collector.READONLY_COMMANDS` 白名單（直接讀同一份檔案，**不接受呼叫端傳任何指令**）
- 帳密從 **stdin（JSON）** 讀進來：不進命令列、不進環境變數、不寫檔、不印出來
- known_hosts 路徑**不收 stdin**：固定用環境變數 WEBIT3_KNOWN_HOSTS（跟主程式 SSH_KNOWN_HOSTS 同一個來源）；
  判斷與寫入用 known_hosts_guard（先鎖再讀再寫、O_NOFOLLOW、任何型別的舊紀錄都算數）
- 認證：只用密碼；對方只開 keyboard-interactive 時，**只回答「不回顯、而且是問密碼」的提示**，其他提示一律中止
- 每個指令有逾時；整次有總截止時間（比父行程時限短，自己先收尾關連線）；另有「盤中截止時間」，到了就停、剩下的不跑
- 每個指令輸出上限 MAX_OUT；連線斷了就停止剩下的指令

stdin：{"host": IP, "port": 22, "username": ..., "password": ..., "timeout": 秒, "total_s": 秒, "stop_at": epoch秒或null}
stdout：一行 JSON。成功 {"ok": true, "outputs": {...}, "rcs": {...}, "lib": ..., "host_key": ..., "stopped": null|"quiet"|"deadline"|"disconnected"}
         失敗 {"ok": false, "stage": input|connect|hostkey|collector|auth|internal, "error_type": ..., "error": ..., "allowed_types": [...], "errno": n, "trace": ...}
結束碼：0＝有印出 JSON（成功失敗看 ok）；4＝輸入格式錯誤
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import math
import os
import socket
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
#: 每個指令輸出上限（bytes）；超過就截斷並結束這個指令
MAX_OUT = 4 * 1024 * 1024
#: 讀到 EOF 後等 exit-status 最多幾秒（同 onboard_engine._ssh_exec）
EXIT_WAIT_S = 10.0


def known_hosts_path() -> str:
    return os.environ.get("WEBIT3_KNOWN_HOSTS", "/opt/webit3/data/known_hosts")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def readonly_commands() -> list[str]:
    """白名單只有一份：san_collector.READONLY_COMMANDS（直接讀檔，不經呼叫端）。"""
    return list(_load("san_collector_whitelist", BACKEND / "san_collector.py").READONLY_COMMANDS)


def _fail(stage: str, exc: BaseException | str, trace: bool = False) -> dict:
    if isinstance(exc, BaseException):
        out = {"ok": False, "stage": stage, "error_type": type(exc).__name__, "error": str(exc)[:500]}
        if getattr(exc, "allowed_types", None):
            out["allowed_types"] = [str(x) for x in exc.allowed_types][:10]
        if isinstance(getattr(exc, "errno", None), int):
            out["errno"] = exc.errno
        if trace:
            out["trace"] = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-3000:]
        return out
    return {"ok": False, "stage": stage, "error_type": "RuntimeError", "error": str(exc)[:500]}


def validate(req: dict) -> dict:
    """輸入一律驗過才用：IP、埠 1–65535、逾時是有限的正數（有上限）。"""
    if not isinstance(req, dict):
        raise ValueError("輸入不是 JSON 物件")
    host = str(ipaddress.ip_address(str(req.get("host") or "").strip()))
    port = int(req.get("port") or 22)
    if not 1 <= port <= 65535:
        raise ValueError("埠號要在 1～65535")

    def _num(k, default, lo, hi):
        v = float(req.get(k) if req.get(k) is not None else default)
        if not math.isfinite(v) or not lo <= v <= hi:
            raise ValueError(f"{k} 要在 {lo}～{hi} 秒")
        return v
    stop_at = req.get("stop_at")
    if stop_at is not None:
        stop_at = float(stop_at)
        if not math.isfinite(stop_at):
            raise ValueError("stop_at 不是有限數")
    return {"host": host, "port": port, "timeout": _num("timeout", 40, 1, 600), "total_s": _num("total_s", 270, 5, 3600),
            "stop_at": stop_at, "username": str(req.get("username") or ""), "password": str(req.get("password") or "")}


def _auth(paramiko, t, username: str, password: str, timeout: float) -> None:
    """密碼認證（fallback 關掉，自己決定要不要回 keyboard-interactive）。
    keyboard-interactive：只回答「不回顯、提示含 password」的提示；有任何別的提示（User:、MOTD、改密碼…）就整個中止。"""
    t.auth_timeout = timeout
    try:
        t.auth_password(username, password, fallback=False)
    except paramiko.BadAuthenticationType as exc:
        if "keyboard-interactive" not in (getattr(exc, "allowed_types", None) or []):
            raise
        odd: list[str] = []

        def handler(_title, _inst, prompts):
            # 只要有一個提示不是「不回顯的密碼提示」，整輪都不送密碼（全部回空字串），回來後中止
            bad = [str(text)[:60] for text, echo in prompts if echo or "password" not in str(text).lower()]
            if bad:
                odd.extend(bad)
                return ["" for _ in prompts]
            return [password for _ in prompts]

        def _odd_error():
            return paramiko.AuthenticationException(f"對方問了不是密碼的提示（{'、'.join(odd)}），已中止，不回答")
        try:
            t.auth_interactive(username, handler)
        except paramiko.AuthenticationException:
            if odd:
                raise _odd_error() from None
            raise
        if odd:
            raise _odd_error()
    if not t.is_authenticated():
        raise paramiko.AuthenticationException("Authentication failed.")


def _run_one(t, cmd: str, timeout: float) -> tuple[int, str]:
    chan = t.open_session(timeout=timeout)
    try:
        chan.set_combine_stderr(True)
        chan.exec_command(cmd)
        chan.shutdown_write()
        chan.settimeout(1.0)
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() > deadline:
                return 124, buf.decode("utf-8", errors="replace") + f"\n（超過 {int(timeout)} 秒，已中止）"
            try:
                data = chan.recv(32768)
            except socket.timeout:
                continue
            if not data:
                break
            buf.extend(data)
            if len(buf) > MAX_OUT:
                return 125, buf[:MAX_OUT].decode("utf-8", errors="replace") + f"\n（輸出超過 {MAX_OUT // 1048576} MB，已截斷）"
        # exit-status 常晚於 EOF 才到：最多再等 EXIT_WAIT_S 秒（同 onboard_engine._ssh_exec），不要一讀到 EOF 就判 -1
        wait_until = time.monotonic() + EXIT_WAIT_S
        while not chan.exit_status_ready() and time.monotonic() < wait_until:
            time.sleep(0.05)
        rc = chan.recv_exit_status() if chan.exit_status_ready() else -1
        return rc, buf.decode("utf-8", errors="replace")
    finally:
        chan.close()


def run(req: dict) -> dict:
    import paramiko

    started = time.monotonic()
    v = validate(req)
    probe = _load("ssh_legacy_probe_algos", HERE / "ssh_legacy_probe.py")
    khg = _load("known_hosts_guard_legacy", BACKEND / "known_hosts_guard.py")
    host, port, timeout = v["host"], v["port"], v["timeout"]
    total_end = started + v["total_s"]
    cmds = readonly_commands()

    def stop_reason() -> str | None:
        if v["stop_at"] is not None and time.time() >= v["stop_at"]:
            return "quiet"
        if time.monotonic() >= total_end:
            return "deadline"
        return None

    if stop_reason():
        return {"ok": True, "outputs": {}, "rcs": {}, "stopped": stop_reason(), "lib": f"paramiko {paramiko.__version__}"}
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except OSError as exc:
        return _fail("connect", exc)
    t = paramiko.Transport(sock)
    try:
        opts = t.get_security_options()
        opts.key_types = probe._extend(opts.key_types, probe.LEGACY["keys"], t._key_info)
        opts.kex = probe._extend(opts.kex, probe.LEGACY["kex"], t._kex_info)
        opts.ciphers = probe._extend(opts.ciphers, probe.LEGACY["ciphers"], t._cipher_info)
        opts.digests = probe._extend(opts.digests, probe.LEGACY["digests"], t._mac_info)
        t.banner_timeout = timeout
        try:
            t.start_client(timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 談判失敗原因原樣回報
            return _fail("connect", exc, trace=True)
        key = t.get_remote_server_key()
        try:
            khg.check_and_add(known_hosts_path(), host, key)
        except khg.KnownHostsError as exc:
            return {**_fail("hostkey" if exc.kind == "mismatch" else "collector", str(exc)), "error_type": "KnownHostsError"}
        try:
            _auth(paramiko, t, v["username"], v["password"], timeout)
        except Exception as exc:  # noqa: BLE001
            return _fail("auth", exc, trace=True)
        outputs: dict[str, str] = {}
        rcs: dict[str, int] = {}
        stopped = None
        for cmd in cmds:
            stopped = stop_reason()
            if stopped:
                break
            if not t.is_active():
                stopped = "disconnected"
                break
            base = cmd.split()[0]
            left = max(1.0, min(timeout, total_end - time.monotonic()))
            try:
                rc, out = _run_one(t, cmd, left)
            except Exception as exc:  # noqa: BLE001 - 單一指令失敗照記；連線斷了就停掉剩下的
                rc, out = -1, f"{type(exc).__name__}: {exc}"
            outputs[base], rcs[base] = out, rc
        return {"ok": True, "outputs": outputs, "rcs": rcs, "lib": f"paramiko {paramiko.__version__}",
                "host_key": key.get_name(), "stopped": stopped}
    finally:
        t.close()


def main() -> int:
    try:
        req = json.loads(sys.stdin.read() or "{}")
        validate(req)
    except (ValueError, TypeError) as exc:
        print(json.dumps(_fail("input", f"輸入格式錯誤：{exc}"), ensure_ascii=False))
        return 4
    try:
        out = run(req)
    except ImportError as exc:
        out = _fail("import", exc)
    except Exception as exc:  # noqa: BLE001 - 任何未預期的錯誤也要回 JSON（呼叫端才講得出原因）
        out = _fail("internal", exc, trace=True)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
