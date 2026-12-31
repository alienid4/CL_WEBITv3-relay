"""HMC 加收 G2（虛擬 FC／WWPN）、G10（CPU 用量／共用池）、G11（虛擬網卡／SEA／韌體）、G12（目前／設定檔）、G13（實體卡／設定檔）
與 HMC 排程收集（J13）。全部自造假輸出（假名、10.99.x），不連任何設備。"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import hmc_collector  # noqa: E402
import hmc_parse  # noqa: E402
import hmc_schedule  # noqa: E402
import onboard_engine  # noqa: E402
import quiet_window as qw  # noqa: E402

SYS = "Server-9999-99X-FAKE001"
SYS2 = "Server-9999-99X-FAKE002"
SENTINEL = "pw-SENTINEL-77"

OUT = {
    "lshmc -V": 'version= Version: 10\n Release: 3\n',
    "lssyscfg -r sys": (f"name={SYS},type_model=9999-99X,serial_num=FAKE001,state=Operating\n"
                        f"name={SYS2},type_model=9999-98X,serial_num=FAKE002,state=Operating\n"),
    f"lssyscfg -r lpar -m {SYS}": ("name=vios1,lpar_id=1,lpar_env=vioserver,state=Running,os_version=VIOS 3.1.4.50,curr_profile=normal,default_profile=normal\n"
                                   "name=vios2,lpar_id=2,lpar_env=vioserver,state=Running,os_version=VIOS 3.1.4.50,curr_profile=normal,default_profile=normal\n"
                                   "name=aixA,lpar_id=3,lpar_env=aixlinux,state=Running,os_version=AIX 7.2,curr_profile=normal,default_profile=normal\n"
                                   "name=aixB_DR,lpar_id=4,lpar_env=aixlinux,state=Not Activated,os_version=Unknown,curr_profile=,default_profile=prod\n"),
    f"lshwres -r proc -m {SYS} --level lpar": (
        "lpar_name=vios1,lpar_id=1,curr_proc_mode=shared,curr_proc_units=1.0,curr_procs=2,curr_sharing_mode=uncap,curr_uncap_weight=255,curr_max_proc_units=2.0,curr_shared_proc_pool_name=DefaultPool\n"
        "lpar_name=vios2,lpar_id=2,curr_proc_mode=shared,curr_proc_units=1.0,curr_procs=2,curr_sharing_mode=uncap,curr_uncap_weight=255\n"
        "lpar_name=aixA,lpar_id=3,curr_proc_mode=shared,curr_proc_units=2.0,curr_procs=4,curr_sharing_mode=uncap,curr_uncap_weight=128,curr_max_proc_units=4.0\n"
        "lpar_name=aixB_DR,lpar_id=4,curr_proc_mode=shared,curr_proc_units=0.0,curr_procs=0\n"),
    f"lshwres -r mem -m {SYS} --level lpar": ("lpar_name=vios1,lpar_id=1,curr_mem=8192\nlpar_name=vios2,lpar_id=2,curr_mem=8192\n"
                                              "lpar_name=aixA,lpar_id=3,curr_mem=32768\nlpar_name=aixB_DR,lpar_id=4,curr_mem=0\n"),
    f"lshwres -r virtualio --rsubtype fc --level lpar -m {SYS}": (
        'lpar_name=aixA,lpar_id=3,slot_num=10,adapter_type=client,remote_lpar_id=1,remote_lpar_name=vios1,remote_slot_num=30,"wwpns=C0:50:76:00:AA:00:00:04,c0507600aa000005"\n'
        'lpar_name=aixA,lpar_id=3,slot_num=11,adapter_type=client,remote_lpar_id=2,remote_lpar_name=vios2,remote_slot_num=31,"wwpns=c0507600aa00000a,c0507600aa00000b"\n'
        'lpar_name=vios1,lpar_id=1,slot_num=30,adapter_type=server,remote_lpar_id=3,remote_lpar_name=aixA,remote_slot_num=10\n'),
    f"lsnportlogin -m {SYS}": ("lpar_name=aixA,lpar_id=3,slot_num=10,wwpn=c0507600aa000004,wwpn_status=1\n"
                               "lpar_name=aixA,lpar_id=3,slot_num=10,wwpn=C0:50:76:00:AA:00:00:05,wwpn_status=0\n"),
    f"lshwres -r virtualio --rsubtype scsi --level lpar -m {SYS}": "lpar_name=aixA,lpar_id=3,slot_num=5,adapter_type=client,remote_lpar_name=vios1,remote_slot_num=20\n",
    f"lslparutil -r lpar -m {SYS} -s h -h 2": (
        "time=12/10/2026 16:00:00,event_type=sample,lpar_name=aixA,lpar_id=3,curr_proc_mode=shared,capped_cycles=1000,uncapped_cycles=0,entitled_cycles=4000,idle_cycles=0,time_cycles=2000\n"
        "time=12/10/2026 17:00:00,event_type=sample,lpar_name=aixA,lpar_id=3,curr_proc_mode=shared,capped_cycles=3000,uncapped_cycles=1000,entitled_cycles=8000,idle_cycles=0,time_cycles=4000\n"),
    f"lshwres -r procpool -m {SYS}": "name=DefaultPool,shared_proc_pool_id=0,max_pool_proc_units=,curr_reserved_pool_proc_units=0\n",
    f"lshwres -r virtualio --rsubtype eth --level lpar -m {SYS}": (
        'lpar_name=vios1,lpar_id=1,slot_num=2,port_vlan_id=1,is_trunk=1,trunk_priority=1,"addl_vlan_ids=100,200",vswitch=ETHERNET0,mac_addr=AA0000000001\n'
        'lpar_name=vios2,lpar_id=2,slot_num=2,port_vlan_id=1,is_trunk=1,trunk_priority=2,"addl_vlan_ids=100,200",vswitch=ETHERNET0,mac_addr=AA0000000002\n'
        "lpar_name=aixA,lpar_id=3,slot_num=2,port_vlan_id=100,is_trunk=0,addl_vlan_ids=,vswitch=ETHERNET0,mac_addr=AA0000000003\n"),
    f"lslic -t sys -m {SYS}": "lic_type=Managed System,ecnumber=01VL950,activated_spname=FW950.80,activated_level=123,installed_level=123\n",
    f"lshwres -r io --rsubtype slot -m {SYS}": (
        'unit_phys_loc=U78D9.001.FAKE001,drc_name=U78D9.001.FAKE001-P1-C2,description=PCIe3 2-port 32Gb FC Adapter,lpar_name=vios1,lpar_id=1\n'
        'unit_phys_loc=U78D9.001.FAKE001,drc_name=U78D9.001.FAKE001-P1-C7,description=PCIe3 2-port 32Gb FC Adapter,lpar_name=vios2,lpar_id=2\n'
        'unit_phys_loc=U78D9.001.FAKE001,drc_name=U78D9.001.FAKE001-P1-C8,description=PCIe3 2-port 32Gb FC Adapter,lpar_name=vios2,lpar_id=2\n'
        'unit_phys_loc=U78D9.001.FAKE001,drc_name=U78D9.001.FAKE001-P1-C9,description=Empty slot,lpar_name=null,lpar_id=none\n'),
    f"lssyscfg -r prof -m {SYS}": (
        'name=normal,lpar_name=aixA,lpar_id=3,desired_mem=32768,desired_procs=4,desired_proc_units=2.0\n'
        'name=prod,lpar_name=aixB_DR,lpar_id=4,desired_mem=262144,desired_procs=8,desired_proc_units=4.0,"virtual_fc_adapters=""10/client/1/vios1/30//1"""\n'
        'name=old,lpar_name=aixB_DR,lpar_id=4,desired_mem=20480,desired_procs=1,desired_proc_units=0.5\n'),
    # SYS2：沒有 VIOS，實體 FC 直接配給分區；lslparutil／procpool 不支援
    f"lssyscfg -r lpar -m {SYS2}": "name=aixC,lpar_id=1,lpar_env=aixlinux,state=Running,os_version=AIX 7.2\n",
    f"lshwres -r proc -m {SYS2} --level lpar": "lpar_name=aixC,lpar_id=1,curr_proc_mode=ded,curr_procs=6\n",
    f"lshwres -r mem -m {SYS2} --level lpar": "lpar_name=aixC,lpar_id=1,curr_mem=131072\n",
    f"lshwres -r io --rsubtype slot -m {SYS2}": ("drc_name=U78D9.001.FAKE002-P1-C1,description=PCIe3 4-port 16Gb FC Adapter,lpar_name=aixC,lpar_id=1\n"
                                                 "drc_name=U78D9.001.FAKE002-P1-C8,description=PCIe3 4-port 16Gb FC Adapter,lpar_name=aixC,lpar_id=1\n"),
}
FAIL = {
    f"lslparutil -r lpar -m {SYS2} -s h -h 2": (1, "HSCL350B The user does not have the appropriate authority."),
    f"lshwres -r procpool -m {SYS2}": (1, "HSCLA27A The managed system does not support multiple shared processor pools."),
}


