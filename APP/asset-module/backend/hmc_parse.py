"""HMC（IBM Hardware Management Console）唯讀輸出 parser。

HMC CLI（lssyscfg／lshwres）預設輸出是每列一筆、`attr=value,attr=value` 逗號分隔；
值若含逗號會用雙引號包起來、內部雙引號用兩個表示。HMC 也常把**整組** `"attr=v1,v2"` 包起來，兩種都認。

⚠️ 2026-09-13：此 parser 依 HMC 官方指令格式撰寫。2026-12-10 首收（hmcviewer）已確認 lssyscfg／lshwres 基本欄位；
G2／G10～G13 加收的欄位名（wwpns、is_trunk、trunk_priority、curr_uncap_weight、desired_mem、drc_name…）
官方文件沒列輸出欄位，是【推論】＋J20／J21 實測幾欄，parser 一律 key=value 容錯（缺欄＝None，不猜）。
只解析文字、不連任何設備。
"""
from __future__ import annotations

import re
from datetime import datetime
import wwpn as _wwpn


def _read_quoted(line: str, j: int) -> tuple[str, int]:
    """line[j] 是開頭雙引號：讀到配對的結尾雙引號（"" 是一個字面雙引號），回 (內容, 結尾後位置)。"""
    buf = []
    j += 1
    n = len(line)
    while j < n:
        if line[j] == '"':
            if j + 1 < n and line[j + 1] == '"':   # 兩個雙引號＝一個字面雙引號
                buf.append('"'); j += 2; continue
            j += 1
            break
        buf.append(line[j]); j += 1
    return ''.join(buf), j


def parse_kv_line(line: str) -> dict:
    """`a=1,b="x,y",c=3` → {'a':'1','b':'x,y','c':'3'}（尊重雙引號內的逗號）。
    `a=1,"wwpns=w1,w2",c=3` → {'a':'1','wwpns':'w1,w2','c':'3'}（整組被包起來的寫法）。"""
    out: dict[str, str] = {}
    i, n = 0, len(line)
    while i < n:
        while i < n and line[i] in ' \t':                # `, "wwpns=…"`：逗號後的空白先跳過，引號才認得出來
            i += 1
        if i >= n:
            break
        if line[i] == '"':                              # 整組 "key=v1,v2" 被包起來
            tok, j = _read_quoted(line, i)
            if j < n and line[j] == ',':
                j += 1
            if '=' in tok:
                k, v = tok.split('=', 1)
                if k.strip():
                    out[k.strip()] = v.strip()
            i = j
            continue
        eq = line.find('=', i)
        if eq < 0:
            break
        key = line[i:eq].strip()
        j = eq + 1
        if j < n and line[j] == '"':
            val, j = _read_quoted(line, j)
            if j < n and line[j] == ',':
                j += 1
        else:
            comma = line.find(',', j)
            if comma < 0:
                val = line[j:]; j = n
            else:
                val = line[j:comma]; j = comma + 1
        if key:
            out[key] = val.strip()
        i = j
    return out


def parse_kv_lines(text: str) -> list[dict]:
    rows = []
    for ln in (text or '').splitlines():
        ln = ln.strip()
        if not ln or '=' not in ln:
            continue
        rows.append(parse_kv_line(ln))
    return rows


_NULLS = ('', 'null', 'none')


def nv(v):
    """HMC 的空值寫法（空字串、字面 null／none，不分大小寫）一律當 None，免得 "null" 被當成有值。"""
    if v is None:
        return None
    s = str(v).strip()
    return None if s.lower() in _NULLS else s


def rows(text: str) -> list[dict]:
    """parse_kv_lines＋每個值過 nv()（build_inventory 一律用這個）。"""
    return [{k: nv(v) for k, v in d.items()} for d in parse_kv_lines(text)]


# ---------------------------------------------------------------- WWPN


def norm_wwpn(w) -> str | None:
    """WWPN 正規化：一律走全站一把尺 wwpn.norm_wwpn（U52③）。"""
    return _wwpn.norm_wwpn(w)


