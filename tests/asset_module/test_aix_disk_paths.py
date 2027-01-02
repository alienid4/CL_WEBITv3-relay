"""G4 線 D：AIX hdisk 路徑／Volume Serial、網卡位置碼與 EtherChannel 假冗餘（2026-12-10）。

假輸出照真機指令的格式自造（主機名、序號、WWPN、IP 全是假的；例子 IP 一律 10.99.x）。
鎖住的事：
1. 一台只開一次 SSH（迴圈在目標機上跑，不是每顆 hdisk 一次）
2. 腳本只含唯讀白名單指令；白名單以外的一律擋下、不送出
3. lsmpio 權限不足＝只收到一半，講缺哪一部分、影響哪幾項，不讓整台失敗
4. EtherChannel 兩埠同一張實體卡＝假冗餘（同卡）
5. 資料表可重跑建立；重收整份替換、沒收到的那部分保留上一次
"""
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import aix_disk_paths as A  # noqa: E402

UID0 = "600507680AAA00000000000000000001"
UID5 = "600507680AAA00000000000000000005"


def _disk(name, lspath, lsmpio, uid, lsmpio_rc=0):
    return (f"@@DISK {name}\n@@SEC lspath\n{lspath}\n@@RC 0\n"
            f"@@SEC lsmpio\n{lsmpio}\n@@RC {lsmpio_rc}\n"
            f"@@SEC unique_id\n{uid}\n@@RC 0\n")


def _lsmpio(name, serial, vol):
    return (f"Device:  {name}\n"
            "           Vendor Id:  IBM\n"
            "          Product Id:  2145\n"
            "            Capacity:  300.00GiB\n"
            f"         Volume Name:  {vol}\n"
            f"       Volume Serial:  {serial} (Page 83 NAA)\n")


LSPATH0 = ("hdisk0:fscsi0:500507680aaa0e21,0:Available:Enabled\n"
           "hdisk0:fscsi0:500507680aaa0dcd,0:Available:Enabled\n"
           "hdisk0:fscsi2:500507680aaa1e21,0:Available:Enabled\n"
           "hdisk0:fscsi2:500507680aaa1dcd,0:Available:Enabled")
# hdisk5：4 條只剩 1 條活著（另 3 條 Failed／Missing）
LSPATH5 = ("hdisk5:fscsi0:500507680aaa0e21,1000000000000:Available:Enabled\n"
           "hdisk5:fscsi0:500507680aaa0dcd,1000000000000:Available:Failed\n"
           "hdisk5:fscsi2:500507680aaa1e21,1000000000000:Missing:Missing\n"
           "hdisk5:fscsi2:500507680aaa1dcd,1000000000000:Available:Disabled")

LSDEV_DISK = ("hdisk0 Available 00-00-02 MPIO IBM 2145 FC Disk\n"
              "hdisk1 Available 01-00    NVMe 4K Flash Disk\n"
              "hdisk5 Available 00-00-02 MPIO IBM 2145 FC Disk")
LSDEV_ADAPTER = ("ent0  Available 00-00 4-Port Gigabit Ethernet PCI-Express Adapter (e414571614102004)\n"
                 "ent1  Available 00-01 4-Port Gigabit Ethernet PCI-Express Adapter (e414571614102004)\n"
                 "ent4  Available 01-00 4-Port Gigabit Ethernet PCI-Express Adapter (e414571614102004)\n"
                 "ent5  Available 00-02 4-Port Gigabit Ethernet PCI-Express Adapter (e414571614102004)\n"
                 "ent8  Available       EtherChannel / IEEE 802.3ad Link Aggregation\n"
                 "ent9  Available       EtherChannel / IEEE 802.3ad Link Aggregation\n"
                 "fcs0  Available 02-00 PCIe3 2-Port 32Gb FC Adapter (df1000e314101506)")
LOC = "U78DA.ND0.FAKE001-P0"


