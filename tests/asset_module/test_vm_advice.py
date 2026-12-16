"""5.3 VM 管理建議：內部磁碟快滿（同一把尺、邊界、關機／範本不判、去重取最新）、Tools 異常、加總＝下鑽。"""
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import vm_advice as va  # noqa: E402

NOW = datetime(2026, 10, 2, 9, 0, 0)


def _conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _extra(conn, sheet, key, rec, at="2026-10-01 09:00:00"):
    conn.execute("INSERT INTO source_record (source, source_key, payload, resolved_status, collected_at) "
                 "VALUES (?,?,?,'extra',?)", (f"vcenter_extra:{sheet}", key, json.dumps(rec, ensure_ascii=False), at))


def _part(vm, uuid, disk, cap, used, free_pct=None, power="poweredOn", template="False"):
    return {"VM": vm, "VM UUID": uuid, "Disk": disk, "Capacity MiB": cap, "Consumed MiB": used,
            "Free %": free_pct, "Powerstate": power, "Template": template, "VI SDK Server": "10.99.0.1"}


def _tools(vm, uuid, st, power="poweredOn", template="False"):
    return {"VM": vm, "VM UUID": uuid, "Tools": st, "Powerstate": power, "Template": template,
            "Tools Version": "12345", "VI SDK Server": "10.99.0.1"}


def test_內部磁碟_同一把尺與邊界(tmp_path):
    conn = _conn(tmp_path)
    try:
        _extra(conn, "vPartition", "a", _part("vm1", "u1", "/", 1000, 799.4))    # 79.9 → 不列
        _extra(conn, "vPartition", "b", _part("vm1", "u1", "/var", 1000, 799.5))  # 80.0（四捨五入）→ 處理
        _extra(conn, "vPartition", "c", _part("vm2", "u2", "C:\\", 1000, 950))    # 95 → 高
        _extra(conn, "vPartition", "d", _part("vm3", "u3", "/data", None, None, free_pct=5))  # 沒容量 → 100−5＝95 高
        _extra(conn, "vPartition", "e", _part("vm4", "u4", "/", None, None))      # 都沒有 → 未收集
        conn.commit()
        d = va.guest_disks(conn, links={}, now=NOW)
        assert [(r["vm"], r["level"]) for r in d["rows"]] == [("vm2", "high"), ("vm3", "high"), ("vm1", "handle")]
        assert d["high"] == 2 and d["handle"] == 1 and d["vms"] == 3 and d["uncollected"] == 1
        assert "100 − 剩餘 %" in d["rows"][1]["why"]
    finally:
        conn.close()


def test_內部磁碟_關機範本不判_同分割區取最新(tmp_path):
    conn = _conn(tmp_path)
    try:
        _extra(conn, "vPartition", "a", _part("off", "u5", "/", 1000, 990, power="poweredOff"))
        _extra(conn, "vPartition", "b", _part("tpl", "u6", "/", 1000, 990, template="True"))
        _extra(conn, "vPartition", "c1", _part("vm7", "u7", "/", 1000, 990), at="2026-09-01 09:00:00")
        _extra(conn, "vPartition", "c2", _part("vm7", "u7", "/", 1000, 100), at="2026-10-01 09:00:00")  # 最新已清掉
        conn.commit()
        d = va.guest_disks(conn, links={}, now=NOW)
        assert d["rows"] == [] and d["skipped_inactive"] == 2 and d["raw"] == 4 and d["judged"] == 1
    finally:
        conn.close()


