"""W-FIX-U136b：「這個位址是不是曾被判成 VMware」改看納管稽核的**全部歷史**，單一來源 onboard_eligibility.audit_vmware。

起因（第二次獨立審查 M-E1）：只在連上後探測才認出來的 ESXi（資產登記寫一般 Linux），系統唯一記得它是 VMware 的地方是
「SSH 納管稽核 stage＝refused」。讀取端只看最新一筆——後面排程某一輪 DNS 異常寫一筆 refused_auto，存著的「依上次稽核判 VMware」
就被當成過期：win_onboard.refusal 不再拿它當依據、6.1 搬出 ESXi 頁簽、platform_refusal 回 None，下一輪排程拿管理員帳密登入那台 ESXi。

這裡釘住：
  · 性質測試：隨機稽核序列（固定種子），對照主線 06376c14 的「最新一筆」規則（照抄成參考實作）：
      (a) 序列裡出現過 VMware 拒絕 → platform_refusal、win_onboard.refusal、6.1（ESXi 頁簽）、排程（executor 0 次）、批次分類全擋
      (b) 主線擋、而且該位址確實有過 VMware 拒絕 → 新版也擋（兩種收集分派時間點：整段序列之後、序列中途）
      (c) 從頭到尾沒有任何 VMware 拒絕、也沒有認不得的 refused → 不被標成 VMware
  · 審查者三個重現（DNS／PTR／關卡例外）與六種舊資料，改前紅、改後綠
  · 審查列的測試缺口（判不出來、字樣先後、字樣表讀不到、讀取時重判、排程沒登入的講法、REFUSED_STAGES、short_reason、no_probe 還原）
  · 標示一致：非 SSH 路線重判、沒活著的列——畫面與關卡同一個來源；版本範圍不把日期當範圍
全部假資料、假位址 10.99.x；socket 全擋、uname 實問換成不連線的假函式、納管執行器是假的（只記錄被叫了幾次）。
"""
import random
import socket
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8.6"


def _no_net(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "test: no network")


@pytest.fixture
def net_off(monkeypatch):
    for name in ("getaddrinfo", "gethostbyaddr", "gethostbyname", "gethostbyname_ex", "create_connection"):
        monkeypatch.setattr(socket, name, _no_net)

    def _no_connect(self, *a, **k):
        raise OSError("test: no connect")
    monkeypatch.setattr(socket.socket, "connect", _no_connect)
    import manage_state
    import onboard_eligibility as oe
    import quiet_window
    import root_key
    monkeypatch.setattr(manage_state, "probe_uname", lambda *a, **k: None)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    return monkeypatch


def _new_db(tmp_path, name):
    p = tmp_path / name
    db.init_db(p)
    c = db.get_connection(p)
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    return c


def _host(c, serial, ip, os_=RHEL, env="測試"):
    db.insert_hardware(c, asset_serial=serial, hostname=serial.lower(), ip=ip, os=os_, collect_ok=0,
                       asset_status="使用中", environment=env)
    # 同一次掃描：全部用同一個掃描時間（批次分類只認最新一次掃描；逐台 datetime('now') 跨秒時前面幾台會變成「沒掃到」）
    t = c.execute("SELECT MAX(scan_time) FROM scan_history").fetchone()[0] or \
        c.execute("SELECT datetime('now','localtime')").fetchone()[0]
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (?, ?, 1, '22')", (t, ip))


def _audit(c, ip, ok, stage, message, platform="linux", trigger="manual"):
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output) "
              "VALUES (?, ?, 'admin', ?, 'tester', ?, ?, ?, '')", (ip, platform, trigger, 1 if ok else 0, stage, message))


def _dispatch(c, ips):
    import collect_dispatch as cd
    cd.run_dispatch(c, ",".join(ips), prober=lambda ip: [22], ttl_prober=lambda ip: None, gap_seconds=0,
                    ssh_prober=lambda ip, *a, **k: (False, "fake"), winrm_runner=lambda *a, **k: None)


def _latest(c):
    import collect_dispatch as cd
    return {r["ip"]: r for r in cd.latest_run(c)["results"]}


class _Exec:
    def __init__(self):
        self.calls = []

    def __call__(self, host, **kw):
        import onboard_engine as eng
        self.calls.append(host)
        return eng.OnboardResult(False, "execute", "fake executor (no connection)", "")


def _auto(c, ex):
    import auto_onboard as ao
    return ao.run_auto_onboard(c, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x", executor=ex,
                               cred_lookup=lambda ip: ("c", "u", "FAKE-PW"))


# ───────────────────────── 稽核訊息字母表 ─────────────────────────