def _ent(name, loc, attrs):
    lscfg = (f"  {name}             {loc}  4-Port Gigabit Ethernet PCI-Express Adapter (e414571614102004)\n"
             "        Network Address.............FACE00000001\n") if loc else \
            f"  {name}             EtherChannel / IEEE 802.3ad Link Aggregation\n"
    return f"@@ENT {name}\n@@SEC lscfg\n{lscfg}@@RC 0\n@@SEC lsattr\n{attrs}\n@@RC 0\n"


def fake_output(lsmpio_denied=False):
    uid0 = f"unique_id 33213{UID0}04214503IBMfcp Unique device identifier False"
    uid5 = f"unique_id 33213{UID5}04214503IBMfcp Unique device identifier False"
    denied = "lsmpio: 0514-031 Permission denied (must be root)"
    out = ["@@BEGIN webit3-aix-paths 1", "@@SEC lsdev_disk", LSDEV_DISK, "@@RC 0"]
    out.append(_disk("hdisk0", LSPATH0, denied if lsmpio_denied else _lsmpio("hdisk0", UID0, "fake01_rootvg"),
                     uid0, 1 if lsmpio_denied else 0))
    out.append(_disk("hdisk1", "", "lsmpio: hdisk1 is not an MPIO device", "unique_id 1 Unique device identifier False", 1))
    out.append(_disk("hdisk5", LSPATH5, denied if lsmpio_denied else _lsmpio("hdisk5", UID5, "fake01_uvg"),
                     uid5, 1 if lsmpio_denied else 0))
    out += ["@@SEC lsdev_adapter", LSDEV_ADAPTER, "@@RC 0"]
    out.append(_ent("ent0", f"{LOC}-C1-T1", "media_speed Auto_Negotiation Media speed True"))
    out.append(_ent("ent1", f"{LOC}-C1-T2", "media_speed Auto_Negotiation Media speed True"))
    out.append(_ent("ent4", f"{LOC}-C8-T1", "media_speed Auto_Negotiation Media speed True"))
    out.append(_ent("ent5", f"{LOC}-C1-T3", "media_speed Auto_Negotiation Media speed True"))
    # ent8＝ent0+ent4（跨 C1、C8 兩張卡）；ent9＝ent1+ent5（都在 C1）→ 假冗餘
    out.append(_ent("ent8", None, "adapter_names ent0,ent4 EtherChannel Adapters True\n"
                                  "backup_adapter NONE Adapter used when whole channel fails True\n"
                                  "mode 8023ad EtherChannel mode of operation True"))
    out.append(_ent("ent9", None, "adapter_names ent1,ent5 EtherChannel Adapters True\n"
                                  "backup_adapter NONE Adapter used when whole channel fails True\n"
                                  "mode 8023ad EtherChannel mode of operation True"))
    out.append("@@END")
    return "\n".join(out) + "\n"


class CountingRunner:
    def __init__(self, out):
        self.out = out
        self.calls = []

    def __call__(self, host, cmd):
        self.calls.append((host, cmd))
        return self.out


def _conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    return c


# ═══ 1. 單一 SSH、ksh -s stdin 純文字 ═══════════════════════════════

def test_一台只開一次SSH_且走_ksh_stdin_純文字():
    run = CountingRunner(fake_output())
    res = A.collect(run, "10.99.1.12")
    assert len(run.calls) == 1, "每顆 hdisk 各開一次 SSH 會把目標機連線數放大"
    cmd = run.calls[0][1]
    assert cmd.startswith("LC_ALL=C LANG=C ksh -s <<'WEBIT3_AIX_PATHS_EOF'\n")   # D#3 固定英文輸出
    assert cmd.rstrip().endswith("WEBIT3_AIX_PATHS_EOF")
    assert "base64" not in cmd and "sshpass" not in cmd and "sudo" not in cmd
    assert "for d in" in cmd and "for e in" in cmd          # 迴圈在目標機上跑
    assert res["state"] == "正常"


