"""W-FIX-U136c（測試缺口）：第三次審查 revF/mut.py 有 6 個突變沒有任何測試會紅（M01、M03、M05、M07、M09、M20）——各補一支會紅的。
全部假資料、假位址 10.99.x；只讀寫暫存庫，不連線。

  M01 成功列（ok=1）也算 VMware           → test_m01_success_row_never_vmware
  M03 refused_auto 一律不算               → test_m03_refused_auto_with_vmware_text_counts
  M05 DNS 句只看開頭就拿掉括號            → test_m05_dns_sentence_with_tail_keeps_vmware_word
  M07 Windows 列套一般規則                → test_m07_windows_rows_only_with_vmware_words
  （b_runner）疊成已納管的列不重判         → test_overlay_collected_still_rejudged_by_vmware_history
  M09 SQL 不撈 platform 含 esxi 的非 refused 列 → test_m09_platform_esxi_non_refused_row_counts
  M20 失敗清單不看歷史                    → test_m20_current_failures_uses_history
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

IP = "10.99.188.10"


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "gaps.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _audit(c, ip, *, ok=0, stage="refused", message="", platform="linux", trigger="manual"):
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output) "
              "VALUES (?,?,?,?,?,?,?,?,?)", (ip, platform, "admin", trigger, "tester", ok, stage, message, ""))
    c.commit()


def test_m01_success_row_never_vmware():
    import onboard_engine as eng
    for plat in ("linux", "esxi", "vmware"):
        assert oe.audit_row_is_vmware("refused", eng.ESXI_REFUSED_MESSAGE, plat, 1) is False
        assert oe.audit_row_is_vmware("refused", eng.ESXI_REFUSED_MESSAGE, plat, 0) is True


def test_m03_refused_auto_with_vmware_text_counts(conn):
    msg = "VMware 設備不可納管（依據：vCenter 名單）"
    assert oe.audit_row_is_vmware("refused_auto", msg, "linux", 0) is True
    assert oe.audit_row_is_vmware("refused_auto", oe.DNS_UNHEALTHY_ERROR, "linux", 0) is False
    _audit(conn, IP, stage="refused_auto", message=msg, trigger="auto")
    assert oe.audit_vmware(conn, IP)


@pytest.mark.parametrize("stage", ["refused", "refused_auto"])
def test_m05_dns_sentence_with_tail_keeps_vmware_word(stage):
    base = f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）"
    assert oe.audit_row_is_vmware(stage, base, "linux", 0) is False        # 整句是 DNS 句：括號裡的名稱不算證據
    tail = base + "｜VMware ESXi 不可納管"
    assert oe.audit_row_is_vmware(stage, tail, "linux", 0) is True          # 後面還有字：不是整句 DNS 句，VMware 字樣照算


def test_m07_windows_rows_only_with_vmware_words(conn):
    # 一般規則：認不得的 refused 也當 VMware；Windows 那套的紀錄只認帶 VMware 類字樣的（沒有字樣＝另有納管方式，不算）
    for i, msg in enumerate(("其他不認得的拒絕原因 xyz", "儲存設備——另有納管方式，不走 Windows 納管",
                             f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vcenter01.example）")):
        assert oe.audit_row_is_vmware("refused", msg, "linux", 0) is (i == 0)
        ip = f"10.99.188.{20 + i}"
        _audit(conn, ip, message=msg, platform="windows")
        assert oe.audit_vmware(conn, ip) is None, msg
    # W-FIX-U136d（D3，主管裁定）：Windows 列只認關卡自己寫的 VMware 拒絕句（固定開頭）——
    # 改前這裡驗「帶字樣就算」（「VMware 設備不可納管」「uname: VMkernel detected」），那兩句不是任何寫入點會寫進 Windows 列的格式，
    # 改成驗關卡格式算、任意字樣不算（完整格式表與誤中反例在 test_u136d_windows_rows.py）
    for i, (st, msg) in enumerate((("refused", "VMware 設備不可納管，沒有登入：依據：vCenter 名單"),
                                   ("refused", "VMware 平台（ESXi／vCenter）——另有納管方式；不登入、不納管"),
                                   ("refused_auto", "人工指定為「ESXi」——另有納管方式，不走 Linux／AIX 納管（a 於 b）"))):
        ip = f"10.99.188.{90 + i}"
        _audit(conn, ip, stage=st, message=msg, platform="Windows")
        assert oe.audit_vmware(conn, ip), msg
    for i, msg in enumerate(("VMware 設備不可納管", "uname: VMkernel detected")):
        ip = f"10.99.188.{95 + i}"
        _audit(conn, ip, message=msg, platform="Windows")
        assert oe.audit_vmware(conn, ip) is None, msg
    assert oe.windows_row_is_vmware("execute", "VMware") is False


def test_m09_platform_esxi_non_refused_row_counts(conn):
    _audit(conn, IP, stage="connect", message=oe.DNS_UNHEALTHY_ERROR, platform="esxi", trigger="auto")
    assert oe.audit_vmware(conn, IP), "platform 欄是 esxi 的列（舊版 ESXi 候選）不論階段都算"


def test_m20_current_failures_uses_history(conn):
    import onboard_engine as eng
    import onboard_failures as of
    _audit(conn, IP, message=eng.ESXI_REFUSED_MESSAGE)
    _audit(conn, IP, stage="execute", message="連線逾時（timed out）")       # 最後一筆是執行失敗
    rows = {r["ip"]: r for r in of.current_failures(conn, include_elsewhere=True)}
    assert rows[IP]["reason"] == of.REASON_NOT_ONBOARDABLE, rows[IP]
    assert IP not in {r["ip"] for r in of.current_failures(conn, elsewhere={})}


def test_overlay_collected_still_rejudged_by_vmware_history(conn):
    """讀取時疊成「已納管」的列（依成功稽核）：W-FIX-U136d（D2，主管裁定）——只有**最後一次納管成功之後**又出現 VMware 拒絕
    才改回 VMware；最後一次成功在 VMware 拒絕之後的照主線顯示已納管（W-FIX-U136c 那版一律重判，改了 6.1 頁簽口徑）。
    兩種先後都驗；先後規則的完整測試在 test_u136d_overlay_order.py。"""
    from datetime import datetime, timedelta

    import collect_dispatch as cd
    import onboard_engine as eng

    ip = "10.99.188.120"
    db.insert_hardware(conn, asset_serial="SN-OV", ip=ip, environment="測試", asset_status="使用中")
    cd.run_dispatch(conn, ip, prober=lambda _i: [22], ssh_prober=lambda _i: (False, "Permission denied (publickey)"))
    assert cd.latest_run(conn)["results"][0]["status"] in (cd.STATUS_NEEDS_CREDENTIAL, cd.STATUS_ONBOARD_FAILED)

    def at(m):
        return (datetime.now() + timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")

    for ok, stage, msg, when in ((0, "refused", eng.ESXI_REFUSED_MESSAGE, at(60)), (1, "verify", "x", at(61))):
        conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, ok, stage, message, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", (ip, "linux", "admin", "manual", ok, stage, msg, when))
    conn.commit()
    r = cd.latest_run(conn)["results"][0]
    assert r["status"] == cd.STATUS_COLLECTED, ("成功在 VMware 拒絕之後：照主線疊成已納管", r)
    # 最後一次成功之後又出現 VMware 拒絕 → 疊上的已納管改回 VMware
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, ok, stage, message, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?)", (ip, "linux", "admin", "manual", 0, "refused", eng.ESXI_REFUSED_MESSAGE, at(62)))
    conn.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = ? WHERE ip = ?", (at(61), ip))
    conn.commit()
    r = cd.latest_run(conn)["results"][0]
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi", r
    # 沒有 VMware 歷史的照舊疊成已納管（test_dispatch_overlay_onboarded 那條不受影響）
    conn.execute("DELETE FROM onboard_audit WHERE stage = 'refused'")
    conn.commit()
    assert cd.latest_run(conn)["results"][0]["status"] == cd.STATUS_COLLECTED

def test_windows_row_unknown_sentences_not_vmware():
    """判不出來那兩句（讀稽核出錯、反查失敗）裡有「VMware」字樣——寫在 Windows 列也不可算成 VMware（N23）。"""
    for why in (oe.AUDIT_READ_ERROR_WHY, oe.PTR_UNKNOWN_WHY):
        assert oe.windows_row_is_vmware("refused", why) is False, why
        assert oe.windows_row_is_vmware("refused_auto", f"沒有登入：{why}") is False, why


def test_read_error_row_message_is_unknown_sentence():
    """讀稽核出錯回的那一筆，message 就是判不出來那一句（N01：改回講 VMware 會被寫回稽核、永久當 VMware）。"""
    class _Broken:
        def execute(self, *a, **k):
            raise RuntimeError("disk I/O error")
    got = oe.audit_vmware(_Broken(), IP)
    assert got["error"] and got["message"] == oe.AUDIT_READ_ERROR_WHY
    assert oe.is_vmware_unknown_text(got["message"]) and not oe.is_vmware_text(got["message"])


@pytest.mark.parametrize("text", ["RHEL 7.9/8.6", "Ubuntu 18.04/20.04", "App 2016.1/2019.2", "Ver 3.2020/5", "X 1.12/2023"])
def test_dotted_version_ranges_are_multi(text):
    """帶小數點的版本範圍（N16：版本字樣不認「.數字」時，後三筆會被切成「1/2019」「2020/5」「12/2023」當日期而放行）。"""
    import appliance_suspect
    assert appliance_suspect.multi_version(text) is True