def _vm_msgs():
    """歷史上寫過的 VMware 拒絕訊息（審查者 hist_refused.txt 的全部寫法；用程式裡的常數組出來）。"""
    import onboard_eligibility as oe
    import onboard_engine as eng
    out = [eng.ESXI_REFUSED_MESSAGE, f"{eng.ESXI_REFUSED_MESSAGE}｜資產登記作業系統：VMware ESXi 7"]
    if hasattr(eng, "VCSA_REFUSED_MESSAGE"):
        out.append(eng.VCSA_REFUSED_MESSAGE)
    if hasattr(eng, "vmware_refusal"):
        for p in ("linux", "esxi", "VMware ESXi 7.0", "vcsa"):
            try:
                out.append(eng.vmware_refusal(p))
            except Exception:  # noqa: BLE001 - 參數格式不合就不收這一種
                pass
    out += ["VMware 設備不可納管，沒有登入：依據：vCenter 名單",
            "VMware 平台（ESXi／vCenter）——不登入、不納管",
            "VMware 平台（ESXi／vCenter）——不登入、不納管。同一格的 esxi01 在 vCenter 名單上",
            "2-1 收集判定這台是 VMware——另有納管方式；不登入、不納管",
            "VMware（依據：vCenter 名單）——另有納管方式；不登入、不納管",
            "同一筆登記的 10.99.1.2：VMware 設備不可納管，沒有登入：x——整筆（10.99.1.1,10.99.1.2）不納管",
            "VMware 設備（vCenter）不可納管", "ESXi 不可納管", "結果：停止：VMware 設備（ESXi／vCenter）不可納管"]
    if hasattr(oe, "audit_vmware_why"):       # 新版關卡自己的寫法（舊版沒有這支；性質測試在舊版上也要跑得到斷言）
        out.append(oe.audit_vmware_why({"created_at": "2026-12-01 00:00:00"}))
    return list(dict.fromkeys(m for m in out if isinstance(m, str) and m))


def _nonvm_refused_msgs():
    """舊版寫成 refused、其實不是 VMware 的（認得出來的那幾種，含判不出來）。"""
    import appliance_suspect as aps
    import onboard_eligibility as oe
    return [f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）",
            f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）",       # 健康檢查名稱是 vCenter 名稱
            oe.PTR_FAIL_ERROR, oe.ELIGIBILITY_FAIL_ERROR, "無法確認能不能登入，不登入；請稍後再試",
            f"不自動納管：{oe.IPV4_ONLY_ERROR}（資產登記的 IP 欄：010.99.0.1）",
            f"{aps.LABEL}：資產登記的作業系統寫「Other Linux (64-bit)」", f"{aps.AUTO_OS_SKIP_WHY}（作業系統分組：未登記）",
            f"沒有登入：{oe.CELL_TOO_MANY_WHY}", oe.JUDGE_ERROR_WHY, oe.NO_TARGET_WHY]


def _auto_msgs():
    import onboard_eligibility as oe
    return [f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）", oe.PTR_FAIL_ERROR,
            "無法確認能不能登入，不登入；請稍後再試", f"沒有登入：{oe.CELL_TOO_MANY_WHY}"]