def test_腳本只用到官方查證過的唯讀指令():
    used = set(A.script_commands(A.SCRIPT))
    assert used <= A.READONLY_COMMANDS
    assert {"lsdev", "lspath", "lsmpio", "lsattr", "lscfg"} <= used
    assert 'lspath -l "$d" -F "name:parent:connection:path_status:status"' in A.SCRIPT


# ═══ 2. 白名單：非白名單必擋 ════════════════════════════════════════

@pytest.mark.parametrize("bad", [
    'chdev -l "$d" -a reserve_policy=no_reserve',
    'rmdev -dl hdisk9',
    'cfgmgr',
    'for d in `chpath -l hdisk0 -s disable`; do echo x; done',
    'lsdev -Cc disk | sudo tee /tmp/x',
    'echo abc | base64 -d',
    'lsdev -Cc disk > /tmp/out.txt',
    'lspath -l hdisk0; rm -f /etc/hosts',
    # D#1 檢核指出的繞法：雙引號裡的子指令、$( )、單一 &、單引號、反斜線、here-doc 結尾標記
    'echo "$(chdev -l hdisk0 -a pv=clear)"',
    'echo "`rm -f /tmp/x`"',
    'echo $(cfgmgr)',
    'echo ok & chdev -l hdisk0 -a pv=clear',
    "echo 'x' ",
    'echo ok \\\n; rm x',
    'echo "$HOME"',
    'echo $d',
    'WEBIT3_AIX_PATHS_EOF',
    'for x in a b; do echo "$x"; done',
])
def test_非白名單與繞過語法一律擋下(bad):
    script = A.SCRIPT.replace('echo "@@END"', bad + '\necho "@@END"')
    with pytest.raises(ValueError):
        A.validate_script(script)


def test_只送固定常數樣板_不接受外部腳本():
    """D#1：build_command 不收參數；就算有人改了模組上的 SCRIPT 名字，送出的仍是常數 _SCRIPT。"""
    with pytest.raises(TypeError):
        A.build_command("cfgmgr")                       # noqa
    orig = A.SCRIPT
    try:
        A.SCRIPT = 'cfgmgr\necho "@@END"'
        run = CountingRunner(fake_output())
        A.collect(run, "10.99.1.12")
        assert "cfgmgr" not in run.calls[0][1]
    finally:
        A.SCRIPT = orig


def test_正本腳本過白名單():
    A.validate_script(A.SCRIPT)


# ═══ 3. 解析 ═════════════════════════════════════════════════════

def test_路徑解析_活著的數量與目標WWPN正規化():
    res = A.build_result(fake_output())
    d = {h["hdisk"]: h for h in res["hdisks"]}
    assert d["hdisk0"]["path_total"] == 4 and d["hdisk0"]["path_alive"] == 4 and d["hdisk0"]["verdict"] == "正常"
    assert d["hdisk5"]["path_total"] == 4 and d["hdisk5"]["path_alive"] == 1 and d["hdisk5"]["verdict"] == "路徑不足"
    assert d["hdisk1"]["is_san"] == 0 and d["hdisk1"]["verdict"] == "本機碟"
    p = [x for x in res["paths"] if x["hdisk"] == "hdisk5"]
    assert {x["parent"] for x in p} == {"fscsi0", "fscsi2"}
    assert p[0]["target_wwpn"] == "500507680aaa0e21" and p[0]["lun_id"] == "1000000000000"


def test_對應鍵_優先用_Volume_Serial_退回_unique_id():
    res = A.build_result(fake_output())
    d = {h["hdisk"]: h for h in res["hdisks"]}
    assert d["hdisk0"]["uid_key"] == UID0.lower() and d["hdisk0"]["uid_source"] == "lsmpio Volume Serial"
    res2 = A.build_result(fake_output(lsmpio_denied=True))
    d2 = {h["hdisk"]: h for h in res2["hdisks"]}
    assert d2["hdisk0"]["volume_serial"] is None
    assert d2["hdisk0"]["uid_key"] == UID0.lower() and d2["hdisk0"]["uid_source"] == "unique_id"