def test_Tools_處理與參考分開_加總等於下鑽(tmp_path):
    conn = _conn(tmp_path)
    try:
        _extra(conn, "vTools", "1", _tools("a", "t1", "toolsNotInstalled"))
        _extra(conn, "vTools", "2", _tools("b", "t2", "toolsNotRunning"))
        _extra(conn, "vTools", "3", _tools("c", "t3", "toolsOld"))
        _extra(conn, "vTools", "4", _tools("d", "t4", "toolsOk"))
        _extra(conn, "vTools", "5", _tools("e", "t5", "toolsNotRunning", power="poweredOff"))
        _extra(conn, "vPartition", "p", _part("x", "u9", "/", 100, 99))
        conn.commit()
        o = va.overview(conn, now=NOW)
        t = o["tools"]
        assert (t["not_installed"], t["not_running"], t["old"], t["ok"], t["skipped_inactive"]) == (1, 1, 1, 1, 1)
        assert [r["kind"] for r in t["rows"] if r["issue"]] == ["toolsNotInstalled", "toolsNotRunning"]
        assert len(t["rows"]) == t["not_installed"] + t["not_running"] + t["old"]
        assert o["todo"] == 1 + 1 + 1     # 磁碟 1（高）＋沒裝＋沒在跑；版本舊不算
        assert o["data_at"] == "2026-10-01 09:00:00" and o["stale"] is False and o["missing"] == ["vHealth", "vInfo"]
    finally:
        conn.close()


def test_沒有資料_全部是零不報錯(tmp_path):
    conn = _conn(tmp_path)
    try:
        o = va.overview(conn, now=NOW)
        assert o["todo"] == 0 and o["data_at"] is None and o["disk"]["raw"] == 0 and o["tools"]["raw"] == 0
        assert o["missing"] == ["vPartition", "vTools", "vHealth", "vInfo"]
    finally:
        conn.close()


def test_檢核修正_舊匯入不列_固定滿不判_狀態不明不算正常_百分號(tmp_path):
    conn = _conn(tmp_path)
    try:
        # 同一座 vCenter：9/01 那次有 gone，10/01 最新一次沒有 → gone 已刪，不列
        _extra(conn, "vPartition", "g", _part("gone", "u10", "/", 1000, 990), at="2026-09-01 09:00:00")
        _extra(conn, "vPartition", "k", _part("keep", "u11", "/", 1000, 990), at="2026-10-01 09:00:00")
        _extra(conn, "vPartition", "s", _part("keep", "u11", "/snap/core/1", 100, 100), at="2026-10-01 09:00:00")
        _extra(conn, "vPartition", "z", _part("zero", "u12", "/", 0, 0), at="2026-10-01 09:00:00")
        _extra(conn, "vPartition", "p", _part("pct", "u13", "/", None, None, free_pct="5%"), at="2026-10-01 09:00:00")
        _extra(conn, "vPartition", "n", _part("nan", "u14", "/", "NaN", 10), at="2026-10-01 09:00:00")
        _extra(conn, "vTools", "u", _tools("blank", "t9", ""), at="2026-10-01 09:00:00")
        _extra(conn, "vTools", "c", _tools("case", "t8", "TOOLSNOTRUNNING", power="POWEREDON"), at="2026-10-01 09:00:00")
        conn.commit()
        d = va.guest_disks(conn, links={}, now=NOW)
        assert sorted(r["vm"] for r in d["rows"]) == ["keep", "pct"]
        assert d["old_rows"] == 1 and d["fixed_excluded"] == 2 and d["uncollected"] == 1
        t = va.tools(conn, links={}, now=NOW)
        assert (t["unknown"], t["not_running"], t["ok"]) == (1, 1, 0)
        assert [r["kind"] for r in t["rows"] if r["issue"]] == ["toolsNotRunning"]
    finally:
        conn.close()


def test_識別欄全缺不誤併(tmp_path):
    conn = _conn(tmp_path)
    try:
        _extra(conn, "vPartition", "a#0", {"Disk": "/", "Capacity MiB": 100, "Consumed MiB": 95, "Powerstate": "poweredOn"})
        _extra(conn, "vPartition", "a#1", {"Disk": "/", "Capacity MiB": 100, "Consumed MiB": 85, "Powerstate": "poweredOn"})
        conn.commit()
        d = va.guest_disks(conn, links={}, now=NOW)
        assert (d["high"], d["handle"], d["vms"]) == (1, 1, 2)
    finally:
        conn.close()


