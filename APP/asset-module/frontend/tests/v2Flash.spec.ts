/**
 * G1（2026-12-10）6.2 設備收集「IBM FlashSystem」頁籤：
 *   - 非管理員沒有收集按鈕；管理員選憑證收集，body 只帶憑證名稱；當場輸入時收完密碼清空
 *   - 明細 fd=：預設主機→LUN，host= 只看那台主機；失敗狀態顯示原因
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLatest } from '../composables/useLatest'
import Flash from '../components/v2/Flash.vue'

let pending: { url: string; opts: any; resolve: (v: any) => void; reject: (e: any) => void }[] = []
const route = reactive<{ query: Record<string, string> }>({ query: {} })
const auth = { isAdmin: false }
beforeEach(() => {
  pending = []; route.query = {}; auth.isAdmin = false
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted, useLatest })) vi.stubGlobal(k, v)
  vi.stubGlobal('useRoute', () => route)
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isAdmin: ref(auth.isAdmin), canWrite: ref(true), isViewer: ref(false) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string, opts: any) => new Promise((resolve, reject) => pending.push({ url, opts, resolve, reject })) }))
})
afterEach(() => vi.unstubAllGlobals())
enableAutoUnmount(afterEach)

const V2Table = defineComponent({ props: ['rows', 'cols', 'prefix'], setup(p, { slots }) {
  return () => h('div', { 'data-prefix': p.prefix }, (p.rows ?? []).map((r: any) => h('div', { class: 'row' },
    (p.cols ?? []).map((c: any) => h('span', { class: `c-${c.k}` }, slots[`cell-${c.k}`] ? slots[`cell-${c.k}`]!({ row: r }) : String(c.text ? c.text(r) : r[c.k] ?? ''))))))
} })
const pass = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const opts = { global: { components: { V2Table, InfoNote: pass, NuxtLink: pass } } }
const flush = async (fn: (p: any) => any) => { await flushPromises(); for (const p of pending.splice(0)) p.resolve(fn(p)); await flushPromises() }
const LIST = { items: [{ ip: '10.99.7.10', hostname: 'FSTEST01', collected: true, status: '失敗', kind_label: '認證失敗', last_message: '認證失敗：Permission denied' }], total: 1, collected: 1 }

describe('FlashSystem 收集（G1）', () => {
  it('非管理員沒有收集按鈕；狀態寫出失敗種類', async () => {
    const w = mount(Flash, opts)
    await flush(() => LIST)
    expect(w.find('[data-test="admin-only"]').exists()).toBe(true)
    expect(w.findAll('button').some(b => b.text() === '收集')).toBe(false)
    expect(w.find('.c-st').text()).toContain('失敗：帳號或密碼不對')        // U121：四頁籤同一套失敗字樣，原文點開看
  })
  it('管理員選憑證：body 只帶 ip＋憑證名稱；當場輸入收完清密碼', async () => {
    auth.isAdmin = true
    const w = mount(Flash, opts)
    await flush(p => (p.url === '/api/credentials' ? [{ name: 'FS_RO', kind: 'storage', username: 'webit3sc' }] : LIST))
    await w.findAll('button').find(b => b.text() === '收集')!.trigger('click')
    await w.find('select').setValue('FS_RO')
    await w.findAll('button').find(b => b.text() === '開始收集')!.trigger('click')
    await flushPromises()
    const post = pending.find(p => p.url === '/api/flash/collect')!
    expect(post.opts.body).toEqual({ ip: '10.99.7.10', credential: 'FS_RO' })
    post.resolve({ ok: true, kind: 'ok', message: '收集成功' })
    await flush(() => LIST)
    await w.findAll('button').find(b => b.text() === '收集')!.trigger('click')
    await w.find('select').setValue('')
    const inputs = w.findAll('.modal input')
    await inputs[0].setValue('webit3sc'); await inputs[1].setValue('pw')
    await w.findAll('button').find(b => b.text() === '開始收集')!.trigger('click')
    await flushPromises()
    expect(pending.find(p => p.url === '/api/flash/collect')!.opts.body).toEqual({ ip: '10.99.7.10', username: 'webit3sc', password: 'pw' })
    pending.find(p => p.url === '/api/flash/collect')!.reject({ data: { detail: '認證失敗：Permission denied' } })
    await flush(() => LIST)
    await w.findAll('button').find(b => b.text() === '收集')!.trigger('click')
    expect((w.findAll('.modal input')[1].element as HTMLInputElement).value).toBe('')
  })
  it('明細 fd=：預設主機→LUN；host= 只看那台', async () => {
    route.query = { tab: 'flash', fd: '10.99.7.10', host: 'HOSTA' }
    const w = mount(Flash, opts)
    await flush(p => (p.url.startsWith('/api/flash/systems/') ? {
      name: 'TEST_FS5300', status: '正常', data: { missing: [], events: [] }, hosts: [], ports: [], nodes: [], vdisks: [],
      maps: [{ host_id: '0', host_name: 'HOSTA', vdisk_id: '0', vdisk_uid: 'UIDA', capacity_bytes: 300 * 1024 ** 3 },
             { host_id: '1', host_name: 'HOSTB', vdisk_id: '1', vdisk_uid: 'UIDB', capacity_bytes: null }] } : LIST))
    const rows = w.findAll('[data-prefix="M"] .row')
    expect(rows.length).toBe(1)
    expect(rows[0].find('.c-vdisk_uid').text()).toBe('UIDA')
    expect(rows[0].find('.c-gb').text()).toBe('300')
  })
})