@pytest.mark.parametrize("raw,want", [
    ("50:05:07:68:0A:AA:0E:21", "500507680aaa0e21"),
    ("0x500507680AAA0E21", "500507680aaa0e21"),
    ("500507680aaa0e21", "500507680aaa0e21"),
    ("not-a-wwpn", None),
    ("", None),
])
def test_WWPN正規化_小寫去冒號(raw, want):
    assert A.norm_wwpn(raw) == want


def test_unique_id_擷取規則():
    assert A.uid_from_unique_id(f"33213{UID0}04214503IBMfcp") == UID0.lower()
    assert A.uid_from_unique_id("3321F" + "6" + "0" * 31 + "04214503IBMfcp") == "6" + "0" * 31
    assert A.uid_from_unique_id("1") is None
    assert A.uid_from_volume_serial(f"{UID0} (Page 83 NAA)") == UID0.lower()
    assert A.uid_from_volume_serial("garbage") is None


# ═══ 4. 只收到一半 ═══════════════════════════════════════════════

def test_lsmpio權限不足_只收到一半_講缺哪一部分_不讓整台失敗():
    res = A.build_result(fake_output(lsmpio_denied=True))
    assert res["state"] == "只收到一半"
    assert "lsmpio" in res["missing"]
    why = res["missing"]["lsmpio"]
    assert "權限不足" in why and "hdisk0" in why and "hdisk5" in why and "Volume Serial" in why
    assert "hdisk1" not in why, "本機 NVMe 沒有 lsmpio 是正常的，不可以算缺"
    # 路徑照樣收到
    assert {h["hdisk"]: h["path_alive"] for h in res["hdisks"]}["hdisk5"] == 1
    assert res["disk_ok"] and res["nic_ok"]


def test_腳本根本沒跑起來_要講沒收到():
    res = A.build_result("")
    assert res["state"] == "沒收到" and res["missing"]
    assert not res["disk_ok"] and not res["nic_ok"]


# ═══ 5. 網卡位置碼與假冗餘 ════════════════════════════════════════

def test_LACP兩埠同一張卡_標假冗餘():
    res = A.build_result(fake_output())
    n = {x["ent"]: x for x in res["nics"]}
    assert n["ent0"]["card"] == f"{LOC}-C1" and n["ent4"]["card"] == f"{LOC}-C8"
    assert n["ent8"]["kind"] == "EtherChannel" and n["ent8"]["members"] == "ent0,ent4"
    assert n["ent8"]["redundancy"] == "跨卡"
    assert n["ent9"]["redundancy"] == "假冗餘（同卡）"
    assert n["ent1"]["etherchannel"] == "ent9" and n["ent1"]["redundancy"] == "假冗餘（同卡）"
    assert n["ent9"]["ec_mode"] == "8023ad"


@pytest.mark.parametrize("members,locs,want", [
    (["ent0"], {"ent0": "U1-P0-C1-T1"}, "單埠（無冗餘）"),
    (["ent0", "ent1"], {"ent0": "U1-P0-C1-T1", "ent1": None}, "無法判定（缺位置碼）"),
    (["ent0", "ent1"], {"ent0": "U1-V3-C2-T1", "ent1": "U1-V3-C3-T1"}, "虛擬網卡（冗餘看 VIOS）"),
    (["ent0", "ent1"], {"ent0": "U1-P0-C1-T1", "ent1": "U1-P0-C1-T4"}, "假冗餘（同卡）"),
])
def test_冗餘判定邊界(members, locs, want):
    assert A.judge_etherchannel(members, locs) == want


# ═══ 6. 落庫：可重跑、整份替換、沒收到的保留 ═════════════════════════