@pytest.fixture()
def fake_hmc(monkeypatch):
    seen: list[str] = []

    def fake(ip, u, p, cmd, timeout=40, **k):
        seen.append(cmd)
        if cmd in FAIL:
            return FAIL[cmd]
        return 0, OUT.get(cmd, "No results were found.")
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    return seen


# ---------------------------------------------------------------- 白名單
def test_白名單_非白名單一律擋_含viosvrcmd():
    for t in hmc_collector.READONLY_TEMPLATES:
        assert hmc_collector.is_allowed(t.format(sys=SYS)), t
    for bad in (f'viosvrcmd -m {SYS} -p vios1 -c "lsmap -all -npiv"', f"chsyscfg -r lpar -m {SYS} -i x", f"rmsyscfg -r lpar -m {SYS}",
                f"lshwres -r io --rsubtype slot -m {SYS}; rm -rf /", f"lshwres -r io --rsubtype slot -m {SYS} | tee x",
                f"lshwres -r io --rsubtype slot -m `id`", f"lshwres -r io --rsubtype slot -m {SYS} -F x", "mkhmcusr -u x", "",
                f"lssyscfg -r lpar -m viosvrcmd"):
        assert not hmc_collector.is_allowed(bad), bad


def test_收集只送白名單指令(fake_hmc):
    hmc_collector.collect("10.99.0.5", "u", SENTINEL)
    assert fake_hmc and all(hmc_collector.is_allowed(c) for c in fake_hmc)
    assert not any("viosvrcmd" in c for c in fake_hmc)
    assert all(SENTINEL not in c for c in fake_hmc)


