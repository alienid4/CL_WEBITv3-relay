"""known_hosts 的 accept-new 判斷——新版收集（onboard_engine._AcceptNewPolicy）與舊版子行程（tools/ssh_legacy_exec.py）共用同一份。

2026-12-10 檢核（Antigravity 第 1、8、12、14 點）後改成這樣：
- **只要這台在 known_hosts 有任何一種型別的紀錄**（含新版 paramiko 已不認得、讀檔時會默默略過的 ssh-dss），
  這次給的金鑰又不是同一把 → 一律當「跟記錄不同」拒絕。原本新版看不到 ssh-dss 那行，會把設備當首見，
  中間人只要改給 ssh-ed25519 就會被接受、拿到明文帳密。
- 先鎖再讀再寫（POSIX flock；同一行程內另有呼叫端的執行緒鎖），避免並行時重複寫或寫壞。
- 開檔用 O_NOFOLLOW（有的平台才有），不跟著符號連結寫到別的檔。
- 讀寫失敗是「收集端」問題：訊息以「收集端 known_hosts」開頭，**不冠** Host key verification failed
  （那是金鑰變更／疑似中間人的字樣，會把資安帶去查不存在的攻擊）。
不 import paramiko：舊版子行程用自己的 paramiko，所以金鑰物件由呼叫端傳進來（只用 get_name／get_base64）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os


class KnownHostsError(Exception):
    """kind：mismatch（跟記錄不同）／collector（收集端讀寫問題）。訊息可直接給人看。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def _hashed_match(field: str, host: str) -> bool:
    """OpenSSH HashKnownHosts 格式：|1|salt|hash"""
    try:
        _, _, salt_b64, hash_b64 = field.split("|", 3)
        salt = base64.b64decode(salt_b64)
        want = base64.b64decode(hash_b64)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(hmac.new(salt, host.encode(), hashlib.sha1).digest(), want)


def recorded(text: str, host: str) -> list[tuple[str, str]]:
    """這台在 known_hosts 文字裡的所有紀錄 [(型別, base64)]，不管這個 paramiko 認不認得那種型別。"""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if parts[0].startswith("@") and len(parts) > 1:     # @cert-authority／@revoked 標記：照樣當成「有紀錄」
            parts = parts[1:]
        if len(parts) < 3:
            continue
        names = parts[0].split(",")
        if host in names or any(n.startswith("|1|") and _hashed_match(n, host) for n in names):
            out.append((parts[1], parts[2]))
    return out


def check_and_add(path: str, host: str, key) -> str:
    """accept-new。回 "known"（同一把，放行）或 "added"（首見，已寫入，放行）；不放行就丟 KnownHostsError。"""
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o644)
    except OSError as exc:
        raise KnownHostsError("collector", f"收集端 known_hosts 寫不進去（{path}：{exc.strerror}），不接受未記錄的主機金鑰") from exc
    with os.fdopen(fd, "r+", encoding="ascii", errors="replace", newline="") as fh:
        try:
            import fcntl                    # Windows（只有測試環境）沒有：靠呼叫端的執行緒鎖
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except ImportError:
            pass
        except OSError as exc:
            raise KnownHostsError("collector", f"收集端 known_hosts 鎖不住（{path}：{exc.strerror}），不接受未記錄的主機金鑰") from exc
        try:
            fh.seek(0)
            text = fh.read()
        except (OSError, ValueError) as exc:
            raise KnownHostsError("collector", f"收集端 known_hosts 讀不到（{path}：{exc}），不接受未記錄的主機金鑰") from exc
        name, b64 = key.get_name(), key.get_base64()
        rec = recorded(text, host)
        if any(t == name and k == b64 for t, k in rec):
            return "known"
        if rec:
            types = "、".join(sorted({t for t, _ in rec}))
            raise KnownHostsError("mismatch", f"Host key verification failed：{host} 在 known_hosts 已有記錄（{types}），"
                                              f"但這次給的主機金鑰不同（{name}）")
        try:
            if text and not text.endswith("\n"):
                fh.write("\n")
            fh.write(f"{host} {name} {b64}\n")
            fh.flush()
        except OSError as exc:
            raise KnownHostsError("collector", f"收集端 known_hosts 寫不進去（{path}：{exc.strerror}），不接受未記錄的主機金鑰") from exc
    return "added"
