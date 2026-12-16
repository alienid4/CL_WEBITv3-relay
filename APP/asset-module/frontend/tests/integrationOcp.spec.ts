// OCP 叢集 API 唯讀收集（2.113.0，U86）設定畫面實掛：權杖欄位只送出不回顯（留空不送 token 鍵）、作廢權杖送 clear_token、
// 到期提醒有字、測試連線帶叢集名走 POST /test、立即收集走 POST /run、沒有任何「略過驗證」選項。API 全假、無網路。
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Comp from '../components/v2/IntegrationOcp.vue'

enableAutoUnmount(afterEach)
const calls: { url: string; opts: any }[] = []
const toasts: { m: string; t: string }[] = []
let view: any
let testReply: any

const baseView = () => ({
  enabled: false, run_at: '18:30',
  clusters: [
    { name: 'demo-ocp-a', api_url: 'https://api.demo-ocp-a.example.local:6443', cia_name: '', ca_pem: '', ca_set: false, enabled: true, has_token: true,
      token_expires: '2026-12-20', token_set_at: '2026-12-01 10:00:00', token_warn: '權杖 5 天後到期（2026-12-20），請先換新', updated_at: '', updated_by: 'admin' },
    { name: 'demo-ocp-b', api_url: 'https://api.demo-ocp-b.example.local:6443', cia_name: 'demo-ocp-bb', ca_pem: '', ca_set: false, enabled: true, has_token: false,
      token_expires: '', token_set_at: '', token_warn: '', updated_at: '', updated_by: 'admin' }],
  config_audit: [{ id: 1, at: '2026-12-15 09:00:00', username: 'admin', action: '新增 demo-ocp-a' }],
  latest: { clusters: [{ name: 'demo-ocp-a', status: '正常', message: '讀到 5 個節點', collected_at: '2026-12-15 18:30:05', ok_at: '2026-12-15 18:30:05', version: '4.16.21',
    upgrading: false, degraded_operators: [], degraded_count: 0, nodes_total: 5, nodes_ready: 5, nodes_at: '2026-12-15 18:30:05', nodes_fresh: false, missing: [], token_warn: '', configured: true }],
  counts: { 正常: 1, 待設定: 1 }, last_run: null, runs: [] },
})

function fakeApi(u: string, o: any = {}) {
  calls.push({ url: u, opts: o })
  const m = o.method ?? 'GET'
  if (u === '/api/integrations/ocp' && (m === 'GET' || m === 'PUT')) return Promise.resolve(view)
  if (u === '/api/integrations/ocp/test') return Promise.resolve(testReply)
  if (u === '/api/integrations/ocp/run') return Promise.resolve({ status: 'ok', message: '2 座叢集收集完成' })
  return Promise.resolve({})
}

const V2Table = defineComponent({
  props: ['rows', 'cols', 'prefix', 'empty'],
  setup(p) {
    return () => (p.rows.length
      ? h('table', { class: 'tbl', 'data-prefix': p.prefix }, p.rows.map((r: any) => h('tr', { class: 'row' }, p.cols.map((c: any) => h('td', { class: 'c-' + c.k }, String(r[c.k] ?? '—'))))))
      : h('p', { class: 'empty' }, p.empty))
  },
})

beforeEach(() => {
  calls.length = 0; toasts.length = 0
  view = baseView()
  testReply = { ok: true, message: '版本 4.16.21，節點清單讀得到' }
  for (const [k, v] of Object.entries({ ref, computed, onMounted, reactive })) vi.stubGlobal(k, v)
  vi.stubGlobal('useApi', () => ({ apiFetch: (u: string, o: any) => fakeApi(u, o) }))
  vi.stubGlobal('useToast', () => ({ showToast: (m: string, t: string) => toasts.push({ m, t }) }))
})