def test_建表可重跑_落庫與讀取():
    c = _conn()
    A.ensure_tables(c)
    A.ensure_tables(c)                       # 重跑不炸
    r = A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    assert r["hdisks"] == 3 and r["paths"] == 8 and r["state"] == "正常"
    data = A.read(c, ["FAKE-SN-1"])
    assert [h["hdisk"] for h in data["hdisks"]] == ["hdisk0", "hdisk1", "hdisk5"]
    assert all(h["collected_at"] for h in data["hdisks"] + data["paths"] + data["nics"])
    assert A.path_count_mismatches(c) == []
    # 再收一次：整份替換，不會變兩倍
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    assert c.execute("SELECT count(*) FROM aix_hdisk_path").fetchone()[0] == 8
    assert c.execute("SELECT count(*) FROM aix_hdisk").fetchone()[0] == 3


def test_沒收到的那部分保留上一次():
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    A.store(c, "FAKE-SN-1", {**A.build_result(""), "raw": ""})
    assert c.execute("SELECT count(*) FROM aix_hdisk").fetchone()[0] == 3
    assert A.read(c, ["FAKE-SN-1"])["state"] == "沒收到"


def test_讀取路徑不建表_表不在回_None():
    c = _conn()
    assert A.read(c, ["FAKE-SN-1"]) is None
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'aix_%'").fetchone()[0] == 0
    assert A.path_count_mismatches(c) == []


def test_不變式抓得到_加總跟下鑽不一致():
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    c.execute("UPDATE aix_hdisk SET path_alive = 3 WHERE hdisk = 'hdisk5'")
    assert A.path_count_mismatches(c)


# ═══ 7. 收集主迴圈接線：AIX 才跑、失敗不中斷、講原因 ══════════════════

def test_收集主迴圈_AIX才跑_失敗要講原因(monkeypatch):
    import host_spec_collector as H

    c = _conn()
    notes: dict = {}
    H._collect_aix_paths(c, CountingRunner(fake_output(lsmpio_denied=True)), "10.99.1.12", "FAKE-SN-1", notes)
    assert "只收到一半" in notes["FAKE-SN-1"]["aix_paths"] and "lsmpio" in notes["FAKE-SN-1"]["aix_paths"]

    def boom(*a, **k):
        raise RuntimeError("ssh 斷線")
    monkeypatch.setattr(A, "collect_and_store", boom)
    notes2: dict = {}
    H._collect_aix_paths(c, None, "10.99.1.12", "FAKE-SN-2", notes2)
    assert "收集失敗" in notes2["FAKE-SN-2"]["aix_paths"]


def test_主機履歷段落_不是AIX又沒收過就不顯示_有資料標路徑不足():
    import v2_sections as vs

    class Ctx:
        def __init__(self, conn, os_):
            self.conn, self.serials, self.rows = conn, ["FAKE-SN-1"], [{"os": os_}]

        def onboarded(self):
            return True

        def for_host(self, kind):
            return None

    c = _conn()
    assert vs.s_aix_paths(Ctx(c, "Red Hat Enterprise Linux 9.4")).get("na") is True
    assert vs.s_aix_nics(Ctx(c, "Red Hat Enterprise Linux 9.4")).get("na") is True
    sec = vs.s_aix_paths(Ctx(c, "7200-05-09-2446"))
    assert not sec.get("na") and sec["unknown"]
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    sec = vs.s_aix_paths(Ctx(c, "7200-05-09-2446"))
    rows = {r["hdisk"]: r for r in sec["rows"]}
    assert rows["hdisk5"]["verdict"] == "路徑不足" and rows["hdisk5"]["verdict_tone"] == "bad"
    assert sec["count"] == 3 and "路徑不足 1 顆" in sec["note"]
    assert any(col.get("tone") for col in sec["cols"])
    nic = vs.s_aix_nics(Ctx(c, "7200-05-09-2446"))
    assert {r["ent"]: r["redundancy"] for r in nic["rows"]}["ent9"] == "假冗餘（同卡）"
    assert "假冗餘 1 組" in nic["note"]


# ═══ Antigravity 檢核 D#2～#12 ══════════════════════════════════════