def _vinfo(conn, uuid, vm, power="poweredOff", change="2026-05-01 10:00:00", template="False", srm="False",
           at="2026-10-01 09:00:00", in_use=1024):
    raw = {"VM": vm, "VM UUID": uuid, "Powerstate": power, "Template": template, "SRM Placeholder": srm,
           "Change Version": change, "In Use MiB": in_use, "Provisioned MiB": in_use * 2, "VI SDK Server": "10.99.0.1"}
    conn.execute("INSERT INTO source_record (source, source_key, payload, resolved_status, collected_at) "
                 "VALUES ('vcenter',?,?,'matched',?)", (uuid, json.dumps({"vm_uuid": uuid, "raw": raw}), at))


def _health(conn, key, mtype, name, msg, at="2026-10-01 09:00:00"):
    _extra(conn, "vHealth", key, {"Name": name, "Message": msg, "Message type": mtype, "VI SDK Server": "10.99.0.1"}, at)


def test_第二批_光碟_孤兒磁碟_長期關機(tmp_path):
    conn = _conn(tmp_path)
    try:
        _vinfo(conn, "o1", "old-off", change="2026-06-01 09:00:00")                 # 122 天 → 長期
        _vinfo(conn, "o2", "new-off", change="2026-08-01 09:00:00")                 # 61 天 → 近期
        _vinfo(conn, "o3", "edge", change="2026-07-03 09:00:00")                    # 剛好 90 天 → 長期
        _vinfo(conn, "o4", "tpl", template="True")                                  # 範本不算
        _vinfo(conn, "o5", "srm", srm="True")                                        # SRM 佔位另計
        _vinfo(conn, "o6", "nochg", change=None)                                     # 天數不明
        _vinfo(conn, "on1", "cd-vm", power="poweredOn")
        _health(conn, "h1", "CDROM", "cd-vm", "VM has a CDROM device connected! CD/DVD drive 1")
        _health(conn, "h2", "Zombie", "[ds1] a/a.vmdk", "Possibly a Zombie vmdk file! Please check.")
        _health(conn, "h3", "Zombie", "[ds1] b/b.vmdk", "Possibly a Zombie vmdk file! Please check.")
        _health(conn, "h4", "Zombie", "[ds2] c/c_1.vmdk", "Possibly a Zombie vmdk file! Please check.")
        _health(conn, "h5", "Zombie", "[ds2] gone.vmdk", "Possibly a Zombie vmdk file! Please check.",
                at="2026-09-01 09:00:00")                                            # 舊匯入不列
        _health(conn, "h6", "NTP", "esx1", "NTP Server value is null!")              # 其他類型不算
        conn.commit()
        o = va.overview(conn, now=NOW)
        cd, zb, off = o["cdrom"], o["zombie"], o["off"]
        assert cd["count"] == 1 and cd["rows"][0]["power"] == "poweredon" and cd["rows"][0]["power_text"] == "開機" and cd["rows"][0]["device"] == "CD/DVD drive 1"
        assert zb["count"] == 3 and zb["old_rows"] == 1
        assert zb["by_datastore"] == [{"vcenter": "10.99.0.1", "datastore": "ds1", "count": 2},
                                      {"vcenter": "10.99.0.1", "datastore": "ds2", "count": 1}]
        assert zb["rows"][0]["folder"] == "a"
        assert sorted(r["vm"] for r in off["rows"]) == ["edge", "old-off"]
        assert (off["off_total"], off["recent"], off["unknown_days"], off["srm_excluded"]) == (4, 1, 1, 1)
        assert off["in_use_mib"] == 2048 and off["rows"][0]["days"] == 122
        assert o["todo"] == 0      # 第二批只列參考，不進要你處理
    finally:
        conn.close()


def test_光碟_同名多台不亂對(tmp_path):
    conn = _conn(tmp_path)
    try:
        _vinfo(conn, "d1", "dup", power="poweredOn")
        _vinfo(conn, "d2", "dup", power="poweredOff")
        _health(conn, "h1", "CDROM", "dup", "VM has a CDROM device connected! CD/DVD drive 1")
        conn.commit()
        r = va.cdrom(conn, links={}, now=NOW)["rows"][0]
        assert r["power"] is None and r["vm_uuid"] is None and r["power_text"] == "同名多台（未對應）"
    finally:
        conn.close()


