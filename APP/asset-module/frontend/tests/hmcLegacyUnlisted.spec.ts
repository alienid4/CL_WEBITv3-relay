/**
 * 2.123.0 審查 F3：/api/hmc/consoles 的 items 會帶「未登記」列（unlisted:true，只是讓收失敗的位址看得到），
 * total／collected 不含它們。舊頁 pages/hmc.vue 照 items 逐列畫、頁頭寫「清單 total 台」，
 * 沒濾掉就會列數比頁頭多、未登記列被當一般 HMC。這裡釘住：舊頁不畫未登記列，列數＝頁頭台數。
 * 另外掃一遍前端所有呼叫這支清單端點的檔，每一個都要有處理 unlisted（或只讀 total／collected）。
 */
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import HmcLegacy from '../pages/hmc.vue'

let pending: { url: string; resolve: (v: any) => void }[] = []
beforeEach(() => {
  pending = []
  for (const [k, v] of Object.entries({ ref, reactive, computed, watch, onMounted })) vi.stubGlobal(k, v)
  vi.stubGlobal('definePageMeta', () => {})
  vi.stubGlobal('useToast', () => ({ showToast: () => {} }))
  vi.stubGlobal('useAuth', () => ({ isViewer: ref(false), isAdmin: ref(true) }))
  vi.stubGlobal('useApi', () => ({ apiFetch: (url: string) => new Promise(r => pending.push({ url, resolve: r })) }))
})
afterEach(() => { vi.unstubAllGlobals() })
enableAutoUnmount(afterEach)

const Stub = defineComponent({ setup(_p, { slots }) { return () => h('span', slots.default?.()) } })
const opts = { global: { components: { V2Banner: Stub, InfoNote: Stub } } }

const listed = (ip: string, collected = false) => ({ ip, hostname: `hmc-${ip}`, collected, system_count: null, lpar_count: null, collected_at: null, hmc_version: null })
const unlisted = (ip: string) => ({ ip, hostname: '', unlisted: true, collected: false, last_failed: '帳號或密碼錯誤' })

describe('舊頁 /hmc：未登記列不當一般 HMC 畫', () => {
  it('items 帶未登記列：表格列數＝頁頭「清單 N 台」，不出現未登記那個位址', async () => {
    const w = mount(HmcLegacy, opts)
    await flushPromises()
    for (const p of pending.splice(0)) {
      p.resolve(p.url === '/api/hmc/consoles'
        ? { items: [listed('10.99.3.1', true), listed('10.99.3.2'), unlisted('10.99.3.77')], total: 2, collected: 1, unlisted: 1 }
        : [])
    }
    await flushPromises()
    const rows = w.findAll('tbody tr').filter(r => r.find('td.mono').exists())
    expect(rows.length).toBe(2)
    expect(w.find('.prog').text()).toContain('清單 2 台')
    expect(w.text()).not.toContain('10.99.3.77')
  })
})

describe('前端每一個 /api/hmc/consoles 清單使用端都處理未登記列', () => {
  const root = resolve(__dirname, '..')
  const files: string[] = []
  const walk = (d: string) => {
    for (const n of readdirSync(d)) {
      if (['node_modules', '.nuxt', '.output', 'tests', 'dist'].includes(n)) continue
      const p = join(d, n)
      if (statSync(p).isDirectory()) walk(p)
      else if (/\.(vue|ts)$/.test(n) && readFileSync(p, 'utf-8').includes("'/api/hmc/consoles'")) files.push(relative(root, p).replace(/\\/g, '/'))
    }
  }
  walk(root)
  // 每個使用端怎麼處理：濾掉 unlisted、另外標示 unlisted、或只讀 total／collected（兩者後端都不含未登記）
  const HANDLED: Record<string, RegExp> = {
    'pages/hmc.vue': /!\s*\w+\.unlisted/,
    'components/v2/HmcSchedule.vue': /!\s*\w+\.unlisted/,
    'components/v2/Hmc.vue': /\.unlisted/,
    'pages/v2/collect.vue': /n\.hmc\.collected.*n\.hmc\.total/,
    'components/v2/DeviceScopeBar.vue': /\?scope=\$\{k\}/,       // U139：只抓 scope=retired／merged／new，後端這三種不附未登記補列
  }
  it('使用端清單沒有漏列（新增使用端要在這裡登記處理方式）', () => {
    expect(files.sort()).toEqual(Object.keys(HANDLED).sort())
  })
  for (const [f, re] of Object.entries(HANDLED)) {
    it(`${f} 有處理`, () => { expect(readFileSync(join(root, f), 'utf-8')).toMatch(re) })
  }
})