def test_系統名有特殊字元_不往下查(monkeypatch):
    seen = []

    def fake(ip, u, p, cmd, timeout=40, **k):
        seen.append(cmd)
        return 0, 'name=bad;rm,type_model=x\n' if cmd == "lssyscfg -r sys" else ""
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    assert seen == ["lshmc -V", "lssyscfg -r sys"]
    assert "不往下查" in inv["partial"][0]


# ---------------------------------------------------------------- 解析
def test_kv_整組被雙引號包住與值內逗號():
    d = hmc_parse.parse_kv_line('a=1,"wwpns=c0507600aa000001,c0507600aa000002",b="x,y",c=3,"q=he said ""hi"""')
    assert d == {"a": "1", "wwpns": "c0507600aa000001,c0507600aa000002", "b": "x,y", "c": "3", "q": 'he said "hi"'}


def test_wwpn正規化():
    assert hmc_parse.norm_wwpn("C0:50:76:00:AA:00:00:04") == "c0507600aa000004"
    assert hmc_parse.norm_wwpn("0xC0507600AA000004") == "c0507600aa000004"
    assert hmc_parse.norm_wwpn("c0507600aa00") is None and hmc_parse.norm_wwpn(None) is None
    assert hmc_parse.split_wwpns("C0:50:76:00:AA:00:00:04, c0507600aa000004 ,zz") == ["c0507600aa000004"]


def test_G2_虛擬FC_client到VIOS_兩個WWPN_登入狀態(fake_hmc):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    rows = [r for r in inv["vfc_rows"] if r["lpar_name"] == "aixA"]
    assert {(r["vios"], r["wwpn"], r["wwpn_pos"]) for r in rows} == {
        ("vios1", "c0507600aa000004", 1), ("vios1", "c0507600aa000005", 2),
        ("vios2", "c0507600aa00000a", 1), ("vios2", "c0507600aa00000b", 2)}
    st = {r["wwpn"]: r["login_status"] for r in rows}
    assert st["c0507600aa000004"] == "1" and st["c0507600aa000005"] == "0" and st["c0507600aa00000a"] is None
    assert len(inv["vfc_rows"]) == 4 and not any(r["lpar_name"] == "vios1" for r in inv["vfc_rows"])      # server 端不進 WWPN 表
    a = next(lp for lp in inv["systems"][0]["lpars"] if lp["name"] == "aixA")
    assert a["vscsi"][0]["remote_lpar"] == "vios1"


def test_G10_CPU用量_共用池_權重(fake_hmc):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    s = inv["systems"][0]
    a = next(lp for lp in s["lpars"] if lp["name"] == "aixA")
    assert a["cpu_used_units"] == 1.5 and a["cpu_used_pct"] == 75.0      # (2000+1000)/2000、(3000)/4000
    assert a["uncap_weight"] == "128" and a["sharing_mode"] == "uncap" and a["max_proc_units"] == "4.0"
    assert s["procpools"][0]["name"] == "DefaultPool"


def test_G11_虛擬網卡走哪台VIOS_韌體(fake_hmc):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    s = inv["systems"][0]
    a = next(lp for lp in s["lpars"] if lp["name"] == "aixA")
    assert a["veth"][0]["vlan"] == "100" and a["veth"][0]["sea_vios"] == ["vios1（優先 1）", "vios2（優先 2）"]
    assert s["firmware"] == "FW950.80 123"


def test_G12_執行中讀目前_未啟動讀設定檔(fake_hmc):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    by = {lp["name"]: lp for lp in inv["systems"][0]["lpars"]}
    assert by["aixA"]["mem_mb"] == "32768" and by["aixA"]["mem_src"] == "目前" and by["aixA"]["cpu_src"] == "目前"
    b = by["aixB_DR"]          # 未啟動：讀預設設定檔 prod，不是 20480 那個舊的
    assert b["mem_mb"] == "262144" and b["mem_src"] == "設定檔" and b["profile_name"] == "prod"
    assert b["proc_units"] == "4.0" and b["cpu_src"] == "設定檔" and b["curr_mem_mb"] == "0"


def test_G13_實體卡_單卡判定_沒有VIOS標未使用_設定檔收原文(fake_hmc):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    s1, s2 = inv["systems"]
    assert {v["vios"]: v["single"] for v in s1["vios_fc"]} == {"vios1": True, "vios2": False}
    assert s1["vios_layer"] == "使用中"
    assert any(x["drc_name"].endswith("-P1-C2") and x["lpar_name"] == "vios1" for x in s1["slots"])
    assert "virtual_fc_adapters" in s1["prof_raw"]
    assert s2["vios_layer"] == "未使用" and s2["vios_fc"] == []
    c = s2["lpars"][0]
    assert c["fc_cards"] == 2 and c["mem_mb"] == "131072"


def test_部分失敗只標該項_其他照收(fake_hmc):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    s2 = inv["systems"][1]
    assert set(s2["missing"]) == {"util", "procpool"}
    assert s2["missing"]["util"].startswith("權限不足") and "HSCL350B" in s2["missing"]["util"]
    assert s2["missing"]["procpool"].startswith("此 HMC／機型不支援")
    assert any("CPU 實際用量" in p for p in inv["partial"]) and s2["lpars"][0]["fc_cards"] == 2
    assert inv["systems"][0]["missing"] == {}