def test_檢核修正二_同名光碟都列_暫停另計_缺頁要講(tmp_path):
    conn = _conn(tmp_path)
    try:
        _health(conn, "h1", "CDROM", "same", "VM has a CDROM device connected! CD/DVD drive 1")
        _health(conn, "h2", "CDROM", "same", "VM has a CDROM device connected! CD/DVD drive 1")   # 同名兩台都要列
        _health(conn, "h3", "Zombie", "[ds] x.vmdk", "Possibly a Zombie vmdk file! Please check.")
        _health(conn, "h4", "Zombie", "[ds] x.vmdk", "Possibly a Zombie vmdk file! Please check.")  # 同一檔只算一次
        _vinfo(conn, "s1", "susp", power="suspended")
        _vinfo(conn, "n1", "neg", change="2026-12-01 00:00:00")                                     # 異動晚於資料時間
        conn.commit()
        o = va.overview(conn, now=NOW)
        assert o["cdrom"]["count"] == 2 and o["cdrom"]["rows"][0]["power_text"] == "查無 VM 資料"
        assert o["zombie"]["count"] == 1
        assert o["off"]["suspended"] == 1 and o["off"]["unknown_days"] == 1 and o["off"]["recent"] == 0
        assert o["missing"] == ["vPartition", "vTools"]
    finally:
        conn.close()


def test_U21_有批次時間_同日重匯不殘留_沒有就退回6小時窗(tmp_path):
    conn = _conn(tmp_path)
    try:
        # 上午 09:00 匯一次（有 ghost），下午 13:00 重匯（ghost 已拔光碟）：同一天、6 小時內
        _health(conn, "a#0", "CDROM", "ghost", "VM has a CDROM device connected! CD/DVD drive 1", at="2026-10-01 09:00:00")
        _health(conn, "b#0", "CDROM", "keep", "VM has a CDROM device connected! CD/DVD drive 1", at="2026-10-01 13:00:00")
        conn.commit()
        assert va.cdrom(conn, links={}, now=NOW)["count"] == 2          # 沒批次時間：6 小時窗，兩筆都算
        db.set_setting(conn, "rvtools_last_batch", json.dumps({"vHealth": {"10.99.0.1": "2026-10-01 13:00:00"}}))
        c = va.cdrom(conn, links={}, now=NOW)
        assert c["count"] == 1 and c["rows"][0]["vm"] == "keep" and c["old_rows"] == 1
        db.set_setting(conn, "rvtools_last_batch", "壞掉")                # 壞值：退回 6 小時窗，不報錯
        assert va.cdrom(conn, links={}, now=NOW)["count"] == 2
    finally:
        conn.close()


def test_U21_匯入會記批次時間(tmp_path):
    import rvtools_import
    conn = _conn(tmp_path)
    try:
        rvtools_import._mark_batch(conn, "2026-10-01 13:00:00", [{"vi_sdk_server": "vc1"}],
                                   {"vHealth": [{"VI SDK Server": "vc1"}, {"VI SDK Server": "vc2"}], "vTools": []})
        conn.commit()
        m = json.loads(db.get_setting(conn, "rvtools_last_batch"))
        assert m == {"vInfo": {"vc1": "2026-10-01 13:00:00"}, "vTools": {"vc1": "2026-10-01 13:00:00"},   # vTools 0 列也要記
                     "vHealth": {"vc1": "2026-10-01 13:00:00", "vc2": "2026-10-01 13:00:00"}}
        rvtools_import._mark_batch(conn, "2026-10-02 08:00:00", [], {"vHealth": [{"VI SDK Server": "vc2"}]})
        m = json.loads(db.get_setting(conn, "rvtools_last_batch"))
        assert m["vHealth"] == {"vc1": "2026-10-01 13:00:00", "vc2": "2026-10-02 08:00:00"} and "vInfo" in m
        rvtools_import._mark_batch(conn, "2026-09-01 08:00:00", [], {"vHealth": [{"VI SDK Server": "vc2"}]})   # 比較舊：不蓋
        db.set_setting(conn, "x", "y")
        assert json.loads(db.get_setting(conn, "rvtools_last_batch"))["vHealth"]["vc2"] == "2026-10-02 08:00:00"
        db.set_setting(conn, "rvtools_last_batch", json.dumps({"vHealth": None}))                              # 壞值不擋
        rvtools_import._mark_batch(conn, "2026-10-03 08:00:00", [], {"vHealth": [{"VI SDK Server": "vc2"}]})
        assert json.loads(db.get_setting(conn, "rvtools_last_batch"))["vHealth"] == {"vc2": "2026-10-03 08:00:00"}
    finally:
        conn.close()