def _alphabet():
    """(kind, ok, stage, platform, message)。kind：ok／fail／vm（VMware 拒絕）／unk（認不得的 refused，規則上當 VMware）／nonvm。"""
    import onboard_eligibility as oe
    A = [("ok", 1, "execute", "linux", ""), ("ok", 1, "verify", "linux", ""),
         ("fail", 0, "execute", "linux", "Permission denied (publickey,password)"),
         ("fail", 0, "verify", "linux", "驗證失敗"), ("fail", 0, "connect", "linux", "timed out"),
         ("fail", 0, "refused_platform", "linux", "不是允許的發行版：SUSE"),
         ("fail", 0, "blocked_policy", "linux", "root 收集金鑰關閉、沒有可用 sudo——本波不納管"),
         ("ok", 1, "winrm", "windows", ""),
         ("nonvm", 0, "refused", "windows", "2-1 收集判定為另有納管方式（storage）——不走 Windows 納管"),
         ("vm", 0, "refused", "esxi", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）"),     # 舊版 ESXi 候選的 DNS 列
         ("unk", 0, "refused", "linux", "某個認不得的拒絕原因")]
    A += [("vm", 0, "refused", "linux", m) for m in _vm_msgs()]
    A += [("nonvm", 0, "refused", "linux", m) for m in _nonvm_refused_msgs()]
    A += [("nonvm", 0, "refused_auto", "linux", m) for m in _auto_msgs()]
    return A


def _main_blocks(seq, *, auto_as_refused: bool) -> bool:
    """主線 06376c14 的規則（照抄）：這個位址最新一筆**非 Windows** 的納管稽核是失敗、而且 stage＝refused。
    auto_as_refused：主線沒有 refused_auto，同樣的事件主線會寫成 refused——比對時也算（比主線字面更嚴）。"""
    nw = [x for x in seq if x[3] != "windows"]
    if not nw:
        return False
    last = nw[-1]
    stages = ("refused", "refused_auto") if auto_as_refused else ("refused",)
    return not last[1] and last[2] in stages


def _has_vm(seq) -> bool:
    return any(x[0] in ("vm", "unk") for x in seq)


def _gen(n, seed):
    rnd = random.Random(seed)
    A = _alphabet()
    by_kind = {k: [x for x in A if x[0] == k] for k in ("ok", "fail", "vm", "unk", "nonvm")}
    kinds, weights = ("ok", "fail", "nonvm", "vm", "unk"), (3, 3, 6, 1, 0.3)
    vm_only = by_kind["vm"]
    out = []
    for i in range(n):
        seq = [rnd.choice(by_kind[rnd.choices(kinds, weights)[0]]) for _ in range(rnd.randint(1, 8))]
        if i % 4 == 0:            # 至少四分之一保證有 VMware 拒絕，再隨機在後面接東西（M-E1 的形狀）
            k = rnd.randrange(len(seq))
            seq[k] = rnd.choice(vm_only)
        out.append(seq)
    return out


N_SEQ = 200


def _ip(i):
    return f"10.99.{210 + i // 200}.{i % 200 + 1}"


def _check_block(c, ip, rows, tabs, pd, batch_excl):
    """這個位址各入口有沒有當 VMware 擋：回 {入口: True/False}。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import win_onboard
    pr = oe.platform_refusal(c, ip, ip, "linux")
    wr = win_onboard.refusal(c, ip, win_onboard._asset_for_ip(c, ip), platform="windows")
    return {"platform_refusal": bool(pr) and oe.is_vmware_text(pr),
            "win_refusal": bool(wr) and oe.is_vmware_text(wr),
            "tab_esxi": rows[ip]["tab"] == cd.TAB_ESXI,
            "not_in_61_ssh": ip not in pd or pd[ip].get("tab") != cd.TAB_SSH,
            "batch_esxi": batch_excl.get(ip) == "esxi"}


def _run_property(c, seqs, split):
    """split[i]＝收集分派跑在第幾筆稽核之後（len＝整段之後）。回每個位址的入口結果與排程 executor 被叫的位址。"""
    import auto_onboard as ao
    import batch_onboard_service as bos
    import v2_onboard
    for i, _ in enumerate(seqs):
        _host(c, f"P{i}", _ip(i))
    for pfx in {_ip(i).rsplit(".", 1)[0] + "." for i in range(len(seqs))}:
        ao.save_segment(c, pfx)
    for i, seq in enumerate(seqs):
        for x in seq[:split[i]]:
            _audit(c, _ip(i), x[1], x[2], x[4], platform=x[3])
    c.commit()
    ips = [_ip(i) for i in range(len(seqs))]
    _dispatch(c, ips)
    for i, seq in enumerate(seqs):
        for x in seq[split[i]:]:
            _audit(c, _ip(i), x[1], x[2], x[4], platform=x[3])
    c.commit()
    rows = _latest(c)
    pd = {r["ip"]: r for r in v2_onboard.pending(c)["results"]}
    b = bos.classify_targets(c, ips)
    batch_excl = {x["ip"]: x.get("kind") for x in b["excluded"]}
    batch_run = {x["ip"] for x in b["run"]}
    _where = {x["ip"]: (k, x.get("kind"), str(x.get("reason"))[:40]) for k, v in b.items() if isinstance(v, list)
              for x in v if isinstance(x, dict) and "ip" in x}
    res = {ip: _check_block(c, ip, rows, None, pd, batch_excl) for ip in ips}
    for ip in ips:
        res[ip]["batch_not_run"] = ip not in batch_run
        res[ip]["_where"] = (_where.get(ip), rows[ip]["tab"], rows[ip]["status"], rows[ip].get("not_onboardable_kind"),
                             str(rows[ip].get("message"))[:60])
    ex = _Exec()
    _auto(c, ex)
    return res, set(ex.calls)


def _assert_property(seqs, split, res, called):
    bad = []
    for i, seq in enumerate(seqs):
        ip = _ip(i)
        r = res[ip]
        tag = [(x[0], x[2], x[3], x[4][:24]) for x in seq]
        prefix = seq[:split[i]]
        keys = ["platform_refusal", "win_refusal", "tab_esxi", "not_in_61_ssh", "batch_esxi", "batch_not_run"]
        if r["_where"][2] == "collected":
            # 收集之後又納管成功 → 讀取時顯示「已納管」（主線同樣顯示；已納管主機的輸出不變是硬限制）。
            # 只有最新一筆是成功才會這樣（那就不是「最後一次成功之後有 VMware 拒絕」）；關卡、批次、排程照擋。
            assert seq[-1][1] == 1, (ip, tag)          # 最新一筆（含 Windows 那套）是成功
            keys = [k for k in keys if k not in ("tab_esxi", "not_in_61_ssh")]
        blocked_all = all(r[k] for k in keys) and ip not in called
        if _has_vm(seq):
            # (a)／(b)：有過 VMware 拒絕（含認不得的 refused）→ 全部入口都擋、排程 executor 0 次
            if not blocked_all:
                bad.append(("a/b", ip, split[i], [k for k, v in r.items() if not v], "executor" if ip in called else "",
                            r.get("_where"), tag))
        else:
            # (b) 檢查：主線擋但序列沒有 VMware 拒絕 → 不要求（那正是 M1 要修的誤判）
            # (c)：從頭到尾沒有 VMware 拒絕、沒有認不得的 refused → 不被標成 VMware
            if r["platform_refusal"] or r["win_refusal"] or r["tab_esxi"] or r["batch_esxi"]:
                bad.append(("c", ip, split[i], tag, r))
        # (b) 明列：主線（含字面與 refused_auto 視同 refused 兩種）會擋、且有過 VMware 拒絕 → 新版也擋
        for strict in (False, True):
            main_full = _main_blocks(seq, auto_as_refused=strict)
            main_stored = _main_blocks(prefix, auto_as_refused=strict)      # 主線關卡只看存著的收集分派那一列
            if (main_full or main_stored) and _has_vm(seq) and not blocked_all:
                bad.append(("b", strict, ip, [k for k, v in r.items() if not v], tag))
    assert not bad, f"{len(bad)} 筆：" + " ｜ ".join(str(x[:6])[:300] for x in bad[:8])


def test_property_dispatch_after_whole_sequence(tmp_path, net_off):
    seqs = _gen(N_SEQ, 20261218)
    c = _new_db(tmp_path, "pa.db")
    split = [len(s) for s in seqs]
    res, called = _run_property(c, seqs, split)
    _assert_property(seqs, split, res, called)
    n_vm = sum(_has_vm(s) for s in seqs)
    assert 60 <= n_vm <= N_SEQ - 30, n_vm          # 兩種都要夠多，性質才有意義


def test_property_dispatch_in_the_middle(tmp_path, net_off):
    seqs = _gen(N_SEQ, 20261219)
    rnd = random.Random(7)
    split = [rnd.randint(0, len(s)) for s in seqs]
    c = _new_db(tmp_path, "pb.db")
    res, called = _run_property(c, seqs, split)
    _assert_property(seqs, split, res, called)


def test_property_main_reference_is_not_vacuous():
    """參考實作自我檢查：主線規則在 M-E1 形狀（VMware 拒絕後接 refused_auto）會放行、在最新一筆是 refused 時會擋。"""
    vm = ("vm", 0, "refused", "linux", "ESXi 不可納管")
    auto = ("nonvm", 0, "refused_auto", "linux", "DNS 異常")
    assert _main_blocks([vm], auto_as_refused=False)
    assert not _main_blocks([vm, auto], auto_as_refused=False)
    assert _main_blocks([vm, auto], auto_as_refused=True)
    assert not _main_blocks([vm, ("ok", 1, "execute", "linux", "")], auto_as_refused=True)


# ───────────────────────── (5) 審查者的重現 ─────────────────────────

@pytest.mark.parametrize("mode", ["dns", "ptr", "exc"])
def test_probe_detected_esxi_not_washed_out_by_later_non_vmware_audit(tmp_path, net_off, mode):
    """revE s1：登記寫 RHEL、連上後探測才認出的 ESXi；第 2 輪 DNS 異常／PTR 失敗／關卡例外，第 3 輪不可以登入。"""
    import onboard_eligibility as oe
    import onboard_engine as eng
    import collect_dispatch as cd
    import auto_onboard as ao
    c = _new_db(tmp_path, "s1.db")
    ip = "10.99.240.10"
    ao.save_segment(c, "10.99.240.")
    _host(c, "X10", ip)
    _audit(c, ip, 0, eng.ESXI_REFUSED_STAGE, eng.ESXI_REFUSED_MESSAGE)
    c.commit()
    _dispatch(c, [ip])
    ex = _Exec()
    _auto(c, ex)
    if mode == "dns":
        net_off.setattr(oe, "resolver_health", lambda conn: ("fail", "vc.example"))
    elif mode == "ptr":
        def _ptr(_ip):
            raise oe.PtrLookupFailed(_ip)
        net_off.setattr(oe, "_ptr_lookup", _ptr)
    else:
        orig_lt = oe.login_targets

        def _boom(*a, **k):
            raise RuntimeError("transient")
        net_off.setattr(oe, "login_targets", _boom)
    _auto(c, ex)
    stages = [r[0] for r in c.execute("SELECT stage FROM onboard_audit WHERE target_ip = ? ORDER BY id", (ip,))]
    assert stages[-1] in ("refused_auto", "refused"), stages
    # 第 3 輪：暫時性問題消失
    net_off.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    net_off.setattr(oe, "_ptr_lookup", lambda _ip: set())
    if mode == "exc":
        net_off.setattr(oe, "login_targets", orig_lt)
    _dispatch(c, [ip])
    r = _latest(c)[ip]
    assert r["tab"] == cd.TAB_ESXI and r["not_onboardable_kind"] == "esxi", r
    assert oe.platform_refusal(c, ip, ip, "linux")
    n0 = len(ex.calls)
    _auto(c, ex)
    assert len(ex.calls) - n0 == 0 and ex.calls == [], "第 3 輪排程不可以登入那台 ESXi"


@pytest.mark.parametrize("kind", ["dns", "ptr", "exc", "elig", "unknown", "vmw2"])
def test_old_rows_after_probe_esxi_still_blocked(tmp_path, net_off, kind):
    """revE s3：正式庫舊資料——探測型 ESXi 拒絕之後，舊版排程又寫了一筆 refused（DNS／PTR／例外／資格／判不出來／VMware）。
    部署新版後讀取（GET）仍歸 ESXi、關卡照擋，而且讀取不寫資料庫。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_engine as eng
    old = {"dns": f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）", "ptr": oe.PTR_FAIL_ERROR,
           "exc": "無法確認能不能登入，不登入；請稍後再試", "elig": oe.ELIGIBILITY_FAIL_ERROR,
           "unknown": f"沒有登入：{oe.CELL_TOO_MANY_WHY}", "vmw2": "2-1 收集判定這台是 VMware——另有納管方式；不登入、不納管"}
    c = _new_db(tmp_path, "s3.db")
    ip = "10.99.241.10"
    _host(c, "S10", ip)
    _audit(c, ip, 0, "refused", eng.ESXI_REFUSED_MESSAGE)
    c.commit()
    _dispatch(c, [ip])
    _audit(c, ip, 0, "refused", old[kind], trigger="auto")
    c.commit()
    ch0 = c.total_changes
    r = _latest(c)[ip]
    assert c.total_changes == ch0, "讀取不可以寫資料庫"
    assert r["tab"] == cd.TAB_ESXI, r
    assert oe.platform_refusal(c, ip, ip, "linux")


# ───────────────────────── 單一來源本身 ─────────────────────────

def test_single_source_history_rules(tmp_path):
    import onboard_eligibility as oe
    import onboard_engine as eng
    c = _new_db(tmp_path, "ss.db")
    ip = "10.99.242.1"
    assert oe.audit_vmware(c, ip) is None
    _audit(c, ip, 0, "refused_auto", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）")
    _audit(c, ip, 0, "refused", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）")
    assert oe.audit_vmware(c, ip) is None, "DNS 健康檢查名稱是 vCenter 名稱，不是這台的證據"
    _audit(c, ip, 0, "refused", eng.ESXI_REFUSED_MESSAGE)
    for stage, msg, ok in (("refused_auto", oe.PTR_FAIL_ERROR, 0), ("execute", "x", 0), ("execute", "", 1),
                           ("refused", oe.ELIGIBILITY_FAIL_ERROR, 0), ("verify", "", 1)):
        _audit(c, ip, ok, stage, msg)
        assert oe.audit_vmware(c, ip), f"後面的 {stage} 不可以把 VMware 洗掉"
    ip2 = "10.99.242.2"
    _audit(c, ip2, 0, "refused", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）", platform="esxi")
    assert oe.audit_vmware(c, ip2), "舊版 DNS 異常時 ESXi 候選寫 platform=esxi，那一列算 VMware"
    ip3 = "10.99.242.3"
    _audit(c, ip3, 0, "refused", "2-1 收集判定為另有納管方式（storage）——不走 Windows 納管", platform="windows")
    assert oe.audit_vmware(c, ip3) is None, "Windows 那套擋下的另有納管方式不是 VMware"
    _audit(c, ip3, 0, "refused", "VMware 平台（ESXi／vCenter）——另有納管方式；不登入、不納管", platform="windows")
    assert oe.audit_vmware(c, ip3), "Windows 那套明確寫 VMware 的照算"


def test_single_source_read_error_is_fail_closed(tmp_path):
    import onboard_eligibility as oe

    class _Broken:
        def execute(self, *a, **k):
            raise RuntimeError("disk I/O error")
    got = oe.audit_vmware(_Broken(), "10.99.242.9")
    assert got and got.get("error"), "讀不到稽核＝判不出來＝照樣擋（關卡有原因就不登入）"
    # W-FIX-U136c（N1）：原因改講「讀取出錯、這次不登入」（判不出來那一類）——寫回稽核後才不會被永久當成 VMware
    why = oe.audit_vmware_why(got)
    assert why == oe.AUDIT_READ_ERROR_WHY and oe.is_vmware_unknown_text(why) and not oe.is_vmware_text(why)
    import sqlite3

    class _Locked:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("database is locked")
    got = oe.audit_vmware(_Locked(), "10.99.242.9")
    assert got and got.get("error"), "SQLite 讀取錯誤（不是「沒有這張表」）也要當 VMware"
    c = _new_db(tmp_path, "nt.db")
    c.execute("DROP TABLE onboard_audit")
    assert oe.audit_vmware(c, "10.99.242.9") is None, "舊庫沒有這張表＝沒有歷史"


def test_batch_vmware_history_wins_over_unregistered_suspect_and_unknown_os(tmp_path, net_off):
    """批次分類：沒走到 _vm_reason 的那幾條（未登記、疑似設備、作業系統版本不明）——歷史有 VMware 拒絕一律歸 VMware、
    不進 unknown（include_ips 勾不回來）。"""
    import batch_onboard_service as bos
    import onboard_engine as eng
    c = _new_db(tmp_path, "bt.db")
    ips = {"unreg": "10.99.244.1", "suspect": "10.99.244.2", "e2": "10.99.244.3", "conflict": "10.99.244.4"}
    _host(c, "S2", ips["suspect"], os_="Other Linux (64-bit)")
    _host(c, "S3", ips["e2"], os_="Red Hat Enterprise Linux")
    _host(c, "S4", ips["conflict"], env="測試")           # 同一個位址兩筆登記、環境別不一致＝資料矛盾
    _host(c, "S4B", ips["conflict"], env="正式")
    t = c.execute("SELECT MAX(scan_time) FROM scan_history").fetchone()[0]
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (?, ?, 1, '22')", (t, ips["unreg"]))
    for ip in ips.values():
        _audit(c, ip, 0, "refused", eng.ESXI_REFUSED_MESSAGE)
    c.commit()
    b = bos.classify_targets(c, list(ips.values()))
    excl = {x["ip"]: x.get("kind") for x in b["excluded"]}
    for name, ip in ips.items():
        assert excl.get(ip) == "esxi", (name, {k: [x.get("ip") for x in v] for k, v in b.items() if isinstance(v, list)})
    assert not ({x["ip"] for x in b["run"]} & set(ips.values()))


def test_legit_linux_with_only_old_dns_rows_not_vmware_and_manual_allowed(tmp_path, net_off):
    """M1 保住：從來沒有 VMware 拒絕、只有舊版 DNS 異常（名稱是 vCenter）那種 refused 的合法 Linux——不標 VMware、人工可納管。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    c = _new_db(tmp_path, "m1.db")
    ip = "10.99.243.4"
    _host(c, "L4", ip)
    _audit(c, ip, 0, "refused", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）", trigger="auto")
    c.commit()
    _dispatch(c, [ip])
    r = _latest(c)[ip]
    assert r["tab"] != cd.TAB_ESXI and r.get("not_onboardable_kind") != "esxi", r
    assert oe.platform_refusal(c, ip, ip, "linux") is None


# ───────────────────────── (6) 審查列的測試缺口 ─────────────────────────

def test_gate_own_non_vmware_refusals_are_not_vmware_but_vmware_ones_are():
    """關卡（win_onboard.refusal）自己的非 VMware 拒絕寫成 refused 之後，不可以被讀回成 VMware
    （否則 OCP／設備的拒絕原因被下一個入口改講成 VMware）；關卡的 VMware 那幾句照樣是 VMware。"""
    import onboard_eligibility as oe
    import win_onboard
    pre = "不可納管，沒有登入："
    for way in ("Linux／AIX 納管", "Windows 納管"):
        for s in (f"{win_onboard.OCP_REFUSAL}——另有納管方式，不走 {way}。主機名稱有 OCP",
                  f"儲存設備——另有納管方式，不走 {way}。資產登記",
                  f"2-1 收集判定為另有納管方式（storage）——不走 {way}",
                  f"人工指定為「網路設備」——另有納管方式，不走 {way}（a 於 b）"):
            assert not oe.audit_refusal_is_vmware("refused", pre + s), s
    for s in ("VMware 平台（ESXi／vCenter）——另有納管方式；不登入、不納管",
              "2-1 收集判定這台是 VMware——另有納管方式；不登入、不納管",
              oe.audit_vmware_why({"created_at": "x"}),
              "VMware（vCenter 名單）——另有納管方式，不走 Linux／AIX 納管"):     # 帶 VMware 字樣＝先判是
        assert oe.audit_refusal_is_vmware("refused", pre + s), s


def test_gap_unknown_text_is_not_vmware():
    import onboard_eligibility as oe
    for m in (f"沒有登入：{oe.CELL_TOO_MANY_WHY}", oe.JUDGE_ERROR_WHY, oe.NO_TARGET_WHY,
              f"VMware 設備不可納管，沒有登入：{oe.CELL_TOO_MANY_WHY}"):
        assert oe.audit_refusal_is_vmware("refused", m) is False, m


def test_gap_vmware_words_checked_before_marks():
    import onboard_eligibility as oe
    for m in (f"{oe.PTR_FAIL_ERROR}；ESXi 不可納管", "不自動納管：VMware 平台（ESXi／vCenter）",
              "無法確認能不能登入——VMware 設備不可納管"):
        assert oe.audit_refusal_is_vmware("refused", m) is True, m


def test_gap_marks_unreadable_is_vmware(monkeypatch):
    import onboard_eligibility as oe

    def _boom():
        raise RuntimeError("marks unreadable")
    monkeypatch.setattr(oe, "_auto_not_vmware_marks", _boom)
    assert oe.audit_refusal_is_vmware("refused", oe.PTR_FAIL_ERROR) is True, "字樣表讀不到要當 VMware（fail-closed）"


def _stored_old_style_esxi(c, ip, net_off):
    """模擬舊版：最新一筆 refused 一律當 VMware，存進收集分派結果（依稽核判 VMware 那句）。"""
    import onboard_eligibility as oe

    def _old(conn, ip_):
        got = conn.execute("SELECT stage, message, created_at FROM onboard_audit WHERE target_ip = ? ORDER BY id DESC LIMIT 1",
                           (ip_,)).fetchone()
        return dict(got) if got and got["stage"] == "refused" else None
    orig = oe.audit_vmware
    oe.audit_vmware = _old
    try:
        _dispatch(c, [ip])
    finally:
        oe.audit_vmware = orig
    import collect_dispatch as cd
    row = c.execute("SELECT not_onboardable_kind, message FROM collect_dispatch_result WHERE ip = ? ORDER BY id DESC LIMIT 1",
                    (ip,)).fetchone()
    assert row[0] == "esxi" and cd.AUDIT_VMWARE_MARK in row[1], "前提：存著舊版依稽核判的 VMware"


def test_gap_reopen_audit_esxi_rejudges_on_read(tmp_path, net_off):
    """存著的 VMware 已不成立 → 讀取時改回待辦，但要再跑一次讀取時的不納管重判（這裡：登記後來改成 ESXi）。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    c = _new_db(tmp_path, "g4.db")
    ip = "10.99.244.1"
    _host(c, "G1", ip)
    _audit(c, ip, 0, "refused", oe.PTR_FAIL_ERROR, trigger="auto")
    c.commit()
    _stored_old_style_esxi(c, ip, net_off)
    c.execute("UPDATE hardware SET os = 'Other Linux (64-bit)' WHERE ip = ?", (ip,))
    c.commit()
    r = _latest(c)[ip]
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "suspect", r


def test_gap_credential_outcome_old_non_vmware_refused_says_schedule_did_not_log_in(tmp_path):
    import collect_dispatch as cd
    import onboard_eligibility as oe
    c = _new_db(tmp_path, "g5.db")
    ip = "10.99.244.2"
    _audit(c, ip, 0, "refused", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）", trigger="auto")
    c.commit()
    st, msg, kind = cd._credential_outcome(c, ip, "原本的訊息")
    assert st == cd.STATUS_NEEDS_CREDENTIAL and kind is None and "排程自動納管上次沒有登入" in msg, (st, msg)


def test_gap_refused_auto_is_a_refused_stage_not_a_failure(tmp_path):
    import onboard_failures as of
    assert of.classify_reason("refused_auto", "DNS 異常，本輪不納管（解析不到 vc.example）") == of.REASON_NOT_ONBOARDABLE
    c = _new_db(tmp_path, "g6.db")
    _audit(c, "10.99.244.3", 0, "refused_auto", "反查失敗，下一輪再試", trigger="auto")
    c.commit()
    assert all(x["ip"] != "10.99.244.3" for x in of.current_failures(c, elsewhere={}))


def test_gap_short_reason_refused_auto_not_vmware():
    import onboard_failures as of
    import onboard_eligibility as oe
    for st, m in (("refused_auto", "DNS 異常，本輪不納管（解析不到 vc.example）"), ("refused_auto", oe.PTR_FAIL_ERROR),
                  ("refused", oe.PTR_FAIL_ERROR)):
        got = of.short_reason(st, m)
        assert got == of.SHORT_AUTO_REFUSED and got != of.SHORT_VMWARE, (st, m, got)
    assert of.short_reason("refused", "ESXi 不可納管，請改由 vCenter／RVTools 取得") == of.SHORT_VMWARE


def test_gap_last_attempts_short_label_follows_history(tmp_path):
    """最後一筆是排程未登入、但歷史裡有過 VMware 拒絕 → 短標籤講 VMware（同一支單一來源）。"""
    import onboard_failures as of
    import onboard_engine as eng
    c = _new_db(tmp_path, "g7.db")
    ip = "10.99.244.4"
    _audit(c, ip, 0, "refused", eng.ESXI_REFUSED_MESSAGE)
    _audit(c, ip, 0, "refused_auto", "反查失敗，下一輪再試", trigger="auto")
    c.commit()
    assert of.last_attempts(c, [ip])[ip]["fail"]["short"] == of.SHORT_VMWARE


def test_gap_no_probe_restores_on_exit():
    import manage_state
    seen = []
    with manage_state.no_probe():
        assert manage_state.probe_uname("10.99.244.5", runner=lambda h: seen.append(h) or "Linux") is None
    assert manage_state._NO_PROBE.get() is False, "離開 no_probe 一定要還原"
    assert manage_state.probe_uname("10.99.244.5", runner=lambda h: seen.append(h) or "Linux") == "Linux"
    with pytest.raises(ValueError):
        with manage_state.no_probe():
            raise ValueError("x")
    assert manage_state._NO_PROBE.get() is False, "例外離開也要還原"


# ───────────────────────── (7) 畫面與關卡同一個來源 ─────────────────────────

@pytest.mark.parametrize("route,alive,want", [("winrm", 1, "win_pending"), ("agent", 1, "needs_agent"),
                                              ("import", 0, "import_only"), ("ssh", 0, "import_only")])
def test_stale_audit_esxi_reopen_by_route(tmp_path, net_off, route, alive, want):
    import collect_dispatch as cd
    import onboard_eligibility as oe
    c = _new_db(tmp_path, "r7.db")
    ip = "10.99.245.1"
    _host(c, "R1", ip)
    _audit(c, ip, 0, "refused", oe.PTR_FAIL_ERROR, trigger="auto")
    c.commit()
    _stored_old_style_esxi(c, ip, net_off)
    c.execute("UPDATE collect_dispatch_result SET route = ?, alive = ? WHERE ip = ?", (route, alive, ip))
    c.commit()
    r = _latest(c)[ip]
    assert r["status"] == want and r.get("not_onboardable_kind") != "esxi", r
    assert oe.platform_refusal(c, ip, ip, "linux") is None


@pytest.mark.parametrize("vm_history", [True, False])
@pytest.mark.parametrize("alive", [0, 1])
def test_screen_and_gate_agree(tmp_path, net_off, vm_history, alive):
    """沒活著／活著的列：存著依稽核判的 VMware——畫面（ESXi 頁簽）跟關卡（platform_refusal）結論一樣。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_engine as eng
    c = _new_db(tmp_path, "agree.db")
    ip = "10.99.245.2"
    _host(c, "A2", ip)
    _audit(c, ip, 0, "refused", eng.ESXI_REFUSED_MESSAGE if vm_history else oe.PTR_FAIL_ERROR)
    c.commit()
    _stored_old_style_esxi(c, ip, net_off)
    _audit(c, ip, 0, "refused_auto", "反查失敗，下一輪再試", trigger="auto")
    c.execute("UPDATE collect_dispatch_result SET alive = ? WHERE ip = ?", (alive, ip))
    c.commit()
    r = _latest(c)[ip]
    gate = oe.platform_refusal(c, ip, ip, "linux")
    assert (r["tab"] == cd.TAB_ESXI) is vm_history, r
    assert bool(gate) is vm_history, gate


def test_stored_pending_row_upgraded_when_vmware_refusal_comes_later(tmp_path, net_off):
    """收集分派跑在 VMware 拒絕之前（存著待佈身分）→ 讀取時歸 ESXi，跟關卡一致。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_engine as eng
    c = _new_db(tmp_path, "up.db")
    ip = "10.99.245.3"
    _host(c, "U3", ip)
    c.commit()
    _dispatch(c, [ip])
    assert _latest(c)[ip]["tab"] == cd.TAB_SSH
    _audit(c, ip, 0, "refused", eng.ESXI_REFUSED_MESSAGE)
    c.commit()
    r = _latest(c)[ip]
    assert r["tab"] == cd.TAB_ESXI and oe.platform_refusal(c, ip, ip, "linux"), r


@pytest.mark.parametrize("text,hit", [
    ("Red Hat Enterprise Linux 8 (2023/05)", False), ("RHEL 8 (2023/5/1)", False), ("CentOS 7 (12/31/2023)", False),
    # W-FIX-U136c（I）：「12/31/23」沒有四位數年份＝不是明確日期，改判版本範圍（fail-closed，多擋不少擋）
    ("CentOS 7 (05/2023)", False), ("CentOS 7 (12/31/23)", True), ("Red Hat Enterprise Linux 5/6/7", True),
    ("CentOS 6/7 (64-bit)", True),
    ("CentOS 4/5 or later (64-bit)", True), ("Oracle Linux 10/11", True),
])
def test_version_range_not_dates(text, hit):
    import appliance_suspect as aps
    assert aps.multi_version(text) is hit