def test_分區清單沒收到_VIOS層是不知道不是未使用():
    inv = hmc_parse.build_inventory(f"name={SYS},state=Operating\n", missing_by_sys={SYS: {"lpar": "權限不足：HSCL350B"}})
    assert inv["systems"][0]["vios_layer"] is None and inv["partial"]


def test_必要查詢失敗仍丟錯(monkeypatch):
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda ip, u, p, cmd, timeout=40, **k: (1, "denied") if cmd == "lssyscfg -r sys" else (0, ""))
    with pytest.raises(RuntimeError, match="保留上次結果"):
        hmc_collector.collect("10.99.0.5", "u", "p")


def test_盤中截止時間到_中止(fake_hmc):
    with pytest.raises(qw.QuietWindowBlocked):
        hmc_collector.collect("10.99.0.5", "u", "p", stop_at=0.0)
    assert fake_hmc == []


# ---------------------------------------------------------------- 入庫（可重跑）
@pytest.fixture()
def conn(monkeypatch):
    p = Path(tempfile.mkdtemp()) / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    import credential_store
    import onboard_eligibility
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, ip, **k: (ip, None))
    monkeypatch.setattr(credential_store, "resolve_storage", lambda conn, name, ip, key_path=None: ("webit3sc", SENTINEL))
    monkeypatch.setattr(credential_store, "audit_use", lambda *a, **k: None)
    c.execute("INSERT INTO collect_credential (name, kind, username, secret_enc, scope) VALUES ('hmc-ro','storage','webit3sc','x','10.99.0.')")
    c.commit()
    hmc_schedule._EXC_UNTIL.clear()
    yield c
    c.close()


def test_入庫_WWPN表可重跑_fc失敗保留上次(conn, fake_hmc, monkeypatch):
    inv = hmc_collector.collect("10.99.0.5", "u", "p")
    r = hmc_collector.store(conn, "10.99.0.5", inv, "admin")
    assert r["vfc_count"] == 4 and r["partial"]
    hmc_collector.store(conn, "10.99.0.5", inv, "admin")            # 再存一次不重複
    hmc_collector.ensure_tables(conn)                                # 建表可重跑
    assert conn.execute("SELECT COUNT(*) FROM hmc_vfc").fetchone()[0] == 4
    FAIL[f"lshwres -r virtualio --rsubtype fc --level lpar -m {SYS}"] = (1, "HSCL1234 error")
    try:
        inv2 = hmc_collector.collect("10.99.0.5", "u", "p")
    finally:
        FAIL.pop(f"lshwres -r virtualio --rsubtype fc --level lpar -m {SYS}")
    hmc_collector.store(conn, "10.99.0.5", inv2, "admin")
    assert conn.execute("SELECT COUNT(*) FROM hmc_vfc").fetchone()[0] == 4     # fc 沒收到：保留上次，不清空
    data = json.loads(conn.execute("SELECT data_json FROM hmc_console").fetchone()[0])
    assert "vfc_rows" not in data and data["systems"][0]["missing"]["fc"]


# ---------------------------------------------------------------- 排程
AFTER = datetime(2026, 12, 10, 18, 1)       # 週四收盤後
INSIDE = datetime(2026, 12, 10, 10, 0)      # 週四盤中
IP, IP2 = "10.99.0.5", "10.99.0.6"


def _enable(conn, ips=(IP,)):
    return hmc_schedule.save_config(conn, {"enabled": True, "time": "18:00", "credential": "hmc-ro", "ips": list(ips)}, "admin")


def test_排程預設關閉(conn, monkeypatch):
    assert hmc_schedule.get_config(conn)["enabled"] is False
    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: pytest.fail("關閉不可連線"))
    assert hmc_schedule.tick(conn, now=AFTER) == 0
    assert hmc_schedule.daily_check_rows(conn, {"code": "HMC", "section": "Storage", "name": "x"}, AFTER) == []


def test_排程設定檢查(conn):
    with pytest.raises(hmc_schedule.ConfigError, match="盤中"):
        hmc_schedule.validate(conn, {"enabled": True, "time": "10:00", "credential": "hmc-ro", "ips": [IP]})
    with pytest.raises(hmc_schedule.ConfigError, match="盤中"):
        hmc_schedule.validate(conn, {"enabled": True, "time": "08:10", "credential": "hmc-ro", "ips": [IP]})
    with pytest.raises(hmc_schedule.ConfigError, match="不含"):
        hmc_schedule.validate(conn, {"enabled": True, "time": "18:00", "credential": "hmc-ro", "ips": ["10.99.9.1"]})
    with pytest.raises(hmc_schedule.ConfigError, match="storage"):
        hmc_schedule.validate(conn, {"enabled": True, "time": "18:00", "credential": "nope", "ips": [IP]})
    with pytest.raises(hmc_schedule.ConfigError, match="憑證"):
        hmc_schedule.validate(conn, {"enabled": True, "time": "18:00", "credential": "", "ips": [IP]})


def test_排程盤中不連線並記延後(conn, monkeypatch):
    conn.execute("INSERT INTO app_settings (key, value) VALUES ('hmc_collect_schedule', ?)",
                 (json.dumps({"enabled": True, "time": "07:00", "credential": "hmc-ro", "ips": [IP]}),))
    conn.commit()
    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: pytest.fail("盤中不可連線"))
    assert hmc_schedule.tick(conn, now=INSIDE) == 0
    assert qw.was_deferred_on(conn, "hmc_schedule_tick", "2026-12-10")