def test_U20_VM內部磁碟已知例外(tmp_path):
    import capacity_exempt as ce
    conn = _conn(tmp_path)
    try:
        ce.ensure(conn)
        _extra(conn, "vPartition", "a", _part("vm1", "u1", "/data", 1000, 950))   # 95% 高
        _extra(conn, "vPartition", "b", _part("vm2", "u2", "/", 1000, 850))       # 85% 處理
        conn.commit()
        cand = [c for c in ce.candidates(conn)["rows"] if c["kind"] == "vmdisk"]
        assert sorted(c["key"] for c in cand) == ["u1::/data", "u2::/"]
        c1 = next(c for c in cand if c["key"] == "u1::/data")
        assert c1["used_pct"] == 95.0 and c1["cap_gb"] == round(1000 / 1024, 1)
        ce.set_exempt(conn, c1, "備份暫存區，固定滿", 90, "admin", now=datetime(2026, 10, 2, 9, 0))
        conn.commit()
        d = va.guest_disks(conn, links={}, now=NOW)
        assert (d["high"], d["handle"], d["exempted"]) == (0, 1, 1)
        assert d["rows"][0]["exempt_key"] == "u2::/" and d["rows"][0]["exempt_text"] is None
        assert va.overview(conn, now=NOW)["todo"] == 1
    finally:
        conn.close()



def test_U21_新一批0列_舊列不再列(tmp_path):
    conn = _conn(tmp_path)
    try:
        _health(conn, "a#0", "CDROM", "old", "VM has a CDROM device connected! CD/DVD drive 1", at="2026-10-01 09:00:00")
        db.set_setting(conn, "rvtools_last_batch", json.dumps({"vHealth": {"10.99.0.1": "2026-10-01 10:00:00"}}))
        conn.commit()
        c = va.cdrom(conn, links={}, now=NOW)
        assert c["count"] == 0 and c["old_rows"] == 1
    finally:
        conn.close()


def test_U20_例外分割區降到80以下仍取樣_沒UUID不能設例外(tmp_path):
    import capacity_exempt as ce
    conn = _conn(tmp_path)
    try:
        ce.ensure(conn)
        _extra(conn, "vPartition", "a", _part("vm1", "u1", "/data", 1000, 950))
        _extra(conn, "vPartition", "n", {**_part("nouuid", "", "/", 1000, 950)})
        conn.commit()
        cand = [c for c in ce.candidates(conn)["rows"] if c["kind"] == "vmdisk"]
        assert [c["key"] for c in cand] == ["u1::/data"]                       # 沒 UUID 的不給鍵
        ce.set_exempt(conn, cand[0], "暫存", 90, "admin", now=datetime(2026, 10, 2, 9, 0))
        conn.execute("UPDATE source_record SET payload = ? WHERE source_key = 'a'",
                      (json.dumps(_part("vm1", "u1", "/data", 1000, 500)),))  # 降到 50%
        conn.commit()
        s = [x for x in ce.vm_disk_samples(conn) if x["key"] == "u1::/data"]
        assert len(s) == 1 and s[0]["used_pct"] == 50.0
    finally:
        conn.close()


