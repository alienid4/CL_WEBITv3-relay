"""「這個位址落在哪些網段、那些網段最近一次掃完是什麼時候」的查表（W-U118，6.1／8.3 進頁效能）。

原本的寫法（existence._scan_time_for、v2_onboard.alive_map）對每個位址把全部網段逐一 `a in net`：
正式機約 443 段 × 幾千個位址＝上百萬次 ipaddress 比較，是 2.1 主機查詢、8.3 EOS、覆蓋率、6.1 待納管共同的最大一塊。

這裡改成：網段依 (版本, 前綴長度) 分組、以網段起點整數為鍵；查一個位址只要對「出現過的前綴長度」各遮罩一次查表。
結果跟原本逐段比對**完全相同**（同一個定義：位址 & 網段遮罩 == 網段起點，版本不同一律不算；取所有涵蓋它的網段時間的最大值），
只是不再逐段比。不快取、不跨請求，每次呼叫端照舊現讀資料庫建表。
"""
from __future__ import annotations

import ipaddress
from typing import Any, Iterable


class CoverIndex:
    """cover＝[(ipaddress 網段物件, 時間)]；best(位址) ＝ max(t for net, t in cover if 位址 in net)，沒有任何網段涵蓋回 None。"""

    __slots__ = ("_groups",)

    def __init__(self, cover: Iterable[tuple[Any, Any]]):
        by: dict[tuple[int, int], dict[int, Any]] = {}
        for net, t in cover:
            d = by.setdefault((net.version, net.prefixlen), {})
            k = int(net.network_address)
            cur = d.get(k)
            if cur is None or t > cur:
                d[k] = t
        # (版本, 位元數-前綴長度＝要清掉的低位數, 表)
        self._groups = [(v, (32 if v == 4 else 128) - pl, d) for (v, pl), d in by.items()]

    def best(self, addr) -> Any:
        """addr＝ipaddress 位址物件。"""
        v = addr.version
        n = int(addr)
        best = None
        for ver, shift, d in self._groups:
            if ver != v:
                continue
            t = d.get((n >> shift) << shift)
            if t is not None and (best is None or t > best):
                best = t
        return best

    def best_str(self, ip) -> Any:
        """字串位址；解析不了回 None（跟原本 ValueError 就略過同義）。"""
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return None
        return self.best(a)
