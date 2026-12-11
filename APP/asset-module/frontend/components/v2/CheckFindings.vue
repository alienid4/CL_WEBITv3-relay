<script setup lang="ts">
// 主機頁「即時檢測」結果（2026-12-06 使用者：「只寫個異常，我完全看不出什麼東西異常」「誰吃了 33.6、誰最多才是重點」）。
// 三段：① 異常在哪（每件附證據＋先查指令）② 誰吃最多 CPU／記憶體 ③ 正常的收起來（展開＝4.1 同一份明細）。
// OS、開機時間這類主機頁上面已有的資料不再重列。指令只給複製，不做成執行按鈕（系統不替人按重啟）。
const props = defineProps<{ sel: any }>()
const c = computed(() => props.sel)
const { showToast } = useToast()
// 221／公司機走 http，瀏覽器不給 navigator.clipboard → 退回 execCommand（Antigravity 檢核 M11）
async function copy(cmd: string) {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(cmd)
    else {
      const t = document.createElement('textarea'); t.value = cmd; t.style.position = 'fixed'; t.style.opacity = '0'
      document.body.appendChild(t); t.select(); const ok = document.execCommand('copy'); t.remove()
      if (!ok) throw new Error('copy')
    }
    showToast('已複製：' + cmd.slice(0, 60))
  } catch { showToast('複製失敗，請在下方指令上按右鍵複製', 'error') }
}
const fin = (v: any) => typeof v === 'number' && Number.isFinite(v)
const gb = (kb: any) => (fin(kb) ? `${(kb / 1048576).toFixed(1)} GB` : '—')
// 路徑來自目標主機，貼回終端機前加單引號（Antigravity 檢核 H4）
const sq = (v: string) => `'${String(v).replace(/'/g, `'\\''`)}'`
const bad = (v: any) => !!v && v.level && v.level !== 'green'

interface Finding { lv: string; unit?: string; pat?: { key: string; label: string; detail?: string } | null; title: string; facts: string[]; log?: string[]; logNote?: string | null; inspect?: string[]; act?: string[]; seeTop?: 'cpu' | 'mem' }
const allFindings = computed<Finding[]>(() => {
  const x = c.value
  if (!x) return []
  const out: Finding[] = []
  if (!x.reachable) {
    out.push({ lv: 'red', title: x.unresolved ? '主機名查不到' : '連不上這台', facts: [x.error || '沒有錯誤訊息'] })
    return out
  }
  const detail: any[] = x.failed_detail ?? []
  for (const u of (x.failed_units ?? []) as string[]) {
    const d = detail.find(z => z.unit === u)
    const facts: string[] = []
    if (d?.oneshot) facts.push('批次工作：上一次執行失敗（不是服務現在掛著）')
    else if (d?.type) facts.push('常駐服務：現在沒在跑')
    if (d?.reason_hint || d?.result) facts.push(`失敗原因：${d.reason_hint || d.result}${d.exit_status && d.exit_status !== '0' ? `（結束碼 ${d.exit_status}）` : ''}`)
    if (d?.stopped_at) facts.push(`停止時間：${d.stopped_at}`)
    if (d?.last_active) facts.push(`最後一次啟動：${d.last_active}`)
    if (d?.restarts) facts.push(`systemd 自動重啟過 ${d.restarts} 次`)
    if (d?.status_text) facts.push(`服務自己回報：${d.status_text}`)
    if (d?.triggered_by) facts.push(`觸發來源：${d.triggered_by}`)
    out.push({ lv: 'red', unit: u, pat: x.failed_pattern?.[u] ?? null, title: `服務失敗：${u}`, facts, log: d?.log_lines ?? [], logNote: d?.log_note ?? null, inspect: d?.inspect ?? [`systemctl status -- ${sq(u)} --no-pager -l`, `journalctl -u ${sq(u)} -n 100 --no-pager`], act: d?.act })
  }
  for (const r of (x.readonly_mounts ?? []) as any[])
    out.push({ lv: 'red', title: `檔案系統變唯讀：${r.mount}`, facts: ['該可寫卻被重掛成唯讀，多半是磁碟出錯'], inspect: [`dmesg -T | grep -i -E "error|xfs|ext4" | tail -30`, `findmnt -- ${sq(r.mount)}`] })
  for (const d of (x.disks ?? []) as any[]) {
    if (!bad(d)) continue
    const p = d.use_pct ?? d.pct
    const ip = d.inode_pct != null && d.inode_pct >= 0 ? d.inode_pct : null
    const inodeWorse = ip != null && ip > (p ?? 0)
    out.push({ lv: d.level, title: inodeWorse ? `檔案數（inode）快滿：${d.mount} ${ip}%` : `磁碟快滿：${d.mount} ${p}%`, facts: [`已用 ${gb(d.used_kb)} / ${gb(d.size_kb ?? d.total_kb)}`, ...(ip != null ? [`inode ${ip}%`] : [])],
      // du／find 會掃整顆磁碟：加 ionice／nice 降到最低優先，避免在忙的正式機上雪上加霜（Antigravity 檢核 M12）
      inspect: inodeWorse
        ? [`ionice -c3 nice -n19 find ${sq(d.mount)} -xdev -type d -size +1M 2>/dev/null | head -20`]
        : [`ionice -c3 nice -n19 du -xh --max-depth=2 -- ${sq(d.mount)} 2>/dev/null | sort -h | tail -15`, `ionice -c3 nice -n19 find ${sq(d.mount)} -xdev -type f -size +500M -exec ls -lh {} + 2>/dev/null | sort -k5 -h | tail`] })
  }
  if (bad(x.cpu)) out.push({ lv: x.cpu.level, title: `CPU 偏高：${x.cpu.usage_pct}%`, facts: [`${x.cpu.ncpu} 核`, ...(x.cpu.iowait_pct != null ? [`等磁碟（iowait）${x.cpu.iowait_pct}%`] : [])], seeTop: 'cpu' })
  if (bad(x.load)) out.push({ lv: x.load.level, title: `負載偏高：每核 ${x.load.per_cpu}`, facts: [`1／5／15 分鐘：${x.load.load1}／${x.load.load5}／${x.load.load15}（${x.load.ncpu} 核）`], seeTop: 'cpu' })
  if (bad(x.mem)) out.push({ lv: x.mem.level, title: `記憶體偏高：${x.mem.used_pct}%`, facts: [`可用 ${gb(x.mem.avail_kb)} / 總共 ${gb(x.mem.total_kb)}`, ...(x.mem.swap_total_kb ? [`swap ${x.mem.swap_pct}%`] : [])], seeTop: 'mem' })
  if (bad(x.io)) out.push({ lv: x.io.level, title: `磁碟 I/O 很忙：${x.io.device} ${x.io.util}%`, facts: x.io.await_ms != null ? [`每次 I/O 平均等 ${x.io.await_ms} ms`] : [], inspect: ['iostat -xz 1 3'] })
  if (bad(x.tcp)) out.push({ lv: x.tcp.level, title: '連線狀態堆積', facts: [`CLOSE-WAIT ${x.tcp.close_wait}、SYN-RECV ${x.tcp.syn_recv}、TIME-WAIT ${x.tcp.time_wait}`], inspect: ['ss -tanp state close-wait | head -30'] })
  if (bad(x.net)) out.push({ lv: x.net.level, title: '網卡有錯誤／丟包', facts: [`錯誤 ${x.net.total_errs}、丟包 ${x.net.total_drops}`], inspect: ['ip -s link'] })
  if (bad(x.ssh_fails)) out.push({ lv: x.ssh_fails.level, title: `SSH 登入失敗 ${x.ssh_fails.fails} 次`, facts: [`來源 ${x.ssh_fails.distinct_ips} 個 IP`, ...((x.ssh_fails.top_sources ?? []) as any[]).slice(0, 3).map((s: any) => `${s.ip}：${s.count} 次`)] })
  if (bad(x.kernel_errors)) out.push({ lv: x.kernel_errors.level, title: `核心錯誤 ${x.kernel_errors.total} 筆`, facts: [`記憶體不足砍程式（OOM）${x.kernel_errors.oom} 筆、磁碟 I/O 錯誤 ${x.kernel_errors.io_error} 筆`, ...((x.kernel_errors.samples ?? []) as any[]).slice(0, 3).map((t: any) => String(t?.line ?? t))], inspect: ['dmesg -T --level=err,crit,alert,emerg | tail -30'] })
  if (bad(x.uptime)) out.push({ lv: x.uptime.level, title: '剛重開機', facts: [x.uptime.text || `開機 ${x.uptime.days} 天`], inspect: ['last -x reboot | head', 'journalctl -b -1 -n 50 --no-pager'] })
  // 門檻只在後端（裁判判定：前後端各寫一份會不一致）
  if (x.zombies_level && x.zombies_level !== 'green') out.push({ lv: 'yellow', title: `殭屍行程 ${x.zombies} 個`, facts: [], inspect: ['ps -eo pid,ppid,stat,comm | grep -w Z'] })
  if (x.ntp_synced === false) out.push({ lv: 'yellow', title: '時間沒同步', facts: ['NTP 未同步，時間可能飄'], inspect: ['timedatectl', 'chronyc tracking'] })
  if (x.dns_ok === false) out.push({ lv: 'yellow', title: 'DNS 查詢失敗', facts: [], inspect: ['cat /etc/resolv.conf'] })
  // 跟基準比（原本主機頁就有，換元件時不能掉；Antigravity 檢核 H3）
  const df = x.diff
  if (df?.missing_ports?.length) out.push({ lv: 'red', title: `監聽埠消失：${df.missing_ports.join('、')}`, facts: [`基準：${String(df.baseline_at || '').slice(0, 16)}`], inspect: ['ss -tlnp'] })
  if (df?.new_ports?.length) out.push({ lv: 'yellow', title: `新增監聽埠：${df.new_ports.join('、')}`, facts: [`基準：${String(df.baseline_at || '').slice(0, 16)}`], inspect: ['ss -tlnp'] })
  if (df?.disk_jumps?.length) out.push({ lv: 'yellow', title: '磁碟用量跳升', facts: df.disk_jumps.map((j: any) => `${j.mount} ${j.from}% → ${j.to}%`) })
  const order: Record<string, number> = { red: 0, yellow: 1 }
  // 同燈號內：新出現／反覆排前面，持續排後面（U13：時有時無比一直壞更值得先查）
  const pk = (f: Finding) => (f.pat?.key === 'persist' ? 1 : 0)
  return out.sort((a, b) => ((order[a.lv] ?? 2) - (order[b.lv] ?? 2)) || (pk(a) - pk(b)))
})
// 已知例外（U12）：人工登記過、還沒到期、同一台（識別碼相同）的失敗服務 → 收到下面「已知例外」，燈號照實不變
const ex = computed(() => c.value?.exceptions ?? null)
const knownOf = computed(() => new Map(((ex.value?.known ?? []) as any[]).map(k => [k.target, k])))
const findings = computed(() => allFindings.value.filter(f => !(f.unit && knownOf.value.has(f.unit))))
const knownFindings = computed(() => allFindings.value.filter(f => f.unit && knownOf.value.has(f.unit)).map(f => ({ f, k: knownOf.value.get(f.unit!) })))
const recovered = computed(() => (ex.value?.recovered ?? []) as any[])
const invalid = computed(() => (ex.value?.invalid ?? []) as any[])
const showKnown = ref(false)
const reg = reactive<{ unit: string; reason: string; owner: string; days: number; busy: boolean; err: string }>({ unit: '', reason: '', owner: '', days: 30, busy: false, err: '' })
function openReg(u: string) { Object.assign(reg, { unit: u, reason: '', owner: '', days: 30, busy: false, err: '' }) }
async function submitReg() {
  if (!reg.reason.trim() || !reg.owner.trim()) { reg.err = '原因和歸屬都要填'; return }
  reg.busy = true; reg.err = ''
  try {
    const r = await apiFetch<any>('/api/health-check/exceptions', { method: 'POST', body: { ip: c.value.ip, target: reg.unit, reason: reg.reason, owner: reg.owner, days: reg.days, machine_id: c.value.machine_id ?? null } })
    if (!c.value.exceptions) c.value.exceptions = { known: [], recovered: [], invalid: [] }
    c.value.exceptions.known = [...c.value.exceptions.known.filter((k: any) => k.target !== r.target), r]
    c.value.exceptions.invalid = (c.value.exceptions.invalid ?? []).filter((k: any) => k.target !== r.target)
    showToast(`已登記：${r.target}（到期 ${String(r.expire_at).slice(0, 10)}）`); reg.unit = ''
  } catch (e: any) { reg.err = `登記失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}` } finally { reg.busy = false }
}
const revoking = ref<number | null>(null)
async function revoke(k: any) {
  if (revoking.value != null) return
  if (!window.confirm(`撤銷「${k.target}」的已知例外登記？撤銷後它會列回異常（紀錄會保留）。`)) return
  revoking.value = k.id
  try {
    await apiFetch(`/api/health-check/exceptions/${k.id}`, { method: 'DELETE' })
    for (const key of ['known', 'recovered'] as const) c.value.exceptions[key] = c.value.exceptions[key].filter((z: any) => z.id !== k.id)
    showToast(`已撤銷：${k.target}`)
  } catch (e: any) { showToast(`撤銷失敗：${e?.data?.detail ?? e?.message ?? '未知錯誤'}`, 'error') } finally { revoking.value = null }
}
// 換一台主機或重新檢測：登記表單歸零，不能把上一台的草稿送到這一台（檢核 10）
watch(() => c.value?.ip, () => { reg.unit = '' })
const topRows = (k: string) => ((c.value?.[k] ?? []) as any[]).slice(0, 5).map((p, i) => ({ ...p, __no: i + 1, user: p.user ?? '—', mem: p.mem ?? '—' }))
const topCpu = computed(() => topRows('top_cpu'))
const topMem = computed(() => topRows('top_mem'))
const memLine = computed(() => {
  const m = c.value?.mem
  if (!m) return '記憶體 沒量到'
  const used = fin(m.total_kb) && fin(m.avail_kb) ? m.total_kb - m.avail_kb : null
  return `記憶體 ${m.used_pct ?? '—'}%（已用 ${gb(used)} / ${gb(m.total_kb)}）`
})
const cpuLine = computed(() => {
  const u = c.value?.cpu
  return u ? `CPU ${u.usage_pct}%（${u.ncpu} 核）` : 'CPU 沒量到'
})
const sum = (rows: any[], k: string) => Math.round(rows.reduce((a, r) => a + (Number(r[k]) || 0), 0) * 10) / 10
const memRest = computed(() => {
  const m = c.value?.mem
  if (!m || !fin(m.used_pct) || !topMem.value.length) return ''
  const top = sum(topMem.value, 'mem')
  // ps 的 %MEM 會把共享記憶體重複算（資料庫常見），合計可能超過整機已用（Antigravity 檢核 M10）
  if (top >= m.used_pct) return `前 ${topMem.value.length} 名合計 ${top}%（含共享記憶體重複計算，所以可能比整機已用還高）`
  return `前 ${topMem.value.length} 名合計 ${top}%；其餘 ${Math.round((m.used_pct - top) * 10) / 10}% 是其他行程與核心使用`
})
// 不自己扣算「正常幾項」（容易算錯，Antigravity 檢核 M13）：只講後端查了幾項
const total = computed(() => c.value?.coverage?.total ?? null)
// 異常清單是空的，但整體燈號不是綠：不可以寫「都正常」（Antigravity 檢核 H5）
const unexplained = computed(() => !findings.value.length && !knownFindings.value.length && !!c.value && c.value.overall && c.value.overall !== 'green')
const notes = computed(() => (c.value?.notes ?? []) as string[])
const missing = computed(() => (c.value?.coverage?.missing ?? []) as any[])
const showAll = ref(false)
const NL = String.fromCharCode(10)
const LVT: Record<string, string> = { red: '異常', yellow: '注意' }
</script>

<template>
  <div class="cf">
    <p class="meta">檢測時間 {{ c?.checked_at || '—' }}<template v-if="c?.took_ms != null">・耗時 {{ (c.took_ms / 1000).toFixed(1) }} 秒</template>
      <span v-if="c?.reachable && c?.complete === false" class="tag yellow">未完整檢測：{{ missing.map((m: any) => m.name).join('、') }}</span></p>
    <h4>異常在哪<span class="n">（{{ findings.length }} 件）</span></h4>
    <p v-if="unexplained" class="sub">燈號是「{{ LVT[c.overall] ?? c.overall }}」，但沒有對應到上面的項目，原因：{{ notes.join('；') || '見全部檢查明細' }}</p>
    <p v-else-if="!findings.length && knownFindings.length" class="sub">沒有新的異常；另有 {{ knownFindings.length }} 件已知例外（燈號照實維持）</p>
    <p v-else-if="!findings.length" class="ok">這次查到的項目都正常</p>
    <ol v-else class="fl">
      <li v-for="(f, i) in findings" :key="i" :class="f.lv">
        <div class="ft"><span class="no">F{{ i + 1 }}</span><span class="tag" :class="f.lv">{{ LVT[f.lv] ?? f.lv }}</span><b>{{ f.title }}</b><span v-if="f.pat" class="tag pat" :class="f.pat.key" :title="f.pat.detail" data-test="fail-pattern">{{ f.pat.label }}</span></div>
        <ul v-if="f.facts.length || f.pat?.detail" class="facts"><li v-if="f.pat?.detail">{{ f.pat.detail }}</li><li v-for="(t, j) in f.facts" :key="j">{{ t }}</li></ul>
        <template v-if="f.log">
          <pre v-if="f.log.length" class="log" data-test="fail-log">{{ f.log.join(NL) }}</pre>
          <p v-else-if="f.logNote" class="sub">日誌：{{ f.logNote }}</p>
        </template>
        <p v-if="f.seeTop" class="sub">看下方「{{ f.seeTop === 'cpu' ? 'CPU 用最多' : '記憶體用最多' }}」</p>
        <div v-if="f.inspect?.length" class="cmds"><span class="cl">先查</span>
          <button v-for="cmd in f.inspect" :key="cmd" type="button" class="cmd" :title="'點一下複製'" @click="copy(cmd)">{{ cmd }}</button></div>
        <div v-if="f.act?.length" class="cmds"><span class="cl warn">確認原因後</span>
          <button v-for="cmd in f.act" :key="cmd" type="button" class="cmd" :title="'點一下複製'" @click="copy(cmd)">{{ cmd }}</button></div>
        <template v-if="f.unit && ex">
          <button v-if="reg.unit !== f.unit" type="button" class="lb sm" data-test="reg-open" @click="openReg(f.unit)">登記為已知例外</button>
          <div v-else class="reg" data-test="reg-form">
            <label>原因<input v-model="reg.reason" maxlength="200" placeholder="例：屬巡檢系統，已停用"></label>
            <label>歸屬<input v-model="reg.owner" maxlength="200" placeholder="專案或負責人"></label>
            <label>到期<select v-model.number="reg.days"><option :value="30">30 天</option><option :value="90">90 天</option></select></label>
            <button type="button" class="btn" :disabled="reg.busy" @click="submitReg">登記</button>
            <button type="button" class="lb sm" @click="reg.unit = ''">取消</button>
            <InfoNote>登記後這個服務在報告裡收到「已知例外」，燈號不變；到期或主機重灌會自動失效。若是別的專案停用的服務，請對方把它 disable 或移除，從源頭解決。</InfoNote>
            <p v-if="reg.err" class="sub err">{{ reg.err }}</p>
          </div>
        </template>
      </li>
    </ol>
    <p v-if="invalid.length" class="sub">{{ invalid.length }} 筆登記已失效、列回異常：{{ invalid.map((k: any) => `${k.target}（${k.invalid_why}）`).join('、') }}</p>

    <template v-if="knownFindings.length">
      <button type="button" class="lb" data-test="known-toggle" @click="showKnown = !showKnown">{{ showKnown ? '▾' : '▸' }} 已知例外（{{ knownFindings.length }} 件，已登記）</button>
      <ol v-if="showKnown" class="fl">
        <li v-for="(x, i) in knownFindings" :key="x.k.id" class="known">
          <div class="ft"><span class="no">K{{ i + 1 }}</span><b>{{ x.f.title }}</b></div>
          <ul class="facts"><li>原因：{{ x.k.reason }}・歸屬：{{ x.k.owner }}</li><li>{{ x.k.created_by }} 登記於 {{ String(x.k.created_at).slice(0, 16) }}・到期 {{ String(x.k.expire_at).slice(0, 10) }}</li>
            <li v-for="(t, j) in x.f.facts" :key="j">{{ t }}</li></ul>
          <pre v-if="x.f.log?.length" class="log">{{ x.f.log.join(NL) }}</pre>
          <button type="button" class="lb sm" @click="revoke(x.k)">撤銷登記</button>
        </li>
      </ol>
    </template>
    <template v-if="recovered.length">
      <h4>已恢復<span class="n">（{{ recovered.length }} 件）</span><InfoNote>登記過、但這次沒有失敗。確認不會再發生就撤銷登記。</InfoNote></h4>
      <ol class="fl">
        <li v-for="(k, i) in recovered" :key="k.id" class="known">
          <div class="ft"><span class="no">R{{ i + 1 }}</span><b>{{ k.target }}</b><span class="sub">{{ k.invalid_why ? `登記已失效（${k.invalid_why}）` : '這次沒有失敗' }}・原因：{{ k.reason }}・到期 {{ String(k.expire_at).slice(0, 10) }}</span></div>
          <button type="button" class="lb sm" @click="revoke(k)">撤銷登記</button>
        </li>
      </ol>
    </template>

    <template v-if="c?.reachable">
      <h4>誰吃最多</h4>
      <div class="tops">
        <div>
          <p class="tl">{{ cpuLine }}<InfoNote>前 5 名行程，數字是檢測那一刻 ps 的 %CPU（單核為 100%）。</InfoNote></p>
          <V2Table v-if="topCpu.length" :rows="topCpu" prefix="C" :max="5" empty="沒有資料"
                   :cols="[{ k: 'comm', label: '程式' }, { k: 'user', label: '帳號' }, { k: 'pid', label: 'PID', mono: true }, { k: 'cpu', label: 'CPU %', mono: true }, { k: 'mem', label: '記憶體 %', mono: true }]" />
          <p v-else class="sub">這次沒收到行程清單</p>
        </div>
        <div>
          <p class="tl">{{ memLine }}<InfoNote>前 5 名行程，%MEM 是占實體記憶體的比例。</InfoNote></p>
          <V2Table v-if="topMem.length" :rows="topMem" prefix="M" :max="5" empty="沒有資料"
                   :cols="[{ k: 'comm', label: '程式' }, { k: 'user', label: '帳號' }, { k: 'pid', label: 'PID', mono: true }, { k: 'mem', label: '記憶體 %', mono: true }, { k: 'cpu', label: 'CPU %', mono: true }]" />
          <p v-else class="sub">這次沒收到行程清單</p>
          <p v-if="memRest" class="sub">{{ memRest }}</p>
        </div>
      </div>
    </template>

    <p v-if="missing.length" class="sub">沒查到：{{ missing.map((m: any) => m.name).join('、') }}<InfoNote><span v-for="m in missing" :key="m.key">{{ m.name }}：{{ m.why }}。</span></InfoNote></p>
    <button type="button" class="lb" data-test="check-all" @click="showAll = !showAll">{{ showAll ? '▾ 收起全部檢查明細' : `▸ 全部檢查明細${total != null ? `（共 ${total} 大類）` : ''}` }}</button>
    <V2HealthDetail v-if="showAll" :sel="c" />
  </div>
</template>

<style scoped>
.cf h4 { margin: 14px 0 6px; font-size: 15px; }
.cf h4 .n { color: var(--ink-soft); font-weight: 400; }
.ok { color: var(--good); }
.fl { list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }
.fl > li { border: 1px solid var(--border); border-left: 4px solid var(--border-strong); border-radius: 10px; padding: 8px 12px; background: var(--card); }
.fl > li.red { border-left-color: var(--bad); }
.fl > li.yellow { border-left-color: var(--warn); }
.ft { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.no { font-family: var(--disp); color: var(--ink-aux); font-size: 12px; }
.tag { font-size: 12px; padding: 1px 8px; border-radius: 999px; }
.tag.red { background: var(--bad-soft); color: var(--bad); }
.tag.yellow { background: var(--warn-soft); color: var(--warn-text); }
.facts { margin: 4px 0 0 18px; padding: 0; color: var(--ink-soft); font-size: 14px; overflow-wrap: anywhere; }
.meta { margin: 4px 0; font-size: 13px; color: var(--ink-soft); display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.cmds { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 6px; }
.cl { font-size: 12px; color: var(--ink-aux); min-width: 64px; }
.cl.warn { color: var(--warn-text); }
.cmd { overflow-wrap: anywhere; font-family: ui-monospace, Consolas, monospace; font-size: 12px; background: var(--sub); border: 1px solid var(--border); border-radius: 6px; padding: 2px 8px; cursor: pointer; color: var(--ink); text-align: left; }
.cmd:hover { border-color: var(--brand); }
.log { margin: 6px 0 0; padding: 8px 10px; background: var(--sub); border: 1px solid var(--border); border-radius: 8px; font-size: 12px; line-height: 1.5; white-space: pre-wrap; word-break: break-all; max-height: 220px; overflow: auto; }
.tops { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; }
.tl { margin: 0 0 4px; font-weight: 600; }
.sub { color: var(--ink-soft); font-size: 13px; margin: 6px 0; }
.tag.pat { background: var(--sub); color: var(--ink-soft); border: 1px solid var(--border); }
.tag.pat.new, .tag.pat.flap { border-color: var(--bad); color: var(--bad); }
.fl > li.known { border-left-color: var(--ink-aux); }
.lb.sm { font-size: 13px; padding: 4px 0; }
.reg { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 6px; font-size: 13px; }
.reg label { display: flex; gap: 4px; align-items: center; }
.reg input { width: 200px; }
.err { color: var(--bad); }
.lb { background: none; border: 0; color: var(--brand); cursor: pointer; padding: 6px 0; font-size: 14px; }
</style>