def test_U22_Tools已知例外_狀態換了照常提醒_到期恢復(tmp_path):
    import capacity_exempt as ce
    conn = _conn(tmp_path)
    try:
        ce.ensure(conn)
        _extra(conn, "vTools", "a", _tools("appliance", "u1", "toolsNotInstalled"))
        _extra(conn, "vTools", "b", _tools("vm2", "u2", "toolsNotRunning"))
        _extra(conn, "vTools", "c", _tools("vm3", "", "toolsNotInstalled"))          # 沒 UUID：不能設例外
        _extra(conn, "vTools", "d", _tools("dup-a", "ud", "toolsNotInstalled"))
        _extra(conn, "vTools", "e", {**_tools("dup-b", "ud", "toolsNotInstalled"), "VI SDK Server": "10.99.0.2"})
        _extra(conn, "vTools", "f", _tools("old", "u4", "toolsOld"))                   # 參考，不給鍵
        conn.commit()
        cand = {c["key"]: c for c in ce.candidates(conn)["rows"] if c["kind"] == "vmtools"}
        assert set(cand) == {"u1::toolsnotinstalled", "u2::toolsnotrunning", "ud::toolsnotinstalled"}  # 同 UUID 取最新一列；沒 UUID、版本舊沒有鍵
        assert cand["u1::toolsnotinstalled"]["used_pct"] is None
        ce.set_exempt(conn, cand["u1::toolsnotinstalled"], "廠商設備，裝不了 Tools", 30, "admin", now=datetime(2026, 10, 2, 9, 0))
        conn.commit()
        t = va.tools(conn, links={}, now=NOW)
        assert (t["not_installed"], t["not_running"], t["exempted"]) == (2, 1, 1)   # vm3、ud 照列
        assert t["exempted_by"] == {"toolsNotInstalled": 1, "toolsNotRunning": 0}
        assert all(r["vm"] != "appliance" for r in t["rows"])
        assert va.overview(conn, now=NOW)["todo"] == 3
        ce.tick(conn, now=datetime(2026, 10, 3, 9, 0), force=True)                      # 沒有用量：tick 不會讓它失效
        assert conn.execute("SELECT status FROM capacity_exempt").fetchone()[0] == "active"
        # 狀態換了（沒裝 → 沒在跑）：鍵不同，照常提醒新狀態
        conn.execute("UPDATE source_record SET payload = ? WHERE source_key = 'a'",
                     (json.dumps(_tools("appliance", "u1", "toolsNotRunning")),))
        conn.commit()
        t = va.tools(conn, links={}, now=NOW)
        assert t["exempted"] == 0 and any(r["vm"] == "appliance" and r["kind"] == "toolsNotRunning" for r in t["rows"])
        # 換回沒裝，但已過期：照常列、附「已到期」
        conn.execute("UPDATE source_record SET payload = ? WHERE source_key = 'a'",
                     (json.dumps(_tools("appliance", "u1", "toolsNotInstalled")),))
        conn.commit()
        later = datetime(2026, 11, 5, 9, 0)
        st = ce.load(conn, later)
        t = va.tools(conn, links={}, now=later, exempt_state=st)
        row = next(r for r in t["rows"] if r["vm"] == "appliance")
        assert t["exempted"] == 0 and row["exempt_text"].startswith("例外已到期")
    finally:
        conn.close()


def test_U22_檢核_修好後例外失效_不傳例外狀態也用傳入的時間(tmp_path):
    import capacity_exempt as ce
    conn = _conn(tmp_path)
    try:
        ce.ensure(conn)
        _extra(conn, "vTools", "a", _tools("appliance", "u1", "toolsNotInstalled"))
        _extra(conn, "vPartition", "p", _part("vm1", "u9", "/data", 1000, 950))
        conn.commit()
        cand = {c["key"]: c for c in ce.candidates(conn)["rows"]}
        set_at = datetime(2026, 10, 2, 9, 0)
        ce.set_exempt(conn, cand["u1::toolsnotinstalled"], "廠商設備", 30, "admin", now=set_at)
        ce.set_exempt(conn, cand["u9::/data"], "暫存", 30, "admin", now=set_at)
        conn.commit()
        later = datetime(2026, 11, 5, 9, 0)                    # 已過 30 天：不傳 exempt_state，也要用 later 判斷
        assert va.tools(conn, links={}, now=later)["exempted"] == 0
        assert va.guest_disks(conn, links={}, now=later)["exempted"] == 0
        assert va.tools(conn, links={}, now=NOW)["exempted"] == 1
        # 修好（變正常）：tick 把例外標失效，之後再壞照常提醒
        conn.execute("UPDATE source_record SET payload = ? WHERE source_key = 'a'", (json.dumps(_tools("appliance", "u1", "toolsOk")),))
        conn.commit()
        ce.tick(conn, now=datetime(2026, 10, 3, 9, 0), force=True)
        row = conn.execute("SELECT status, end_note FROM capacity_exempt WHERE kind = 'vmtools'").fetchone()
        assert row[0] == "void" and "toolsok" in row[1]
        conn.execute("UPDATE source_record SET payload = ? WHERE source_key = 'a'", (json.dumps(_tools("appliance", "u1", "toolsNotInstalled")),))
        conn.commit()
        assert va.tools(conn, links={}, now=NOW)["not_installed"] == 1
        # 關機（不在判斷資料裡）不算狀態改變
        conn.execute("DELETE FROM capacity_exempt")
        conn.commit()
        ce.set_exempt(conn, ce.candidates(conn)["rows"][0] if ce.candidates(conn)["rows"][0]["kind"] == "vmtools"
                      else next(c for c in ce.candidates(conn)["rows"] if c["kind"] == "vmtools"), "廠商設備", 30, "admin", now=set_at)
        conn.execute("UPDATE source_record SET payload = ? WHERE source_key = 'a'",
                     (json.dumps(_tools("appliance", "u1", "toolsNotInstalled", power="poweredOff")),))
        conn.commit()
        ce.tick(conn, now=datetime(2026, 10, 3, 9, 0), force=True)
        assert conn.execute("SELECT status FROM capacity_exempt WHERE kind = 'vmtools'").fetchone()[0] == "active"
    finally:
        conn.close()