def split_wwpns(v: str | None) -> list[str]:
    """一律走全站一把尺 wwpn.split_wwpns（U52③）。"""
    return _wwpn.split_wwpns(v)


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _key(d: dict) -> str | None:
    return d.get('lpar_id') or d.get('lpar_name') or d.get('name')


def _lpar_of(lpars: dict, d: dict) -> dict | None:
    """用 lpar_id 對，沒有就用名稱對。"""
    lid = d.get('lpar_id')
    if lid and lid in lpars:
        return lpars[lid]
    name = d.get('lpar_name') or d.get('name')
    for lp in lpars.values():
        if name and lp.get('name') == name:
            return lp
    return None


def _is_fc(desc: str | None) -> bool:
    low = (desc or '').lower()
    return 'fibre channel' in low or bool(re.search(r'\bfc\b', low)) or 'fiber channel' in low


def _not_running(state: str | None) -> bool:
    return (state or '').strip().lower() in ('not activated', 'not available', 'error', '')


def _ts(v) -> datetime | None:
    """lslparutil 的 time：預設 MM/DD/YYYY HH:MM:SS（也收 ISO 寫法）。"""
    s = nv(v)
    if not s:
        return None
    for fmt in ('%m/%d/%Y %H:%M:%S', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- 效能（G10）
def cpu_usage(samples: list[dict]) -> dict:
    """lslparutil -r lpar 同一分區的兩筆 sample 算用量（IBM 官方公式，取最近兩筆的差值）：
    共用：用量 PU＝(Δcapped+Δuncapped)/Δtime_cycles、使用率％＝(Δcapped+Δuncapped)/Δentitled×100；
    專用：用量 PU＝(Δcapped−Δidle)/Δtime_cycles、使用率％＝(Δcapped−Δidle)/Δcapped×100。
    樣本不夠、必要欄位沒有、任一差值為負（分區重開機／LPM 計數器歸零）或時間差為 0：回空（不猜，不把沒收到算成 0）。"""
    ev = []
    for s in samples:
        if (s.get('event_type') or 'sample') != 'sample':
            continue
        ts = _ts(s.get('time'))
        tc = _f(s.get('time_cycles'))
        if ts is None and tc is None:
            continue
        ev.append((ts or datetime.min, tc if tc is not None else -1.0, s))
    ev.sort(key=lambda x: (x[0], x[1]))                   # 時間轉成 datetime 再排（不用字串排 MM/DD/YYYY）
    if len(ev) < 2:
        return {}
    a, b = ev[-2][2], ev[-1][2]
    ded_mode = (b.get('curr_proc_mode') or '').lower() == 'ded'
    need = ('capped_cycles', 'idle_cycles', 'time_cycles') if ded_mode else ('capped_cycles', 'uncapped_cycles', 'entitled_cycles', 'time_cycles')
    d = {}
    for k in need:
        va, vb = _f(a.get(k)), _f(b.get(k))
        if va is None or vb is None:
            return {}
        d[k] = vb - va
        if d[k] < 0:
            return {}
    if d['time_cycles'] <= 0:
        return {}
    if ded_mode:
        used = d['capped_cycles'] - d['idle_cycles']
        pct = used / d['capped_cycles'] * 100 if d['capped_cycles'] > 0 else None
    else:
        used = d['capped_cycles'] + d['uncapped_cycles']
        pct = used / d['entitled_cycles'] * 100 if d['entitled_cycles'] > 0 else None
    if used < 0:
        return {}
    return {'cpu_used_units': round(used / d['time_cycles'], 2), 'cpu_used_pct': round(pct, 1) if pct is not None else None,
            'util_at': b.get('time'), 'util_from': a.get('time')}


# ---------------------------------------------------------------- 組合
#: 每個 managed system 加收的部分（key＝extra_by_sys 裡的鍵、名稱＝畫面「缺哪一部分」用語）
PARTS = {
    'fc': '虛擬 FC（client→VIOS、WWPN）',
    'nport': 'NPIV 登入狀態',
    'scsi': '虛擬 SCSI',
    'util': 'CPU 實際用量',
    'procpool': '共用處理器池',
    'eth': '虛擬網卡／SEA',
    'lic': '韌體版本',
    'slot': '實體卡歸屬與位置碼',
    'prof': '分區設定檔',
}


def build_inventory(sys_text: str, lpar_by_sys: dict[str, str] | None = None,
                    proc_by_sys: dict[str, str] | None = None,
                    mem_by_sys: dict[str, str] | None = None,
                    hmc_version: str | None = None,
                    extra_by_sys: dict[str, dict[str, str]] | None = None,
                    missing_by_sys: dict[str, dict[str, str]] | None = None) -> dict:
    """組出 {hmc_version, systems:[{name,type_model,serial,state,firmware,lpars:[...], ...}], vfc_rows:[...]}。

    extra_by_sys：{系統名: {部分鍵（PARTS）: 原始輸出}}；missing_by_sys：{系統名: {部分鍵: 沒收到的原因}}。
    記憶體／CPU（G12）：分區沒啟動（Not Activated）讀設定檔 desired_*，其他讀 curr_*；mem_src／cpu_src 標「目前／設定檔」。"""
    lpar_by_sys = lpar_by_sys or {}
    proc_by_sys = proc_by_sys or {}
    mem_by_sys = mem_by_sys or {}
    extra_by_sys = extra_by_sys or {}
    missing_by_sys = missing_by_sys or {}

    systems = []
    vfc_rows: list[dict] = []
    for s in rows(sys_text):
        name = s.get('name')
        if not name:
            continue
        ex = extra_by_sys.get(name, {})
        missing = dict(missing_by_sys.get(name, {}))
        # LPAR 基本資料
        lpars: dict[str, dict] = {}
        for lp in rows(lpar_by_sys.get(name, '')):
            key = lp.get('lpar_id') or lp.get('name')
            lpars[key] = {
                'name': lp.get('name'),
                'lpar_id': lp.get('lpar_id'),
                'env': lp.get('lpar_env'),          # aixlinux / vioserver / os400
                'state': lp.get('state'),
                'os_version': lp.get('os_version'),
                'curr_profile': lp.get('curr_profile'),
                'default_profile': lp.get('default_profile'),
                'vfc': [], 'vscsi': [], 'veth': [], 'slots': [],
            }
        # CPU（目前）
        for pr in rows(proc_by_sys.get(name, '')):
            lp = _lpar_of(lpars, pr)
            if lp is None:
                continue
            lp['curr_proc_units'] = pr.get('curr_proc_units')
            lp['curr_procs'] = pr.get('curr_procs')
            lp['proc_mode'] = pr.get('curr_proc_mode')                 # shared / ded
            lp['sharing_mode'] = pr.get('curr_sharing_mode')           # uncap / cap / share_idle_procs…
            lp['uncap_weight'] = pr.get('curr_uncap_weight')
            lp['max_proc_units'] = pr.get('curr_max_proc_units')
            lp['max_procs'] = pr.get('curr_max_procs')
            lp['pool_name'] = pr.get('curr_shared_proc_pool_name')
        # 記憶體（目前，MB）
        for me in rows(mem_by_sys.get(name, '')):
            lp = _lpar_of(lpars, me)
            if lp is not None:
                lp['curr_mem_mb'] = me.get('curr_mem')
        # 設定檔（G12／G13）：每個分區取 curr_profile → default_profile → 第一個
        profs: dict[str, list[dict]] = {}
        for pf in rows(ex.get('prof', '')):
            profs.setdefault(pf.get('lpar_name') or pf.get('lpar_id') or '', []).append(pf)
        for lp in lpars.values():
            cand = profs.get(lp['name'] or '') or profs.get(lp['lpar_id'] or '') or []
            pick = (next((p for p in cand if lp.get('curr_profile') and p.get('name') == lp.get('curr_profile')), None)          # 先比 curr_profile
                    or next((p for p in cand if lp.get('default_profile') and p.get('name') == lp.get('default_profile')), None)  # 再比 default_profile
                    or (cand[0] if cand else None))
            if pick:
                lp['profile_name'] = pick.get('name')
                lp['prof_mem_mb'] = pick.get('desired_mem')
                lp['prof_procs'] = pick.get('desired_procs')
                lp['prof_proc_units'] = pick.get('desired_proc_units')
                lp['prof_uncap_weight'] = pick.get('uncap_weight')
        # G12：顯示值＋來源
        for lp in lpars.values():
            if _not_running(lp.get('state')):
                lp['mem_mb'] = lp.get('prof_mem_mb')
                lp['mem_src'] = '設定檔' if lp.get('prof_mem_mb') is not None else None
                lp['proc_units'] = lp.get('prof_proc_units') or lp.get('prof_procs')
                lp['procs'] = lp.get('prof_procs')
                lp['cpu_src'] = '設定檔' if lp['proc_units'] is not None else None
            else:
                lp['mem_mb'] = lp.get('curr_mem_mb')
                lp['mem_src'] = '目前' if lp.get('curr_mem_mb') is not None else None
                lp['proc_units'] = lp.get('curr_proc_units') or lp.get('curr_procs')
                lp['procs'] = lp.get('curr_procs')
                lp['cpu_src'] = '目前' if lp['proc_units'] is not None else None
        # G2：虛擬 FC
        login: dict[str, str] = {}
        for nl in rows(ex.get('nport', '')):                       # lsnportlogin 原生 key=value
            w = norm_wwpn(nl.get('wwpn'))
            if w:
                login[w] = nl.get('wwpn_status') or ''
        for fc in rows(ex.get('fc', '')):
            lp = _lpar_of(lpars, fc)
            item = {'slot': fc.get('slot_num'), 'adapter_type': fc.get('adapter_type'),
                    'remote_lpar': fc.get('remote_lpar_name'), 'remote_lpar_id': fc.get('remote_lpar_id'),
                    'remote_slot': fc.get('remote_slot_num'), 'wwpns': split_wwpns(fc.get('wwpns'))}
            if lp is not None:
                lp['vfc'].append(item)
            if (fc.get('adapter_type') or '').lower() == 'client':
                for pos, w in enumerate(item['wwpns'], 1):
                    st = login.get(w)
                    vfc_rows.append({'system': name, 'lpar_name': fc.get('lpar_name') or (lp or {}).get('name'),
                                     'lpar_id': fc.get('lpar_id') or (lp or {}).get('lpar_id'), 'slot': item['slot'],
                                     'vios': item['remote_lpar'], 'vios_slot': item['remote_slot'], 'wwpn': w, 'wwpn_pos': pos,
                                     'login_status': st})
        # vSCSI
        for sc in rows(ex.get('scsi', '')):
            lp = _lpar_of(lpars, sc)
            if lp is not None:
                lp['vscsi'].append({'slot': sc.get('slot_num'), 'adapter_type': sc.get('adapter_type'),
                                    'remote_lpar': sc.get('remote_lpar_name'), 'remote_slot': sc.get('remote_slot_num')})
        # G11：虛擬網卡＋SEA（VIOS 上 is_trunk=1 的網卡＝SEA 橋接端；client 的 VLAN 對到哪台 VIOS 的 trunk）
        eths = rows(ex.get('eth', ''))
        trunks: list[dict] = []
        for e in eths:
            if str(e.get('is_trunk') or '') == '1':
                vl = {x for x in (nv(y) for y in re.split(r'[,\s]+', (e.get('port_vlan_id') or '') + ',' + (e.get('addl_vlan_ids') or ''))) if x}
                trunks.append({'vios': e.get('lpar_name'), 'vswitch': e.get('vswitch'), 'vlans': vl,
                               'priority': e.get('trunk_priority')})
        for e in eths:
            lp = _lpar_of(lpars, e)
            if lp is None:
                continue
            vlan = e.get('port_vlan_id')
            is_trunk = str(e.get('is_trunk') or '') == '1'
            sea = [] if is_trunk else sorted(
                (t for t in trunks if vlan in t['vlans'] and (not e.get('vswitch') or not t['vswitch'] or t['vswitch'] == e.get('vswitch'))),
                key=lambda t: (t['priority'] or '9', t['vios'] or ''))
            lp['veth'].append({'slot': e.get('slot_num'), 'vlan': vlan, 'addl_vlans': e.get('addl_vlan_ids'),
                               'vswitch': e.get('vswitch'), 'mac': e.get('mac_addr'), 'is_trunk': is_trunk,
                               'trunk_priority': e.get('trunk_priority'),
                               'sea_vios': [f"{t['vios']}（優先 {t['priority']}）" if t['priority'] else t['vios'] for t in sea]})
        # G10：CPU 實際用量
        util: dict[str, list[dict]] = {}
        for u in rows(ex.get('util', '')):
            util.setdefault(u.get('lpar_id') or u.get('lpar_name') or '', []).append(u)
        for lp in lpars.values():
            lp.update(cpu_usage(util.get(lp['lpar_id'] or '') or util.get(lp['name'] or '') or []))
        procpools = [{'name': p.get('name'), 'id': p.get('shared_proc_pool_id'),
                      'max_pool_proc_units': p.get('max_pool_proc_units'), 'curr_reserved': p.get('curr_reserved_pool_proc_units')}
                     for p in rows(ex.get('procpool', ''))]
        # G11：韌體（lslic -t sys）
        lic = (rows(ex.get('lic', '')) or [{}])[0]
        fw_lic = None
        if lic.get('activated_level') or lic.get('ecnumber'):
            fw_lic = ' '.join(x for x in (lic.get('activated_spname') or lic.get('ecnumber'), lic.get('activated_level')) if x) or None
        # G13：實體卡
        slots = []
        for sl in rows(ex.get('slot', '')):
            row = {'drc_name': sl.get('drc_name'), 'description': sl.get('description'), 'lpar_name': sl.get('lpar_name'),
                   'lpar_id': sl.get('lpar_id'), 'phys_loc': sl.get('phys_loc'), 'is_fc': _is_fc(sl.get('description'))}
            slots.append(row)
            lp = _lpar_of(lpars, sl) if (sl.get('lpar_id') or sl.get('lpar_name')) else None      # 未配置的槽：lpar_id／lpar_name 是 none／null
            if lp is not None:
                lp['slots'].append(row)
        lp_list = list(lpars.values())
        slot_known = 'slot' in ex and 'slot' not in missing
        for lp in lp_list:
            lp['is_vios'] = (lp.get('env') or '').lower() == 'vioserver'
            lp['fc_cards'] = sum(1 for x in lp['slots'] if x['is_fc']) if slot_known else None     # 實體卡沒收到＝不知道，不是 0
        vios = [lp for lp in lp_list if lp['is_vios']]
        vios_fc = [{'vios': v['name'], 'fc_cards': v['fc_cards'] if slot_known else None,
                    'single': (v['fc_cards'] < 2) if slot_known else None} for v in vios]
        systems.append({
            'name': name,
            'type_model': s.get('type_model'),
            'serial': s.get('serial_num'),
            'state': s.get('state'),
            'firmware': fw_lic or s.get('curr_sys_firmware') or s.get('sys_firmware'),
            'lic': lic or None,
            'procpools': procpools,
            # 沒有 VIOS（實體卡直接配給分區）＝未使用，不是缺資料；分區清單沒收到＝不知道（None），不可說成未使用
            'vios_layer': '使用中' if vios else (None if 'lpar' in missing else '未使用'),
            'vios_fc': vios_fc,
            'slots': slots,
            'prof_raw': ex.get('prof') if 'prof' not in missing else None,
            'missing': missing,
            'lpars': lp_list,
        })
    lpar_total = sum(len(s['lpars']) for s in systems)
    partial = [f"{s['name']}：{PARTS.get(k, k)}（{why}）" for s in systems for k, why in s['missing'].items()]
    return {'hmc_version': hmc_version, 'systems': systems,
            'system_count': len(systems), 'lpar_count': lpar_total,
            'vfc_rows': vfc_rows, 'partial': partial}