def test_D2_沒有RC或沒有END_算截斷_不判正常也不覆寫舊資料():
    full = fake_output()
    cut = full[:full.index("hdisk5:fscsi0:500507680aaa0dcd")]      # 斷在 hdisk5 的 lspath 中間
    res = A.build_result(cut)
    assert res["state"] == "只收到一半" and "完整性" in res["missing"]
    assert not res["disk_ok"] and not res["nic_ok"]
    assert A._sec_state("hdisk0 Available", None) == "truncated"
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(full), "raw": "x"})
    A.store(c, "FAKE-SN-1", {**res, "raw": cut})
    assert c.execute("SELECT count(*) FROM aix_hdisk").fetchone()[0] == 3
    assert {r["hdisk"]: r["path_alive"] for r in c.execute("SELECT hdisk, path_alive FROM aix_hdisk")}["hdisk5"] == 1
    assert A.read(c, ["FAKE-SN-1"])["state"] == "只收到一半"


def test_D4_lsattr網卡失敗_列入缺漏_不可以默默變0組():
    out = fake_output().replace(
        "@@SEC lsattr\nadapter_names ent1,ent5 EtherChannel Adapters True\n"
        "backup_adapter NONE Adapter used when whole channel fails True\n"
        "mode 8023ad EtherChannel mode of operation True\n@@RC 0",
        "@@SEC lsattr\nlsattr: 0514-031 Permission denied\n@@RC 1")
    assert out != fake_output(), "假輸出沒有換到，測試會變空測"
    res = A.build_result(out)
    assert res["state"] == "只收到一半"
    assert "網卡屬性" in res["missing"] and "ent9" in res["missing"]["網卡屬性"]
    assert "權限不足" in res["missing"]["網卡屬性"]


def test_D5_未收到不可以寫成沒有路徑不足():
    import v2_sections as vs

    class Ctx:
        conn, serials, rows = None, ["FAKE-SN-1"], [{"os": "7200-05-09-2446"}]

        def onboarded(self):
            return True

        def for_host(self, kind):
            return None

    out = fake_output().replace("@@SEC lspath\n" + LSPATH0 + "\n@@RC 0",
                                "@@SEC lspath\nlspath: 0514-031 Permission denied\n@@RC 1")
    assert out != fake_output(), "假輸出沒有換到，測試會變空測"
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(out), "raw": "x"})
    ctx = Ctx()
    ctx.conn = c
    sec = vs.s_aix_paths(ctx)
    assert "未收到 1 顆（路徑不足狀態不明）" in sec["note"] and "沒有路徑不足" not in sec["note"]


def test_D6_SRIOV邏輯埠尾碼歸到同一張卡():
    assert A.card_of("U78DA.ND0.FAKE001-P1-C2-T1-S1") == "U78DA.ND0.FAKE001-P1-C2"
    assert A.card_of("U78DA.ND0.FAKE001-P1-C2-T2-S3") == "U78DA.ND0.FAKE001-P1-C2"
    assert A.judge_etherchannel(["ent0", "ent1"], {"ent0": "U1-P1-C2-T1-S1", "ent1": "U1-P1-C2-T2-S1"}) == "假冗餘（同卡）"


def test_D7_vSCSI碟不是本機碟_lspath沒收到也不推成本機碟():
    out = fake_output().replace(
        "hdisk1 Available 01-00    NVMe 4K Flash Disk", "hdisk1 Available       Virtual SCSI Disk Drive").replace(
        "@@DISK hdisk1\n@@SEC lspath\n\n@@RC 0", "@@DISK hdisk1\n@@SEC lspath\nhdisk1:vscsi0:810000000000:Available:Enabled\n@@RC 0")
    assert out != fake_output(), "假輸出沒有換到，測試會變空測"
    d = {h["hdisk"]: h for h in A.build_result(out)["hdisks"]}
    assert d["hdisk1"]["is_san"] == 1 and d["hdisk1"]["verdict"] == "路徑不足"
    assert A._is_local_disk({"description": "NVMe 4K Flash Disk"}, [], lspath_ok=False) is False
    assert A._is_local_disk({"description": "NVMe 4K Flash Disk"}, [], lspath_ok=True) is True