def test_排程窗外一次一台_紀錄_只收到一半(conn, fake_hmc):
    _enable(conn, ips=(IP,))
    assert hmc_schedule.tick(conn, now=AFTER) == 1
    assert hmc_schedule.tick(conn, now=AFTER) == 0                 # 今天試過了
    st = hmc_schedule.status(conn, now=AFTER)
    assert st["rows"][0]["ok"] is True and st["rows"][0]["code"] == "partial" and "只收到一半" in st["rows"][0]["message"]
    logs = conn.execute("SELECT ok, actor FROM collect_attempt_log WHERE kind='hmc_collect'").fetchall()
    assert [(r["ok"], r["actor"]) for r in logs] == [(1, "排程")]
    assert conn.execute("SELECT COUNT(*) FROM hmc_vfc").fetchone()[0] == 4
    rows = hmc_schedule.daily_check_rows(conn, {"code": "HMC", "section": "Storage", "name": "HMC 排程收集"}, AFTER)
    assert rows[0]["verdict"] == "ok" and "只收到一半 1" in rows[0]["value_text"]


def test_排程認證失敗熔斷_其餘停跑_手動重啟(conn, monkeypatch):
    _enable(conn, ips=(IP, IP2))
    got = []

    def fake(ip, u, pw, **k):
        got.append(ip)
        raise RuntimeError(f"Permission denied（帳號或密碼不對）｜{SENTINEL}")
    monkeypatch.setattr(hmc_collector, "collect", fake)
    assert hmc_schedule.tick(conn, now=AFTER) == 1
    assert hmc_schedule.tick(conn, now=AFTER) == 0
    assert got == [IP]
    st = hmc_schedule.status(conn, now=AFTER)
    assert st["breaker"]["ip"] == IP and {r["code"] for r in st["rows"]} == {"auth", "breaker"}
    assert all(SENTINEL not in (r["message"] or "") for r in st["rows"])
    rows = hmc_schedule.daily_check_rows(conn, {"code": "HMC", "section": "Storage", "name": "x"}, AFTER)
    assert rows[0]["verdict"] == "bad" and "熔斷" in rows[0]["reason"]
    assert hmc_schedule.resume(conn, "admin") is True and hmc_schedule.get_breaker(conn) is None
    # 檢核 #12：觸發熔斷的首台（code=auth）也放行，改好密碼重啟後當天會補收
    assert hmc_schedule.due_ips(conn, hmc_schedule.get_config(conn), AFTER) == [IP, IP2]


def test_排程入口已登記():
    assert qw.ENTRIES["hmc_schedule_tick"]["cls"] == "A"
    assert qw.TICK_SITES["hmc_schedule.py:tick"] == "hmc_schedule_tick"
    assert "hmc" in qw.STAGGER


# ===================================================================== Antigravity 檢核 12 點（2026-12-10）
def _store_from(conn, monkeypatch, out_patch: dict, fail_patch: dict | None = None):
    out = {**OUT, **out_patch}
    fails = {**FAIL, **(fail_patch or {})}

    def fake(ip, u, p, cmd, timeout=40, **k):
        if cmd in fails:
            return fails[cmd]
        return 0, out.get(cmd, "No results were found.")
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    return hmc_collector.store(conn, IP, hmc_collector.collect(IP, "u", "p"), "admin")


def test_agy01_系統名被擋_全部列入沒收到_不誤刪WWPN(conn, fake_hmc, monkeypatch):
    hmc_collector.store(conn, IP, hmc_collector.collect(IP, "u", "p"), "admin")
    assert conn.execute("SELECT COUNT(*) FROM hmc_vfc WHERE system=?", (SYS,)).fetchone()[0] == 4
    # 同一台 HMC 的系統清單裡，SYS 這次變成不安全名稱（測試用：讓 _SAFE 擋掉）→ 模擬方式：把 _SAFE 換成永遠不過
    monkeypatch.setattr(hmc_collector, "_SAFE", __import__("re").compile(r"\A(?!x)x\Z"))
    inv = hmc_collector.collect(IP, "u", "p")
    assert set(inv["systems"][0]["missing"]) == set(hmc_collector.ALL_PARTS)
    r = hmc_collector.store(conn, IP, inv, "admin")
    assert conn.execute("SELECT COUNT(*) FROM hmc_vfc WHERE system=?", (SYS,)).fetchone()[0] == 4 and r["vfc_count"] == 4


def test_agy02_除役系統清掉WWPN_lpar失敗沿用上次_vfc_count是落庫筆數(conn, fake_hmc, monkeypatch):
    hmc_collector.store(conn, IP, hmc_collector.collect(IP, "u", "p"), "admin")
    conn.execute("INSERT INTO hmc_vfc (hmc_ip, system, wwpn) VALUES (?, 'Server-GONE', 'c0507600aa0000ff')", (IP,))
    conn.commit()
    r = _store_from(conn, monkeypatch, {}, {f"lssyscfg -r lpar -m {SYS}": (1, "HSCL350B not authorized"),
                                             f"lshwres -r virtualio --rsubtype fc --level lpar -m {SYS}": (1, "HSCL9999 error")})
    assert conn.execute("SELECT COUNT(*) FROM hmc_vfc WHERE system='Server-GONE'").fetchone()[0] == 0     # 除役：清掉
    assert r["vfc_count"] == conn.execute("SELECT COUNT(*) FROM hmc_vfc WHERE hmc_ip=?", (IP,)).fetchone()[0] == 4
    data = json.loads(conn.execute("SELECT data_json FROM hmc_console WHERE ip=?", (IP,)).fetchone()[0])
    s1 = data["systems"][0]
    assert len(s1["lpars"]) == 4 and s1["carried"]["lpar"]           # 分區清單沿用上次，不歸 0
    assert r["lpar_count"] == 5