def test_U24_設定最後異動各種格式都認得_認不得列原始值():
    from datetime import datetime as D
    p = va.parse_time
    assert p("2025-06-13 15:10:31") == D(2025, 6, 13, 15, 10, 31)
    assert p("2025-06-13T07:10:31.123Z") == D(2025, 6, 13, 7, 10, 31)
    assert p("2025/6/13 下午 03:10:31") == D(2025, 6, 13, 15, 10, 31)
    assert p("2025/6/13 上午 12:05:00") == D(2025, 6, 13, 0, 5, 0)
    assert p("2025/6/13 15:10") == D(2025, 6, 13, 15, 10, 0)
    assert p("6/13/2025 3:10:31 PM") == D(2025, 6, 13, 15, 10, 31)
    assert p(45821.5) == D(2025, 6, 13, 12, 0, 0)
    assert p("45821.5") == D(2025, 6, 13, 12, 0, 0)
    assert p("") is None and p(None) is None and p("亂寫") is None and p(5) is None


def test_U24_中文格式長期關機算得出來_認不得的列原始值(tmp_path):
    conn = _conn(tmp_path)
    try:
        _vinfo(conn, "u1", "old1", change="2025/6/13 下午 03:10:31")
        _vinfo(conn, "u2", "bad", change="亂寫的日期")
        conn.commit()
        o = va.powered_off(conn, links={}, now=NOW)
        assert o["count"] == 1 and o["rows"][0]["last_change"] == "2025-06-13 15:10:31"
        assert o["unknown_days"] == 1 and o["unknown_examples"] == ["亂寫的日期"]
    finally:
        conn.close()


def _aria(conn, uuid, vm, power="poweredOn", tools_run=None, tools_ver=None, vc="10.99.0.9", at="2026-10-01 09:00:00"):
    raw = {"VM": vm, "VM UUID": uuid, "Powerstate": power, "VI SDK Server": vc, "Aria Resource ID": f"r-{uuid}"}
    if tools_run:
        raw["Tools status"] = tools_run
    if tools_ver:
        raw["Tools version status"] = tools_ver
    conn.execute("INSERT INTO source_record (source, source_key, payload, resolved_status, collected_at) "
                 "VALUES ('vcenter',?,?,'matched',?)", (uuid, json.dumps({"vm_uuid": uuid, "raw": raw}), at))