const mnt = () => mount(Comp, { global: { stubs: { InfoNote: { template: '<i class="note"><slot /></i>' }, V2Table, NuxtLink: { props: ['to'], template: '<a :href="to"><slot /></a>' } } } })
const btn = (w: any, t: string) => w.findAll('button').find((b: any) => b.text() === t)
const tokenInputs = (w: any) => w.findAll('input[aria-label=權杖]')

describe('OCP 叢集 API 設定畫面', () => {
  it('權杖不回顯：欄位空白、placeholder 寫已設定；到期提醒有字；沒有略過驗證', async () => {
    const w = mnt(); await flushPromises()
    const t = tokenInputs(w)
    expect(t.length).toBe(2)
    expect((t[0].element as HTMLInputElement).value).toBe('')
    expect(t[0].attributes('type')).toBe('password')
    expect(t[0].attributes('placeholder')).toContain('已設定')
    expect(t[1].attributes('placeholder')).toContain('未設定')
    expect(w.find('[data-test=token-warn]').text()).toContain('5 天後到期')
    const labels = w.findAll('input, select, textarea, button').map((e: any) => `${e.attributes('aria-label') ?? ''} ${e.text()}`).join('|')
    expect(labels).not.toMatch(/驗證|verify|insecure/i)                       // 沒有任何「略過憑證驗證」的控制項（說明文字講「沒有略過選項」不算）
  })

  it('儲存：留空的權杖不送 token 鍵；有填才送；作廢送 clear_token', async () => {
    const w = mnt(); await flushPromises()
    await tokenInputs(w)[1].setValue('sha256~demoTokenBBBBBBBBBBBBBBBBBBBB')
    await w.find('input[aria-label=作廢權杖]').setValue(true)
    await btn(w, '儲存設定')!.trigger('click'); await flushPromises()
    const put = calls.find(c => c.url === '/api/integrations/ocp' && c.opts.method === 'PUT')!
    const [a, b] = put.opts.body.clusters
    expect('token' in a).toBe(false)
    expect(a.clear_token).toBe(true)
    expect(b.token).toBe('sha256~demoTokenBBBBBBBBBBBBBBBBBBBB')
    expect(b.cia_name).toBe('demo-ocp-bb')
    expect(put.opts.body).toMatchObject({ enabled: false, run_at: '18:30' })
    expect(toasts.map(x => x.m)).toContain('已儲存設定')
  })

  it('測試連線帶叢集名走 POST /test；失敗也顯示原因', async () => {
    const w = mnt(); await flushPromises()
    await btn(w, '測試連線')!.trigger('click'); await flushPromises()
    const c = calls.find(x => x.url === '/api/integrations/ocp/test')!
    expect(c.opts).toMatchObject({ method: 'POST', body: { name: 'demo-ocp-a' } })
    expect(w.find('[data-test=test-result]').text()).toContain('連線成功')
    testReply = { ok: false, message: '權杖無效或已過期（401），請到設定頁更新權杖' }
    await btn(w, '測試連線')!.trigger('click'); await flushPromises()
    expect(w.find('[data-test=test-result]').text()).toContain('連線失敗：權杖無效')
  })

  it('立即收集走 POST /run；狀態燈六種都有字', async () => {
    const w = mnt(); await flushPromises()
    await btn(w, '立即收集')!.trigger('click'); await flushPromises()
    expect(calls.find(c => c.url === '/api/integrations/ocp/run')!.opts.method).toBe('POST')
    const lamps = w.find('[data-test=ocp-counts]').text()
    for (const s of ['正常 1', '過期 0', '失敗 0', '只收到一半 0', '沒收到 0', '待設定 1']) expect(lamps).toContain(s)
  })

  it('狀態表有節點資料時間，舊的標舊資料', async () => {
    const w = mnt(); await flushPromises()
    expect(w.find('.c-nodes_when').text()).toBe('2026-12-15 18:30:05（舊資料）')
    expect(w.find('.c-ready').text()).toBe('5／5')
  })
})