def test_agy02_fc失敗_分區的vfc沿用上次(conn, fake_hmc, monkeypatch):
    hmc_collector.store(conn, IP, hmc_collector.collect(IP, "u", "p"), "admin")
    _store_from(conn, monkeypatch, {}, {f"lshwres -r virtualio --rsubtype fc --level lpar -m {SYS}": (1, "HSCL9999 error")})
    data = json.loads(conn.execute("SELECT data_json FROM hmc_console WHERE ip=?", (IP,)).fetchone()[0])
    a = next(lp for lp in data["systems"][0]["lpars"] if lp["name"] == "aixA")
    assert len(a["vfc"]) == 2 and data["systems"][0]["carried"]["fc"]


def test_agy03_入庫失敗整段回滾_主表不半寫(conn, fake_hmc, monkeypatch):
    hmc_collector.ensure_tables(conn)
    conn.commit()
    inv = hmc_collector.collect(IP, "u", "p")
    inv["vfc_rows"][0]["wwpn"] = None                 # hmc_vfc.wwpn NOT NULL → 寫到一半失敗
    with pytest.raises(Exception):
        hmc_collector.store(conn, IP, inv, "admin")
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM hmc_console").fetchone()[0] == 0


def test_agy04_cpu用量_時間轉datetime排序_負差值與缺欄回空():
    base = {"event_type": "sample", "lpar_id": "3", "curr_proc_mode": "shared", "uncapped_cycles": "0", "idle_cycles": "0"}
    a = {**base, "time": "12/31/2026 23:00:00", "capped_cycles": "1000", "entitled_cycles": "4000", "time_cycles": "2000"}
    b = {**base, "time": "01/01/2027 00:00:00", "capped_cycles": "3000", "entitled_cycles": "8000", "time_cycles": "4000"}
    assert hmc_parse.cpu_usage([b, a])["cpu_used_units"] == 1.0          # 字串排序會把 01/01/2027 排在前面
    reset = {**b, "capped_cycles": "10"}                                  # 重開機後計數器歸零
    assert hmc_parse.cpu_usage([a, reset]) == {}
    miss = {k: v for k, v in b.items() if k != "entitled_cycles"}
    assert hmc_parse.cpu_usage([a, miss]) == {}


def test_agy05_null_none_當成沒有值():
    sys_text = f"name={SYS},state=Operating\n"
    lpar = "name=aixD,lpar_id=1,lpar_env=aixlinux,state=Running\n"
    proc = "lpar_name=aixD,lpar_id=1,curr_proc_mode=ded,curr_proc_units=null,curr_procs=4\n"
    eth = ("lpar_name=v1,lpar_id=9,port_vlan_id=1,is_trunk=1,trunk_priority=1,addl_vlan_ids=none\n"
           "lpar_name=aixD,lpar_id=1,port_vlan_id=none,is_trunk=0\n")
    inv = hmc_parse.build_inventory(sys_text, {SYS: lpar}, {SYS: proc}, {}, extra_by_sys={SYS: {"eth": eth}})
    d = inv["systems"][0]["lpars"][0]
    assert d["proc_units"] == "4" and d["cpu_src"] == "目前"
    assert d["veth"][0]["vlan"] is None and d["veth"][0]["sea_vios"] == []
    assert hmc_parse.nv("NULL") is None and hmc_parse.nv(" none ") is None and hmc_parse.nv("0") == "0"


def test_agy06_系統名規則收斂():
    assert hmc_collector.is_allowed(f"lshwres -r procpool -m {SYS}")
    for bad in ("lshwres -r procpool -m -F", "lshwres -r procpool -m -x", "lshwres -r procpool -m 系統A",
                "lshwres -r procpool -m srv\n", "lshwres -r procpool -m .hidden"):
        assert not hmc_collector.is_allowed(bad), bad
    assert not hmc_collector._SAFE.match("-F") and not hmc_collector._SAFE.match("Ｓerver") and not hmc_collector._SAFE.match("a\n")


def test_agy07_SSH逾時夾在盤中截止前(monkeypatch):
    import time as _t
    seen = []

    def fake(ip, u, p, cmd, timeout=40, **k):
        seen.append(timeout)
        return 0, ""
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    hmc_collector.collect(IP, "u", "p", stop_at=_t.time() + hmc_collector.STOP_SAFETY_S + 20)
    assert seen and all(t <= 20 for t in seen)
    seen.clear()
    with pytest.raises(qw.QuietWindowBlocked):
        hmc_collector.collect(IP, "u", "p", stop_at=_t.time() + hmc_collector.STOP_SAFETY_S + 1)
    assert seen == []


def test_agy08_實體卡沒收到_fc_cards是None():
    sys_text = f"name={SYS},state=Operating\n"
    lpar = "name=vios1,lpar_id=1,lpar_env=vioserver,state=Running\n"
    inv = hmc_parse.build_inventory(sys_text, {SYS: lpar}, missing_by_sys={SYS: {"slot": "權限不足"}})
    s = inv["systems"][0]
    assert s["lpars"][0]["fc_cards"] is None and s["vios_fc"][0]["fc_cards"] is None and s["vios_fc"][0]["single"] is None