def test_D8_排程進入盤中就不連線(monkeypatch):
    import host_spec_collector as H
    import quiet_window

    monkeypatch.setattr(quiet_window, "checkpoint", lambda conn, entry, *a, **k: False)
    run = CountingRunner(fake_output())
    notes: dict = {}
    H._collect_aix_paths(_conn(), run, "10.99.1.12", "FAKE-SN-1", notes, scheduled=True)
    assert run.calls == [] and "盤中" in notes["FAKE-SN-1"]["aix_paths"]
    H._collect_aix_paths(_conn(), run, "10.99.1.12", "FAKE-SN-1", {}, scheduled=False)   # 人工按鈕照舊不查
    assert len(run.calls) == 1


def test_D9_例外要寫進庫_明細保留上一次(monkeypatch):
    import host_spec_collector as H

    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})

    def boom(*a, **k):
        raise RuntimeError("ssh 斷線")
    monkeypatch.setattr(A, "collect_and_store", boom)
    H._collect_aix_paths(c, None, "10.99.1.12", "FAKE-SN-1", {})
    data = A.read(c, ["FAKE-SN-1"])
    assert data["state"] == "失敗" and "ssh 斷線" in data["missing"]["全部"]
    assert len(data["hdisks"]) == 3


def test_D10_EtherChannel偽裝置lscfg空輸出不算缺():
    out = fake_output().replace("  ent9             EtherChannel / IEEE 802.3ad Link Aggregation\n@@RC 0",
                                "@@RC 0")
    assert out != fake_output(), "假輸出沒有換到，測試會變空測"
    res = A.build_result(out)
    assert "網卡位置碼" not in res["missing"] and res["state"] == "正常"
    assert {n["ent"]: n["redundancy"] for n in res["nics"]}["ent9"] == "假冗餘（同卡）"


def test_D11_lsattr空值不可以吃到說明欄():
    assert A.parse_unique_id("unique_id  Unique device identifier False") is None
    # 第一個 backup_adapter 是 ent8 的：值變空白，第二欄會吃到說明欄的 "Adapter"
    out = fake_output().replace("backup_adapter NONE", "backup_adapter ", 1)
    assert out != fake_output(), "假輸出沒有換到，測試會變空測"
    n = {x["ent"]: x for x in A.build_result(out)["nics"]}
    assert n["ent8"]["members"] == "ent0,ent4" and n["ent8"]["redundancy"] == "跨卡"


def test_D12_只吞表不存在_其他資料庫錯誤照實拋出():
    class Bad:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("database is locked")
    with pytest.raises(sqlite3.OperationalError):
        A.read(Bad(), ["FAKE-SN-1"])
    with pytest.raises(sqlite3.OperationalError):
        A.path_count_mismatches(Bad())


def test_U49_FlashSystem大寫vdisk_UID跟AIX_uid_key對得上():
    import flash_parse  # noqa: F401  (確認同一環境可載入)
    flash_uid = UID0.upper()                      # flash_parse 入庫一律大寫
    assert A.uid_key_of_flash(flash_uid) == A.uid_from_volume_serial(UID0) == UID0.lower()
    assert A.uid_key_of_flash("not-a-uid") is None and A.uid_key_of_flash(None) is None
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE v(vdisk_uid TEXT)"); conn.execute("CREATE TABLE h(uid_key TEXT)")
    conn.execute("INSERT INTO v VALUES (?)", (flash_uid,)); conn.execute("INSERT INTO h VALUES (?)", (UID0.lower(),))
    assert conn.execute("SELECT count(*) FROM v JOIN h ON lower(v.vdisk_uid) = h.uid_key").fetchone()[0] == 1


# ═══ 2026-12-11 獨立審查第 4、5 點 ═══════════════════════════════════