def test_U24_API收集的vCenter_Tools用API狀態_不再說沒匯入(tmp_path):
    conn = _conn(tmp_path)
    try:
        _aria(conn, "a1", "noinst", tools_ver="guestToolsNotInstalled")
        _aria(conn, "a2", "norun", tools_run="guestToolsNotRunning", tools_ver="guestToolsCurrent")
        _aria(conn, "a3", "ok", tools_run="guestToolsRunning", tools_ver="guestToolsCurrent")
        _aria(conn, "a4", "old", tools_run="guestToolsRunning", tools_ver="guestToolsNeedUpgrade")
        _aria(conn, "a5", "off", power="poweredOff", tools_ver="guestToolsNotInstalled")
        conn.commit()
        o = va.overview(conn, now=NOW)
        t = o["tools"]
        assert (t["not_installed"], t["not_running"], t["old"], t["ok"], t["api_rows"]) == (1, 1, 1, 1, 4)   # 關機那台不算判斷
        assert all(r["source"] == "API" for r in t["rows"])
        assert o["missing"] == [] and o["api_vcs"] == ["10.99.0.9"]
        assert o["api_only"] == {"vPartition": ["10.99.0.9"], "vHealth": ["10.99.0.9"]}
    finally:
        conn.close()


def test_U24_API關機用第一次看到關機日(tmp_path):
    conn = _conn(tmp_path)
    try:
        _aria(conn, "o1", "long", power="poweredOff", at="2026-10-01 09:00:00")
        _aria(conn, "o2", "short", power="poweredOff", at="2026-10-01 09:00:00")
        conn.execute("DROP TABLE vm_off_seen")               # 模擬舊庫升版：第一次建表時用現有資料補起點（2026-10-01）
        va.ensure_off(conn)
        assert conn.execute("SELECT COUNT(*) FROM vm_off_seen").fetchone()[0] == 2
        conn.execute("UPDATE vm_off_seen SET first_off_at = '2026-06-01 09:00:00' WHERE vm_uuid = 'o1'")
        conn.commit()
        o = va.powered_off(conn, links={}, now=NOW)
        assert o["count"] == 1 and o["rows"][0]["vm"] == "long" and o["rows"][0]["basis"] == "first_seen"
        assert o["watching"] == 1 and o["unknown_days"] == 0
        va.note_power(conn, [{"raw": {"VM UUID": "o1", "Powerstate": "poweredOff"}}], "2026-10-08 09:00:00")
        va.note_power(conn, [{"raw": {"VM UUID": "o1", "Powerstate": "poweredOff"}}], "2026-10-08 09:00:00")   # 同一批重送不加次數
        assert conn.execute("SELECT seen_count FROM vm_off_seen WHERE vm_uuid = 'o1'").fetchone()[0] == 2
        assert "收到 2 次" in va.powered_off(conn, links={}, now=NOW)["rows"][0]["why"]
        va.note_power(conn, [{"raw": {"VM UUID": "o1", "Powerstate": "poweredOn"}}], "2026-10-09 09:00:00")
        assert conn.execute("SELECT COUNT(*) FROM vm_off_seen WHERE vm_uuid = 'o1'").fetchone()[0] == 0   # 開機就清掉
    finally:
        conn.close()


def test_U24_檢核_Tools對照正規化_混用環境照樣提醒缺頁():
    assert va.api_tools_status({"Tools status": "not running", "Tools version status": "guestToolsCurrent"}) == "toolsNotRunning"
    assert va.api_tools_status({"Tools status": "guestToolsRunning", "Tools version status": "guestToolsBlacklisted"}) == "toolsOld"
    assert va.api_tools_status({"Tools status": "怪值"}) == ""
    assert va.parse_time("2025/6/13下午03:10:31").hour == 15
    assert va.parse_time("2025/6/13 下午 03:10:31 垃圾") is None


def test_U24_檢核_混用環境_RVTools的vCenter沒匯分頁照樣提醒(tmp_path):
    conn = _conn(tmp_path)
    try:
        _aria(conn, "a1", "api-vm", tools_run="guestToolsRunning", tools_ver="guestToolsCurrent")
        _vinfo(conn, "r1", "rv-vm", power="poweredOn")              # RVTools 來的 vCenter（10.99.0.1）
        conn.commit()
        o = va.overview(conn, now=NOW)
        assert "vPartition" in o["missing"] and "vHealth" in o["missing"]
        assert o["tools"]["missing"] is False and o["tools"]["api_rows"] == 1
    finally:
        conn.close()