def test_agy09_lsnportlogin收key_value():
    assert "lsnportlogin -m {sys}" in hmc_collector.READONLY_TEMPLATES
    assert not any("-F" in t for t in hmc_collector.READONLY_TEMPLATES if t.startswith("lsnportlogin"))


def test_agy10_逗號後空白再接整組引號_profile先比curr():
    d = hmc_parse.parse_kv_line('lpar_name=a, "wwpns=c0507600aa000001,c0507600aa000002", slot_num=3')
    assert d == {"lpar_name": "a", "wwpns": "c0507600aa000001,c0507600aa000002", "slot_num": "3"}
    sys_text = f"name={SYS},state=Operating\n"
    lpar = "name=aixE,lpar_id=1,lpar_env=aixlinux,state=Not Activated,curr_profile=cur,default_profile=def\n"
    prof = ("name=def,lpar_name=aixE,lpar_id=1,desired_mem=1024\n"
            "name=cur,lpar_name=aixE,lpar_id=1,desired_mem=4096\n")
    inv = hmc_parse.build_inventory(sys_text, {SYS: lpar}, extra_by_sys={SYS: {"prof": prof}})
    assert inv["systems"][0]["lpars"][0]["profile_name"] == "cur" and inv["systems"][0]["lpars"][0]["mem_mb"] == "4096"


def test_agy11_補跑走背景執行緒(monkeypatch):
    import scan_service
    called = []
    monkeypatch.setattr(hmc_schedule, "tick_in_background", lambda c: called.append("bg") or True)
    monkeypatch.setattr(hmc_schedule, "tick", lambda c, now=None: pytest.fail("補跑不可同步跑 tick"))
    assert scan_service.CATCHUP["hmc_schedule_tick"](None) is True and called == ["bg"]


def test_agy12_非SSH階段失敗不熔斷(conn, monkeypatch):
    import credential_store
    _enable(conn, ips=(IP, IP2))

    def refuse(conn, name, ip, key_path=None):
        raise credential_store.CredentialRefused("Permission denied：憑證適用範圍不含這台")
    monkeypatch.setattr(credential_store, "resolve_storage", refuse)
    monkeypatch.setattr(hmc_collector, "collect", lambda *a, **k: pytest.fail("不該連線"))
    assert hmc_schedule.tick(conn, now=AFTER) == 1
    assert hmc_schedule.get_breaker(conn) is None                         # 字眼命中也不熔斷
    assert hmc_schedule.status(conn, now=AFTER)["rows"][0]["code"] == "failed"
    assert hmc_schedule.due_ips(conn, hmc_schedule.get_config(conn), AFTER) == [IP2]


# ================================================================ 2026-12-11 獨立審查第 3、11 點：人工收集（API）盤中守門與入庫失敗
@pytest.fixture()
def api_client(monkeypatch, tmp_path):
    import api
    import onboard_eligibility
    from fastapi.testclient import TestClient

    p = tmp_path / "a.db"
    db.init_db(p)

    def _get_db():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()

    state = {"quiet": False}
    monkeypatch.setattr(qw, "in_quiet_window", lambda conn, now=None: state["quiet"])
    monkeypatch.setattr(onboard_eligibility, "login_target_refusal", lambda conn, raw, **k: (raw, None))
    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}

    def rows(sql):
        g = _get_db()
        c = next(g)
        try:
            return [dict(r) for r in c.execute(sql)]
        finally:
            g.close()
    try:
        yield TestClient(api.app, raise_server_exceptions=False), state, rows
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


def test_審查3_HMC人工收集_途中跨進盤中就停_回409_不改上次狀態(api_client, monkeypatch):
    client, state, rows = api_client
    sent: list[str] = []

    def fake(ip, u, p, cmd, timeout=40, **k):
        sent.append(cmd)
        state["quiet"] = True                       # 第一條送出後時間跨過 08:30
        return 0, OUT.get(cmd, "No results were found.")
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    r = client.post("/api/hmc/collect", json={"ip": "10.99.0.5", "username": "u", "password": SENTINEL})
    assert r.status_code == 409 and "進盤中停止" in r.text and len(sent) == 1
    assert rows("SELECT * FROM hmc_console") == []                       # 沒寫任何資料＝上次狀態原封不動
    log = rows("SELECT ok, message FROM collect_attempt_log WHERE kind='hmc_collect'")
    assert len(log) == 1 and log[0]["ok"] == 0 and "進盤中停止" in log[0]["message"]


def test_審查3_HMC人工收集_窗外照跑且帶stop_at(api_client, monkeypatch):
    client, state, rows = api_client
    got = {}
    real = hmc_collector.collect

    def spy(ip, u, p, timeout=40, gate=None, stop_at=None):
        got.update(gate=gate, stop_at=stop_at)
        return real(ip, u, p, timeout=timeout, gate=gate, stop_at=stop_at)
    monkeypatch.setattr(hmc_collector, "collect", spy)
    monkeypatch.setattr(hmc_schedule, "stop_at_for", lambda conn, t: 9e12)
    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda ip, u, p, cmd, timeout=40, **k: (0, OUT.get(cmd, "No results were found.")))
    r = client.post("/api/hmc/collect", json={"ip": "10.99.0.5", "username": "u", "password": SENTINEL})
    assert r.status_code == 200, r.text
    assert callable(got["gate"]) and got["stop_at"] == 9e12