class TimeoutRunner:
    """模擬 manage_state.SSHRunner：有 run_timeout／last；逾時回空字串、last 記逾時原因。"""

    def __init__(self, out="", rc=None, err="逾時（20 秒內沒有回應）"):
        self.run_timeout = None
        self.timeout = 10
        self.out, self.rc, self.err = out, rc, err
        self.seen_timeout = None
        self.last = None

    def __call__(self, host, cmd):
        self.seen_timeout = self.run_timeout
        self.last = {"rc": self.rc, "err": self.err}
        return self.out


def test_審查4_這支呼叫用較長時限_呼叫完還原_不動共用預設():
    r = TimeoutRunner(out=fake_output(), rc=0, err="")
    A.collect(r, "10.99.1.5")
    assert r.seen_timeout == A.AIX_PATHS_RUN_TIMEOUT >= 180
    assert r.run_timeout is None                    # 還原：同一個 runner 之後的其他收集照原本時限
    import manage_state
    assert manage_state.SSHRunner("k").run_timeout is None   # 共用預設沒被改


def test_審查4_逾時要講逾時_不可以說腳本沒開始():
    res = A.collect(TimeoutRunner(), "10.99.1.5")
    assert res["state"] == "失敗"
    assert res["missing"]["全部"].startswith("逾時") and "沒有開始執行" not in res["missing"]["全部"]
    res2 = A.collect(TimeoutRunner(rc=255, err="ssh: connect to host 10.99.1.5 port 22: Connection refused"), "10.99.1.5")
    assert res2["missing"]["全部"].startswith("連不上")
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    A.store(c, "FAKE-SN-1", res)                   # 逾時：明細維持上一次
    assert c.execute("SELECT count(*) FROM aix_hdisk_path").fetchone()[0] == 8
    assert A.read(c, ["FAKE-SN-1"])["state"] == "失敗"


def test_審查5_lsmpio被拒_沿用那顆上次的Volume_Serial_對接鍵不被洗掉():
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output(lsmpio_denied=True)), "raw": "x"})
    h = {r["hdisk"]: dict(r) for r in c.execute("SELECT * FROM aix_hdisk")}
    assert h["hdisk0"]["volume_serial"].startswith(UID0) and h["hdisk0"]["uid_key"] == UID0.lower()
    assert h["hdisk0"]["uid_source"] == "lsmpio Volume Serial" and "沿用上次" in h["hdisk0"]["missing"]
    assert A.path_count_mismatches(c) == []


def _no_lspath(out: str) -> str:
    """把每顆 hdisk 的 lspath 段換成權限不足（離開碼 1）。"""
    import re as _re
    return _re.sub(r"@@SEC lspath\n.*?@@RC 0\n", "@@SEC lspath\nlspath: 0514-031 Permission denied\n@@RC 1\n", out, flags=_re.S)


def test_審查5_lspath全部被拒_不刪路徑_路徑數沿用上次_加總仍等於下鑽():
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(fake_output()), "raw": "x"})
    res = A.build_result(_no_lspath(fake_output()))
    assert res["disk_ok"] and "lspath" in res["missing"]
    A.store(c, "FAKE-SN-1", {**res, "raw": "x"})
    assert c.execute("SELECT count(*) FROM aix_hdisk_path").fetchone()[0] == 8      # 沒被洗掉
    h = {r["hdisk"]: dict(r) for r in c.execute("SELECT * FROM aix_hdisk")}
    assert (h["hdisk5"]["path_alive"], h["hdisk5"]["path_total"]) == (1, 4) and h["hdisk5"]["verdict"] == "路徑不足"
    assert "路徑沿用上次" in h["hdisk5"]["missing"]
    assert A.path_count_mismatches(c) == []


def test_審查5_從沒收過的那顆_沒收到仍是不知道():
    c = _conn()
    A.store(c, "FAKE-SN-1", {**A.build_result(_no_lspath(fake_output())), "raw": "x"})
    h = {r["hdisk"]: dict(r) for r in c.execute("SELECT * FROM aix_hdisk")}
    assert h["hdisk5"]["path_total"] is None and h["hdisk5"]["verdict"] == "未收到"
    assert c.execute("SELECT count(*) FROM aix_hdisk_path").fetchone()[0] == 0
