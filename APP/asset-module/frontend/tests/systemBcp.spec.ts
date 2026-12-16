// U76（2026-12-12）系統履歷「營運持續」：顯示人改標記、改一列只送有變的欄、核心／RTO 沒寫說明不送、非管理員沒有「改」。全假資料。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

enableAutoUnmount(afterEach)
let calls: { url: string; opts: any }[] = []
let toasts: string[] = []
let canEdit = true
const Table = defineComponent({ props: ['rows', 'cols', 'prefix', 'unit', 'empty', 'exportCols', 'exportName'], setup(p, { slots }) {
  return () => h('div', { class: 'tbl', 'data-prefix': p.prefix, 'data-xcols': (p.exportCols ?? []).map((c: any) => c.k).join(',') }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' }, (p.cols ?? []).map((c: any) => {
    if (slots[`cell-${c.k}`]) return slots[`cell-${c.k}`]!({ row: r })
    return h('span', { class: `c-${c.k}` }, String(c.text ? c.text(r) : r[c.k]))
  }))))
} })
const cell = (label: string, value: string, extra: any = {}) => ({ label, value, import_value: value, manual: false, status: null, choices: [], note_required: false, ...extra })
function info() {
  return {
    api_id: 'N-001', can_edit: canEdit, can_export_restricted: canEdit, restricted_fields: ['alt_plan'],
    system: { is_core: cell('核心系統', '是', { choices: ['是', '否'], note_required: true }), core_reason: cell('核心判斷邏輯', '交易'), drill_freq: cell('演練頻率', '每年', { choices: ['每年', '每三年'] }), drill_2025h2: cell('2025 下半年演練', '') },
    orig: [{ orig_id: 'N-001', orphaned: false, cells: { orig_name: cell('原資產名稱', '甲'), rto: cell('RTO', '2小時', { manual: true, import_value: '1小時', note_required: true }), rpo: cell('RPO', '0.5小時', { note_required: true }), mtpd: cell('MTPD', '1小時', { note_required: true }), core_status: cell('核心系統狀態', 'V'), drill_priority: cell('優先演練程度', '高: 關鍵'), alt_plan: cell('中斷替代方案', '異地 AA'), ap_local_dr: cell('AP 本地備援', 'Y', { choices: ['Y', 'N', 'N/A'] }), ap_remote_dr: cell('AP 異地備援', 'Y'), db_local_dr: cell('DB 本地備援', 'N'), db_remote_dr: cell('DB 異地備援', 'N') } },
      { orig_id: 'N-005', orphaned: true, cells: { orig_name: cell('原資產名稱', '甲副'), rto: cell('RTO', '30分鐘'), rpo: cell('RPO', ''), mtpd: cell('MTPD', ''), core_status: cell('核心系統狀態', ''), drill_priority: cell('優先演練程度', ''), alt_plan: cell('中斷替代方案', ''), ap_local_dr: cell('AP 本地備援', ''), ap_remote_dr: cell('AP 異地備援', ''), db_local_dr: cell('DB 本地備援', ''), db_remote_dr: cell('DB 異地備援', '') } }],
  }
}

beforeEach(() => {
  calls = []; toasts = []; canEdit = true
  for (const [k, v] of Object.entries({ ref, reactive, computed, onMounted, watch })) vi.stubGlobal(k, v)
  vi.stubGlobal('useToast', () => ({ showToast: (m: string) => { toasts.push(m) } }))
  vi.stubGlobal('useApi', () => ({ apiFetch: async (url: string, opts: any = {}) => { calls.push({ url, opts }); return url.endsWith('/audit') ? { rows: [] } : info() } }))
})

async function mk() {
  const C = (await import('../components/v2/SystemBcp.vue')).default
  const w = mount(C, { props: { apiId: 'N-001' }, global: { stubs: { V2Table: Table, InfoNote: { template: '<i />' } } } })
  await flushPromises()
  return w
}

describe('U76 營運持續', () => {
  it('摘要顯示核心與最短 RTO（30分鐘＜2小時），人改有標記，清冊已無的原系統有標記', async () => {
    const w = await mk()
    expect(w.text()).toContain('核心 是')
    expect(w.text()).toContain('最短 RTO 30分鐘')
    expect(w.find('[data-testid="bcp-orig"]').text()).toContain('人改')
    expect(w.text()).toContain('清冊已無')
  })
  it('管理員改 RTO 沒寫說明不送；寫了只送有變的那一欄', async () => {
    const w = await mk()
    await w.findAll('.lb')[0].trigger('click')
    const inputs = w.find('[data-testid="bcp-editor"]').findAll('input')
    const rto = inputs.find(i => i.attributes('placeholder') === '清冊：1小時')!
    await rto.setValue('4小時')
    await w.find('[data-testid="bcp-editor"] .btn').trigger('click')
    await flushPromises()
    expect(calls.filter(c => c.opts.method === 'PUT')).toHaveLength(0)
    expect(toasts.join()).toContain('變更說明')
    const note = w.find('.note input')
    await note.setValue('改架構')
    await w.find('[data-testid="bcp-editor"] .btn').trigger('click')
    await flushPromises()
    const put = calls.find(c => c.opts.method === 'PUT')!
    expect(put.url).toBe('/api/business-systems/N-001/bcp')
    expect(put.opts.body).toEqual({ level: 'orig', orig_id: 'N-001', fields: { rto: '4小時' }, note: '改架構' })
  })
  it('非管理員：沒有改的按鈕，匯出欄不含中斷替代方案', async () => {
    canEdit = false
    const w = await mk()
    expect(w.find('[data-test="bcp-edit-sys"]').exists()).toBe(false)
    expect(w.findAll('.lb')).toHaveLength(0)
    expect(w.find('[data-testid="bcp-orig"]').attributes('data-xcols')).not.toContain('alt_plan')
  })
  it('管理員匯出欄含中斷替代方案', async () => {
    const w = await mk()
    expect(w.find('[data-testid="bcp-orig"]').attributes('data-xcols')).toContain('alt_plan')
  })
})