def test_審查11_HMC入庫失敗_回滾_記紀錄_遮密碼_回500(api_client, monkeypatch):
    client, state, rows = api_client
    import sqlite3

    monkeypatch.setattr(onboard_engine, "_ssh_exec", lambda ip, u, p, cmd, timeout=40, **k: (0, OUT.get(cmd, "No results were found.")))

    def boom(conn, ip, inv, by):
        conn.execute("INSERT INTO hmc_console (ip, system_count) VALUES (?, 1)", (ip,))   # 寫到一半
        raise sqlite3.OperationalError(f"database is locked ({SENTINEL})")
    monkeypatch.setattr(hmc_collector, "store", boom)
    r = client.post("/api/hmc/collect", json={"ip": "10.99.0.5", "username": "u", "password": SENTINEL})
    assert r.status_code == 500 and "寫入資料庫失敗" in r.text and SENTINEL not in r.text
    assert rows("SELECT * FROM hmc_console") == []                       # 已回滾，主表沒有半套
    log = rows("SELECT ok, message, detail_json FROM collect_attempt_log WHERE kind='hmc_collect'")
    assert len(log) == 1 and log[0]["ok"] == 0 and SENTINEL not in log[0]["message"] + (log[0]["detail_json"] or "")


def test_審查3_SAN人工收集_途中跨進盤中就停_回409(api_client, monkeypatch):
    client, state, rows = api_client
    sent: list[str] = []

    def fake(ip, u, p, cmd, timeout=40, **k):
        sent.append(cmd)
        state["quiet"] = True
        return 0, ""
    monkeypatch.setattr(onboard_engine, "_ssh_exec", fake)
    r = client.post("/api/san/collect", json={"ip": "10.99.0.7", "username": "u", "password": SENTINEL})
    assert r.status_code == 409 and "進盤中停止" in r.text and len(sent) == 1
    assert rows("SELECT * FROM san_switch") == []
    log = rows("SELECT ok, message FROM collect_attempt_log WHERE kind='san_collect'")
    assert len(log) == 1 and log[0]["ok"] == 0


def test_審查7_HMC多IP登記_收第二個IP_清單只算一台(conn, fake_hmc):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, device_model) "
                 "VALUES ('S-HMC1', 'demo-hmc1', '10.99.0.8／10.99.0.9', 'HMC 7063-CR2')")
    conn.commit()
    assert [i["collected"] for i in hmc_collector.list_consoles(conn)] == [False]
    hmc_collector.store(conn, "10.99.0.9", hmc_collector.collect("10.99.0.9", "u", "p"), "admin")
    items = hmc_collector.list_consoles(conn)
    assert len(items) == 1 and items[0]["collected"] and items[0]["ip"] == "10.99.0.9"
    assert items[0]["hostname"] == "demo-hmc1" and items[0]["system_count"] == 2
    hmc_collector.store(conn, "10.99.0.77", hmc_collector.collect("10.99.0.77", "u", "p"), "admin")   # 沒登記、手動輸入
    assert {i["ip"] for i in hmc_collector.list_consoles(conn)} == {"10.99.0.9", "10.99.0.77"}


# ---------------------------------------------------------------- U52②：雙 HMC 同一個 WWPN 只算一次
def test_vfc_by_wwpn_雙HMC去重(tmp_path):
    import sqlite3

    import hmc_collector as hc
    c = sqlite3.connect(tmp_path / "v.db")
    c.row_factory = sqlite3.Row
    assert hc.vfc_by_wwpn(c) == {}            # 表還沒建＝沒資料，不丟錯
    hc.ensure_tables(c)
    ins = ("INSERT INTO hmc_vfc (hmc_ip, system, lpar_name, lpar_id, slot, vios, vios_slot, wwpn, wwpn_pos, login_status, "
           "collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)")
    c.execute(ins, ("10.99.1.1", "SYS-A", "aix01", "3", "30", "vios1", "130", "c050760000000001", 0, "1", "2026-12-10 10:00:00"))
    c.execute(ins, ("10.99.1.2", "SYS-A", "aix01", "3", "30", "vios1", "130", "c050760000000001", 0, "1", "2026-12-11 09:00:00"))
    c.execute(ins, ("10.99.1.1", "SYS-A", "aix02", "4", "30", "vios2", "131", "c050760000000002", 0, "0", "2026-12-10 10:00:00"))
    c.execute(ins, ("10.99.1.2", "SYS-A", "aix09", "4", "30", "vios2", "131", "c050760000000002", 0, "0", "2026-12-09 10:00:00"))
    all_ = hc.vfc_by_wwpn(c)
    assert len(all_) == 2
    a = all_["c050760000000001"]
    assert a["hmc_ip"] == "10.99.1.2" and a["hmc_ips"] == ["10.99.1.1", "10.99.1.2"] and a["conflict"] is False
    b = all_["c050760000000002"]
    assert b["lpar_name"] == "aix02" and b["conflict"] is True      # 兩台說法不同：取較新的、標衝突
    only = hc.vfc_by_wwpn(c, ["C0:50:76:00:00:00:00:01", "bogus"])
    assert list(only) == ["c050760000000001"]
    assert hc.vfc_by_wwpn(c, ["bogus"]) == {}
