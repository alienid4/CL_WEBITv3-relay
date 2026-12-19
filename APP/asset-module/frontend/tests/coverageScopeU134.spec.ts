// U134（2026-12-18 使用者定口徑「應該只要收已納管的」）：V2Coverage 頁首「已收 N／應收 M 台」只算已納管；
// 未納管跟不支援、排除並排在「範圍外」，三格各自顯示台數、點了下鑽（筆數＝格子數字）；應收 0 時百分比顯示「—」。
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { computed, onMounted, ref, watch } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Coverage from '../components/v2/Coverage.vue'

const wrappers: VueWrapper[] = []
afterEach(() => { wrappers.splice(0).forEach(w => w.unmount()); vi.unstubAllGlobals() })

const LABELS = { ok: '有資料', stale: '資料過期', failed: '收集失敗', pending: '已納管尚無資料', unmanaged: '未納管', unsupported: '不支援', excluded: '排除' }
function SUM(c: Record<string, number>) {
  const counts = { ok: 0, stale: 0, failed: 0, pending: 0, unmanaged: 0, unsupported: 0, excluded: 0, ...c }
  const scope = counts.ok + counts.stale + counts.failed + counts.pending
  const out = counts.unmanaged + counts.unsupported + counts.excluded
  return { kind: 'account', counts, scope_total: scope, valid: counts.ok, out_of_scope: out,
    out_of_scope_counts: { unmanaged: counts.unmanaged, unsupported: counts.unsupported, excluded: counts.excluded },
    pct: scope ? Math.round(counts.ok * 1000 / scope) / 10 : null,
    in_scope_states: ['ok', 'stale', 'failed', 'pending'], out_scope_states: ['unmanaged', 'unsupported', 'excluded'],
    state_labels: LABELS, label: '帳號', formula: `有資料且未逾期 ${counts.ok} ÷ 應收（已納管）${scope} 台`, source: 'x', stale_days: 8,
    platforms: ['Linux'], generated_at: '2026-12-18 10:00:00' }
}
const ROWS = (st: string, n: number) => Array.from({ length: n }, (_, i) => ({ key: `k${st}${i}`, name: `h${i}`, ip: `10.99.9.${i + 1}`, state: st }))

function mountCov(sum: any) {
  for (const [k, v] of Object.entries({ ref, computed, watch, onMounted })) vi.stubGlobal(k, v)
  const calls: any[] = []
  vi.stubGlobal('useApi', () => ({ apiFetch: vi.fn(async (_p: string, o: any) => {
    calls.push(o.query)
    const st = o.query.state
    if (!st) return sum
    const want = st === 'scope' ? sum.in_scope_states : st === 'out' ? sum.out_scope_states : [st]
    return { rows: want.flatMap((s: string) => ROWS(s, sum.counts[s] ?? 0)) }
  }) }))
  const Table = { props: ['rows'], template: '<div class="tbl" :data-n="rows.length"></div>' }
  const w = mount(Coverage, { props: { kind: 'account' }, global: { stubs: { InfoNote: { template: '<i class="note"><slot /></i>' }, V2Table: Table } } })
  wrappers.push(w)
  return { w, calls }
}

describe('U134 V2Coverage：應收只算已納管、範圍外三格', () => {
  it('已收 1／應收 4 台、25%；未納管 3 台不在應收', async () => {
    const { w } = mountCov(SUM({ ok: 1, stale: 1, failed: 1, pending: 1, unmanaged: 3, unsupported: 1, excluded: 1 }))
    await flushPromises()
    expect(w.find('[data-test="cov-recv"]').text().replace(/\s+/g, '')).toBe('已收1台／應收4台')
    expect(w.find('[data-test="cov-pct"]').text()).toBe('25%')
    const grp = w.find('[data-test="cov-out-group"]')
    expect(grp.find('[data-test="cov-out"]').text().replace(/\s+/g, '')).toBe('範圍外5')
    expect(grp.find('[data-test="cov-unmanaged"]').text().replace(/\s+/g, '')).toBe('未納管3')
    expect(grp.find('[data-test="cov-unsupported"]').text().replace(/\s+/g, '')).toBe('不支援1')
    expect(grp.find('[data-test="cov-excluded"]').text().replace(/\s+/g, '')).toBe('排除1')
    // 未納管只出現一次（在範圍外），不會又排在應收那幾格
    expect(w.findAll('[data-test="cov-unmanaged"]').length).toBe(1)
  })

  it('範圍外三格與「範圍外」都點得開，下鑽筆數＝格子數字', async () => {
    const sum = SUM({ ok: 2, pending: 1, unmanaged: 3, unsupported: 2, excluded: 1 })
    const { w, calls } = mountCov(sum)
    await flushPromises()
    for (const st of ['unmanaged', 'unsupported', 'excluded']) {
      await w.find(`[data-test="cov-${st}"]`).trigger('click')
      await flushPromises()
      expect(calls.at(-1)).toMatchObject({ kind: 'account', state: st })
      expect(Number(w.find('.tbl').attributes('data-n'))).toBe(sum.counts[st as keyof typeof sum.counts])
      await w.find(`[data-test="cov-${st}"]`).trigger('click')      // 收起
      await flushPromises()
    }
    await w.find('[data-test="cov-out"]').trigger('click')
    await flushPromises()
    expect(calls.at(-1)).toMatchObject({ state: 'out' })
    expect(Number(w.find('.tbl').attributes('data-n'))).toBe(sum.out_of_scope)
    expect(w.text()).toContain('範圍外')
    await w.find('[data-test="cov-scope"]').trigger('click')
    await flushPromises()
    expect(calls.at(-1)).toMatchObject({ state: 'scope' })
    expect(Number(w.find('.tbl').attributes('data-n'))).toBe(sum.scope_total)
  })

  it('全部未納管：應收 0 台、百分比顯示「—」不是 0% 或 100%', async () => {
    const { w } = mountCov(SUM({ unmanaged: 5 }))
    await flushPromises()
    expect(w.find('[data-test="cov-recv"]').text().replace(/\s+/g, '')).toBe('已收0台／應收0台')
    expect(w.find('[data-test="cov-pct"]').text()).toBe('—')
    expect(w.find('[data-test="cov-unmanaged"]').text().replace(/\s+/g, '')).toBe('未納管5')
  })

  it('只有不支援：應收 0、百分比「—」', async () => {
    const { w } = mountCov(SUM({ unsupported: 2 }))
    await flushPromises()
    expect(w.find('[data-test="cov-pct"]').text()).toBe('—')
    expect(w.find('[data-test="cov-unsupported"]').text().replace(/\s+/g, '')).toBe('不支援2')
  })

  it('註：口徑寫應收＝已納管、未納管不計入應收', async () => {
    const { w } = mountCov(SUM({ ok: 1, unmanaged: 1 }))
    await flushPromises()
    const note = w.find('.note').text()
    expect(note).toContain('應收＝已納管')
    expect(note).toMatch(/範圍外不計入應收：未納管/)
    expect(note).not.toContain('與排除不計入分母')
  })
})
